# NAMA-02 — Core implementation and API contracts

> **Revised in NAMA-05B (owner decision):** there is exactly one unallocated NAMA balance per INS/SCH/OCON account. Restricted legacy credits/lots no longer exist; unused legacy AG/SCL capacity converts to `max(remaining AG, remaining SCL)` ordinary units. Only allocation captures the current policy. Passages below that describe restricted inventory are superseded (see `NAMA-05B-management.md` §0).

Code: `helper/nama.py` (domain, one transaction per call), `services/nama_service.py` (gateway
handlers), `helper/db/nama_migration.py` (schema), `scripts/nama_sync_packages.py` (future
packages). Tests: `tests/test_nama_core.py`.

## 1. Staged cutover

| Switch | Off (default, today) | On (`AG_NAMA_ENABLED=1`) |
|---|---|---|
| NAMA actions below | answer `error_code: "disabled"` | active |
| Signup of ins/sch/ocon | 1 unit of every old package (unchanged) | **1 ordinary NAMA**, no AG/SCL/PSY rows, same transaction, logged |
| `ag_change_student_access(_batch)` | old capacity-consuming path | NAMA flag toggle: entitlement-bounded, no capacity, CON allowed |
| Admin `ag_change_capacity` | old per-package charge | refused (use `ag_nama_charge`) |
| `ag_create_purchase_order` | old AG/SCL/PSY products | refused; open orders are held, not finalized (see `PRICING_PAYMENT_PHASE3_MELLAT.md`) |
| Report downloads and catalogs | `permission` (start flag) gates availability | a NAMA entitlement gates availability; the start flag no longer hides reports |

The flag must be switched on every API and scheduler process together, after
`helper/db/nama_migration.py` has created the tables and NAMA-04 has converted legacy data.
The schema alters no existing table, so creating it early is harmless.

## 2. Schema (additive)

| Table | Key constraints | Purpose |
|---|---|---|
| `capacity_package` row `package_name='NAMA'` (existing table) | existing unique (user, package) | ordinary balance: `allowed` (available), `used`, `total_allowed`; invariant `allowed + used = total_allowed` |
| `capacity_logs` (existing) | — | ledger: `NAMA` rows for the one balance |
| `nama_account_policy` | PK owner | current policy: `ag_allowed`, `scl_allowed`, `psy_default_allowed`, `psy_rules_json` (exceptions), `version` |
| `nama_request` | UNIQUE (actor_kind, actor_id, request_key) | idempotency + audit: action, target, owner, student, ledger row, stored result |
| `nama_assignment` | **UNIQUE (stu_user_id)**; CHECK source ∈ {ordinary, legacy_migrated} | one NAMA per student, immutable `snapshot_json` |
| `nama_entitlement` | UNIQUE (stu, package); CHECK `0 ≤ used ≤ allowed` | package quota; start/report flags stay in `student_package_access` |

`student_package_access` keeps its meaning: `permission` = may start, `limit` = may view reports.

## 3. Transaction and idempotency guarantees

* **Allocation** is one transaction:
  1. Store the request key.
  2. Lock the policy row (UPDLOCK/HOLDLOCK on SQL Server).
  3. Check the relation, archive state, existing assignment and unreconciled legacy access.
  4. Resolve the scope.
  5. Run the conditional `UPDATE … SET allowed = allowed - 1 WHERE allowed >= 1`.
  6. Write the ledger row, the assignment with its snapshot, the entitlements and flags
     (0/0), and the stored result.

  Any error rolls back all of it, the request key included, so a retry can succeed.
* **Never negative:** every debit is a conditional UPDATE. A credit's CHECK constraint is the
  second line of defence.
* **One unit per student:** UNIQUE `stu_user_id`. A concurrent duplicate fails at insert,
  rolls back its debit, and answers `already_assigned`.
* **Replays:** the same actor and key with the same action and target returns the first
  result with `"replayed": true`. The same key with a different action or target returns
  `key_conflict`. An admin charge's target includes the count, so a changed count is a
  conflict.
* **Policy edits** lock the same policy row as allocation. An allocation therefore sees the
  policy either before or after a concurrent edit, and its snapshot records which.
* **Ledger reconciliation for the ordinary pool:** `allowed = Σ change`,
  `total_allowed = Σ change>0`, `used = −Σ change<0`. Each debit is counted once
  (`nama.ledger_totals`).
* **Never logged:** tokens and student personal data. Ledger history exposes only the
  student id.

## 4. API contracts

All requests use the existing envelopes. Failures are a normal business error
(`status: 200`, `error: <Persian message>`) plus `error_code` and sometimes `error_detail`.

