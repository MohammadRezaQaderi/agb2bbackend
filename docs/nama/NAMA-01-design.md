# NAMA-01 — Product unification: discovery and implementation design

> **Revised in NAMA-05B (owner decision):** there is exactly one unallocated NAMA balance per INS/SCH/OCON account. Restricted legacy credits/lots no longer exist; unused legacy AG/SCL capacity converts to `max(remaining AG, remaining SCL)` ordinary units. Only allocation captures the current policy. Passages below that describe restricted inventory are superseded (see `NAMA-05B-management.md` §0).

Read-only pass. No source, database, Redis or template changes were made.
"Fact" = verified in source at the commits below. "Design" = proposal for NAMA-02..07.

## 0. Final owner decisions (NAMA-02) — these override the proposals below

| Topic | Final decision | Overrides |
|---|---|---|
| Product | NAMA is the only future product: AG 1, SCL 1, every permitted PSY package 4 attempts. Price is decided later; no NAMA checkout yet. | §6, §17.1 |
| Signup | Each new ins/sch/ocon gets exactly **1 ordinary NAMA**, in the signup transaction and logged; con/stu get none; no AG/SCL/PSY rows under NAMA. Migrated accounts get no signup grant. | §17.2 |
| Default policy | AG, SCL, all PSY and future PSY allowed. Only the admin edits policy. | §17.3 |
| Legacy source | Production `AGB2B` has **AG and SCL only**; PSY never reached production and all earlier payments are tests. No PSY legacy rights exist. | §11 (PSY parts), §17.5 |
| Unused legacy balance | Per account: `max(ag, scl)` units added to the one ordinary NAMA balance (NAMA-05B revision; the earlier restricted-credit split is withdrawn). Example: 3 AG, 5 SCL → 5 NAMA. No PSY rights are imported. | §11 A (the layered algorithm) |
| Existing students | AG and/or SCL entitlement → `legacy_migrated` assignment for those packages with the old consumption carried over; no inventory debit, no fabricated ledger rows, no PSY, no new attempts, first cycle stays. Students with neither get nothing; ambiguous rows are reported, not guessed. | §11 B, §17.4 |
| Policy conflict | None possible: unallocated NAMA carries no policy; the current policy applies at allocation. | §11 D |
| Payments | Test payments may be cleaned from the destination in NAMA-04; nothing is deleted in NAMA-02; Mellat stays. | — |
| Admin UI | Backend actions only now; a small separate admin frontend comes later. | §17.7 |

**Implementation deviations from §7, chosen in NAMA-02** (details in `NAMA-02-api.md`):
* **No existing table is altered.** Quotas live in the new `nama_entitlement`, not in new
  `student_package_access` columns. Idempotency, audit and student links live in the new
  `nama_request`, not in new `capacity_logs` columns.
  *Reason:* the ORM maps every column, so altering a shared table would break the running
  application before the migration; additive tables keep it compatible until cutover.
* **Legacy inventory** is not a separate table: converted units join the ordinary balance
  (NAMA-05B revision; `nama_legacy_credit` was removed before any deployment).
* **Activation:** behaviour switches only with `AG_NAMA_ENABLED=1`. The schema migration is
  separate (`helper/db/nama_migration.py`) and is not part of the regular live-migration
  list.
* **Attempt identity** (§7.6, §12) remains NAMA-03 work. NAMA-02 provides
  `nama.reserve_attempt` and the quota counters.

§17 is closed except the abandoned-attempt rule (§17.6), which NAMA-03 decides.

> **NAMA-03 (implemented):** attempts are one row each in `nama_package_attempt`; attempt 1
> keeps the plain package key and folder, attempt n ≥ 2 uses `PKG@n` and
> `psy/PKG/attempt-<n>/`, so no existing table changes shape (instead of the `attempt_no`
> columns proposed in §7 and §12). No reset. See `docs/nama/NAMA-03-attempts.md`.

## 1. Git state

