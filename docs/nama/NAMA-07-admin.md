# NAMA-07: Administration panel backend (with NAMA-07.1 hardening and pricing)

The independent admin frontend (`AGAdminFrontend`, branch `feat/nama-admin`) talks only to this
backend. It reuses the existing `POST /ag_api/admin_request` gateway and the NAMA admin actions
from NAMA-02. This phase adds expiring admin sessions and read-only panel queries. It does not
change capacity, policy, payment, report or conversion rules.

## 1. Authentication

| Item | Behaviour |
|---|---|
| Admin identity | Existing `admins` table. Operators still create admins and rotate their personal key with `python helper/db/create_admin.py --name <admin> --token <key>`. There is no public registration. |
| Sign-in | `POST /ag_api/admin_signin` `{request_data: {admin_name, token}}`. The personal key is compared in constant time and is never stored or returned. |
| Session | Success returns `{session_token, admin_name, expires_at}`. The token is `adm_` plus 32 random bytes. Only its SHA-256 hash is stored in `admin_session`. |
| Lifetime | `AG_ADMIN_SESSION_HOURS` (default 8, clamped to 1–24). Expired, revoked or disabled-admin sessions are rejected. |
| Sign-out | The `ag_admin_signout` action revokes the session server-side. |
| Failures | Every failure returns the same envelope 404 (`not_auth_return`), without revealing whether the admin exists. Failed and successful sign-ins are audited as `ag_admin_signin`, with no request data. |
| Non-admin tokens | Student, consultant, school and institution tokens never resolve to an admin. Any `adm_` token that fails the session lookup is rejected without falling back to the personal-token check. |
| Personal tokens | Legacy static tokens are limited by a transition boundary (section 1a). The panel never keeps them: the browser stores only the session token, in `sessionStorage`. |
| Throttling | Sign-in is refused (envelope 429) after 5 failures for one admin name within 15 minutes, counted from the audit log so every process shares the limit, and after 20 failures from one client address per process. Unknown names are throttled exactly like real ones, and an unknown name costs the same hash comparison as a wrong key. A successful sign-in resets the per-name count. |
| Key rotation | `create_admin.py` requires keys of at least 24 characters. Rotating a key or disabling an admin revokes every open session of that admin. |
| Attribution | Mutations go through the existing gateway, so each one is logged to `admin_logs` with `admin_id`, and NAMA mutations also record `nama_request.actor_id`. |

### 1a. Transition boundary for legacy static tokens

- `AG_ADMIN_LEGACY_TOKENS` (default `1` until cutover): static personal tokens are accepted on
  `admin_request`, but only for the pre-NAMA-07 operator actions in
  `routers.actions.ADMIN_STATIC_TOKEN_ACTIONS`:
  - `ag_change_capacity`, `ag_get_user_info`, `ag_check_student_quiz_answer`;
  - `ag_nama_charge`, `ag_nama_get_balance`, `ag_nama_get_policy`, `ag_nama_set_policy`, `ag_nama_get_capacity_history`.
- Every panel action (`ag_admin_*`, including pricing) requires a session. A static token gets
  the same 404 there as a forged one.
- At the coordinated cutover, once operator scripts sign in instead, set
  `AG_ADMIN_LEGACY_TOKENS=0`. Static tokens are then rejected everywhere, and only expiring,
  revocable sessions remain.
- Session tokens can never fall back to static-token lookup: any `adm_` token that fails the
  session check is rejected.

### 1b. Logging

- Request data for logged admin actions goes through `helper/log_sanitizer`, which redacts
  `token`, `session_token`, passwords, OTPs and similar keys.
- Sign-in audits record no request data at all.
- The audit page shows only whitelisted detail keys.
- Tests assert that neither personal keys nor session tokens appear in `admin_logs` or in
  application logs.

**Audit rows (`admin_logs`)**

- A successful mutation (`ag_nama_charge`, `ag_nama_set_policy`, `ag_change_capacity`,
  `ag_admin_save_pricing_draft`, `ag_admin_activate_pricing`) commits its audit row in the same
  transaction. If the row cannot be written, the change is rolled back and the admin gets an error.
