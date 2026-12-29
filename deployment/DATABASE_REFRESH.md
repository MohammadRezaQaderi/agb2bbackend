# AGB2B production snapshot refresh into COPY

`refresh-and-migrate.ps1` is the only supported operator entry point for refreshing `AGB2B_COPY` from `AGB2B` and running the existing guarded migration pipeline. The script is intentionally Windows-only and was not executed against a SQL Server by this change. A successful script run is required before physical acceptance is claimed.

## Preconditions

- Run from the canonical repository checkout on the SQL Server/application Windows host, using the account that owns the two COPY PM2 applications.
- Keep production writers for `AGB2B` online. The script stops `ag-test-api-primary-1` and `ags-test-student-api-primary-1`, and also stops (and verifies stopped) any other PM2 process whose working directory is this checkout or whose `AG_DB_DATABASE` is `AGB2B_COPY`, such as the report scheduler. Processes bound only to `AGB2B` are never touched. Stopped workers are never restarted by the script.
- The COPY report queue (`AG_REDIS_QUEUE_NAME`) must be empty before and after the writers stop. Queued jobs are never discarded; the run refuses until they finish.
- NAMA conversion preflight compares `AGB2B` and the restored `AGB2B_COPY`. A busy source can change between the backup and preflight and make preflight report blocking drift; run the refresh in a quiet window.
- No operator or automation may issue an external `RESTORE DATABASE` against `AGB2B_COPY` from the start of Refresh through final verification. The file lock and SQL application lock coordinate cooperating refresh runners; a SQL administrator can bypass them. The destination's restore history and database generation are checked on each guarded connection, between child stages, and during quiz batches. Any mismatch fails closed.
- Do not use the script to modify `AGB2B`, the previous application directory, unrelated PM2 applications, SQL Agent, Nginx, or shared Redis keys. Mellat and NAMA stay disabled.
- Maintain a private local `.env` with the repository's existing runtime configuration. At minimum the migration process needs `AG_DB_SERVER`, `AG_DB_UID`, `AG_DB_PWD`, and `AG_DB_TRUST_CERT`. The existing application runtime keys (including Fernet, SMS, and Redis settings) remain loaded as configured. Do not copy the secrets into this repository.
- Provision `C:\ProgramData\AGB2B\refresh-policy.json` and its `account_policy_path` as owner-controlled files. `-InitializePolicy` creates them from the exact prior approved preview and manifest after validating that approval, the configured SQL connection address, actual `SERVERPROPERTY('ServerName')`, SQL permissions, private input ACLs, application configuration, and isolated Redis PING. The parent policy records `sql_connection_address` separately from `expected_server_name`, source=`AGB2B`, destination=`AGB2B_COPY`, derived backup/data/log directories, private account/runtime-manifest paths, and the isolated migration Redis endpoint and OTP namespace. The directories must exist; destination MDF/LDF paths cannot belong to another database. Both generated files and `.env` must have restrictive ACLs.
- The generated account policy remains private and retains the approved account removals, merge and retirement decisions, unresolved phone groups, phone corrections, ownership/reference fingerprints, capacity transfer and audit decisions, setting decisions, and approved inventory fingerprints. It is the reusable reviewed policy; each refresh still creates a fresh snapshot-bound approval. The runner compares current data to the reviewed policy and stops before reconciliation when accounts, references, capacity, or settings fall outside it. Do not put phone values or these policy files in Git, logs, public backups, or tickets.
- The migration Redis endpoint/database must differ from the application Redis endpoint/database, and its cache namespace must be a dedicated `AGB2B_REHEARSAL_*` name. The script only PINGs it. Account recovery invalidation deletes exact reviewed phone keys; it never flushes the database or keys outside that namespace.

## One-time initialization and execution

Run the one-time initialization from the approved checkout. It reads the existing private preview and approved manifest, verifies the approval against that exact preview through the canonical account-policy validator, checks the configured SQL Server and isolated Redis endpoint, and writes the reusable private policy files with restricted ACLs. It does not print policy contents or phone values.

