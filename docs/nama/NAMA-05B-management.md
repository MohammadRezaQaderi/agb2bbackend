# NAMA-05B — Management simplification and student lifecycle

Backend changes that support the simplified management frontend. Everything stays behind
`AG_NAMA_ENABLED`; legacy behaviour before the cutover is unchanged except for two
corrections that apply in both modes (marked **both modes** below).

## 0. Revision: one NAMA inventory (owner decision)

Each INS/SCH/OCON account has exactly **one** NAMA balance and **one** current policy.

* Purchases, admin charges, the signup grant and the legacy conversion all add to the same
  balance. None of them records or depends on a policy.
* Only allocation reads the policy current at that moment and stores it in the student's
  immutable snapshot. Later policy changes affect later allocations only.
* Example: buy 10, allocate 7 (3 left), buy 10 (13 left), the admin prohibits AG; the next
  allocation leaves 12 and gives the student SCL and permitted PSY without AG, while the first
  seven keep AG.
* A policy that permits nothing makes allocation fail with `nothing_permitted` and consume
  nothing; it never blocks purchasing or charging.
* Unused legacy AG/SCL capacity converts to `max(remaining AG, remaining SCL)` ordinary units.
  `legacy_migrated` assignments (students who already had AG and/or SCL) stay limited to
  their historical access, carry no future PSY, and are not counted as allocated inventory.

Removed (never deployed): the `nama_legacy_credit` table and DDL, `NamaAssignment.legacy_credit_id`,
the `legacy_credit` assignment source, `legacy_credit_id` on `ag_nama_allocate` (ignored if
still sent), `credit_not_found` / `credit_blocked`, `legacy_credit_composition`, the
`NAMA_LEGACY:*` ledger rows, and `ordinary` / `legacy_credits` / `available` in balance
responses.

`ag_nama_get_balance` (management and admin) now returns
`{granted, allocated, remaining, policy}`.

## 1. Student identity lock

Module: `helper/student_lifecycle.py`.

Once a student has **any** `nama_assignment` row (`ordinary` or `legacy_migrated`):

| Operation | Result |
|---|---|
| Profile edit by INS/SCH/OCON/CON (`ag_change_student`) | refused: «اطلاعات دانش‌آموز پس از فعال‌سازی نما قابل ویرایش نیست.» |
| Student self-edit of name (`ags_change_user_info`) | refused, same message |
| Permanent deletion | no API deletes students; `assert_student_deletable()` is the guard for any future path, and `fk_nama_assignment_student` (no cascade) makes the database refuse it too |
| Removing/refunding the assignment | no such action exists; covered by a test over the action registry |
| Second allocation | `already_assigned` (unchanged, database `UNIQUE(stu_user_id)`) |
| Start/report permission switches | allowed (not identity data) |
| Archive / restore | allowed |

Education level and track stay immutable as before (`reject_education_change`).

**Race safety.** Profile edits (`lock_student_for_profile_edit`) and NAMA allocation
(`nama.allocate` → `_lock_student_row`) both start with a no-op `UPDATE stu SET
edited_time = edited_time WHERE user_id = ?`. That holds an exclusive row lock on SQL Server
and the write lock on SQLite until commit, so one waits for the other: an edit that commits
first is followed by the allocation, an edit that starts later sees the assignment and is
refused. (A read-hint lock alone is ignored by SQLite, which the regression test exposed.)

**Ownership (both modes).** The edit paths used to update any student by id. The lock now
filters by the stored relation (`owner_user_id` for INS/SCH, `consultant_user_id` for
OCON/CON, the student themself for `stu`); anything else answers «دانش‌آموز یافت نشد یا به
او دسترسی ندارید.», the same as an unknown id.

## 2. Archive and restore

Existing soft archive (`stu.is_archived`, `archived_at`, `archived_by`) is reused.

* Roles: **INS, SCH and OCON** (SCH added; **both modes**), each within its stored relation.
  CON cannot archive.
