# Database Schema Workflow

`db_creator.py` defines the target schema for a new, empty database. Runtime
SQLAlchemy models map to that schema; they do not create or migrate tables.

Do not use the historical `AGB2B_COPY` as a rehearsal target. Provision a new,
disposable SQL Server database from a verified legacy backup as described
below. The older `copy_agb2b.py` and `copy_db.sql` workflows are outside this
procedure; `copy_db.sql` contains destructive replacement SQL. Do not use
`--migrate-password-hash` or `--drop-legacy-old-tables` for a normal upgrade.

The student education migration assigns students with Persian birth year
`1390` or earlier to the second period, and later birth years to the first
period. Set `AG_STUDENT_SECOND_PERIOD_MAX_BIRTH_YEAR` before migration when the
school-year boundary differs. Existing `education_field` values remain NULL
because birth year does not identify a student's رشته.

## Reproducible legacy rebuild

The guarded runner accepts only the explicitly named rehearsal database
`AGB2B_REHEARSAL_COPY` and checks that `AG_DB_DATABASE` and the connected SQL
Server instance match. Never point it at `AGB2B` or `AGB2B_COPY`.

```text
set AG_DB_DATABASE=AGB2B_REHEARSAL_COPY
python helper/db/rebuild_database.py --dry-run --legacy-rehearsal-compatibility --target-database AGB2B_REHEARSAL_COPY --expected-server "ACTUAL_SERVER_NAME"
```

Review the printed duplicate inventory and `QUIZ_PLAN` counts. Dry-run performs
source inspection and Architecture dry-run checks only; it does not claim that
later schema stages already exist. For apply, pass those exact reviewed counts
and explicitly confirm offline writers and a verified backup:

This supplied legacy dataset requires the explicit rehearsal exception flag
shown above and below. Without it, strict uniqueness verification rejects the
known duplicate phone and setting groups. The flag accepts only the exact
reviewed inventory; changed or unknown groups stop before the quiz scan.

```text
python helper/db/rebuild_database.py --apply --legacy-rehearsal-compatibility --target-database AGB2B_REHEARSAL_COPY --expected-server "ACTUAL_SERVER_NAME" --confirm-offline-and-verified-backup --expected-attempts N --expected-answers N --expected-skipped N --expected-duplicates N
```

The runner applies Architecture, Live grants, reviewed capacity duplicate
repair, canonical empty `dbo.product` creation, purchase schema and the batched quiz backfill. Product DDL is taken from `db_creator.py`; when the table is absent it is created empty in a transaction with its own migration marker. An existing product table is preserved and must match the canonical schema. No product rows are invented and historical payment rows are untouched. Each stage stops the
sequence on failure. Durable markers and final row, reference and balance
checks are verified. A partial failed run is not automatically replayed;
inspect markers, committed quiz batches and the independent rehearsal backup
before recovery.

Architecture preflight checks nullable legacy credentials before writes. A
NULL `users.phone` or `users.password` is recoverable only when a nonempty
value within the canonical width exists in that user's legacy role mirror,
and the mirrors do not disagree; the migration copies that value and then
enforces `NOT NULL`. An unrecoverable or conflicting NULL stops for manual
review without inventing credentials. If `setting.package_name` already
exists, any NULL or blank value stops for review; the migration only assigns
`AG` when adding that package column to an older schema that did not have it.
It then enforces `NOT NULL`. Duplicate phone keys are never deleted or
rewritten. Strict uniqueness is the default. The guarded rehearsal can opt into
`--legacy-rehearsal-compatibility` only when the exact reviewed phone account
groups and setting duplicate pair match the supplied inventory. Unknown or
changed groups stop before the quiz scan. The 34 accounts in those phone groups
retain their IDs, phone values, credentials, roles, entitlements and references;
the absent phone unique index is reported as a legacy schema exception. Such a
run reports `REHEARSAL_PASS_WITH_LEGACY_EXCEPTIONS` and is not production-ready.

The approved duplicate account groups are `6162/6163`, `9247/11695`,
`9241/11468`, `12626/12628`, `6453/6456`, `6739/6740`, `8719/8720`,
`11983/11984`, `5472/5473`, `12553/12554`, `11561/11589`,
`3896/3897/3898/3899`, `5901/11926`, `3393/3425`, `4840/5013`, and
`1684/1685`. The setting duplicate key is `(4768, AG, 3)`, IDs `1072/1073`.

For setting `(4768, AG, 3)`, runtime checks require IDs 1072 and 1073 and equal
description, voice and editor_id values. The repair inspects incoming foreign
keys, likely `setting_id` references, SQL dependencies and triggers; any possible
dependency or changed content stops the transaction. If checks pass, it retains
1072, deletes only 1073, adds the unique setting index and records an idempotent
marker in the same transaction. The original two-row and retained-row evidence
is stored only as private SHA-256 digests and row counts. No setting payload is
copied into the evidence table.

