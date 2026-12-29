# Pricing and Payment Phase 1

## Existing architecture

- `AGUB2BFrontend` owns `/products`, `/payments`, and `/callback/:id`; its
  checkout is intended for `ins`, `sch`, and `ocon` accounts. The callback page
  reads transaction history; it does not verify payment with a provider.
- `AGSB2BFrontend` and `AGStudentFrontend` do not contain a checkout flow.
- `helper/constants.py:PACKAGES_DATA` is the legacy backend price source for
  AG/SCL package totals (including the legacy custom quantity `101`). U has
  separate, conflicting AG/SCL prices. PSY assessments have no legacy backend
  prices and are contact-only in U.
- `ag_add_payment_order` currently validates legacy AG/SCL selections and then
  returns that the payment gateway is unavailable. No active gateway adapter,
  initialization, callback verification, or purchase allocation was found.
- `payment`/`payment_log` have legacy status, amount, gateway reference, and
  JSON product data fields, but no currency, immutable quote version, unique
  idempotency key, or unique provider transaction reference. `capacity_package`
  stores `allowed`, `used`, and `total_allowed` per purchaser/product. Granting
  student access consumes `allowed`; there is no order-to-allocation record.

## Draft assessment catalog

Prices in `helper/assessment_pricing.py` are the approved integer Tomans per
student, separate from AG/SCL bundle pricing. The owner schedule version is
`assessment-prices-phase1-2026`; currency is `IRT`. The published 15 rows and
all four quantity tiers remain in backend configuration and are covered by
tests. The public catalog returns every published price tier separately from
availability. `نمای هوش` is quoteable using its owner-approved existing
combined EQ/Raven identifier. The parent assessment remains visible with
prices but unavailable and cannot be quoted.

| Assessment | Existing product ID | Status |
|---|---|---|
| نمای هوش | `PSY_EQ_IQ` | Mapped; combined EQ and Raven assessment, per owner approval |
| نمای اضطراب | `PSY_ANX` | Mapped |
| نمای افسردگی | `PSY_DEP` | Mapped |
| نمای وسواس | `PSY_OCD` | Mapped |
| نمای شخصیت (MBTI) | `PSY_MBTI` | Mapped |
| نمای هوش‌های چندگانه (گاردنر) | `PSY_GARDNER` | Mapped |
| نمای رابطه با والدین | `PSY_PARENTS` | Mapped; unavailable until the owner opens the sale |
| نمای راهبردهای مواجهه با تنش | `PSY_COPING_STRATEGIES` | Mapped |
| نمای آسیب روانی (SCL90) | `PSY_SCL90` | Mapped |
| نمای نیازهای اساسی (گلسر) | `PSY_NEEDS` | Mapped |
| نمای صفات (نئو) | `PSY_NEO` | Mapped |
| نمای انگیزه تحصیلی | `PSY_MOTIVATION` | Mapped |
| نمای مهارت‌های مطالعاتی | `PSY_STUDY_SKILLS` | Mapped |
| نمای وابستگی به بازی و اینترنت | `PSY_INTERNET` | Mapped |
| نمای مهارت‌های اجتماعی | `PSY_SOCIAL` | Mapped |

The owner approved «نمای هوش» as the existing `PSY_EQ_IQ` combined EQ and Raven
product; the existing quizzes and reports remain unchanged. «نمای رابطه با والدین»
is now `PSY_PARENTS`; it stays catalog-visible with its published prices and
`available: false`, so it cannot be quoted or bought.

## Phase 1 API and safety boundary

- `ag_get_assessment_price_catalog` returns all 15 owner-priced assessments,
  their integer-Toman tiers, availability state, supported quantities, `IRT`,
  and `payment_enabled: false`.
- `ag_quote_assessment_price` accepts an available product code and exact
  integer quantity 10, 20, 50, or 100. It returns unit and total amounts in
  integer Tomans; the client does not calculate the payable amount. Attempts
  to quote the unavailable parent assessment return `PRODUCT_UNAVAILABLE`.
- Both actions are restricted to `ins`, `sch`, and `ocon`.
- `services/payment_foundation.py` provides immutable price snapshots, owner
  checks, explicit order states, and a pure transition guard requiring a
  verified matching payment before `paid`. These are domain primitives only;
  no endpoint persists orders, communicates with a gateway, or allocates
  capacity. Repeating the same terminal transition on one snapshot is
  idempotent, but this is not durable/concurrent callback idempotency.
- U adds a separate preview panel showing server-returned Tomans and the
  combined EQ/Raven description. The parent assessment and its price tiers are
  visible, but selection is disabled with «فعلاً موجود نیست». The payment
  button is natively disabled. The existing AG/SCL checkout catalog and legacy
  transaction behavior were not replaced.

## Gateway and persistence design before TEST payments

No gateway contract or credentials are present in code. `TODO.md` references
Mellat as a possible future integration, not as a verified provider contract.
Do not derive gateway amount units from legacy `* 10` code. After the owner
selects a provider and supplies its sandbox contract, implement a server-only
adapter: create a pending order from a server quote; send only the provider's
documented currency unit; bind provider authority/reference to that order;
verify the callback server-to-server; compare verified amount, currency, and
order; then finalize inside one DB transaction. A browser redirect is never
proof of payment.

Before persistence, submit a separate migration proposal for an order record
with purchaser FK, product code, quantity, immutable unit/total amounts in
Tomans, currency, price schedule version, state, unique purchaser-scoped
idempotency key, and provider references. Add a unique provider transaction
reference and a capacity-allocation ledger with a unique `order_id`. In one
transaction lock the order and capacity row, reject any previously allocated
order, change `pending` to `paid`, increase `capacity_package.allowed` and
`total_allowed` by the purchased quantity, write `capacity_logs`, and insert
the unique allocation record. Failed, canceled, expired, amount-mismatched, or
unverified callbacks must not mutate capacity. This is the intended exactly-
once boundary; it is not implemented by Phase 1's in-memory helpers.

Historical `payment`/`payment_log` records and legacy AG/SCL prices must remain
untouched. No schema changes or migration execution are part of Phase 1.