| Repository | Branch | HEAD | vs origin/develop | Worktree |
|---|---|---|---|---|
| agb2bbackend | develop | `5d614dbaea9d622a6832dd57d35d971ed92ff966` | equal | clean |
| AGSB2BFrontend | develop | `033bfc58d9923fe34dda43827aa39602552bd458` | equal | clean |
| AGUB2BFrontend | develop | `10ff484cdc06580d4f12fb888cd6df0047682de7` | equal | clean |

Other local branches exist (backend: `codex/*`, `feat/*`; AGUB: `codex/mellat-*`) plus sibling
worktree folders (`agb2bbackend-*`, `AGUB2BFrontend-mellat-*`). They were not inspected further.

---

## 2. Existing capacity and audit architecture (facts)

### Tables (`helper/db/sqlalchemy/models.py`)

| Table | Purpose | Key constraints |
|---|---|---|
| `capacity` (139) | parent row per account (`user_id`) | none beyond PK |
| `capacity_package` (148) | **balance per account per package**: `allowed` = remaining, `used`, `total_allowed` | filtered unique index `uq_capacity_package_user_package (user_id, package_name)` |
| `capacity_logs` (172) | ledger: `user_id, capacity_id, capacity_package_id, package_name, allowed, used, change` | none; no request key, no student id |
| `student_package_access` (185) | per student per package: `permission` (= may start), `limit` (= may view reports), `owner_user_id`, `consultant_user_id` | `uq_student_package_access (stu_user_id, package_name)` (db_creator.py:163, architecture_migration.py:593) |
| `stu.access` (JSON, 113) | legacy copy of the same flags; still read as fallback | — |
| `purchase_order`, `purchase_order_item`, `payment_attempt`, `payment_verification`, `capacity_allocation` (260–416) | Mellat purchase pipeline | idempotency keys, `uq_capacity_allocation_order_item`, composite FKs |
| `admin_logs` (497) | every admin action and response | — |

Package names: `AG`, `SCL`, and each PSY package from `quiz_packages/psy/generated_manifest.PACKAGE_NAMES`
(14 today: ANX, DEP, INTERNET, MBTI, MOTIVATION, NEEDS, SOCIAL, NEO, COPING_STRATEGIES, OCD,
EQ_IQ, GARDNER, SCL90, STUDY_SKILLS). `helper/constants.py:59` `PACKAGES_DATA` = AG, SCL tier prices + `{}` per PSY.

### What one capacity unit means (verified, not guessed)

`helper/student_access.py:130 update_student_accesses_and_capacity`:
* a unit of package P is consumed **when a manager turns `permission` for P from 0 to 1 on one student**
  (line 166–169, 187–189);
* that student then has **one attempt** of P (quiz_attempt unique per user/kind/quiz, §5);
* `limit` (report view) never consumes capacity;
* turning `permission` 1→0 and back to 1 **consumes another unit** (was_granted is recomputed from
  current flags) — the old model had no retained entitlement.

So AG, SCL and every PSY unit all mean: *one student × one package × one attempt*. PSY units are not
attempts, not package-wide access, not registration grants; they are the same kind of per-student
activation right as AG/SCL.

### Every write path to balances

| Path | File:line | Ledger row? | Locking / idempotency |
|---|---|---|---|
| Signup grant (ins/sch/ocon) | `queries/accounts.py:13 create_signup_account` → `queries/students.py:599 create_capacity_with_packages` | **no** | — ; grants **1 unit of every package** incl. AG, SCL, all PSY |
| Admin charge | `services/admin/admin_service.py:92 change_capacity` → `queries/admin.py:108 add_capacity_to_user` | yes (`change=+n`) | no lock, **no idempotency** (a retried request charges twice) |
| Purchase finalize | `services/purchase_orders.py:513 finalize_verified_payment` | yes + `capacity_allocation` | `_locked_capacity` UPDLOCK/HOLDLOCK (493), unique allocation per order item, retry wrapper (717) |
| Activation (consume) | `helper/student_access.py:130` → `queries/students.py:660 consume_capacity_package` | **no** | **no row lock**: read-check-write in Python; two concurrent activations can both pass the `allowed` check |
| Live migration `2026_11_06_add_psy_capacity_packages` | `helper/db/live_migration.py:211` | no | inserts zero rows per PSY package |
| Live migrations `2026_12_04/05_grant_psy_capacity_*` | `live_migration.py:257, 591` | yes (`change=1`) | SERIALIZABLE, one unit of each PSY per existing ins/ocon/sch account, marker in `schema_migrations` |
| Account reconciliation (merges) | `helper/db/account_reconciliation.py:1191–1348` | archived | one-off repair tooling |