* Idempotent: repeating an action returns `changed: false` and writes nothing.
* Audited: each real change writes one `api_logs` row in the same transaction
  (`end_point = "ag_api/student_lifecycle"`, `func_name = archive_student|restore_student`,
  `data = {"student_id", "role", "is_archived"}`).
* Never touches NAMA: no refund, no consumption on restore, assignment, entitlements,
  attempts, answers, reports and permissions are unchanged. Login and assessment/report
  access are not revoked by archiving.
* Archived students cannot receive a new allocation (`student_archived`).

## 3. Student list (`ag_get_students`)

New optional request fields (old ones keep working):

| Field | Values | Default |
|---|---|---|
| `archive_state` | `active` \| `archived` \| `all` | `active` (or `archived` when the old `archived: true` is sent) |
| `nama_state` | `assigned` \| `none` | no filter (NAMA mode only; refused before the cutover) |

`archived`/`all` require INS, SCH or OCON.

In NAMA mode every row also carries a compact `nama` summary, batch-loaded for the page in
five queries regardless of page size (`helper/nama_overview.list_summaries`):

```json
"nama": {
  "assigned": true,
  "source": "ordinary | legacy_migrated | null",
  "packages": {
    "AG":  {"package": "AG", "allowed": 1, "used": 1, "remaining": 0, "completed": 1,
            "in_progress": 0, "start": 1, "report": 0, "report_status": "ready"},
    "SCL": {"...": "same shape"}
  },
  "psy": {"packages": 13, "allowed": 52, "used": 3, "remaining": 49, "completed": 2,
          "in_progress": 1, "start_enabled": 13, "report_enabled": 13}
}
```

A package missing from `packages` (or `psy.packages == 0`) is **not part of the student's
NAMA**; clients show it as unavailable, never as incomplete. Report history and PSY package
details are not included; they load on demand (`ag_nama_get_student_history`,
`ag_get_student_report_catalog`).

## 4. Dashboard (`ag_nama_get_dashboard`, management `select_request`)

Request: `{range_days?: 7 | 30}` (anything else means 30). Role-scoped by the stored relation
(`owner_user_id` for INS/SCH, `consultant_user_id` for OCON/CON). Only active (non-archived)
students are counted unless a field says otherwise. Every value comes from grouped or
bounded queries; nothing reads report files, answers or scores.

```json
{
  "account_name": "…",
  "students": {"active": 20, "archived": 2, "with_nama": 15, "without_nama": 5},
  "attempts": {"completed": 25, "in_progress": 8, "reports_ready": 19, "reports_historical": 1},
  "components": {
    "AG":  {"entitled": 14, "completed": 8, "in_progress": 2, "not_started": 4},
    "SCL": {"entitled": 13, "completed": 7, "in_progress": 1, "not_started": 5},
    "PSY": {"entitled": 9, "completed": 10, "in_progress": 5, "not_started": 125, "packages": 36, "attempts_allowed": 144}
  },
  "trend": {"range_days": 30, "days": [{"date": "2026-12-18", "completed": 2, "reports_ready": 1, "allocations": 1}]},
  "activity": [{"type": "completed", "time": "…", "stu_id": 101, "student": "…", "package": "AG"}],
  "consultants": 1,
  "nama_available": 13
}
```

