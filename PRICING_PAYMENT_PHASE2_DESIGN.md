# Pricing and Payment Phase 2 Foundation

## Existing model findings

- Purchaser identities are `users.user_id` rows with roles `ins`, `sch`, and
  `ocon`. Each purchaser is the owner of their own capacity rows; no separate
  organization table/foreign key is part of these purchase identities.
- `capacity_package` has nullable `user_id` and `package_name`, plus
  `allowed`, `used`, and `total_allowed`. There is no `entitlement_key` column
  in the existing schema. Existing consumers identify capacity by
  `(user_id, package_name)`: `AG` and `SCL` are package-wide keys, while every
  PSY product uses its exact `PSY_*` name. The filtered unique index applies to
  non-null natural keys; null-key legacy rows are not allocatable and are not
  consolidated by this work.
  Student assignment consumes one `allowed` unit and increments `used`.
- `TODO.md` documents that duplicate `capacity_package` keys have existed in
  some databases. Allocation now rejects duplicate rows; the source migration
  also stops before installing the unique index if duplicates remain. A
  data-reviewed normalization must precede applying that migration there.
- AG and SCL are package-wide counters: all students granted AG (or SCL) access
  consume that package's shared capacity.
- PSY is already represented by exact `PSY_*` package names in
  `capacity_package`; student assignment, access records, quiz keys, and report
  catalogs use those names. This is assessment-specific capacity, not a generic
  PSY counter. The new allocator uses `product_id` verbatim, so buying
  `PSY_NEO` cannot credit `PSY_ANX`.
- Legacy `payment` and `payment_log` are historical/legacy structures with no
  safe order-level idempotency, immutable pricing snapshot, currency, or
  allocation foreign key. They remain unchanged and are not reused.
- Purchasers own their own orders. The purchaser FK, role snapshot, and
  role-specific profile ID (`ins_id`, `sch_id`, or `ocon_id`) preserve the
  organization/owner context. The profile ID is resolved from the database and
  is an audit snapshot, not a client-provided value. No student relationship
  is created by ordering.

## Added persistence model

ORM models are in `helper/db/sqlalchemy/models.py`; proposed additive SQL Server
DDL is in `helper/db/migrations/2026_12_02_purchase_orders.sql`. It is not
registered for automatic execution and has not been run. Before creating order
tables, that script verifies/adds the unique capacity-package index and aborts
if duplicate entitlement rows still exist; data cleanup needs a separate
reviewed plan.

- `purchase_order`: stable UUID, purchaser FK, role and profile ID snapshots,
  unique purchaser-scoped idempotency key, canonical request fingerprint,
  integer IRT total snapshot, price schedule version, state, expiry and audit
  times.
- `purchase_order_item`: one row per category/product, canonical product ID,
  quantity, integer-Toman unit/line amounts, currency and source schedule.
  Product identity is unique within an order.
- `payment_attempt`: numbered attempts, order FK, immutable amount/currency,
  attempt idempotency key, provider identifiers when later selected, state,
  redirect digest (not the raw redirect URL) and time fields.
- `payment_verification`: server verification evidence with unique
  provider/reference and unique attempt reference, verified outcome,
  amount/currency, timestamp and optional payload hash. Never store provider
  secrets here.
- `capacity_allocation`: one durable allocation per order item, exact
  `capacity_package` FK and product code, quantity, verification FK and unique
  allocation idempotency key. A multi-product order produces one row per line.

All amount fields use integers in Tomans and constraints reject negative values,
nonpositive quantities and line totals that do not equal unit price times
quantity. SQL Server triggers reject updates/deletes to order items, changes to
order ownership/price snapshots, and deletion of orders. No backfill is required because the new schema is
for new orders only. Rollback is only safe while every new table is unused; drop
in reverse FK order and never touch legacy payment or capacity tables.

Migration status: source-only, reviewed, and never executed. No database was
queried or modified for this phase. Applying it requires separate owner
authorization after inspection of the target SQL Server capacity rows and
approval of any necessary duplicate-key reconciliation.

## Lifecycle and API boundary

```text
draft --create payment attempt--> pending --server verified success--> paid
  |                                  |
  +--cancel/expire------------------ +--cancel/expire (only before paid)

Provider-verified failed/canceled/expired attempts remain attached to a pending
order, which can receive a new keyed attempt. An order with an active attempt
cannot be canceled or expired until the provider confirms a terminal outcome.
`failed` is reserved for a future terminal order policy. Paid is final here;
refunds/reversals are not implemented.
```

