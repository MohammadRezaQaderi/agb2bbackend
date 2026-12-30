# NAMA-11: next attempts, package filters, report ZIP and the games switch

## Attempt rules

| Package | Rule |
| --- | --- |
| `PSY_MBTI`, `PSY_NEO`, `PSY_EQ_IQ`, `PSY_NEEDS`, `PSY_GARDNER` | Completed once in total. Nobody can open another attempt. |
| Every other راه‌نما package | After a completed attempt the next one stays closed until a manager of the student enables it. One enabling opens one attempt, within the stored quota. |
| `AG`, `SCL` | Unchanged: the quota is one attempt. |

- Quota is reserved when an attempt starts, not when it is completed. An unfinished attempt can therefore always be continued; it needs neither quota nor a new permission. Only the existing start switch can pause it.
- `nama_entitlement.restart_after_attempt` holds the number of the completed attempt after which the next one is allowed. It stops matching when that next attempt is completed, so nothing has to be reset. `NULL` means not enabled.
- The check runs in `start_attempt` under the entitlement row lock, so direct API calls and parallel requests follow the same rule.
- `ins`, `sch`, `con` and `ocon` can enable, each for its own students only: the owning school or institute, the assigned counselor while both belong to the same account, and the independent counselor for the students assigned to them. Anyone else gets the same answer as for an unknown student. Action: `ag_nama_set_student_permissions` with `{"package": "PSY_OCD", "restart": 1}` (`0` takes it back). It also turns the start permission on. The start switch alone never enables a next attempt. Each change is written to `api_logs` (`nama_next_attempt`).
- An archived student cannot be re-enabled.

### Existing data

Nothing is deleted or recalculated. Attempts completed before this change count as completed: the five packages are closed, and the others wait for a manager of the student. A student who already completed one of the five several times keeps every attempt and report. If such a student has another attempt open, it can still be finished.

Read-only count for `AGB2B_COPY`:

```sql
SELECT package_name, COUNT(*) AS students FROM (
  SELECT stu_user_id, package_name FROM dbo.nama_package_attempt
  WHERE state = 'completed' AND package_name IN ('PSY_MBTI','PSY_NEO','PSY_EQ_IQ','PSY_NEEDS','PSY_GARDNER')
  GROUP BY stu_user_id, package_name HAVING COUNT(*) > 1) d
GROUP BY package_name;
```

## Student list filters

`ag_get_students` accepts, always together with `package_name`:

- `package_access`: `granted` (in the student's نما and start permission on) or `none`.
- `package_progress`: `not_started`, `in_progress`, `completed`. An unfinished attempt wins over older completed ones. Students without the package in their نما match none of them.
- `summary_package`: adds `nama.selected`, the details of that package, to every row.
- `report_states: true`: adds `report_state` (`status`, `message`, `ready`, `total`) to every AG, SCL and selected entry, and `nama.psy.reports` (`ready` = packages with a ready file, `states` = count per state). The states are the ones the dialogs and downloads use. It reads the report folders, so only the access page asks for it.

They are part of the SQL statement, so totals and pages match. A wrong or incomplete filter is refused, not ignored.

## Cycle and field

Editable while the student has no نما, no older package access and no answers. Checked under the student's row lock, which allocation also takes. With NAMA off nothing changes.

## Reports

- `325` is the new code for a failed report. Before, the screens called it "being prepared".
- `POST /ag_api/get_reports_zip/{phone}/{product}` (`AG`, `SCL` or one `PSY_*`; optional `attempt_no`) is for managers with a relation to the student. The archive holds the ready PDFs; a text file names the others with the reason. With no ready report the reason is returned instead of an archive.

## Games switch

`game_access_set` (`student_id`, `enabled`), for the same managers and the same students as above. Chapter requests, suggestions and shared notes stay with the counselor. Stored in `student_games_access`; no row means on. Every student game request is refused with code `inactive` while it is off. Progress, coins and notes are not touched and are there again when it is on. `GAMES_ENABLED` still controls the whole feature.

## Migration

Two additive steps, run by the normal migration on `AGB2B_COPY`:

- `2027_05_01_add_nama_restart_permission`
- `2027_05_01_create_student_games_access`

**Order:** migration first, then the new backend, then the management frontend. The new backend reports NAMA as not ready until both steps exist. The old backend works with the migrated database, so rolling back the code needs no database change. A full Refresh creates both again; enabled next attempts and games switches set on `AGB2B_COPY` are lost with the rest of its test data.