Readers: `queries/dashboard.py:52` (balances), `queries/admin.py:94` (admin user info),
`services/institute|school|owner_consultant` dashboards and `get_capacity`, `queries/students.py:302, 340, 359, 744` (access filters/counts).

**Finding:** two balance-changing paths bypass the ledger (signup grant, consumption) and two have no
concurrency or idempotency protection (admin charge, consumption). NAMA must fix both, because "no
double consumption" is a core requirement.

---

## 3. Charging and purchasing flows (facts)

* **Admin:** `POST /ag_api/admin_request`, `action_type=ag_change_capacity {phone, kind, count}`
  (`routers/actions.py:322`, admin token via `admin_service.authenticate_admin_token`, response
  logged to `admin_logs`). Roles accepted: ins, sch, ocon. **There is no admin UI in any frontend**;
  `AGUB2BFrontend/src/helper/apiConfig/apiConfig.js:92` only knows how to format admin requests.
* **Purchase:** `ag_quote_purchase_cart` → `ag_create_purchase_order` (idempotency key per purchaser) →
  `ag_start_purchase_payment` (Mellat) → callback → `finalize_verified_payment` grants
  `capacity_package[product_id] += quantity`, writes `capacity_logs` and one `capacity_allocation`
  per order item. Categories: `AG`, `SCL` (fixed quantity tiers from `PACKAGES_DATA`) and `PSY`
  (per package) — `helper/assessment_pricing.py:139 quote_purchase_cart`.
* `finalize_verified_payment` is product-agnostic: any `product_id` becomes a `capacity_package`
  row of that name. A `NAMA` product therefore needs **no change** to the payment finalisation.

---

## 4. Student assessment-access architecture (facts)

* Who manages a student: ins/sch via `stu.owner_user_id`; ocon via `stu.consultant_user_id`
  (ocon students have owner = consultant = the ocon, `queries/accounts.py:74–80`); con via
  `stu.consultant_user_id`, con belongs to an ins/sch through `con.owner_user_id`.
* Activation endpoints: `ag_change_student_access`, `ag_change_student_access_batch`
  (`services/management_gateway.py:95, 121`). **CON is explicitly denied** (lines 106, 123).
* Start gate: `services/student/student_service.py:569 submit_quiz_answer` and
  `select_stu_quiz_table_info / select_stu_quiz_info` check `permission == 1`
  (`_package_permission`, line 99; data from `_load_student_access`, line 79: normalized table first,
  JSON fallback).
* Report gate: downloads `routers/reports.py` → `get_report_download_status`
  (`queries/report_downloads.py:68`) requires `permission == 1`, and for the student route also
  `limit == 1`; management routes do not require `limit`, so the student's report flag never removes
  manager access (already the requested behaviour). Object-level authorization:
  `services/other/other_gateway.py:23 check_student_access` (commit 819862a).
* Catalogs: `helper/report_catalog.py:189 build_student_report_catalog`,
  `services/report_catalog_service.py:32` (management), `student_service.select_student_report_catalog`.

---

## 5. Quiz attempt and report identity (facts)

| Item | Identity today | Multiple attempts possible? |
|---|---|---|
| `quiz_attempt` | `UNIQUE (user_id, quiz_kind, quiz_id)` | **no** — `save_attempt` (quiz.py:109) updates the one row |
| `quiz_question_answer` | `UNIQUE (attempt_id, question_id)` | yes per attempt row, but… |
| answer reads for scoring | `list_answers_for_user_kind` (quiz.py:81) — by user + kind, **not attempt** | would merge attempts |
| `quiz_labels` | `UNIQUE (user_id, quiz_kind)`; PSY keeps up to 10 previous label sets in `metadata.history` (`psy_reports/history.py:25`) | overwritten per run |
| `scores`, `scl_scores`, `result_state`, `hedayat_fields` | one row per user (AG/SCL) | no (not needed: AG/SCL stay 1) |
| `redis_logs` | rows per (user, kind); latest row = status | no attempt field |
| Redis payload | `{"user_id", "kind"}` (`student_service.py:534`) | no attempt field |
| Report folder | `Reports/<phone>/psy/<PACKAGE>/` (`report_output.report_scope`, line 50) | one set per package, replaced on regeneration |
| Completion | quiz_attempt.state 2; package complete when every quiz of the package is state 2; last question enqueues the job | — |

