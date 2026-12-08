# Fresh production snapshot migration into AGB2B_COPY

## Scope and release gate

This document prepares a later migration of a **newly restored production snapshot** into `AGB2B_COPY`. Production `AGB2B` is a backup source only and must never be a migration write target. The successful `AGB2B_REHEARSAL_COPY` rehearsal and its completed backup are retained unchanged.

`helper.db.final_copy_migration` currently implements a read-only preflight, deterministic inventory, and blank preview-bound approval template only. It has no apply, repair, DDL, Redis, or child-process path. Do not invent an apply command or repoint the rehearsal runner. A future write workflow needs a separate review of target authorization, actual server identity, new inventory, approval format, transaction recovery, and regression coverage before implementation.

## Existing connection and process surface reviewed

- Direct `pyodbc` connection entrypoints include `architecture_migration.py`, `live_migration.py`, `migrate_quiz_answers.py`, `account_reconciliation.py`, `rebuild_database.py`, `db_creator.py`, `migration.py` (legacy), `copy_agb2b.py`, and `sqlserver_purchase_smoke.py`.
- `rebuild_database.py` starts child Python processes for migration stages. Its current child guard is deliberately limited to `AGB2B_REHEARSAL_COPY`; any future final-copy runner must pass and revalidate the explicit target/server in each child before the child reads data.
- `copy_agb2b.py` is a restore/copy tool, not a final migration executor. It uses `AG_DB_SOURCE_DATABASE` and `AG_DB_COPY_DATABASE`, allows a replacement option, and connects to `master`; do not use its replacement path for this preparation or for restoring over the existing copy without the separate preservation/restore approval below.
- Runtime ORM access is through `helper/db/sqlalchemy/engine.py` and `session.py`; payment/rebuild smoke code can use those sessions. The new preflight does not create an ORM engine or session.
- Runtime Redis access is in `helper/redis_helper.py`, OTP cache/gateway modules, and optional health checks. `account_reconciliation.py` has a special rehearsal-only isolated Redis invalidation path. The new preflight does not import or connect to Redis and must never clear cache state.
- `helper/office/word_helper.py` launches LibreOffice for document conversion; that is an unrelated runtime subprocess and is not called by any migration or by this preflight.
- The preflight imports only read/verification helpers from the quiz and rebuild modules. It opens one explicitly configured `pyodbc` connection, checks server/database identity, uses snapshot isolation, performs SELECTs, rolls back, and closes. It launches no subprocess and starts no SQLAlchemy session.

The preflight requires an explicitly configured server/database, a dedicated read-only SQL login, Mellat disabled, and snapshot isolation already enabled. It rechecks the physical server and database before querying application data. It emits keyed HMACs rather than phone numbers or credentials. Keep the fingerprint key private and stable for the duration of one inventory/approval cycle. The inventory and manifest are created as new files exclusively (mode `0600` on POSIX); on Windows, provision and verify a directory ACL limited to authorized operators before running it. Move artifacts only through an approved protected channel.

Example invocation from Windows CMD after the fresh restore and operator review of the database identity:

```cmd
cd /d C:\work\agb2bbackend
if not exist C:\migration-private mkdir C:\migration-private
set AG_DB_SERVER=<approved-copy-instance-name>
set AG_DB_DATABASE=AGB2B_COPY
set AG_DB_UID=<dedicated-read-only-login>
set AG_MELLAT_ENABLED=false
set RUN_ID=<unique-UTC-run-id>
rem Inject AG_DB_PWD and AG_FINAL_COPY_FINGERPRINT_KEY from the protected secret store without echoing or placing values in command history.
python -u -m helper.db.final_copy_migration --preflight --target-database AGB2B_COPY --expected-server "%AG_DB_SERVER%" --output C:\migration-private\final-copy-inventory-%RUN_ID%.json --approval-template-output C:\migration-private\final-copy-approval-template-%RUN_ID%.json
```

Use a private directory with access restricted to the migration operators. Never put credentials or the fingerprint key in command history, a checked-in file, a ticket, CI log, or the inventory. The example uses placeholders; values must come from the approved secret store. The preflight does not set snapshot isolation or otherwise alter the database.