`services/purchase_orders.py` creates draft snapshots by recalculating the
existing combined quote server-side; caller totals and prices are not accepted.
Same purchaser + same idempotency key + same canonical item set returns the
existing snapshot. Reusing the key for another item set fails. A unique database
constraint is the final defense if simultaneous first submissions race; callers
must reload the winner after a uniqueness conflict. Payment attempt creation is
also keyed by a purchaser-owned retry key, serialized on the order row, and
rejects opening another attempt while one is created/initialized.

Order retrieval and list operations are scoped to the authenticated purchaser;
order details include item-level allocation status. `record_payment_initialization`
accepts adapter output only for an owned, pending attempt, and validates HTTPS
redirect URLs against a trusted server-configured allowlist specific to that
provider. The raw URL is returned transiently to the caller; only its SHA-256
digest is persisted, avoiding accidental storage of bearer tokens in URL paths
or query strings. The function performs no network request and cannot mark an
order paid or allocate capacity. At the Phase 2 foundation stage, no payment
endpoints were registered; the opt-in Mellat adapter and gated endpoints are
documented in the Phase 2.2 section below.

## Exactly-once allocation boundary

The callback handler obtains server-to-server verification evidence from the
configured provider adapter. It then invokes
`finalize_verified_payment` inside one SQLAlchemy transaction. The function:

1. Locks the specific order using SQL Server `UPDLOCK, ROWLOCK` and validates
   the attempt, amount, IRT currency, provider identity and total of immutable
   lines.
2. Inserts the unique verified-payment record.
3. Locks each exact `(purchaser_user_id, product_id)` capacity row and adds the
   purchased student quantity to `allowed` and `total_allowed`, preserving
   `used`.
4. Writes existing `capacity_logs` plus one unique `capacity_allocation` row
   per order item. If the matching capacity row does not exist, the new
   `capacity_package` row has a nullable `capacity_id`; current access and
   consumption select by `user_id`/`package_name`, and duplicate parent
   `capacity` rows are not involved.
5. Marks the attempt and order verified/paid.

Any failure must escape the service and roll back the caller's transaction.
Concurrent callbacks for one order serialize on the order lock. Unique provider
references, one verification per attempt, and unique allocation per order item
are additional database backstops. An identical verified callback after success
returns idempotently only if its verification matches and all line allocations
are present; a different callback is rejected. No allocation occurs for an
unverified, failed, canceled, expired, amount-mismatched, or non-pending order.
Verified unsuccessful results are recorded per attempt as `failed`, `canceled`,
or `expired` while the order remains pending for a new idempotent attempt;
unverified browser redirect/callback data cannot change either state.

SQLite tests cover service rollback and sequential duplicate delivery only.
Capacity allocation uses `UPDLOCK, HOLDLOCK` plus an explicit seek on the
filtered unique natural-key index. This requests SQL Server key-range locking
for a missing non-null `(user_id, package_name)` key. The retry wrapper owns a
fresh session/transaction per attempt and retries at most three times for
deadlock 1205 or recognized allocation-ledger/capacity duplicate-key errors;
the next attempt re-reads order state and allocation rows before incrementing.
An opt-in SQL Server integration suite is in
`tests/integration/test_purchase_orders_sqlserver.py`; it refuses non-empty
databases and requires a disposable database name plus an explicit destructive
test confirmation. The owner has explicitly deferred SQL Server integration
testing until access to the actual server database is provided for a separate
inspection. SQL Server key-range locking, query
plans, deadlock retry behavior, and concurrent allocation therefore remain
unverified; SQLite results are not evidence of SQL Server concurrency
correctness.
Provider-specific redirect allowlists are supplied from trusted server
configuration. Failure/reversal policy is intentionally incomplete: verified
failures close only their attempt, orders remain pending for retries, and
refunds/chargebacks are not modeled.

## Compatibility and next work

Because existing access assignment and consumption already use exact PSY
package names, no separate entitlement table or consumer rewrite is required
for the current model. If future PSY rights become per-student licenses or
assessment sub-features diverge from `PSY_*`, introduce a separate entitlement
consumer before selling those products. Existing AG/SCL package-wide semantics
remain unchanged.