PSY packages have 1–5 quizzes each (ANX 5, DEP 5, INTERNET 5, NEEDS 5, MOTIVATION 4, SOCIAL 4,
COPING 4, STUDY_SKILLS 3, OCD 2, EQ_IQ 2, MBTI/NEO/GARDNER/SCL90 1). **One PSY attempt = one pass through
all quizzes of the package.** There is no retake or reset path today.

---

## 6. Existing versus proposed

| Concern | Today | NAMA |
|---|---|---|
| Inventory | per-package balances | one `NAMA` balance + restricted legacy lots (conversion only) |
| What a unit buys | 1 package × 1 student × 1 attempt | 1 student × (AG 1, SCL 1, each allowed PSY 4) |
| Consumption moment | turning `permission` on | explicit "activate NAMA" for a student |
| Start / report flags | consume / free | both free toggles, only inside the entitlement |
| Package rules | none | admin-managed account policy, snapshotted at activation |
| Attempts | 1, implicit | counted per student package (`attempts_allowed / attempts_used`) |
| CON | read-only | may toggle start/report for own students |

---

## 7. Minimum database changes (design)

All additive, applied through the existing `helper/db/live_migration.py` mechanism
(`Migration(name, fn)` + `schema_migrations` marker). No applied migration is edited.

1. **`nama_account_policy`** — one row per ins/sch/ocon account.
   `owner_user_id PK FK users`, `ag_allowed BIT`, `scl_allowed BIT`, `psy_default_allowed BIT`,
   `psy_rules NVARCHAR(MAX)` JSON `{"PSY_X": 0|1}` (explicit exceptions only), `edited_by`, timestamps.
   *Why:* the account's single current policy; JSON for PSY keeps future packages free of schema work.
2. **`nama_assignment`** — one row per activated student.
   `id`, `stu_user_id` **UNIQUE**, `payer_user_id`, `source` ('nama'|'legacy_lot'), `legacy_lot_id NULL`,
   `scope_snapshot NVARCHAR(MAX)` JSON, `request_key` **UNIQUE**, `created_by`, timestamps.
   *Why:* the UNIQUE on `stu_user_id` is the hard guarantee that a student can never consume twice; the
   snapshot is the policy at activation time.
3. **`nama_legacy_lot`** — restricted credits created only by the conversion.
   `id`, `owner_user_id`, `scope` JSON `{"AG":1,"SCL":1,"PSY_X":1}` (package → attempts),
   `allowed`, `used`, `conversion_run_id`, timestamps.
   *Why:* exact legacy rights cannot be represented by the plain `NAMA` balance, and per-charge
   profiles for new purchases are explicitly not wanted. Lots never receive new credit.
4. **`student_package_access`** (reuse) + columns `assignment_id INT NULL FK`, `attempts_allowed INT NULL`,
   `attempts_used INT NOT NULL DEFAULT 0`. `permission`/`limit` keep their meaning (start / report view).
   NULL `attempts_allowed` on legacy rows = legacy single attempt.
5. **`capacity_logs`** (reuse as the ledger) + `request_key NVARCHAR(120) NULL` with a filtered unique
   index, + `stu_user_id INT NULL`. *Why:* idempotent admin charges and allocations, and an
   allocation trail per student, without a new ledger table.
6. **Attempt identity:** `quiz_attempt.attempt_no INT NOT NULL DEFAULT 1`, unique becomes
   `(user_id, quiz_kind, attempt_no, quiz_id)`; `quiz_labels.attempt_no INT NOT NULL DEFAULT 1`, unique
   `(user_id, quiz_kind, attempt_no)`; `redis_logs.attempt_no INT NULL`.
   Existing rows default to 1, so every historical attempt, label and report is attempt 1.