```powershell
Set-Location D:\WebSites\TestProjects\agb2bbackend
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\deployment\refresh-and-migrate.ps1 -InitializePolicy
```

Initialization uses the existing local `.env`, approved preview/manifest, and Redis password files at the documented private paths. It refuses to overwrite an existing refresh policy. Keep all generated JSON and source approval files outside Git.

After initialization, run one command from Windows CMD (an elevated prompt):

```bat
D:\WebSites\TestProjects\agb2bbackend\deployment\refresh-and-migrate.cmd -Mode Refresh
```

The `.cmd` wrapper calls `powershell.exe -NoProfile -ExecutionPolicy Bypass -File` on the script beside it and returns its exit code. The script resolves its repository and `.env` paths after parameter binding, so it also works when started directly with `powershell.exe -File` (Windows PowerShell 5.1 leaves `$PSScriptRoot` empty while parameter defaults are evaluated). `-PrintResolvedPaths` prints the resolved paths and exits without doing anything else.

Console output is ASCII stage lines (`STAGE_START`, `STAGE_PASS`, `CHECKPOINT`, `PM2 stop <name>: ok`). PM2's process table is not printed on success; when a PM2 command fails, its last lines are printed as ASCII under `pm2:` together with the exit code.

### Backup header validation and diagnosis

Every backup the workflow relies on is checked with `RESTORE VERIFYONLY ... WITH CHECKSUM` and `RESTORE HEADERONLY`. For the source backup each of these must hold, and a failure prints `BACKUP_HEADER_CHECK_FAILED <check> expected=<...> actual=<...>` for each failed check:

| check | rule |
|---|---|
| `single_backup_set` | exactly one backup set in the file |
| `database_name` | `AGB2B` (or `AGB2B_COPY` for COPY backups) |
| `backup_type_full_database` | `BackupType = 1` |
| `server_name` | header `ServerName` (the instance's `@@SERVERNAME`) is the policy server, or the live `@@SERVERNAME` of a connection whose `SERVERPROPERTY('ServerName')` is the policy server (a renamed host keeps its old `@@SERVERNAME`) |
| `backup_set_guid_present` / `backup_set_guid` | non-empty, or the recorded GUID on Resume |
| `is_copy_only`, `has_backup_checksums` | both true |
| `binding_id_is_database_guid` | header `BindingID` equals the live database's `sys.database_recovery_status.database_guid` |
| `database_creation_date_to_second` | header `DatabaseCreationDate` equals `sys.databases.create_date` to the second (the header stores whole seconds, the catalog keeps milliseconds; the previous exact comparison rejected valid backups) |

To see exactly which comparison fails, without stopping, backing up, restoring or writing anything:

```bat
D:\WebSites\TestProjects\agb2bbackend\deployment\refresh-and-migrate.cmd -DiagnoseBackupHeader
D:\WebSites\TestProjects\agb2bbackend\deployment\refresh-and-migrate.cmd -DiagnoseBackupHeader -BackupFile "<path to .bak>"
```

Without `-BackupFile` it reads the newest `AGB2B_FINAL_*.bak` in the policy backup directory. It prints the server identity (`SERVERPROPERTY('ServerName')`, `@@SERVERNAME`, machine, version), the live database GUID and creation date, the relevant header columns, and `CHECK PASS|FAIL <check> expected=... actual=...` lines; exit 0 when all pass, 2 otherwise. It prints no credentials or student data.

`AGB2B_COPY` is a disposable test database; `AGB2B` is the authoritative production source. `Refresh` rebuilds `AGB2B_COPY` from scratch from a fresh backup of `AGB2B` every time; it never migrates an old copy incrementally. NAMA test data already in the COPY (assignments, attempts, admin sessions, test orders, pricing) and any earlier NAMA test activation never block a refresh; production status is never inferred from data. In order:

1. Refuses only if the explicit production cutover lock file is present (see below). `AG_NAMA_ENABLED` and `AG_MELLAT_ENABLED` are forced off for every process the script runs or starts, whatever `.env` says (`FLAGS_FORCED_OFF` is printed when it overrode them).
2. Checks the report queue, stops the two COPY APIs and every affected COPY worker, and checks the queue again.
3. If `AGB2B_COPY` exists it is replaced wholesale and its data is lost (`COPY_REPLACED_WITHOUT_ROLLBACK`). Add `-BackupExistingCopy` to first take a verified COPY_ONLY/CHECKSUM rollback backup `AGB2B_COPY_ROLLBACK_<timestamp>.bak`. If it does not exist, the fresh backup is restored as a new `AGB2B_COPY`.
4. A new unique COPY_ONLY/CHECKSUM backup of `AGB2B`, verified, then restored as `AGB2B_COPY` with explicit `MOVE` mappings. Existing physical files that do not belong to `AGB2B_COPY` stop the restore. `AGB2B` is only read and backed up.
5. The migration chain, each stage a durable checkpoint in `refresh-state.json`, with the generation fingerprint checked after each:
   - `copy_migrated`: `helper.db.rebuild_database --final-copy` (all existing final-copy schema and data stages);
   - `nama_schema`: `helper.db.nama_migration` (the eight staged NAMA steps; idempotent);
   - `conversion_preflight`: `helper.db.nama_conversion --preflight`, plan written to `C:\ProgramData\AGB2B\nama-conversion-plan-<workflow>.json`; any blocking issue stops the run;
   - `legacy_payments_planned`: counts, id ranges and a SHA-256 of this run's `payment` and `payment_log` rows (read only);
   - `pre_conversion_backup`: a verified COPY_ONLY/CHECKSUM backup `AGB2B_COPY_PRE_NAMA_<timestamp>.bak`;
   - `conversion_applied`: `--apply --confirm-verified-backup`;
   - `conversion_verified`: `--verify` (must print `NAMA_CONVERSION_VERIFIED`);
   - `legacy_payments_cleared`: exactly the planned `payment` and `payment_log` rows are deleted from `AGB2B_COPY` (see below);
   - `reports_verified`: `scripts\reorganize_reports.py --ensure` on `AG_REPORTS_DIR`;
   - `completion_gates`: `helper.db.refresh_nama --completion-gates` (conversion verified, NAMA off, Mellat off, commercial pricing unconfigured, no legacy payment rows left).
6. Only after every stage passes is the state marked `complete` and `FINAL_COPY_REFRESH_AND_MIGRATION_COMPLETE` printed.

The conversion keeps the accepted rules: remaining capacity is `max(remaining AG, remaining SCL)`; legacy students keep only their historical AG/SCL rights, are all first-cycle, receive no PSY entitlements and no signup grants; no historical assessment or report is regenerated; pricing stays unconfigured.

**Applications stay stopped by default** (`apis=left_stopped_pending_cutover_approval`). Add `-StartApplications` to start the two COPY APIs in legacy mode (NAMA off, Mellat off) after all verification passes. The report scheduler, NAMA activation, real payments and production API startup stay gated by the cutover approval.

Backups written per run: the verified source backup and the pre-conversion COPY backup required by the conversion safety contract (`--confirm-verified-backup`), plus the old-COPY rollback backup only with `-BackupExistingCopy`. They are kept for recovery; remove old ones manually once a later run is accepted.

### Legacy payment history

Every Refresh ends with empty `dbo.payment` and `dbo.payment_log` tables in `AGB2B_COPY`. No manual cleanup is needed. `AGB2B` keeps its rows: the step connects only to `AGB2B_COPY`. New-flow orders, attempts, verifications and allocations are never deleted. `helper.db.legacy_payment_cleanup` does the work in three parts:

1. **Plan**, before the pre-conversion backup. It is read only and writes `legacy-payment-plan-<workflow>.json` next to the state file, bound to this workflow and restore generation. It holds counts, ids and hashes, no payment data. Nothing is fixed in advance, so zero, more or fewer rows are all fine. It runs after the final-copy migrations because those may rewrite a merged account's `user_id` in these tables.
2. **Apply**, after `conversion_verified`, when all balances are final. The coordinator first verifies the pre-conversion backup file again. Then, in one transaction:
   - prove the server, `AGB2B_COPY` and the restore generation, and lock both payment tables;
   - stop unless the rows still equal the plan in every column, so every deleted row is also in the pre-conversion backup;
   - stop on a foreign key, trigger, view, procedure, replication, change data capture or versioning involving either table;
   - hash the protected tables, delete, and hash them again; any difference rolls everything back;
   - write a marker with the workflow id and plan hash to `schema_migrations`, then commit.
3. **Verify**: both tables are empty and the marker belongs to this workflow. The completion gates check the row count again.

**Protected, every column of every row:** `users`, `stu`, `student_package_access`, `product`, `discounts`, `using_discount`, and every table whose name starts with `capacity`, `nama_`, `purchase_` or `payment_` (except `payment_log`). A later table in those families is covered automatically. **Not compared:** all other tables, such as answers, scores, reports, `ins`, `sch`, `con`, `ocon`, settings and logs. The step has no statement that writes to them, and it stops if the payment tables have a trigger or foreign key that could. It can't see dynamic SQL or code in other databases.

**Locks:** `payment` and `payment_log` are locked completely, and the protected tables against writes, from the start of the transaction until it ends. This includes `users` and `stu`. The test APIs and COPY workers are already stopped. If another session holds a table for more than 15 seconds, the step fails and rolls back.

| Interrupted | State of the rows | `-Mode Resume` |
|---|---|---|
| before the plan checkpoint | untouched | plans again |
| between plan and deletion | untouched | continues; stops if the rows changed since the plan |
| during the deletion | rolled back by SQL Server | deletes the planned rows |
| after the commit, before the checkpoint | deleted | recognises its own marker, deletes nothing, verifies |
| after the checkpoint | deleted | verifies only |

A failure leaves the run incomplete and the APIs stopped. Fix the printed cause and use `-Mode Resume`. If the rows, plan or restore generation changed, start a new `Refresh`; never edit the plan or the marker.

**Getting the rows back:** they stay in `AGB2B`, in the run's source backup, and in its `AGB2B_COPY_PRE_NAMA_<timestamp>.bak`. To look at them, restore the pre-conversion backup under another database name, never over `AGB2B_COPY` or `AGB2B`: that would lose later capacity changes. These backups hold personal data; restrict access.

**Runs from before this step existed:** a completed one can still be resumed (verification only, `LEGACY_PAYMENTS_NOT_PART_OF_THIS_RUN`), locked, or have its snapshot removed; its payment rows stay until the next Refresh. An unfinished one that already took its pre-conversion backup is refused before anything stops: start a new `Refresh`.

### Reports folder

`--ensure` verifies `Reports/<phone>/ag/`, `scl/`, `psy/<PACKAGE>/` and the NAMA-03 `psy/<PACKAGE>/attempt-<n>/` folders. An organized tree is only verified (`REPORTS_RESULT verified_only`). If known historical PDFs still sit flat in a student folder, it plans the move and applies it through the existing locked, manifest-recorded mechanism, then verifies again (`REPORTS_RESULT reorganized`). Any conflict, unexpected folder or changed recorded move stops before anything moves (`REPORTS_RESULT needs_review`). It never regenerates, overwrites or deletes reports and makes no full copy; manifests stay in `<Reports>_reorganization`.

After an interruption, use the same command with `-Mode Resume`:

```bat
D:\WebSites\TestProjects\agb2bbackend\deployment\refresh-and-migrate.cmd -Mode Resume
```

Resume continues only the same interrupted refresh generation; it is never a substitute for a fresh Refresh. Completed checkpoints are skipped (the final-copy migrations and the conversion apply never run twice); the NAMA schema steps, conversion verification, legacy payment verification, Reports check and completion gates always run again. State files written before NAMA-09.0 lack the new fields and are not resumable: run a new Refresh.

Resume requires the protected state file and the exact database-generation fingerprint saved after restore. If a verified source backup was committed but RESTORE had not happened, it safely reuses that exact backup after confirming no later COPY restore exists. If RESTORE happened but generation capture was interrupted, it verifies the exact backup-set GUID and unique latest restore-history row before capturing the generation. Once captured, it refuses unexpected restore/generation changes and delegates to the durable markers/checkpoints in `helper.db.rebuild_database`; it does not restore again.

The central Python runner derives user/role, capacity, setting, and quiz inventories from the restored snapshot. It runs architecture and Live schema changes, reviewed capacity duplicate repair, preparation, current policy-bound account reconciliation, the independently marked INS/OCON and SCH grants, setting repair, product/purchase schema, restartable quiz backfill, durable final evidence, complete verification, and rollback-only purchase smoke. Already committed markers and fully verified quiz batches are skipped. Existing AG/SCL balances and audit records are checked and preserved; each eligible existing INS/OCON/SCH receives one additional unit of each registered PSY package (15 since `PSY_PARENTS`). Registration allocation remains governed by the existing application policy.

The two accepted duplicate-phone groups remain explicitly reported COPY compatibility exceptions. A successful run does not mean strict phone uniqueness or strict production identity readiness. Phone-based authentication remains fail-closed for ambiguous numbers. Mellat and the report scheduler are not activated.

## Failure and recovery

- On any migration, conversion, Reports, gate, generation, policy, verification, or smoke failure, both target APIs stay stopped and the state is never marked complete.
- A blocked conversion preflight or a Reports `needs_review` result needs review of the printed issues; fix the cause, then `-Mode Resume` (the same generation) or a new `Refresh`.
- The previous COPY is only recoverable if the run used `-BackupExistingCopy` (restore the recorded `rollback_backup_path` manually). A failed run is never repaired by hand: use `-Mode Resume` for the same generation, or a new `Refresh` to rebuild from scratch. Preserve the ProgramData state, private policy, current preview, and the newly created source backup. Do not issue an ad hoc restore or manually insert markers.
- If the database generation still matches, rerun with `-Mode Resume`. Each migration marker and quiz batch is independently durable. Partial committed grant markers are validated against the pre-grant baseline; only the missing grant migration is run.
- If generation or restore history differs, stop. The existing run is not resumable. Determine who/what restored COPY, then after authorization run a new `Refresh` from a newly generated source backup. Never restore into or write to `AGB2B`.
- If the APIs fail health checks after migration passes, the database remains verified and APIs stay in their observed PM2 state. Diagnose only the two named COPY API processes; do not start the scheduler or restart unrelated PM2 apps.
- The runner's SQL application lock and the PowerShell exclusive file lock protect cooperating runs, not privileged external restores. Windows operations must prohibit external restores to COPY during the workflow.

The final report shows dynamically derived current inventory through the Python stage output, final generation fingerprint, strict-phone compatibility status, and explicit completion marker. Secret values and phone numbers are never printed by the coordinator.

## Resuming a blocked NAMA conversion

A run that stopped at the conversion preflight keeps its migrated COPY (checkpoints `copy_migrated` and `nama_schema`). Do not run `Refresh` for it.

1. Read-only explanation of every blocking issue in the saved plan:

   ```bat
   deployment\refresh-and-migrate.cmd -DiagnoseConversion
   ```

   It reads AGB2B, the legacy tables kept inside AGB2B_COPY and the migrated tables, and prints counts per classification: `changed_in_source_after_copy` (production changed after the backup), `created_in_source_after_copy`, `reviewed_retirement_capacity_archived`, the legacy role, `copy_migration_mismatch` or `unexplained`. The ids go only to the private `nama-conversion-diagnosis-<workflow>.json` next to the state file.
2. If the only remaining blockers are production changes made after the backup, compare the conversion with the copied state instead of the live database. With the owner's approval, restore the run's own verified backup as a new read-only database. AGB2B and AGB2B_COPY are not touched, and an existing snapshot database or file is never replaced:

   ```bat
   deployment\refresh-and-migrate.cmd -RestoreSourceSnapshot
   ```

   It needs free disk space for one more full copy of AGB2B.
3. Continue the same run:

   ```bat
   deployment\refresh-and-migrate.cmd -Mode Resume
   ```

   or, after step 2:

   ```bat
   deployment\refresh-and-migrate.cmd -Mode Resume -ConversionSource AGB2B_SOURCE_SNAPSHOT
   ```

Resume re-verifies the saved source backup and the COPY restore generation. It does not restore, migrate, reconcile, grant or backfill quiz data again, and it never regenerates reports. It reruns the idempotent NAMA schema step and then continues from the conversion preflight. The conversion accepts the snapshot only when it is READ_ONLY and msdb shows that both it and AGB2B_COPY were restored from the run's verified AGB2B backup set. The source used by the preflight is part of the plan hash, so it cannot change between the preflight and the apply. Production changes made after the backup are not in the COPY, so the real cutover still needs a fresh backup with the production writers stopped.

**Snapshot from the start (recommended for rehearsals while production keeps writing):**

```bat
deployment\refresh-and-migrate.cmd -Mode Refresh -ConversionSource AGB2B_SOURCE_SNAPSHOT
```

After the NAMA schema step, the run restores its own verified AGB2B backup, the same backup set that `AGB2B_COPY` was restored from, as the new READ_ONLY `AGB2B_SOURCE_SNAPSHOT`. The conversion preflight, apply and verify then read only that snapshot.

On `-Mode Resume -ConversionSource AGB2B_SOURCE_SNAPSHOT`:
- The existing snapshot is re-proven and never restored again.
- A missing snapshot is restored only while the conversion is not yet applied.
- After the apply, a missing snapshot or one not proven to come from this run stops the run before anything is read.

The restore needs free disk space for one more full copy of AGB2B.

The snapshot is temporary. Remove it once the run is complete (or if you abandon the snapshot before the conversion is applied):

```bat
deployment\refresh-and-migrate.cmd -RemoveSourceSnapshot
```

It drops only `AGB2B_SOURCE_SNAPSHOT`, and only when the database is READ_ONLY and msdb proves it was restored from the saved run's verified AGB2B backup set. Any other database of that name is left alone. It refuses while an applied conversion is still unverified, because the verification reads the snapshot; finish the run with `-Mode Resume` first. It does nothing if the snapshot is absent. A new `Refresh` refuses to start while the snapshot exists, so it cannot outlive its run.

### Migration timing

Every child stage prints `STAGE_PASS child=<name> seconds=<n>`. The quiz stages print `STAGE_TIME <stage> seconds=<n> answers=<n> answers_per_s=<n>`. The full answer-level quiz verification runs once per run. Later checks in the same process reuse it only while a SHA-256 digest of every row of both quiz tables is unchanged (`QUIZ_VERIFY_REUSED`). SQL Server hashes each row's full contents, then each key range of row hashes, and Python combines the range hashes, so any changed, added or removed row forces a new full verification. The digest is taken before and after the verification, and a result is kept only if both match. A table the digest cannot fully cover is never reused. The legacy quiz scan is reused the same way (`QUIZ_PLAN_REUSED`). `--apply` performs all `--dry-run` checks before writing, so the separate dry-run pass is gone. `AG_QUIZ_BATCH_SIZE` (1–500, default 500) sets the number of attempts per backfill and verification statement.

## Production cutover lock

Once the cutover is approved and before `AGB2B_COPY` takes production NAMA writes, run once:

```bat
D:\WebSites\TestProjects\agb2bbackend\deployment\refresh-and-migrate.cmd -LockAfterCutover
```

This is an optional safeguard. It requires a completed refresh and writes the ACL-restricted `C:\ProgramData\AGB2B\production-cutover.lock`. From then on `Refresh` and `Resume` refuse before stopping anything or taking any backup. The lock file is the only thing that marks the COPY as production. There is no unlock switch; removing the lock is a deliberate manual decision.
