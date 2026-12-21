# NAMA-10: Assessment response-quality monitoring

Response-quality indicators for each **package attempt**. They point out an unusual
answering pattern. They are not a clinical conclusion. They never change scores, reports,
file names, downloads, quotas or capacity.

Code:
- `helper/nama_quality.py`: rules, evaluation, storage, historical seed, read model.
- `helper/db/nama_migration.py`: step `2027_04_01_create_nama_attempt_quality`.
- `scheduler/scheduler.py` (`_runtime_for_job`): the hook.
- `helper/nama_attempts.history` and `services/report_catalog_service.py`: the API.

## 1. Scope

- **What is evaluated:** every questionnaire of the attempt's own package, read from the quiz registry (`get_quiz_table_info(package)`). This covers AG (7), SCL (4), each of the 14 PSY packages, and any package registered later. No package id is hard-coded.
- **Where the answers come from:** an attempt reads only the answers stored under its own storage key. Attempt 1 uses `PSY_OCD`, later attempts use `PSY_OCD@2` and so on.
- **Isolation:** an outcome belongs to exactly one `nama_package_attempt` row. It is never copied to another package or attempt.

## 2. Criteria (rule version `nama-quality-v1`)

The thresholds are the constants at the top of `helper/nama_quality.py`. There is no admin setting.

| | Rule | Flags when |
|---|---|---|
| A, fast responses | `average = (last_answer_time - first_answer_time) / answered_questions` | `average < 15` s (exactly 15 s does not flag) |
| B, repeated responses | `ratio = repeated / comparable` | `ratio >= 0.75` |

Within one attempt the two criteria combine with OR. The attempt is flagged when at least one questionnaire flags.

**Timestamp semantics (criterion A).** Only the server-side timestamps of the stored answer rows (`quiz_question_answer`) are used:
- **First:** the earliest `created_time`, which is the first save of any answer in that questionnaire.
- **Last:** the latest write, `edited_time` or else `created_time`.
- **Revisions:** a revision updates the same row (as `save_question_answer` does), so it lengthens the span and never shortens it.
- **Not used:** report time, student profile `edited_time`, attempt times and client times.
- **Not evaluable:** if a stamp is missing, an edit stamp is before its creation, the span is zero or negative, or there are fewer than 2 answers, criterion A is *not evaluable*. These cases never count as a zero duration.

**Answers.**
- **Deduplication:** answers are deduplicated by question. The stored answer is the last write, as in scoring.
- **What counts as answered:** a question counts if it is in the questionnaire definition and its value is a list of existing option ids.
- **What is dropped:** skipped optional questions, free text, and unknown option ids. These are listed in the per-questionnaire notes.

**Comparable answers (criterion B).**
- **Scale:** questions with the identical ordered option set (ids and labels), single choice, and at least 5 questions in the definition.
- **What is compared:** option positions (ids), never row ids or display text.
- **Per-scale count:** for each scale, the count of its most frequent option is taken.
- **The ratio:** `repeated` is the sum of these counts over all scales, and `comparable` is the number of comparable answers. A questionnaire with a single scale therefore uses exactly `max frequency / comparable answers`, and different scales are never mixed.
- **Not comparable:** multi-select questions and one-off option sets, such as AG aptitude items, the MBTI forced-choice pairs, PSY_SOCIAL questionnaire 4 and PSY_EQ_IQ questionnaire 2. For those questionnaires only criterion A applies.
- **Minimum:** with fewer than 5 comparable answers, criterion B is *not evaluable*.

**Statuses** (`nama_attempt_quality.status`):
- `flagged`: at least one questionnaire meets a criterion.
- `confirmed_clear`: every questionnaire exists and was fully evaluable, and none flagged.
- `not_evaluated`: anything else. This covers insufficient data, a missing questionnaire, a package that is not registered, and an evaluation error (`details_json.reason`).

The API reports a missing row as `not_evaluated`. A `not_evaluated` attempt is never shown as «بدون مشکل».

## 3. Lifecycle

