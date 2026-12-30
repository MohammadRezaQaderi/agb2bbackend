# Phase 3 — Bank Mellat adapter for persistent purchase orders

## Scope

This phase connects the Phase 2 persistent order and allocation foundation to the already-tested Bank Mellat SOAP protocol. It does not copy the legacy AG payment tables or legacy capacity mutation code.

- Provider identifier: mellat
- SOAP WSDL: https://bpm.shaparak.ir/pgwchannel/services/pgw?wsdl
- Payment redirect host: bpm.shaparak.ir
- Amounts in the application and order snapshots remain integer Tomans (IRT).
- Only the adapter converts Tomans to Rials (amount_rial = amount_toman * 10).
- Mellat SaleOrderId / SOAP orderId is the SQL identity of the payment_attempt row.
- Mellat RefId is stored in payment_attempt.provider_payment_id.
- Mellat SaleReferenceId is stored as payment_verification.provider_reference.
- The callback is never treated as proof of payment by itself. bpVerifyRequest and bpSettleRequest must each have returned 0 before the atomic Phase 2 finalizer runs.

## API actions

All actions are behind the existing authenticated management dispatcher and its ins, sch, and ocon purchaser authorization:

- INSERT ag_create_purchase_order: accepts items and idempotency_key; recalculates the backend quote and stores immutable snapshots.
- INSERT ag_start_purchase_payment: accepts order_id and idempotency_key; creates/reuses an attempt, calls bpPayRequest, stores the RefId and redirect digest, and returns a transient redirect URL.
- INSERT ag_resume_purchase_payment: accepts order_id; finishes an own order whose payment the bank has already confirmed, or asks the bank again about an uncertain one, and returns the order plus payment_status. It never starts a payment.
- SELECT ag_get_purchase_order: accepts order_id; returns only the authenticated purchaser's order. payment_confirmed tells that the bank confirmed a payment, even while the order is still pending. payment_uncertain tells that the purchaser returned from the bank with a payment the bank has not confirmed to us; it is never proof of payment.
- SELECT ag_list_purchase_orders: accepts page (from 1), page_size (1 to 50, default 20) and open_only; returns the purchaser's own orders, newest first, with has_more. It contains no bank references.

Public bank callback:

- POST /ag_api/payment/mellat/callback
- Form fields: RefId, ResCode, SaleOrderId, SaleReferenceId
- Correlates the bank RefId and SaleOrderId with the stored attempt.
- On ResCode == 0, calls Verify and then Settle server-to-server.
- Only a fully verified and settled callback calls finalize_verified_payment_with_retry.
- Duplicate callbacks return the already-paid result only when the stored verification matches the same attempt and SaleReferenceId.
- A nonzero ResCode, failed Verify, or failed Settle never allocates capacity. Such callbacks leave the attempt pending for reconciliation; they are not treated as verified failures.
- Everything the backend can refuse on its own (order state, amount, product closed by the NAMA flag) is checked before the bank is contacted.

The finalizer keeps capacity increments, capacity logs, allocation ledger rows, and the paid transition in the same SQL transaction.

## Steps and recovery

Each successful bank answer is committed before the next step, in columns that already exist:

| Recorded state (order still pending) | Meaning | Recovery |
|---|---|---|
| attempt `initialized`, no `payment_verification` row | nobody returned from the bank with a payment: unpaid or abandoned | none |
| attempt `initialized`, verification `succeeded` with `verified = 0` | **uncertain**: the purchaser returned with a payment, but the bank has not answered 0. Outage, lost answer, a code we can't interpret, or a crash | resume or a repeated callback asks the bank again; otherwise operator review |
| attempt `initialized`, verification `succeeded` with `verified = 1` | confirmed; settlement not recorded | resume asks the bank to settle; any answer other than 0 needs an operator |
| attempt `verified`, verification `succeeded` with `verified = 1` | settled; capacity not allocated | resume allocates without contacting the bank |

- The uncertain row is committed **before** the bank is asked to verify. If it can't be written, the bank is not asked. Its reference is stored as `claim:<bank_order_id>:<SaleReferenceId>`, so an unproven number can't occupy the unique reference of a real payment. No column was added.
- While any order of an account is uncertain, or confirmed but unfinished, the backend refuses new orders and payment links for the whole account, from any tab or session. The check is repeated under a lock on the account after the bank has issued a link, so a link is never handed out after the claim was recorded.
- Resume runs on a repeated callback, on ag_resume_purchase_payment, or with `python scripts/mellat_payments.py --resume <order_id>`. No job runs it automatically.
- `python scripts/mellat_payments.py` lists all three groups and changes nothing.
- Every stop writes one api_logs row: end_point `payment/mellat`, func_name = the step that did not finish, data = `order_id`, `bank_order_id` (the number sent to the bank for this attempt) and `bank_code` (null when the bank did not answer), plus the time. The same essentials go to the process log, also when the database can't be written. Credentials, raw bank answers, RefId and SaleReferenceId are not logged; the confirmed SaleReferenceId is kept in `payment_verification`.
- While a confirmed payment is unfinished, the order cannot start another payment, be canceled, or be closed by the NAMA conversion (`confirmed_payment_not_allocated` blocks its plan).
- Codes 43 and 45 are described by third-party clients as "already verified" and "already settled". They are not accepted as success until Behpardakht's own documentation confirms them, so a lost bank answer needs an operator. They never release or complete a payment by themselves.