- Refusals, replays, reads and unexpected failures are written in a separate transaction. If that
  write fails, the outcome goes to the process log. An unexpected failure has status `500` and only
  the exception type.
- Values are fitted to the columns. Messages longer than 500 characters end with `…`. A phone
  longer than 12 characters is stored as digits only, or left empty if it still does not fit; the
  phone as sent stays in `request_data`.

**Unexpected errors (`api_logs`)**

- `error_p` holds the sanitized message. For endpoint errors `data` holds JSON with `exceptions`
  (type, message and code locations of the error and its causes) and, for admin actions,
  `action_type`, `admin_id`, `admin_name` and `admin_auth`. Request data is not included.
- Messages lose values that drivers copy into them: bound parameters, duplicate-key and truncated
  values, credentials, tokens, mobile numbers and e-mail addresses.
- If the row cannot be written, the same sanitized details go to the process log. The logger never
  raises and never retries through the database.

**Future correlation identifiers (not implemented)**

Error responses keep `tracking_code: null`, because clients test `tracking_code != null` when they
read responses. A correlation identifier can be added later without changing that field:

1. Generate a random UUID per request in a middleware and keep it in a `ContextVar`. Do not accept
   the client's value.
2. Store it as `correlation_id` in the `api_logs.data` JSON and in process log lines. This needs no
   migration. `admin_logs` has no free metadata column, so linking it needs a new nullable column.
3. Return it only as an `X-Request-ID` response header. U and S ignore unknown headers. If they are
   on another origin, reading it there also needs `Access-Control-Expose-Headers`.
4. Show it in the clients later as a support code. Never reuse `tracking_code` for it.

### 1c. Recommended IIS, HTTPS, CORS and network restrictions

- Serve the panel and `/ag_api` only over HTTPS. Enable HSTS on the panel's host and redirect
  HTTP to HTTPS.
- Prefer one origin: serve the panel's static build and reverse-proxy `/ag_api` to the backend,
  so no CORS rule is needed. If the panel must live on another origin, allow exactly that origin,
  the `POST` method and the `Content-Type` header. Never use `*`. The panel uses no cookies, so
  credentials stay disallowed.
- Restrict the admin host (and ideally `/ag_api/admin_signin` and `/ag_api/admin_request`) with
  IIS IP and Domain Restrictions or a VPN. Enable IIS Dynamic IP Restrictions as an extra brake on
  sign-in floods.
- Behind IIS the backend may see the proxy's address as the client. The per-name limit doesn't
  depend on it, but the per-client limit is only meaningful when the real client address reaches
  the app.
- Send `X-Frame-Options: DENY` (or a CSP `frame-ancestors 'none'`), `X-Content-Type-Options:
  nosniff` and `Referrer-Policy: no-referrer` on the panel's host. Do not cache API responses.
- Keep `AG_ADMIN_SESSION_HOURS` short (default 8) and rotate personal keys with
  `create_admin.py` whenever an operator changes role.

### Schema step (staged)

`helper/db/nama_migration.py` gains `2027_03_01_create_admin_session`, which is additive and
idempotent:

```
admin_session(id PK, admin_id FK admins.id, token_hash CHAR(64) UNIQUE,
              created_time, expires_at, revoked_at NULL, last_seen_at NULL)
```

It is not part of NAMA readiness (`REQUIRED_TABLES`). Until it exists the panel cannot sign in,
but the operator tools keep working. Run it with the other staged steps on the destination copy
(`python helper/db/nama_migration.py --dry-run`, then without `--dry-run`). It was not run against
AGB2B or AGB2B_COPY in this phase.

## 2. Admin actions used by the panel

All actions go through `POST /ag_api/admin_request` `{token, action_type, request_data}`.

### Reused (NAMA-02/04), unchanged semantics

| Action | Payload | Notes |
|---|---|---|
| `ag_nama_charge` | `{phone, count, request_key, reason?}` | Atomic and idempotent per `request_key`; a replay returns `replayed: true` and grants nothing. `reason` (optional, ≤ 300 characters) is new and is recorded in `admin_logs`. |
| `ag_nama_get_balance` | `{phone}` | |
| `ag_nama_get_policy` / `ag_nama_set_policy` | `{phone}` / `{phone, request_key?, ag?, scl?, psy_default?, psy?: {PKG: 0|1}}` | Applies to future allocations only. |
| `ag_nama_get_capacity_history` | `{phone, limit?}` | |

