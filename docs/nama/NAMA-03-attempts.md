# NAMA-03 — Package attempts, report jobs and report history

Builds on NAMA-02 (`docs/nama/NAMA-02-api.md`). Everything here is off until cutover
(`AG_NAMA_ENABLED`, default off). With the flag off, quiz, scheduler and download behaviour
is exactly as before: attempt keys, outbox and history are not used.

## 1. Rules (owner decisions, final)

| Package | Attempts per NAMA | One attempt is |
|---|---|---|
| AG, SCL | 1 | every AG / SCL questionnaire |
| each entitled PSY package | 4 | every questionnaire of that package (PSY_ANX: 5 questionnaires = 1 attempt) |

- An unfinished attempt is always resumed; there is **no** reset, refund or restart.
- Quota is reserved when an attempt starts, in the same transaction that creates it.
  Resuming, completing, (re)generating reports never reserve again and never touch the
  organisation's NAMA inventory.
- Start permission (`student_package_access.permission`) gates starting **and** answering.
  Report permission (`student_package_access.limit`) gates the student's own report access.
  They are independent; managers keep report access whatever the student's flags are.
- Migrated students keep their historical AG/SCL entitlements (no more) and get no PSY.

## 2. Schema (additive, staged)

New table `nama_package_attempt` (migration `2027_01_20_create_nama_package_attempts`):

| Column | Meaning |
|---|---|
| `id` | stable attempt identity (in report jobs and APIs) |
| `stu_user_id`, `package_name`, `attempt_no` | UNIQUE together |
| `storage_kind` | key in the existing quiz/label tables; UNIQUE per student |
| `entitlement_id` | the `nama_entitlement` row whose quota it reserved |
| `origin` | `nama`, or `legacy_adopted` (quiz rows that predate NAMA) |
| `state` | `in_progress` / `completed`; filtered UNIQUE index: one `in_progress` per student+package |
| `started_at`, `completed_at` | lifecycle times |
| `report_status` | `none` / `pending` / `queued` / `generating` / `ready` / `failed`, separate from `state` |
| `report_requested_at`, `report_enqueued_at`, `report_updated_at` | outbox times |

Migration `2027_01_20_widen_redis_log_kind` widens `redis_logs.kind` from NVARCHAR(20) to
NVARCHAR(50): `PSY_COPING_STRATEGIES` (21 characters) did not fit. It is idempotent and
only runs on the authorised copy, like every NAMA migration.

**No existing table changes shape.** Attempt *n* of a package stores its rows under a key:

| Attempt | Key (`quiz_attempt.quiz_kind`, `quiz_labels.quiz_kind`) | PDF folder |
|---|---|---|
| 1 | `PSY_ANX` (the plain package name, as today) | `Reports/<phone>/psy/PSY_ANX/` |
| n ≥ 2 | `PSY_ANX@n` | `Reports/<phone>/psy/PSY_ANX/attempt-<n>/` |

So every existing row and PDF is attempt 1 with no backfill and nothing moves. The longest
key (`PSY_COPING_STRATEGIES@4`) fits `quiz_attempt.quiz_kind` VARCHAR(25); a test guards it.
Definitions, scoring versions and report files are always those of the package.

**Schema guard:** every NAMA action checks that all NAMA tables exist
(`nama_migration.REQUIRED_TABLES`) and answers `schema_missing` otherwise, so NAMA can't
run on a half-migrated database.

**Deterministic backfill (legacy adoption):** when a student with an entitlement has quiz
rows under the plain package key but no attempt row, the first read or start creates
attempt 1 (`origin = legacy_adopted`). It is `completed` when every questionnaire is state 2,
otherwise `in_progress` (resumable). If the entitlement had not counted it yet, one unit is
reserved; a migrated entitlement that already shows `attempts_used = 1` is not charged
again. A completed legacy attempt is never reopened. Historical reports keep their existing
status sources (`report_status = none`).

## 3. Counters (one source each, cannot drift)

| Shown as | Source |
|---|---|
| `attempts_allowed` | `nama_entitlement.attempts_allowed` |
| `attempts_reserved` | `nama_entitlement.attempts_used` (= number of attempt rows) |
| `attempts_completed` | attempt rows with `state = completed` |
| `attempts_in_progress` | 0 or 1 |
| `attempts_remaining` | allowed − reserved |

Example: allowed 4, completed 1, in progress 1 → reserved 2, remaining 2.

## 4. Lifecycle