- **When:** the report job (`_runtime_for_job`) calls `nama_quality.ensure_evaluated(session_scope, attempt.id)` after the job is matched to its completed attempt and marked `generating`, and before the report is generated and published. Downloads never evaluate.
- **Stored once:** an outcome is written once. A unique index on `attempt_id` settles concurrent jobs. The loser rolls back its read-only session and applies a conditional update, so there are never duplicate rows.
- **Kept:** `confirmed_clear` and `flagged` are kept on every regeneration and retry. `not_evaluated` is recomputed on the next job for that attempt.
- **Failures:** errors are logged and recorded as `not_evaluated` with reason `evaluation_error` when possible. The report job then continues unchanged. The file publication lock and atomic publication are untouched.
- **Nothing new runs:** there is no new scheduler, service, queue or Redis key.

## 4. Persistence: `nama_attempt_quality`

**Columns:**

| Column | Notes |
|---|---|
| `id` | |
| `attempt_id` | FK `nama_package_attempt.id`, unique |
| `stu_user_id` | FK `stu.user_id` |
| `package_name` | |
| `attempt_no` | unique together with `stu_user_id` and `package_name` |
| `status` | CHECK constraint |
| `fast_responses` | BIT |
| `repeated_answers` | BIT |
| `rule_version` | |
| `details_json` | `ISJSON`; per-questionnaire aggregates only: counts, average seconds, ratio, notes |
| `evaluated_at` | |
| `created_time`, `edited_time` | |

**Index:** `(status, stu_user_id)`.

**What is not stored:** answers or answer values. This table is not `redis_logs`. There is no legacy-origin field, migration flag or special historical status.

## 5. Historical initialisation

Completed attempts start as `confirmed_clear`, with no duration or ratio calculation and no answer scan. This applies when:
- the attempt is `state='completed'`;
- it has no quality row yet;
- its report job is not in flight (`report_status` not in `pending`, `queued`, `generating`). In-flight jobs are evaluated by the workflow.

Properties:
- It is additive and idempotent, and never overwrites a row.
- No rows are created for attempts that do not exist, or for open ones.
- Attempts completed later, including later attempts of the same students, are evaluated normally.

It runs in two places:
- **Already converted `AGB2B_COPY`:** the new migration step creates the table and then seeds it in one go.
- **Full refresh:** the staged NAMA schema step runs before the conversion and seeds nothing. `nama_conversion --apply` then seeds the adopted completed attempts in the conversion transaction, and `--verify` reports `attempt_quality_missing` if any are missing.

The conversion's schema check requires every staged NAMA migration to be applied, the new one included. The step is not part of the NAMA readiness gate. Without the table, reads degrade to `not_evaluated` and evaluation is skipped with a warning.

## 6. API contract (backward compatible, additive)

Quality goes only to authorised non-student roles. It is never added to a student response, and no new endpoint was added.

**`ag_nama_get_student_history`** (manager, `nama.authorize_manager`; tenant boundaries are unchanged): each completed attempt gets
```json
"quality": {"status": "flagged", "reasons": ["fast_responses", "repeated_answers"]}
```
`status` is one of `confirmed_clear`, `flagged` or `not_evaluated`. `reasons` is empty unless the attempt is flagged.

**`ag_get_student_report_catalog`** (roles `ins/sch/con/ocon` with access to the student; STU is refused by the gateway):
- every AG/SCL product and every PSY report entry carries `quality`, which is `{"attempt_no", "status", "reasons"}` or `null`;
- it describes the attempt that the package's downloads resolve to, which is the latest completed attempt.

**Unchanged:**
- The student history (`ags_nama_get_history`) and the student catalog.
- Downloads: authorisation, attempt resolution, file names and directories. A flag never blocks a download.

## 7. Applying to `AGB2B_COPY` (Windows CMD, owner-run)

Only the new incremental step is applied. There is no full migration, no Refresh and no rebuild.
1. Run from the test checkout with the test APIs stopped.
2. Keep `report-scheduler-*` stopped.