### Inventory contents

The inventory is generated from the current `AGB2B_COPY` snapshot, without December rehearsal row counts or account maps. It records:

- User count, role distribution, missing credentials/phones, duplicate-phone user IDs and keyed phone fingerprints. Duplicate groups use SQL Server `GROUP BY`/equality semantics, matching the database collation and unique-index behavior. Raw phone and password values are not output.
- Profile ownership for `ins`, `sch`, `ocon`, `con`, and `stu`; conventional/FK integer references and possible JSON references.
- Capacity parent/package/audit row counts and keyed row digests, duplicate parents/packages, counters, and package balances.
- Setting keys, duplicates, full-row keyed digest, columns, conventional and foreign-key references named `setting_id`, triggers, SQL expression dependencies, and possible JSON `setting_id` references. Unsupported dependency-column types are explicitly reported as blockers. It tolerates a legacy schema without `package_name` by projecting a null package name and grouping by physical key columns.
- Presence and exact names of existing migration markers.
- Source quiz attempt/answer planning, duplicate excess, skipped answers, target counts, and full source/target integrity result when destination rows already exist.
- Product and payment table presence, physical column catalog digest, product verifier result, purchase columns/constraints/defaults/indexes/triggers, and current product/payment row counts.

The inventory is evidence for review, not a plan to mutate. Finding IDs are stable hashes. Approval records are bound to the exact whole-preview digest and every inventory section digest. The template starts as `NOT_APPROVED`; it does not contain decisions. A reviewer must independently decide every flagged phone, capacity, and setting group. Rehearsal decisions may be documented as comparison evidence only; they are never imported or applied automatically.

## Entitlement policy for a separately reviewed apply design

- A newly registered `ins`, `sch`, or `ocon` receives one unit for all supported packages: `AG`, `SCL`, and each of the 14 PSY packages.
- An existing eligible `ins`, `sch`, or `ocon` receives exactly one additional unit for each of the 14 PSY packages. Existing AG/SCL capacity is not granted again. `used` is preserved, and `total_allowed` must equal `allowed + used` after the approved increment.
- Each newly applied grant needs a unique durable marker, one auditable log per purchaser/package, deterministic pre/post balance evidence, and a transaction boundary. A completed rerun must prove there were no additional grants or balance changes. Existing account eligibility and package inventories must be freshly derived; do not use rehearsal counts.
- Duplicate package rows, missing parents, invalid counters, unexpected entitlement drift, or incomplete audit evidence must stop for review. No automatic summing, deletion, or capacity transfer is allowed.

The current `helper/db/live_migration.py` is still rehearsal-scoped and retains its historic ins/ocon grant implementation. Do not broaden its target guard as part of this preparation. The final-copy implementation must satisfy the accepted all-three-role entitlement rule independently.

## Identity, duplicates, and production readiness

No unresolved account may be silently merged, removed, or assigned another account's phone. The existing fail-closed phone authentication behavior must remain. The rehearsal identified unresolved phone groups `9241 / 11468` and `5901 / 11926`; they are historical comparison context only and must be rediscovered on the fresh snapshot. Preserve all accounts and references until the owner reviews identity evidence and approves exact actions. Strict completion requires all duplicate identities to be resolved, phone uniqueness verified across the complete account inventory, and the production uniqueness constraint/index validated. Any unknown duplicate group is a blocker.

The current preflight always reports `production_ready=false` because final-copy apply and independent completion verification are not implemented. It also reports duplicate, null, and empty phone blockers. It cannot confer production readiness or resolve identity by itself.

## Remaining rehearsal assumptions to replace only in a separately reviewed final workflow

The existing rehearsal path deliberately contains exact target `AGB2B_REHEARSAL_COPY`, reviewed phone/account mappings, account retirement and phone replacement actions, capacity duplicate groups, setting pair `1072/1073`, migration marker names, fixed historical table exceptions, and the former quiz counts. Those remain necessary safeguards for the accepted rehearsal and must not be deleted or generalized. The new preflight does not reuse those decisions or counts. Any final-copy write workflow must generate a new preview from the newly restored snapshot and obtain new approval.

