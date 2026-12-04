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
- The callback is never treated as proof of payment by itself. bpVerifyRequest and bpSettleRequest must both return 0 before the atomic Phase 2 finalizer runs.

## API actions

All actions are behind the existing authenticated management dispatcher and its ins, sch, and ocon purchaser authorization:

- INSERT ag_create_purchase_order: accepts items and idempotency_key; recalculates the backend quote and stores immutable snapshots.
- INSERT ag_start_purchase_payment: accepts order_id and idempotency_key; creates/reuses an attempt, calls bpPayRequest, stores the RefId and redirect digest, and returns a transient redirect URL.
- SELECT ag_get_purchase_order: accepts order_id; returns only the authenticated purchaser's order.

Public bank callback:

- POST /ag_api/payment/mellat/callback
- Form fields: RefId, ResCode, SaleOrderId, SaleReferenceId
- Correlates the bank RefId and SaleOrderId with the stored attempt.
- On ResCode == 0, calls Verify and then Settle server-to-server.
- Only a fully verified and settled callback calls finalize_verified_payment_with_retry.
- Duplicate callbacks return the already-paid result only when the stored verification matches the same attempt and SaleReferenceId.
- A nonzero ResCode, failed Verify, or failed Settle never allocates capacity. Such callbacks leave the attempt pending for reconciliation; they are not treated as verified failures.

The finalizer keeps capacity increments, capacity logs, verification records, allocation ledger rows, and the paid transition in the same SQL transaction.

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
- The current callback intentionally does not mark a nonzero ResCode as a verified failure. A separate inquiry/reconciliation policy is required before releasing an initialized attempt for retry after an ambiguous callback.
- The frontend must use the authenticated actions above and redirect to the returned redirect_url. The return page must fetch the order status from ag_get_purchase_order; query-string status alone is not authoritative.


Capacity counter note: paid allocations preserve `used` and advance `total_allowed` from `max(stored total_allowed, allowed + used)` to avoid carrying forward legacy undercounts.