## Phase 2.2 Mellat adapter status

Mellat is the selected provider. `services/payment_providers/mellat.py` adapts
the existing AGUserBackend protocol (SOAP `bpPayRequest`, then server-side
`bpVerifyRequest` and `bpSettleRequest`) without reusing its legacy payment or
capacity writes. Mellat receives Rials only at the adapter boundary
(`amount_toman * 10`); all order and verification amounts remain integer
Tomans and `IRT`.

The authenticated `ag_start_mellat_purchase` action creates a backend-quoted
order and a distinct payment attempt, persists an initialization-start marker
before calling the bank, and stores the initialization `RefId` as
`PaymentAttempt.provider_payment_id`. Repeated requests return the existing
redirect when initialized; an uncertain SOAP outcome is left pending and is
not reinitialized. A definite bank rejection closes only that attempt, so a
new attempt can use a distinct numeric bank order reference.

`POST /ag_api/payment/mellat/callback` accepts callback fields as untrusted
form input. It checks the attempt ID, order state, expiration, stored `RefId`,
Toman amount snapshot, and IRT currency before invoking Verify and Settle.
Only a successful server-side Verify/Settle result enters
`finalize_verified_payment_with_retry`; the same transaction persists the
immutable verification, marks the order paid, and allocates every line.
Mellat `RefId` and `SaleReferenceId` are retained separately in the attempt
and verification row. Duplicate callbacks are idempotent after success.
Provider status 43 (already verified) proceeds to Settle, and status 45
(already settled) is accepted as settled only after the callback references
have matched the persisted attempt and order.

`AG_MELLAT_ENABLED` defaults to false. Enabling requires `AG_MELLAT_TERMINAL_ID`,
`AG_MELLAT_USERNAME`, `AG_MELLAT_PASSWORD`, and an HTTPS
`AG_MELLAT_CALLBACK_URL`, `AG_MELLAT_RETURN_URL`, `AG_MELLAT_WSDL_URL`, and
`AG_MELLAT_PAYMENT_URL`; endpoint URLs must be explicitly configured and HTTPS
so enabling cannot silently fall back to the legacy production endpoint. The
return URL is the fixed frontend result route; callback handling appends only
the resolved `order_id`, and the frontend must fetch authenticated order status.
`AG_MELLAT_TIMEOUT_SECONDS` controls the bounded SOAP timeout. The configured
redirect host is validated and used as the provider host allowlist. No credentials are committed. The U
frontend remains unchanged and payment actions remain unavailable by default.

Callback `ResCode` is browser submitted and is not accepted as proof of payment
or definitive failure. A transport error or a negative/unknown Verify or Settle
response therefore leaves the attempt initialized and pending; the current
Mellat adapter does not provide enough authenticated evidence to classify such
an outcome as failed, canceled, or expired. These attempts cannot be retried
automatically and require provider-side reconciliation before an operator
changes their state.

An additive, source-only migration is prepared at
`helper/db/migrations/2026_12_03_mellat_payment_references.sql`; it adds an
initialization marker and the second provider reference with a filtered unique
index. Neither it nor the purchase-order foundation migration has been
executed. The installed SQL Server schema must be reviewed before either is
applied.

Offline verification uses fabricated SQLite data and a mocked SOAP client;
this does not establish SQL Server lock, uniqueness-index, transaction, or
gateway sandbox behavior. Payment must not be enabled until SQL Server
integration testing and controlled Mellat TEST-server acceptance pass.

Remaining prerequisites before enabling payment are:

- Owner-provided access for a separate, read-only inspection of actual SQL
  Server capacity records, including duplicate natural keys.
- Owner review and explicit authorization to apply the source-only migration
  after any required duplicate reconciliation plan is approved.
- SQL Server integration validation against a dedicated disposable database
  after the server/schema assumptions are confirmed.
- Controlled Mellat TEST credentials and an HTTPS callback endpoint, followed
  by sandbox contract/acceptance tests. No credentials or gateway calls were
  used in this implementation.
- A defined terminal failure, refund, and reversal policy, followed by
  purchaser-only frontend integration and review of exactly-once allocation.

No live gateway call, payment activation, or frontend payment enablement was
performed. The authenticated server action and callback are gated off unless
the operator explicitly sets `AG_MELLAT_ENABLED`; AG/SCL legacy checkout and
historical transactions remain unchanged.