The legacy evidence also stores digests of the complete phone mapping and of
all users' IDs, phone values, roles and credential values. Completed
reruns recompute these digests and the full setting inventory. Capacity balances
remain independently covered by capacity evidence. The verifier distinguishes
the rehearsal result from strict production-ready verification; do not treat
the compatibility result as full schema parity.

Live migration markers remain stable in `dbo.schema_migrations`; the purchaser
grants for `ins`/`ocon` and `sch` have separate markers so reruns cannot grant
the same initial capacity twice. The reviewed repair and purchase schema each
use their own transactional marker; no markers are cleared by the runner. The
repair script accepts only the previously audited duplicate mapping and
`preserve_sum` policy. It verifies exact row identities, balances, references,
logs, constraints and absence of unexpected duplicate groups before removing
the known extra rows. Any changed or new duplicate group stops for manual
review. Unknown duplicate records are never deleted automatically. The
purchase migration independently refuses remaining duplicate package keys.

Grant verification compares the capacity audit inventory before and after the
grant migrations and requires exactly one new `change=1` row per granted PSY
package. It does not require historical audit entries for legacy AG/SCL,
pre-existing PSY packages, or structural zero-capacity rows. The reviewed AG/SCL repair preserves the
pre-migration aggregate balances, including `preserve_sum`. Before completion,
the runner stores row counts and SHA-256 digests for capacity parents, package
balances, all capacity audit records, and the per-role PSY grant inventories in the workflow-only
`dbo.rebuild_capacity_evidence` table. It stores no user identifiers or row
payloads there. A completed rerun recomputes and compares those digests, so
added grants, balance changes, missing rows, and audit changes stop
verification without relying on migration timestamps.

`migrate_quiz_answers.py` is additive, batched and repeatable. It checks the
source inventory and timestamps before writes, rejects conflicting duplicate
snapshots and existing target differences, inserts in bounded transactions,
and verifies final counts and references. It keeps `quiz_answer` and history
in place and only permits the explicitly named rehearsal database.

## Fresh empty database

Run `python helper/db/db_creator.py` only for an empty database. It creates
legacy payment and payment log tables, product and quiz label tables, and then
the purchase tables with their indexes, constraints and immutable-order
triggers from the same SQL source used by the rebuild workflow. It creates
missing tables only; it is not an upgrade tool for partially populated
databases. Future schema changes should update this target schema and add an
idempotent step to `live_migration.py`.

`migration.py` is a historical rebuild script that drops current tables and
depends on `*_old` tables. Direct execution is disabled. `last_schema.py` is
not present in this repository.

## Fresh SQL Server rehearsal

1. Restore a verified legacy backup to a **new** database named
   `AGB2B_REHEARSAL_COPY`, using distinct data and log paths. Do not use
   `WITH REPLACE` against `AGB2B` or `AGB2B_COPY`. Keep writers stopped and
   `AG_MELLAT_ENABLED=false`.
2. Set `AG_DB_DATABASE=AGB2B_REHEARSAL_COPY` and approved connection variables.
   Confirm the SQL Server name and `DB_NAME()` in SSMS, then run the dry-run
   command above. Review duplicate groups and dynamic quiz counts.
3. If the duplicate inventory is the exact reviewed mapping, review the repair
   preview and `preserve_sum` balance outcome. Any unexpected group, reference
   or history stops the run and requires a separately reviewed repair plan.
4. Take and verify an independent rehearsal backup. Run the apply command with
   reviewed dynamic counts. Verify markers, quiz source-to-target counts,
   capacity aggregates, one capacity row per user/package, and purchase
   indexes, constraints and triggers.
5. Run `python helper/db/sqlserver_purchase_smoke.py --expected-server "ACTUAL_SERVER_NAME"` on that target. It uses
   mock payment evidence, covers `ins`, `sch` and `ocon`, and rolls its
   transaction back. Then run the orchestrator with `--verify`, the same target
   and server arguments. Capture SQL Server version, outputs and schema
   inventory in the rehearsal record.

Dynamic SQL identifiers in active migration scripts are selected by code or
read from SQL Server metadata and quoted before use. Runtime requests use
SQLAlchemy expressions with bound values. The legacy `migration.py` remains
for reference only.

## Independent Windows SQL Server rehearsal commands

The commands below are the approved sequence for a separately managed Windows
rehearsal host. Replace the angle-bracketed paths, logical file names, server
name, and the four count values with values recorded from that host. Do not
run `RESTORE ... WITH REPLACE`. The database name must not already exist. Keep
the SQL Server isolated from application writers throughout the rehearsal.

In SSMS, first inspect the backup's logical files, then restore to a new name
and new file paths. Use the actual logical names returned by `FILELISTONLY`:

```sql
RESTORE FILELISTONLY FROM DISK = N'<verified-backup-path>\\AGB2B_legacy.bak';
GO

IF DB_ID(N'AGB2B_REHEARSAL_COPY') IS NOT NULL
    THROW 51000, 'AGB2B_REHEARSAL_COPY already exists; stop and inspect it. Never overwrite it.', 1;
RESTORE DATABASE [AGB2B_REHEARSAL_COPY]
FROM DISK = N'<verified-backup-path>\\AGB2B_legacy.bak'
WITH
    MOVE N'<logical-data-name-from-FILELISTONLY>' TO N'<new-data-path>\\AGB2B_REHEARSAL_COPY.mdf',
    MOVE N'<logical-log-name-from-FILELISTONLY>' TO N'<new-log-path>\\AGB2B_REHEARSAL_COPY_log.ldf',
    RECOVERY, STATS = 5;
GO
SELECT CONVERT(nvarchar(128), SERVERPROPERTY('ServerName')) AS server_name,
       DB_NAME() AS current_database;
GO
```

Open a query window connected to `AGB2B_REHEARSAL_COPY` and run the final
`SELECT` again. Confirm the instance name exactly matches the value used below.
From Windows CMD, activate the repository's tested virtual environment and set
the rehearsal-only connection variables. Use the approved account interactively
so credentials are not embedded in commands or saved to the branch:

```bat
cd /d C:\work\agb2bbackend
call .venv\Scripts\activate.bat
set "AG_DB_DATABASE=AGB2B_REHEARSAL_COPY"
set "AG_DB_SERVER=<exact-server-name-from-SSMS>"
set "AG_DB_DRIVER=ODBC Driver 17 for SQL Server"
set "AG_DB_TRUST_CERT=yes"
set /p AG_DB_UID=SQL Server login:
set /p AG_DB_PWD=SQL Server password:
set "AG_MELLAT_ENABLED=false"
python helper\db\rebuild_database.py --dry-run --legacy-rehearsal-compatibility --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%"
```

Review the dry-run duplicate inventory and dynamically printed quiz counts.
Stop if any duplicate group differs from the reviewed mapping or the schema
preflight reports a changed row, balance, role, timestamp, or audit reference.
After confirming no writers, verify the independent backup, and record those
four printed counts, run:

```bat
python helper\db\rebuild_database.py --apply --legacy-rehearsal-compatibility --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%" --confirm-offline-and-verified-backup --expected-attempts <N> --expected-answers <N> --expected-skipped <N> --expected-duplicates <N>
python helper\db\rebuild_database.py --verify --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%"
python helper\db\sqlserver_purchase_smoke.py --expected-server "%AG_DB_SERVER%"
```

The purchase smoke uses mock payment evidence and rolls its transaction back.
Capture the server/version query, all command output, marker inventory, and
schema inventory in the rehearsal record. A durable `rehearsal_rebuild_started`
marker is committed before the first migration. If any stage fails after that
marker, do not rerun apply or delete markers; stop application writers, inspect
the failure and committed quiz batches, and restore the original verified
backup to a new disposable target before another rehearsal. A completed rerun
is verification-only and makes no schema or capacity writes.

The final verifier compares every table and column produced by
`db_creator.py` against the migrated database, including SQL type, length,
nullability, and column set. Purchase columns are checked against the canonical
purchase migration; its named foreign keys and ordered key columns, unique
constraints, check definitions, capacity indexes, and trigger ownership/status
are checked separately. The documented legacy exceptions are retained
`dbo.quiz_answer`, optional `dbo.capacity_old`, the workflow table
`dbo.schema_migrations`, `dbo.rebuild_capacity_evidence`,
`dbo.rebuild_legacy_evidence`, and pre-existing
archived tables whose names end in `_old`. Unknown additional tables or columns
fail verification. A fresh empty
database is created from the same `db_creator.py` and purchase DDL, so this
manifest comparison checks the migrated target against that canonical fresh
schema without modifying either database.

The final rehearsal output must be
`REHEARSAL_PASS_WITH_LEGACY_EXCEPTIONS`, with the explicitly reported missing
`users.phone` unique index and exact retained duplicate phone inventory. This
is a successful isolated rehearsal only. Production readiness remains blocked
until owners resolve duplicate account identities through reviewed ownership
processes and confirm the resulting authentication policy. No account merge or
deletion is part of this migration.

Phone lookup audit: password sign-in and password-reset identity lookup use
`get_user_auth_by_phone`; OTP send and OTP verification use
`get_user_identity_by_phone` / `get_user_auth_by_phone`; registration checks
`user_phone_exists` and refuses an occupied phone. The identity helpers now
raise on multiple matches, causing sign-in, reset and OTP paths to fail closed
through service error handling. Any other phone-based administrative lookup
should use a stable user ID. Do not select one duplicate account arbitrarily.
Before production, move recovery flows to an unambiguous account identifier,
resolve phone ownership with account holders, and only then enforce the unique
phone index.

## Report template CI assets

Required report DOCX templates are ignored by Git (`*.docx`) and this repository
has no CI provisioning step or authorized asset registry. The original
templates exist in the local private `report_templates` directory; they are the
source used by local rendering checks and Report 1 embeds 360 by 1050 media.
The supplied rebuild ZIP does not contain report assets. CI therefore cannot
reproduce the template-dependent tests from a clean checkout today. A repository
owner must identify and authorize a private artifact source and configure a
versioned, checksum-verified CI provisioning step. Do not fabricate templates,
skip these tests, or commit private assets as part of this migration change.