Charge and policy actions keep the NAMA readiness guard. Before cutover they return
`disabled`, and the panel shows them as unavailable.

### New, read-only (`services/admin/admin_panel.py`)

These are not written to `admin_logs`, so the audit page stays a record of operations.

| Action | Payload | Returns |
|---|---|---|
| `ag_admin_me` | — | `{admin_id, admin_name, expires_at, session, nama_enabled}` |
| `ag_admin_dashboard` | — | Grouped counts: accounts by role, students registered/active, active students by owner role, NAMA granted/allocated/remaining, 12-month grant/allocation series from the ledger, attempts by family, report sets by status, completions by month, the latest 8 capacity/policy operations. `nama: null` until the NAMA schema exists. |
| `ag_admin_list_accounts` | `{q?, role? (ins/sch/ocon), page?, page_size? (10/20/50/100)}` | Each account with name, phone, role, registration date, student counts, NAMA balance and policy summary. CON is never listed. |
| `ag_admin_get_account` | `{user_id}` | The account, its capacity, policy view, PSY package registry, ledger (≤ 100 rows) and last 20 orders. CON and other non-owner roles are refused. |
| `ag_admin_list_transactions` | `{user_id?, state?, q?, date_from?, date_to?, page?, page_size?}` | Orders with items, payment attempts and the capacity actually granted (`capacity_allocation`), plus counts per state. |
| `ag_admin_list_audit` | `{q?, action?, date_from?, date_to?, mutations_only? (default 1), page?, page_size?}` | Admin log rows: action, admin, target, result and whitelisted details only (`count, reason, ag, scl, psy_default, psy, kind, phone`). |
| `ag_admin_get_pricing` | — | Pricing overview (section 3). |
| `ag_admin_validate_pricing` | `{tiers: [{min_quantity, unit_price_toman}]}` | Validation result (section 3). Nothing is stored. |

Query rules: every list is filtered and grouped in SQL. There are no per-student loops and no
filesystem scans. A report set means the reports of one completed attempt, not a count of PDF
files.

### Ledger source labels

Ledger rows are labelled only from recorded facts:
- The `nama_request.action` (admin charge, signup grant, allocation, legacy conversion).
- `purchase` when exactly one confirmed `capacity_allocation` has the same time and quantity.
- Otherwise `unrecorded`. Missing actors or reasons are shown as missing, never guessed.

## 3. Admin-managed NAMA pricing (NAMA-07.1)

### Schema (staged step `2027_03_10_create_nama_pricing`)

Additive and idempotent. It is not part of NAMA readiness, and it seeds the state row
unconfigured.

| Table | Purpose |
|---|---|
| `nama_price_schedule(id, created_by_admin_id, note, created_time)` | An immutable price configuration (draft until published). |
| `nama_price_tier(schedule_id, position, min_quantity INT, unit_price_toman BIGINT)` | Its 1–5 tiers. Unique per schedule position and minimum; `min_quantity >= 1`, `unit_price_toman > 0`. |
| `nama_price_state(id = 1, active_schedule_id NULL, revision, updated_time, updated_by_admin_id)` | The singleton active configuration. `NULL` means unconfigured, so checkout is closed. |
| `nama_price_activation(request_key UNIQUE, revision UNIQUE, previous_schedule_id, new_schedule_id, admin_id, created_time)` | Publication history: previous and new configuration, who and when. |

### Source precedence

1. If the `nama_price_state` row exists (the step ran), the database is the only source.
   Environment prices (`AG_NAMA_PRICE_TIERS` / `AG_NAMA_UNIT_PRICE_TOMAN`) are ignored, and the
   panel warns while they are still set. They can never reopen checkout or override a
   publication.
2. Before the step, the environment applies exactly as before.

