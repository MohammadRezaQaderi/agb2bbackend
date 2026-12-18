# NAMA-07: Administration panel backend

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
| Personal tokens | The existing personal tokens still work on `admin_request` for operator scripts. The panel never keeps them: the browser stores only the session token, in `sessionStorage`. |
| Attribution | Mutations go through the existing gateway, so each one is logged to `admin_logs` with `admin_id`, and NAMA mutations also record `nama_request.actor_id`. |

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
| `ag_admin_get_pricing` | — | The current server configuration (`AG_NAMA_PRICE_TIERS` or `AG_NAMA_UNIT_PRICE_TOMAN`), tier ranges, price schedule version, `checkout_open`, `editable: false`. |
| `ag_admin_validate_pricing` | `{tiers: [{min_quantity, unit_price_toman}]}` | Validation errors, or the exact `AG_NAMA_PRICE_TIERS` value to set. Nothing is stored. |

Query rules: every list is filtered and grouped in SQL. There are no per-student loops and no
filesystem scans. A report set means the reports of one completed attempt, not a count of PDF
files.

### Ledger source labels

Ledger rows are labelled only from recorded facts:
- The `nama_request.action` (admin charge, signup grant, allocation, legacy conversion).
- `purchase` when exactly one confirmed `capacity_allocation` has the same time and quantity.
- Otherwise `unrecorded`. Missing actors or reasons are shown as missing, never guessed.

## 3. What the panel deliberately cannot do

- **Payments:** it cannot mark an order paid, change an order or payment attempt, or delete one. Only the Mellat verification flow changes order state. No such action exists in `ADMIN_ACTIONS`.
- **Inventory:** there is no direct balance edit, no restricted or per-product inventory, and no refunds.
- **Accounts and students:** there are no destructive actions on either.
- **Pricing:** prices stay environment-based. Commercial prices are not approved, so the panel validates a draft and shows the environment value an operator would set; it never stores prices. Checkout opens only when NAMA is enabled and a valid configuration exists.

### Future pricing persistence (design only)

If prices need to be edited from the panel later, use a `nama_price_schedule(version PK, tiers_json,
created_by_admin_id, created_time, activated_time NULL)` table:
- Activating a schedule is an audited admin action, idempotent per request key.
- `nama_price_tiers()` reads the active row first and falls back to the environment.
- Orders already keep `price_schedule_version` and per-item unit prices, so historical totals never
  change.
- Activation must require an explicit approval flag, because prices are commercial decisions.

## 4. Deployment notes

- Run the `admin_session` migration step on the destination database before using the panel.
- Serve the panel from its own origin. With `VITE_API_BASE_URL` empty it calls `/ag_api` on the
  same origin, so IIS must reverse-proxy `/ag_api` to the backend. Otherwise set the backend URL at
  build time and allow that origin in IIS CORS. No secret is ever placed in `VITE_*`.
- Restrict the panel's origin (VPN or IP allow-list) where possible; the backend authorizes every
  call regardless.
- Physical SQL Server verification of the new grouped queries (`YEAR`/`MONTH` grouping, `IN`
  filters) is still required, like the earlier NAMA phases.