Error codes:
* `disabled`, `forbidden`, `invalid`;
* `key_required`, `key_conflict`;
* `account_not_found`, `student_not_found` (also used for another tenant's student),
  `student_archived`;
* `already_assigned`, `insufficient`, `nothing_permitted`, `legacy_unreconciled`;
* `not_entitled`, `quota_exhausted`;
* `busy` (lock or concurrent conflict; retry with the same key).

`request_key`: 8–100 characters of `A-Z a-z 0-9 . _ : -`. Generate one per user intent
(a UUID per click) and reuse it on retry.

### Admin — `POST /ag_api/admin_request` (admin token; every call logged to `admin_logs`)

| action_type | request_data | data |
|---|---|---|
| `ag_nama_charge` | `{phone, count (1..100000), request_key}` | `{user_id, charged, balance:{allowed,used,total_allowed}[, replayed]}` |
| `ag_nama_get_balance` | `{phone}` | `{user_id, role, granted, allocated, remaining, policy}` |
| `ag_nama_get_policy` | `{phone}` | `{user_id, policy:{ag, scl, psy_default, psy:{PKG:bool}, version}}` |
| `ag_nama_set_policy` | `{phone, ag?, scl?, psy_default?, psy?:{PKG:0\|1}, request_key?}` | `{user_id, old, new}` |
| `ag_nama_get_capacity_history` | `{phone, before_id?, limit? (≤200)}` | `{user_id, entries[]}` |

* `phone` must identify exactly one ins/sch/ocon account.
* Unknown PSY ids and values other than 0/1 are rejected.
* Old and new policy states are stored in `nama_request.result_json` (action `policy_update`).

### Management — `POST /ag_api/select_request` / `update_request` (token + user_id)

| action_type | roles | request_data | data |
|---|---|---|---|
| `ag_nama_get_balance` | ins, sch, ocon | `{}` | `{granted, allocated, remaining, policy}` |
| `ag_nama_get_capacity_history` | ins, sch, ocon | `{before_id?, limit?}` | `{entries:[{id, time, action, actor, change, allowed_after, used_after, stu_id}]}` |
| `ag_nama_allocate` | ins, sch, ocon | `{stu_id, request_key}` | `{assignment_id, stu_id, source, packages:{PKG:attempts}[, replayed]}` |
| `ag_nama_get_student` | ins, sch, ocon, con | `{stu_id}` | see student view below |
| `ag_nama_set_student_permissions` | ins, sch, ocon, con | `{stu_id, updates:[{package, start?:0\|1, report?:0\|1}]}` | `{stu_id, packages:{PKG:{start, report}}}` |
| `ag_change_student_access` (existing, NAMA mode) | ins, sch, ocon, con | `{stu_id, kind, permission, limit}` | as above |
| `ag_change_student_access_batch` (existing, NAMA mode) | ins, sch, ocon, con | `{updates:[{stu_id, kind, permission, limit}]}` | list of the above, all or nothing |

* **Relations:** ins/sch act on `stu.owner_user_id`; ocon and con act on
  `stu.consultant_user_id`. Everything is read from the database; no client-supplied ids are
  trusted.
* **Balance:** one inventory per account: `granted` (all units ever added), `allocated`
  (consumed by allocations) and `remaining`. The policy is returned beside it and never
  changes it. Migrated students with historical access are not counted as allocated.

### Student — `POST /ags_api/select_request`

| action_type | data |
|---|---|
| `ags_nama_get_entitlements` | `{stu_id, assignment:{id, source, created_time, future_psy_attempts}\|null, packages:[{package, attempts_allowed, attempts_used, attempts_remaining, start, report, can_start}]}` |

## 5. Rules carried by the data

* **Ordinary allocation:** AG 1 and SCL 1 if allowed, 4 attempts for each allowed PSY
  package. Flags start at 0/0. `future_psy_attempts` is 4 if the policy allowed future
  packages, else 0.
* **Snapshot** (`snapshot_json`): source, policy version, the whole policy, resolved
  `packages`, the PSY `registry` at that moment, and the future rule. Policy edits never
  touch snapshots or entitlements.
* **Every allocation** uses the one balance and the policy current at that moment, whatever
  purchase, charge or conversion the unit came from. A policy that permits nothing is refused
  with `nothing_permitted` and consumes nothing.
* **Legacy migrated student** (`create_legacy_migrated_assignment`, used by NAMA-04):
  * AG and/or SCL with 1 attempt each, where `attempts_used` carries the old consumption;
  * no debit and no ledger row, and existing flags, answers and reports are untouched.
* **Ordinary allocation refused:** a student with old `permission=1` rows or any quiz
  attempt, but no assignment, gets `legacy_unreconciled`.
* **Quota:** `nama.reserve_attempt` raises the used count with a conditional UPDATE, then
  refuses with `quota_exhausted`. NAMA-03 calls it when a new attempt starts.
* **Future packages:** `python scripts/nama_sync_packages.py [--apply]` covers ordinary
  assignments whose snapshot allows future packages.
  * Each package missing from the snapshot registry gets one entitlement row, 4 attempts,
    flags 0/0.
  * Existing rows are never changed, so a second run is a no-op.
  * Migrated (`legacy_migrated`) assignments are skipped. Nothing runs on start-up.

## 6. SQL Server verification (not done; needs an isolated test database)

SQLite tests prove the rules, rollbacks, idempotency and that races produce one winner.
They don't prove SQL Server locking. On an isolated SQL Server test database
(`AG_DB_DATABASE=AGB2B_REHEARSAL_COPY`), run `python helper/db/nama_migration.py`, then:

1. **Last unit:** charge 1, then send 20 parallel `ag_nama_allocate` requests for 20
   different students. Expect exactly 1 success, `allowed = 0`, `used = 1`, and one
   `-1` ledger row.
2. **Same student:** charge 5, then send 20 parallel requests for one student with
   different keys. Expect 1 success, balance −1, and no duplicate entitlement rows.
3. **Same key:** 20 parallel requests with one key. Expect 1 ledger row; the others replay
   or answer `busy`, and a retry replays.
4. **Policy race:** alternate `ag_nama_set_policy scl=0/1` with allocations. Every
   snapshot's `policy.scl` must equal "the SCL entitlement exists".
5. **Deadlocks:** watch `sys.dm_tran_locks` and the deadlock graph (extended events). The
   lock order is policy → student row → NAMA capacity row, so no cycle is expected.
6. **Reconciliation:** run `nama.ledger_totals` against `capacity_package` for every account.

NAMA-03 adds steps 7–13 for package attempts: see `docs/nama/NAMA-03-attempts.md` §7.