## Windows CMD and SSMS operator sequence

These are the proposed independent operator steps. The commands below are not executed by this source-only change.

### 1. Preserve both database states

From SSMS, connect to the approved production instance and verify the identity before starting the backup:

```sql
SELECT CONVERT(nvarchar(128), SERVERPROPERTY('ServerName')) AS server_name,
       DB_NAME() AS current_database,
       (SELECT name FROM sys.databases WHERE name = N'AGB2B') AS production_database;
```

Then take a uniquely named fresh COPY_ONLY backup and verify it:

```sql
BACKUP DATABASE [AGB2B]
TO DISK = N'<unique protected backup path>\AGB2B_FINAL_COPY_<UTC timestamp>.bak'
WITH COPY_ONLY, CHECKSUM, STATS = 5;
RESTORE VERIFYONLY
FROM DISK = N'<same unique protected backup path>\AGB2B_FINAL_COPY_<UTC timestamp>.bak'
WITH CHECKSUM;
```

Before replacing the copy, back up and verify the current `AGB2B_COPY` as a preservation artifact using a separate unique file name. Retain the artifact under restricted access and record its checksum. Never use `WITH INIT` or `WITH REPLACE` for either preservation backup.

On the destination instance, select `master` and run the preservation pair before the restore change:

```sql
USE [master];
BACKUP DATABASE [AGB2B_COPY]
TO DISK = N'<unique protected backup path>\AGB2B_COPY_PRESERVED_<UTC timestamp>.bak'
WITH COPY_ONLY, CHECKSUM, STATS = 5;
RESTORE VERIFYONLY
FROM DISK = N'<same unique protected backup path>\AGB2B_COPY_PRESERVED_<UTC timestamp>.bak'
WITH CHECKSUM;
```

### 2. Inspect restore logical files and make isolated physical paths

In SSMS, inspect the fresh source backup:

```sql
RESTORE FILELISTONLY
FROM DISK = N'<protected path>\AGB2B_FINAL_COPY_<UTC timestamp>.bak';
```

Record every logical data/log file name and allocate a new, non-overlapping physical path for every file on the destination server. Keep the existing copy intact until its preservation backup has passed `RESTORE VERIFYONLY WITH CHECKSUM` and the change owner approves the copy replacement.

On the destination instance, rename the preserved database to an approved archive name only after application connections are stopped and the DBA confirms the backup. Do not drop it. Then restore without `REPLACE`:

```sql
USE [master];
ALTER DATABASE [AGB2B_COPY] SET SINGLE_USER WITH ROLLBACK IMMEDIATE;
ALTER DATABASE [AGB2B_COPY] MODIFY NAME = [AGB2B_COPY_PRESERVED_<UTC timestamp>];
ALTER DATABASE [AGB2B_COPY_PRESERVED_<UTC timestamp>] SET MULTI_USER;

RESTORE DATABASE [AGB2B_COPY]
FROM DISK = N'<protected path>\AGB2B_FINAL_COPY_<UTC timestamp>.bak'
WITH CHECKSUM,
     MOVE N'<logical data name>' TO N'<new isolated data path>\AGB2B_COPY.mdf',
     MOVE N'<logical log name>' TO N'<new isolated log path>\AGB2B_COPY_log.ldf',
     RECOVERY, STATS = 5;
RESTORE VERIFYONLY
FROM DISK = N'<protected path>\AGB2B_FINAL_COPY_<UTC timestamp>.bak'
WITH CHECKSUM;
DBCC CHECKDB ([AGB2B_COPY]) WITH NO_INFOMSGS;
```

Use one `MOVE` for each row returned by `RESTORE FILELISTONLY`, including secondary data files. Verify paths do not overlap production or the archived copy. The `ALTER DATABASE` statements are DBA restore preparation, not migration steps; perform them only under the separately approved restore change.

### 3. Verify restored target identity and run the next read-only phase