**Start** (`ags_nama_start_attempt`): authenticate the student → resolve the entitlement
(read with UPDLOCK/HOLDLOCK on SQL Server) → check the start flag → adopt legacy rows →
resume the `in_progress` attempt if any (no quota) → otherwise `reserve_attempt` (conditional
UPDATE, fails with `quota_exhausted`) and insert the next attempt, all in one transaction.
If a concurrent start wins, the loser's transaction (and reservation) rolls back on the
unique index and it retries, which resumes the winner's attempt.

**Answers** (`ags_change_quiz_answer` on `/ags_api/update_request`, unchanged): under NAMA the
answer is bound to one attempt:
- `attempt_id` given → it must be the student's own attempt of that package and in progress,
  else `attempt_not_found` / `attempt_not_active`.
- no `attempt_id` → the unfinished attempt; allowed only for attempt 1 (older clients), so a
  stale page can never write into attempt 2+ (`attempt_required`). The very first attempt of
  a package may be started implicitly this way.
- the questionnaire must belong to the package (`invalid_quiz`), the question to the questionnaire
  (`invalid_question`), questionnaires go in order (`quiz_order`), a finished questionnaire
  can't change (`quiz_completed`). The last question is the last real (non-example) one in the
  definition, not the client's `last_question_id`.
- the first stored answer of a questionnaire must be one the client can really send first
  (`question_order`). Examples (`is_example`; today only in AG questionnaire 1) are shown by the
  client and not submitted, so that is the first real question. A timed section that runs out
  submits nothing for its unanswered questions, so the first real question of a later section is
  valid too when every section before it is timed or holds only examples. For AG questionnaire 1
  this gives 4, 19, 36 and 52, plus 1 for older clients that submitted the examples; every other
  questionnaire starts only at its first question.
- a non-empty `state` says that time ran out and finishes the questionnaire. It is accepted only
  for a question of the last section, and only when that section is timed (`timeout_not_allowed`);
  today that is AG questionnaire 1, questions 52-61. `question_Answer` is the selection the student
  had not submitted yet: it is stored when it is a complete answer to that question, and otherwise
  ignored, so it never replaces a stored answer. Repeating the request after it succeeded succeeds
  again and changes nothing. The server keeps no timer, so it cannot know whether time really ran
  out; the client's word is taken.

**Completion:** when every questionnaire of the attempt is finished, one conditional UPDATE
moves `in_progress → completed` and sets `report_status = pending` in the same transaction
(outbox). Only the request that wins that UPDATE queues the job, after commit:
`{"user_id", "kind": <package>, "attempt_id", "attempt_no"}` → `report_status = queued`.
If Redis fails the row stays `pending`; the scheduler re-queues pending rows older than two
minutes, at most once a minute (`nama_attempts.requeue_pending`).