The `NAMA` balance itself is a normal `capacity_package` row with `package_name='NAMA'`; admin charge,
purchase finalize, dashboards and `capacity_allocation` work unchanged.

---

## 8. Reused as-is

`capacity`, `capacity_package`, `capacity_logs`, `capacity_allocation`, the whole purchase/payment
pipeline, `student_package_access` uniqueness, `admin_logs`, `quiz_question_answer` (already
per attempt row), the report publication lifecycle (`report_job`, `publish_report_set`, locks),
download security and catalogs (extended, not replaced), the PSY registry
(`quiz_packages/psy/provider.load_packages`) as the single source of package names.

---

## 9. Account policy and assignment snapshot (design)

**Effective policy** of an account for package P:
`AG → ag_allowed`, `SCL → scl_allowed`, `PSY_X → psy_rules.get(X, psy_default_allowed)`.
An account without a policy row uses the default policy (owner decision 3; proposed: all allowed,
future PSY allowed).

**Snapshot at activation** (stored in `nama_assignment.scope_snapshot`), resolved, not referenced:

```json
{"policy_at": "2027-01-10T09:12:00", "packages": {"AG": 1, "SCL": 0, "PSY_ANX": 4, "PSY_DEP": 0},
 "future_psy": 4, "known_packages": ["AG","SCL","PSY_ANX","PSY_DEP", "..."]}
```

Value = attempts granted (0 = prohibited). `future_psy` = attempts for a package not yet known at
activation (0 when `psy_default_allowed` was off). Later policy edits never touch existing snapshots.

**Owner's example, step by step:** seven activations under policy SCL=1 store `SCL:1`; admin sets
`scl_allowed=0`; five activations store `SCL:0` and get no SCL row, so SCL can't be started or
enabled for them; admin sets `scl_allowed=1`; later activations store `SCL:1`; the first twelve are
unchanged because nothing rewrites snapshots or entitlement rows.

---

## 10. Future PSY packages (design)

Idempotent job `sync_nama_new_packages()` run at scheduler/API start-up and from a CLI:
for each registered PSY package P and each `nama_assignment` whose snapshot `known_packages` lacks P:
* attempts = `future_psy` of that snapshot (legacy lots carry `future_psy: 0`);
* if attempts > 0 and **no** `student_package_access` row exists for (student, P): insert one with
  `attempts_allowed=attempts`, `attempts_used=0`, `permission=0`, `limit=0`, `assignment_id`;
* append P to `known_packages` in the same transaction.

The UNIQUE `(stu_user_id, package_name)` makes a second run a no-op; existing rows (explicit
restrictions, used attempts) are never modified; no package count is hard-coded; start/report flags
stay off.

---

## 11. Legacy conversion rules (design, exact)

Per account, run once per conversion run, inside one SERIALIZABLE transaction per account.

**A. Unused organisation balances** `r_P = capacity_package.allowed` for every package with `r_P > 0`.
Layered decomposition:

```
while any r_P > 0:
    scope = {P : r_P > 0};  m = min(r_P for P in scope)
    create nama_legacy_lot(scope = {P: 1 for P in scope}, allowed = m)
    r_P -= m for P in scope
```

Then set each `capacity_package.allowed = 0` with a `capacity_logs` row `change = -old_allowed`,
`request_key = 'nama-conv:<run>:<user>:<P>'`, and one `+m` log row per lot (package_name
`NAMA_LOT:<lot_id>`). Historical rows and `used`/`total_allowed` stay as they are.

* 10 AG, 5 SCL → lot{AG,SCL}×5, lot{AG}×5. 20 AG, 0 SCL → lot{AG}×20.
* Signup/migration grants typical case: AG 3, SCL 1, every PSY 1 →
  lot{AG,SCL,all 14 PSY}×1, lot{AG}×2.
* Partial PSY: AG 4, PSY_ANX 2, PSY_DEP 1 → lot{AG,ANX,DEP}×1, lot{AG,ANX}×1, lot{AG}×2.