```bat
cd /d D:\WebSites\TestProjects\agb2bbackend
git fetch origin
git checkout feat/nama-attempt-quality
git pull --ff-only origin feat/nama-attempt-quality
pm2 stop ag-test-api-primary-1
pm2 stop ags-test-student-api-primary-1
sqlcmd -S "%AG_DB_SERVER%" -Q "BACKUP DATABASE [AGB2B_COPY] TO DISK = N'C:\migration-private\AGB2B_COPY_before_nama10.bak' WITH COPY_ONLY, CHECKSUM, INIT"
sqlcmd -S "%AG_DB_SERVER%" -Q "RESTORE VERIFYONLY FROM DISK = N'C:\migration-private\AGB2B_COPY_before_nama10.bak' WITH CHECKSUM"
set AG_NAMA_ENABLED=0
set AG_MELLAT_ENABLED=false
set AG_DB_DATABASE=AGB2B_COPY
python helper\db\nama_migration.py --dry-run
python helper\db\nama_migration.py
```

**Use the same interpreter as the API.** If the test API runs from a virtual environment, call that `python.exe`.

**Expected output:**
- The earlier steps print `SKIP: migration '...' already applied`.
- Then `RUN: 2027_04_01_create_nama_attempt_quality`, `APPLIED: created nama_attempt_quality`, `APPLIED: <n> existing completed attempts initialised as confirmed_clear` and `APPLIED: 2027_04_01_create_nama_attempt_quality`.
- A rerun prints `SKIP` for the step.

**Read-only check:**

```bat
sqlcmd -S "%AG_DB_SERVER%" -d AGB2B_COPY -Q "SELECT status, COUNT(*) AS attempts FROM dbo.nama_attempt_quality GROUP BY status; SELECT COUNT(*) AS completed_without_row FROM dbo.nama_package_attempt a WHERE a.state='completed' AND NOT EXISTS (SELECT 1 FROM dbo.nama_attempt_quality q WHERE q.attempt_id=a.id); SELECT COUNT(*) AS duplicates FROM (SELECT attempt_id FROM dbo.nama_attempt_quality GROUP BY attempt_id HAVING COUNT(*)>1) d"
```

`completed_without_row` should be 0. Attempts whose report job was in flight are the only exception: the scheduler evaluates those, and it stays stopped. `duplicates` must be 0.

Then optionally re-verify the conversion (read and verify only):

```bat
python -m helper.db.nama_conversion --verify --source-database AGB2B --target-database AGB2B_COPY --expected-server "%AG_DB_SERVER%" --plan-file <the plan file of the verified run>
```

## 8. Test-API deployment and rollback

**Deploy:**
1. Apply section 7.
2. `pm2 restart ag-test-api-primary-1 --update-env` and `pm2 restart ags-test-student-api-primary-1 --update-env`.
3. Deploy the AGUB2BFrontend build of the matching branch to the U test site. AGSB2BFrontend (student) and AGAdminFrontend are unchanged.
4. Do not start `report-scheduler-*`. New evaluations happen only when the owner runs the scheduler.

**Rollback** (in order; each step is independent):
1. **Code:**
   - `git checkout develop`, then `git pull --ff-only origin develop`, then restart the two test APIs.
   - The old code ignores the extra table, and the old frontend ignores the extra `quality` fields.
2. **Schema, only if the table must go** (owner decision; it holds no answers):

   ```bat
   sqlcmd -S "%AG_DB_SERVER%" -d AGB2B_COPY -Q "SET XACT_ABORT ON; BEGIN TRAN; DROP TABLE dbo.nama_attempt_quality; DELETE FROM dbo.schema_migrations WHERE name = '2027_04_01_create_nama_attempt_quality'; COMMIT"
   ```

3. **Full:** restore `C:\migration-private\AGB2B_COPY_before_nama10.bak` with the test APIs stopped.

## 9. Known limitations

- **Thresholds:** they are fixed by the request and are not calibrated per questionnaire. Binary scales (yes/no) reach 75 % more easily than five-point scales. That is why the result is an indicator.
- **Questionnaires without a comparable scale:** for these (see section 2), only speed is evaluated.
- **Timed-out or sparsely answered questionnaires:** these can leave an attempt `not_evaluated` (shown as unavailable, never as clear).
- **SQLite tests:** they prove the rules and the one-row race, not SQL Server locking. The unique index provides the guarantee on SQL Server.
- **Runtime adoption:** attempts adopted from legacy quiz rows at runtime (`adopt_legacy_attempt` outside the conversion) are not seeded. They read as `not_evaluated` until a report job for them runs.