**Scheduler:** a job with `attempt_id` must match the student and package and be completed,
else it is refused (an old job can never write into a newer attempt). A job without
`attempt_id` is attempt 1, so jobs queued before NAMA still work. The attempt is marked
`generating`, then `ready` or `failed`. PSY scoring reads only that attempt's answers; labels
are stored under its key; the PDFs are published into its own folder with its own job and
publication locks (`.locks/psy-PSY_ANX-attempt-3.lock`). Publishing attempt 1 replaces files
in `psy/PSY_ANX/` only, never its `attempt-<n>` sub-folders. A failed generation leaves the
published set untouched. Earlier results shown in a report are the completed earlier
attempts (plus attempt 1's own stored history), oldest first, never later ones.

## 5. API contracts (all `business_error` + `error_code` on failure; `disabled` before cutover)

### Student — `POST /ags_api/insert_request`

`ags_nama_start_attempt` `{package}` →
`{attempt_id, package, attempt_no, state, started_at, completed_at, report_status, resumed}`.
Errors: `not_entitled`, `start_disabled`, `quota_exhausted`, `invalid`, `busy`, `forbidden`.

### Student — `POST /ags_api/select_request`

`ags_nama_get_history` `{package?}` → `{stu_id, packages: [{package, attempts_allowed,
attempts_reserved, attempts_completed, attempts_in_progress, attempts_remaining, start,
report, attempts: [{attempt_id, attempt_no, state, started_at, completed_at, report_status,
reports: [{report, file_name, download_action, attempt_no}]}]}]}`. `reports` is empty when the
student's report flag is off or the attempt isn't completed; only files that exist are listed.
The student API lists only the student report kind (`report`); advisor-only kinds
(`summary`, `protocols`, `family`, `teacher`, `parent` — `PSY_REPORT_KINDS[...]["advisor"]`) are
listed for managers only, as in the report catalog (NAMA-06).

`ags_get_quiz_table_info` / `ags_get_quiz_info` accept an optional `attempt_id`; without it
they show the unfinished attempt, else the latest one. Response shapes are unchanged.

`ags_nama_get_entitlements` (NAMA-02) is unchanged.

### Management — `POST /ag_api/select_request`

`ag_nama_get_student_history` `{stu_id, package?}` → same shape as the student history, with
report files regardless of the student's report flag. INS/SCH/OCON/CON within their existing
relation only; anything else answers `student_not_found`.

### Downloads — `POST /ags_api/get_psy_pdf/{phone}/{package}/{report}` and `/ag_api/…`

The student route (`/ags_api/`) refuses advisor-only report kinds after authentication, with the
same 321 answer as an unknown report; managers (`/ag_api/`) keep them (NAMA-06).

Body as before (`{"request_data": {"token", "user_id"}}`) plus optional `attempt_no`. Order:
authenticate → object-level authorisation → report flag (student route) → the attempt is
resolved on the server among that student's **completed** attempts (default: the latest) →
its status (`queued`/`generating` → 324/323) → the file from that attempt's folder only
(later attempts never fall back to the historical flat folder). An unknown, unfinished or
malformed `attempt_no` answers 404. AG/SCL downloads are unchanged. `Cache-Control:
no-store, private`; no tokens in URLs.

### Error codes added

`schema_missing`, `start_disabled`, `attempt_required`, `attempt_not_active`,
`attempt_not_found`, `invalid_quiz`, `invalid_question`, `question_order`, `quiz_completed`,
`quiz_order`, `timeout_not_allowed`.

## 6. Frontend notes (no frontend change in NAMA-03)

Existing clients keep working for every first attempt. To offer attempts 2–4 a client calls
`ags_nama_start_attempt`, then passes the returned `attempt_id` to the quiz-page reads and to
every answer; history pages use `ags_nama_get_history` / `ag_nama_get_student_history` and pass
`attempt_no` to the PSY download.

## 7. SQL Server verification (pre-release requirement; not done)

On an isolated copy (`AG_DB_DATABASE=AGB2B_REHEARSAL_COPY`), after
`python helper/db/nama_migration.py`, in addition to NAMA-02 §6:

7. **Concurrent starts:** 20 parallel `ags_nama_start_attempt` for one student and package.
   Expect one attempt row, `attempts_used` +1, everyone else resumed it.
8. **Last attempt:** with 3 of 4 used, 20 parallel starts. Expect exactly one attempt 4,
   `attempts_used = 4`, then `quota_exhausted` once it is completed.
9. **Concurrent completion:** send the last answer of an attempt from 10 parallel requests.
   Expect one `completed` transition, one queued job, one `redis_logs` row.
10. **Duplicate scheduling:** push the same job payload twice and run the scheduler. Expect
    the same attempt's set regenerated, no new attempt, no quota change.
11. **Rollback:** kill the connection between reservation and insert (or inject an error).
    Expect `attempts_used` unchanged and no attempt row.
12. **Identity uniqueness:** try to insert a second `in_progress` row and a duplicate
    `(stu, package, attempt_no)` by hand. Both must fail on the constraints.
13. **Outbox:** stop Redis, complete an attempt (row stays `pending`), start Redis; within
    about three minutes the scheduler queues it once.

## NAMA-06 — student-facing visibility

Applied per package (AG, SCL, every PSY package) on every student path; the two flags stay
independent and nothing is deleted, reset, refunded or re-snapshotted when they change:

| start | report | assessment (dashboard, assessment pages) | results and reports |
|---|---|---|---|
| off | off | hidden | hidden |
| off | on | hidden | hidden |
| on | off | visible | hidden (not on the reports page) |
| on | on | visible | visible as completed / generated |

"Visible" also requires the entitlement under NAMA (`AG_NAMA_ENABLED`; before NAMA the access row
is the entitlement). `services.student.student_service.student_visible_packages` is the rule.

- `ags_get_dashboard`: `access_state`/`quiz` list visible packages only; AG/SCL results only with
  both flags.
- `ags_get_report_catalog`: only visible packages with the report flag on; AG/SCL products are
  omitted otherwise (no locked placeholders).
- `ags_nama_get_entitlements`, `ags_nama_get_history`: packages with the start flag off are left
  out (the assignment itself is still returned).
- `ags_nama_start_attempt`, answers, `ags_get_quiz_table_info`, `ags_get_quiz_info`: refused while
  the start flag is off (unchanged).
- `/ags_api/…_pdf`: entitled, start on and report on; under NAMA the entitlement no longer stands in
  for the start flag on the student route.
- Managers (`/ag_api/…`, management history and catalog) are unchanged.

Restoring the flags shows the same attempts, the same unfinished attempt (resumed, nothing
reserved again) and the same reports.