*Conservation proof:* each iteration subtracts `m` from exactly the packages in `scope` and creates
`m` lot units containing exactly those packages. So for every P, the sum over lots of
`allowed × [P ∈ scope]` equals the original `r_P`, and the loop ends after at most as many steps as
there are distinct balance values.

Each lot attempt value is **1** for every package, PSY included. That is the exact old right; owner
decision 5 can raise PSY to 4.
Trade-off, stated: the owner's rule bundles rights onto the same students. The old model could spend
AG and SCL units on different students.

**B. Already-activated students** (`student_package_access` rows): entitled if `permission = 1` now
**or** any `quiz_attempt` exists for that package. Set `attempts_allowed = 1` and
`attempts_used = 1` if an attempt exists, else 0. Rows with `permission = 0` and no attempt are not
entitled, because the old model would charge again to re-enable them. Flags are kept as they are.
No `nama_assignment` is created; they are legacy entitlements.

**C. Consumed attempts, reports, signup grants:** nothing moves. Historical attempts become
attempt 1. Historical PDFs stay in their folders. Signup and migration grants are part of the
balances in A, and their original log rows are kept.

**D. Policy conflict:** a lot unit whose scope contains a package the account's *current* policy
prohibits is shown as `blocked_by_policy:[...]` and cannot be assigned. Its rights are kept. It
unblocks if the admin re-allows the package, or if the admin assigns it with an explicitly reduced
scope. That decision goes to `admin_logs` plus a `capacity_logs` row, and the dropped part is
recorded, never silently lost.

**E. Procedure:** `scripts/convert_capacity_to_nama.py --preflight | --apply | --verify | --rollback <run>`,
the same shape as `reorganize_reports.py`.
* **Preflight** (read-only): per-account table of balances → lots, flags anomalies, and makes no
  changes. Anomalies are negative `allowed`, duplicate package rows, unknown package names, and
  `allowed + used ≠ total_allowed`.
* **Apply:** accounts with anomalies are skipped and reported, never guessed. A manifest is written
  outside the database.
* **Verify:** for each account and package, the old `allowed` equals the sum over lots of
  `allowed × [P ∈ scope]`. It also checks there's no double run, because `request_key` is unique.
* **Rollback:** only for lots with `used = 0`. Restore `allowed` from the manifest and delete the
  lots, with compensating log rows.
* **Re-running:** only new positive balances convert, such as orders for old categories paid after
  cutover.

---

## 12. Multiple attempts and report history (design)

* **Start:** when a student opens a package with no attempt in progress, the API locks the
  `student_package_access` row (UPDLOCK). It requires `permission = 1` and
  `attempts_used < attempts_allowed`, then sets `attempts_used += 1` and
  `attempt_no = attempts_used`. Quiz rows are created with that `attempt_no` in the same
  transaction. AG/SCL have `attempts_allowed = 1`, so they behave exactly as today.
* **Resume:** the in-progress `attempt_no` is the highest one with an unfinished quiz. Resuming
  never increments the counter.
* **Abandon:** an unfinished attempt blocks a new one; there's no refund (owner decision 6).
* **Complete:** the last question enqueues `{"user_id", "kind", "attempt_no"}`. An old payload
  without `attempt_no` means 1.
* **Generation:** the scheduler scores only that attempt's answers (`list_answers_for_attempt_no`).
  It writes `quiz_labels` per `attempt_no` and `redis_logs.attempt_no`. Failures and re-runs never
  touch the counters.
* **PSY history:** report history comes from the earlier `quiz_labels` rows of the same package,
  ordered by `attempt_no`, instead of `metadata.history`. The renderers get the same
  `PsyAttempt` objects, so report content and design are unchanged. Old metadata history stays
  readable for attempt 1.
* **Storage:** attempt 1 keeps `Reports/<phone>/psy/<PKG>/`, so the 19,963 historical PDFs are
  untouched. Attempt n ≥ 2 is published to `Reports/<phone>/psy/<PKG>/attempt-<n>/` through the
  same `report_job` / `publish_report_set`, with `report_scope(kind, attempt_no)`. Each attempt's
  set is immutable and never mixed with another.