## Operator review

`scripts/mellat_payments.py` ends each unfinished payment with one of these, derived from the recorded state and the last logged event (there is no separate state in the schema):

| Shown | What to do |
|---|---|
| RESUME | Run the script with `--resume <order_id>`. It continues only from what the bank confirmed |
| OPERATOR REVIEW | The bank gave a code we can't interpret, or its result is unknown. Check the merchant panel as below |
| OWNER DECISION | The product was closed by a NAMA change. Honour, convert or refund is the owner's choice |
| NONE | Unpaid or abandoned. Review it only if the purchaser reports a charge |

If an event could not be written to api_logs, the list can't show its code; search the process log for `Payment stopped at`.

First run `--resume <order_id>` once: after an outage the bank may simply answer now. If it is still unclear, search the merchant panel by `bank_order_id` and note whether the payment exists, its amount in rials (ten times the order's tomans), whether it is verified, settled or reversed, with the times, and the bank's reference (SaleReferenceId). Then record what the panel shows:

| The panel shows | Command | Effect |
|---|---|---|
| Paid and **settled** | `--settled <order_id> --bank-reference <n> --amount-rial <n>` | the capacity is added once, without asking the bank |
| Paid and **verified, not settled** | `--verified <order_id> --bank-reference <n> --amount-rial <n>` | the bank is asked to settle; the capacity is added only if it answers 0 |
| **Absent, failed or reversed** | `--not-paid <order_id>` | the attempt is closed without capacity, and the account can pay again with a new order |
| Paid, but neither verified nor reversed yet | none | wait and look again; ask Behpardakht if it stays so |

Each needs `--operator <name>` and `--note <what the panel shows>`. Without `--apply` the command only says whether it would be accepted. Example:

    python scripts/mellat_payments.py --settled <order_id> --bank-reference <n> --amount-rial <n> --operator <name> --note "settled, 14:05"

- The amount and the reference must be those of the order. If they differ, nothing is recorded: escalate to the owner.
- `--not-paid` is refused until 30 minutes after the bank was last asked, because its answer may still arrive. Use it only when the panel shows a final result: once closed, a late return from the bank is logged as `callback_conflict` and does not add capacity.
- A recorded settlement can't be declared unpaid. Refunds are an owner decision.
- Every finding writes an `api_logs` row (`operator_settled`, `operator_verified`, `operator_not_paid`) with the operator's name and note, in the same transaction.
- Don't add the capacity by an admin charge while the order can still be completed: a later resume would add it a second time.

The backend never records a confirmation or settlement without the bank's `0` or an operator's finding, and never refunds or reverses a payment.

## Unpaid orders

There is no cancel action. An unpaid order stays `pending`; the same attempt can be paid again until the order expires, 30 minutes after it was created. After that a new order is needed. The expired order is not relabelled and can still be completed if the bank confirms a payment for it.

## Orders open at a NAMA flag change

- Not confirmed yet: the bank is not asked to verify or settle, the callback returns verification_pending and `check_products` is logged. Whether and when the bank returns the purchaser's money is Mellat's rule and must be confirmed with Behpardakht.
- Already confirmed or settled: held as recorded. The purchase is never converted to another product. Honouring, converting or refunding it is an owner decision; refunds are not implemented.
- Best avoided: disable Mellat, wait for open payments to finish, and check that `scripts/mellat_payments.py` lists nothing before changing the flag.

## Deployment configuration

Payment is disabled by default. Enable it only in the intended environment after the existing Phase 2 migration is reviewed/applied and the callback URL is reachable over HTTPS.

Required when AG_MELLAT_ENABLED=true in production:

- AG_MELLAT_USERNAME
- AG_MELLAT_PASSWORD
- AG_MELLAT_TERMINAL_ID
- AGB2B_MELLAT_CALLBACK_URL — exact public API callback URL
- AGB2B_MELLAT_RETURN_URL — approved U frontend return page

Optional:

- AG_MELLAT_WSDL_URL
- AG_MELLAT_PAYMENT_URL — must remain on bpm.shaparak.ir

Credentials have no source-code defaults. Do not copy secrets into Git or print them in deployment logs. Existing AGUserBackend environment variable names may be reused by the deployment secret store, but the B2B process must receive them explicitly.

## Important boundaries

- No migration is added in this phase; it uses PaymentAttempt.id for the bank SaleOrderId and existing provider/reference columns.
- No legacy AG payment tables are written.
- No discount behavior is copied.
- No capacity is allocated from callback form fields.
- Payment stays disabled unless AG_MELLAT_ENABLED=true.
- The current callback intentionally does not mark a nonzero ResCode as a verified failure. Only an operator's finding releases an attempt after an ambiguous callback.
- The frontend must use the authenticated actions above and redirect to the returned redirect_url. The return page must fetch the order status from ag_get_purchase_order; query-string status alone is not authoritative.


Capacity counter note: paid allocations preserve `used` and advance `total_allowed` from `max(stored total_allowed, allowed + used)` to avoid carrying forward legacy undercounts.