Commercial prices are not approved, so the step publishes nothing: production stays unconfigured
and checkout stays closed until an administrator publishes a schedule. NAMA checkout also still
needs `AG_NAMA_ENABLED`.

### Actions (session only, logged to `admin_logs` with the acting admin)

| Action | Payload | Result |
|---|---|---|
| `ag_admin_get_pricing` | — | `managed`, `schema_ready`, `source` (`database`/`environment`/null), `configured`, `version`, `tiers` (with ranges), `revision`, `active_schedule_id`, `activated_by`/`activated_time`, `environment_ignored`, `drafts[]` (latest 20), `history[]` (latest 20 publications), `checkout_open`, limits. |
| `ag_admin_validate_pricing` | `{tiers: [{min_quantity, unit_price_toman}]}` | `{valid, errors[{tier, field, message}], tiers}`. Changes nothing. |
| `ag_admin_save_pricing_draft` | `{tiers, note?}` | `{schedule_id, version: "nama-schedule-<id>", tiers}`. Validates and stores an immutable, inactive schedule. |
| `ag_admin_activate_pricing` | `{schedule_id \| null, expected_revision, request_key}` | `{revision, active_schedule_id, previous_schedule_id, replayed, checkout_open}`. `schedule_id: null` closes checkout. |

Validation rules:
- 1 to 5 tiers of whole numbers, with the first tier starting at 1.
- Minimums strictly increase, so tiers never overlap. Each tier runs up to the next tier's
  minimum and the last has no upper bound, so there are no gaps by construction.
- Every minimum is at most 100,000, and every price is between 1 and 2,000,000,000 toman.

Activation errors (`error_code`):
- `invalid`: a bad key, revision or table.
- `not_found`: an unknown schedule.
- `unchanged`: the schedule is already active at that revision.
- `conflict`: another admin published first (stale `expected_revision`), or the request key was
  reused for a different operation.

A replay of the same request key returns the recorded result with `replayed: true` and changes
nothing.

Concurrency: publication is a single `UPDATE nama_price_state ... WHERE id = 1 AND revision =
:expected`. Only one of two concurrent publications on the same revision can match it. The
unique `revision` and `request_key` on `nama_price_activation` back this up.

### Quotes, checkout and orders

- `quote_nama_cart` takes one pricing snapshot and copies that snapshot's version onto the line,
  so the unit price and `price_schedule_version` always match.
- Order creation reads prices inside the order's own transaction.
- Orders store their unit prices, line totals, total and `price_schedule_version`
  (`nama-schedule-<id>`, or `nama-unit-…`/`nama-tiers-…` from the environment).
- Payment attempts charge the stored order total, so publishing, replacing or closing prices never
  changes an order that already exists.

## 4. What the panel deliberately cannot do

- **Payments:** it cannot mark an order paid, change an order or payment attempt, or delete one. Only the Mellat verification flow changes order state. No such action exists in `ADMIN_ACTIONS`.
- **Inventory:** there is no direct balance edit, no restricted or per-product inventory, and no refunds.
- **Accounts and students:** there are no destructive actions on either.
- **Pricing history:** saved schedules cannot be edited or deleted. A change is a new schedule, and every publication is kept.

## 5. Deployment notes

- Run the staged steps `2027_03_01_create_admin_session` and `2027_03_10_create_nama_pricing` on
  the destination database before using the panel. The second leaves pricing unconfigured.
- Serve the panel from its own origin. With `VITE_API_BASE_URL` empty it calls `/ag_api` on the
  same origin, so IIS must reverse-proxy `/ag_api` to the backend. Otherwise set the backend URL at
  build time and allow that origin in IIS CORS. No secret is ever placed in `VITE_*`.
- Restrict the panel's origin (VPN or IP allow-list) where possible; the backend authorizes every
  call regardless.
- Physical SQL Server verification is still required, like the earlier NAMA phases. Cover the new
  grouped queries (`YEAR`/`MONTH` grouping, `IN` filters) and the pricing revision update under
  concurrent publications.
- Remove `AG_NAMA_PRICE_TIERS` / `AG_NAMA_UNIT_PRICE_TOMAN` from server environments once pricing
  is database-managed.