* **Download:** the existing POST PSY endpoint takes an optional `request_data.attempt_no`
  (default: the latest completed attempt). Catalog entries gain `attempt_no` and `completed_at`.
  Authorization is unchanged.

---

## 13. API contracts and authorization (design)

Admin (`/ag_api/admin_request`, admin token, `admin_logs`):
* `ag_change_capacity {phone, kind:"NAMA", count, request_key?}`: the existing action. `NAMA` is
  added to the valid kinds, and old kinds are refused after cutover. A repeated `request_key`
  returns the first result.
* `ag_get_nama_policy {phone}` / `ag_set_nama_policy {phone, ag, scl, psy_default, psy:{PKG:0|1}}`.
* `ag_get_capacity_history {phone, before_id?, limit}`.
* `ag_resolve_legacy_lot {phone, lot_id, stu_phone, drop:[PKG]}` (§11 D).

Management (`/ag_api/select_request`, `/ag_api/update_request`, token in body):
* `ag_get_nama_balance` → `{nama:{allowed,used,total}, legacy_lots:[{id,scope,allowed,blocked_by_policy}], policy}`.
* `ag_assign_nama {stu_id, lot_id?, request_key}` → assignment and entitlements. A replay with
  the same key returns the same assignment.
* `ag_get_student_entitlements {stu_id}` → per package
  `{entitled, attempts_allowed, attempts_used, in_progress_attempt, permission, limit}`.
* `ag_change_student_access(_batch)` (existing): no longer consumes capacity. It rejects packages
  without an entitlement row and only toggles `permission`/`limit`.
* `ag_get_capacity_history` (own account).

Student (`/ags_api/select_request`): `ags_get_dashboard` and `ags_get_access_product` gain
`attempts_allowed`, `attempts_used` and `can_start` per package; `ags_get_report_catalog` gains
per-attempt PSY entries. Downloads are as in §12.

| Action | INS | SCH | OCON | CON | STU | Admin |
|---|---|---|---|---|---|---|
| Charge NAMA / set policy | – | – | – | – | – | ✔ |
| Read own balance/policy/history | ✔ | ✔ | ✔ | – | – | ✔ (any) |
| Assign NAMA to student | own (`owner_user_id`) | own (`owner_user_id`) | own (`consultant_user_id`) | ✘ | ✘ | – |
| Read student entitlements | own | own | own | assigned (`consultant_user_id`) | self | – |
| Toggle start/report | own, within entitlement | same | same | assigned, within entitlement (**new**) | ✘ | – |
| Start/resume attempt | – | – | – | – | if `permission` and attempts left | – |
| Download reports | own | own | own | assigned | self, needs `limit` | – |

**Conflict to confirm:** CON gains a write permission it doesn't have today (management_gateway.py:106, 123).

---

## 14. Frontend changes (design)

**AGUB2BFrontend**
* `components/dashboard/capacitySection.js`, `capacityDetails.js`, `productDashboardSections.js`: show
  the NAMA balance, legacy lots (blocked ones marked), and the policy read-only.
* `components/studentManagement/studentManagementDashboard.js` and `lists/studentList`: add an
  "activate NAMA" action with a confirmation dialog, sending a `request_key` generated per click.
  The action is hidden for con.
* `components/productAccess/productAccessPage.js` (lens = AG, dopamine = SCL) and
  `components/psyAccess/psyAccessPage.js` (+ `helper/modals/accessManagement.js`):
  * toggles only for entitled packages, showing used/allowed attempts;
  * drop the "capacity will be used" wording;
  * enable for con.
* `components/products`, `components/payment`: one NAMA product. The cart and Mellat flow are
  otherwise unchanged.
* Reports (`lists/reportList`): an attempt label on PSY entries. Downloads already use the secure
  POST.
* Admin: no UI exists today and none is proposed unless the owner asks (decision 7).

**AGSB2BFrontend**
* `components/dashboard/dashboard.js`, `components/product`, `components/psy/psyPackages.js`: remaining
  attempts and a start/continue state per package.
* `components/quiz/quizOverall.js`, `components/quizShow/quizPage.js`: "start attempt n of 4" versus
  "continue".
* `components/lists/reportList`: an attempt selector for PSY reports.