In SSMS, connect to the intended destination instance, select `AGB2B_COPY`, and verify:

```sql
SELECT CONVERT(nvarchar(128), SERVERPROPERTY('ServerName')) AS server_name,
       DB_NAME() AS database_name,
       CONVERT(nvarchar(10), DATABASEPROPERTYEX(DB_NAME(), 'IsSnapshotIsolationOn')) AS snapshot_isolation;
```

Use a dedicated login that is not `sysadmin`, `securityadmin`, `db_owner`, `db_datawriter`, `db_ddladmin`, or `db_securityadmin`, and that has no database `CONTROL`, `ALTER`, `ALTER ANY SCHEMA`, or `CREATE TABLE` permission and no object-level `INSERT`, `UPDATE`, `DELETE`, `ALTER`, or `CONTROL` permission on user tables or views. The command checks these effective permission results before scanning application data. If snapshot isolation is not already enabled, stop and obtain separate DBA approval; this preflight does not enable it. In CMD, inject the server, read-only login, password, and private fingerprint key from protected configuration, then run:

```cmd
cd /d C:\work\agb2bbackend
if not exist C:\migration-private mkdir C:\migration-private
set AG_DB_SERVER=<verified-server-name>
set AG_DB_DATABASE=AGB2B_COPY
set AG_DB_UID=<read-only-login>
set AG_MELLAT_ENABLED=false
set RUN_ID=<unique-UTC-run-id>
rem Inject AG_DB_PWD and AG_FINAL_COPY_FINGERPRINT_KEY from the protected secret store without echoing or placing values in command history.
python -u -m helper.db.final_copy_migration --preflight --target-database AGB2B_COPY --expected-server "%AG_DB_SERVER%" --output C:\migration-private\final-copy-inventory-%RUN_ID%.json --approval-template-output C:\migration-private\final-copy-approval-template-%RUN_ID%.json
```

The command is read-only and creates no SQL Server, Redis, subprocess, or migration-marker writes. Review inventory and approval template offline. **There is no final-copy apply/finalize command yet.** Only a separately reviewed implementation and a newly approved, preview-bound manifest can authorize later work.

### 4. Future migration, verification, and rollback gate

No write command is provided in this preparation. Before a final-copy apply is authorized, the independent implementation review must cover a fresh target and approval digest, explicit target/server identity on every connection and child process, all migration stage ordering, idempotency, interruption recovery, quiz data verification, grants and durable audit evidence, product/payment schema, completion marker, and fail-closed phone identity resolution. The write executor must reject both `AGB2B` and `AGB2B_REHEARSAL_COPY` unconditionally.

After any future approved apply, verify using an independent guarded connection and a fresh inventory; compare exact marker inventory, grant logs and balances, account/phone uniqueness, settings, full quiz attempt/answer integrity, purchase schema and smoke results before declaring completion. For a failed or uncertain stage, stop and preserve logs/evidence; do not rerun blindly. Inspect transaction state and committed markers read-only. Recovery must use a verified fresh source backup restored to a new isolated recovery database path/name, never production. Restore the preserved `AGB2B_COPY` archive only under a separately approved rollback change after all consumers are stopped. Keep both backups and the preserved copy until the owner accepts the final outcome.

## DOCX CI asset provisioning blocker

The CI DOCX failures are caused by private report templates/assets absent from the source checkout. Do not fabricate templates, weaken or skip asset-dependent tests, or commit private assets without authorization. Proposed reproducible provisioning:

1. Store the approved templates in a restricted private artifact/package store with an immutable version and an owner-approved SHA256 manifest.
2. Grant the CI workflow narrowly scoped, short-lived access (prefer GitHub OIDC/federated credentials) to download that immutable artifact into the ignored `report_templates` directory before the test step.
3. Verify every expected relative path and SHA256 against the versioned manifest before tests; fail closed on missing, extra, or mismatched assets.
4. Do not print templates, credentials, or signed download URLs in logs. Keep the source repository and public workflow logs free of the private files.
5. Add a separate security/ownership review before enabling CI access. Until then, report asset-dependent CI status separately; do not bypass CI.