| Field | Exact meaning |
|---|---|
| `students.active` | students in scope with `is_archived = 0` |
| `students.archived` | students in scope with `is_archived = 1` (never in the other counts) |
| `students.with_nama` / `without_nama` | active students with / without any `nama_assignment` (ordinary or migrated) |
| `attempts.completed` / `in_progress` | NAMA package attempts of active students in that state (AG/SCL one per student, PSY up to four per package) |
| `attempts.reports_ready` | completed attempts whose `report_status = 'ready'` (set by the scheduler after publishing the PDF set) |
| `attempts.reports_historical` | completed AG/SCL attempts adopted from the legacy system (`origin = 'legacy_adopted'`, `report_status = 'none'`) whose latest `redis_logs` job for that student and assessment has `status = 2` (generation finished). It is the job log, not a check of the files. |
| `components.AG/SCL.entitled` | active students with an AG/SCL entitlement; `not_started = entitled − completed − in_progress` |
| `components.PSY.entitled` | active students with at least one PSY entitlement |
| `components.PSY.packages` / `attempts_allowed` | PSY entitlement rows and the sum of their allowed attempts |
| `components.PSY.not_started` | allowed PSY attempts not yet reserved (`Σ allowed − Σ used`) |
| `trend.days[].completed` | attempts completed that day (`completed_at`) |
| `trend.days[].reports_ready` | attempts whose report became ready that day (`report_updated_at`, status `ready`) |
| `trend.days[].allocations` | ordinary NAMA allocations that day (`nama_assignment.created_time`; migrated assignments excluded) |
| `activity` | the 10 latest of: allocations, NAMA attempt starts, completions and ready reports, for students in scope; name and package only |
| `consultants` | INS/SCH only: consultants whose `owner_user_id` is the account |
| `nama_available` | INS/SCH/OCON only (never CON): the one NAMA balance, `balance_view()["remaining"]` |

Report metrics count **attempts with a ready report set**, not PDF files: one AG attempt publishes two PDFs (three for second cycle), one SCL attempt four, one PSY attempt its package's set. The dashboard labels this «نوبت‌های با کارنامه آماده». No filesystem scan is performed.

Packages a student is not entitled to are never counted as incomplete. AG/SCL counts are
students; PSY counts are attempts. Clients must not mix the two units.

## 5. NAMA price tiers

Configuration (environment):

```
AG_NAMA_PRICE_TIERS="1:<toman>,<min>:<toman>,..."   # 1 to 5 tiers, unit price per NAMA
AG_NAMA_UNIT_PRICE_TOMAN=<toman>                     # single-tier shortcut (kept)
```

Validation (`config._nama_price_tiers`): 1–5 `min:price` pairs, the first minimum is 1,
minimums strictly increase, prices are positive whole numbers ≤ 2,000,000,000. Any invalid
value closes checkout (it does **not** fall back to the unit price). Nothing is assumed when
neither is set. No production thresholds or prices are configured by this change.

The unit price for a quantity is the price of the highest tier whose minimum is ≤ the
quantity. Quantities are any whole number from 1 to `NAMA_MAX_PURCHASE_QUANTITY` (100,000).

`ag_quote_purchase_cart` (NAMA mode) adds:

```json
"items": [{"...": "...", "unit_price_toman": 900, "tier_min_quantity": 10}],
"tiers": [{"min_quantity": 1, "unit_price_toman": 1000}, {"min_quantity": 10, "unit_price_toman": 900}],
"max_quantity": 100000
```

Orders store `price_schedule_version` = `nama-unit-<price>` for a single tier, otherwise
`nama-tiers-<min>x<price>-...`. `ag_create_purchase_order` is refused while no valid tier
configuration exists. Mellat verification, payment idempotency and the post-cutover refusal
of old orders/callbacks are unchanged.

## 6. Tests

`tests/test_nama_lifecycle.py` (synthetic SQLite): edit before/after ordinary and migrated
allocation, student self-edit, cross-tenant edits, deletion guard, no remove/refund action,
edit/allocation race, archive authorization, idempotency and audit, archive keeps NAMA and
permissions, archived allocation refused, active/archived/all filters, NAMA list summaries
and their constant query count, historical-access summaries, role-scoped dashboard, the
single balance under any policy, migrated assignments not counted as consumption, tier
validation/boundaries/schedule version/order price. `tests/test_nama_core.py` covers the
owner's buy-10 / allocate-7 / buy-10 / prohibit-AG example; `tests/test_nama_conversion.py`
covers the `max(AG, SCL)` conversion.

SQLite proves the rules and outcomes, not SQL Server locking; add "profile edit vs.
allocation of the same student" to the physical SQL Server test plan.