Light visual cleanup is left to NAMA-07; no framework or architecture changes.

---

## 15. Implementation sequence

| Step | Scope | Exit criteria |
|---|---|---|
| **NAMA-02** | Additive schema (§7) through live migrations, ORM models, read-only conversion preflight script | migrations dry-run clean on a copy; preflight report for a test copy |
| **NAMA-03** | NAMA core service: policy resolve, assign transaction, ledger with `request_key`, admin charge/policy/history, balance API, CON permission change | race and idempotency tests pass |
| **NAMA-04** | Attempt identity: `attempt_no` in attempts/labels/redis_logs/payload, start/resume/count rules, scheduler per attempt, PSY attempt folders, download `attempt_no`, catalog | AG/SCL outputs byte-identical in behaviour; PSY 4 attempts end-to-end |
| **NAMA-05** | Cutover: NAMA product and pricing, old categories closed, `change_student_access` no longer consumes, `sync_nama_new_packages` | old consume path gone; sync idempotent |
| **NAMA-06** | Conversion apply/verify/rollback (§11), run on a test copy, reconciliation report | verify = 0 differences |
| **NAMA-07** | Both frontends (§14) + light visual cleanup | builds and tests, manual flows |

---

## 16. Invariants, acceptance and tests

**Invariants**

1. Per account: `NAMA.allowed + NAMA.used = Σ(+changes) − Σ(−changes)` in `capacity_logs`, so
   every change is logged.
2. Per student: at most one `nama_assignment` (UNIQUE). Its activation is exactly one `−1` log row
   (UNIQUE `request_key`).
3. Activation runs as one transaction: `UPDLOCK` balance row → `allowed ≥ 1` → insert assignment →
   decrement → insert log → insert entitlement rows. Any failure rolls everything back.
4. Per student package: `0 ≤ attempts_used ≤ attempts_allowed`, enforced in the locked start
   transaction and backed by a CHECK constraint.
5. `attempt_no` is unique per (student, package, quiz) and never reused.
6. Conversion: for every account and package, old `allowed` = Σ lots `allowed × [P ∈ scope]`.
7. Snapshots and entitlement rows are never changed by policy edits; only §10 inserts missing rows.

**Examples**
* **Double click on "activate":** the second request hits the UNIQUE `stu_user_id` or the same
  `request_key`, rolls back and returns the first assignment. Balance −1, not −2.
* **Two managers activating the last unit at once:** the UPDLOCK serializes them. The second sees
  `allowed = 0` and fails, so the balance never goes negative.
* **Retried admin charge with the same `request_key`:** one `+n`.
* **Report generation failing three times:** `attempts_used` is unchanged and the attempt is
  regenerated in place.

**Focused tests:** each invariant against SQLite (the pattern already used in
`tests/test_ag_track_samples.py`), plus:
* concurrent activation with two sessions;
* conversion property tests over random balances (conservation, at most k lots);
* the owner's 7/5 SCL policy scenario;
* the future-package sync run twice;
* legacy row classification (B);
* PSY attempts 1→4 with the 5th refused;
* resume not counting;
* failure not counting;
* attempt folders never overwriting attempt 1;
* the download authorization matrix (existing security tests extended);
* the AG/SCL regression suites unchanged.

---

## 17. Owner decisions still open

1. NAMA price and quantity tiers, and whether AG/SCL/PSY purchases close at cutover. Proposed:
   yes; old pending orders still finalize and are converted on the next conversion run.
2. The signup grant under NAMA. Today: 1 unit of every package. Options: 1 NAMA, or none.
3. The default policy for accounts without a policy row. Proposed: everything allowed, future PSY
   allowed.
4. A student with legacy activations who later receives NAMA. Proposed: the attempts they already
   used count toward the NAMA quota (for example 1 of 4 PSY_ANX used), with no extra AG/SCL
   attempt.
5. Legacy lot PSY attempts: exactly 1 (proposed, matches the old right) or upgraded to 4.
6. Abandoned unfinished attempts: blocked and never refunded (proposed), or a manager-reset
   action.
7. Whether an admin UI is needed now, or admin stays API-only as today.
