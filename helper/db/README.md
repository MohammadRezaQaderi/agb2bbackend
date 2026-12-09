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
later schema stages already exist. The first write is a separate schema and
capacity preparation stage that stops before PSY grants. Create a private
account preview and exact approval checklist, review them with the account
owner, execute the approved account reconciliation, and only then continue the
grants and remaining migration. `--apply` is rejected until those stages finish.

This supplied legacy dataset requires the explicit rehearsal exception flag
shown above and below. Without it, strict uniqueness verification rejects the
known duplicate phone and setting groups. The flag accepts only the exact
reviewed inventory; changed or unknown groups stop before the quiz scan.

```text
python helper/db/rebuild_database.py --prepare-account-reconciliation --legacy-rehearsal-compatibility --target-database AGB2B_REHEARSAL_COPY --expected-server "ACTUAL_SERVER_NAME" --confirm-offline-and-verified-backup
```

Preparation applies Architecture, Live schema migrations and the reviewed
capacity duplicate repair. Account reconciliation transfers approved
ownership, explicitly handles profile/settings/capacity collisions, corrects
the two operator-supplied phone values, and removes exactly 14 approved
accounts. It preserves the two unresolved duplicate phone groups and historical
capacity audit actors. PSY grants run only after this marker is verified.
`dbo.product` is created empty from `db_creator.py` when absent; historical
product and payment rows are not invented or rewritten. Purchase schema and
schema parity are checked before the expensive quiz count/backfill. A partial
failed run is not automatically replayed; inspect markers, committed quiz
batches and the independent backup, then restore to a new disposable target.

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
were part of the original reviewed inventory. Only the two explicitly protected
duplicate groups (four accounts) remain unchanged in the completed rehearsal;
the other reviewed accounts are reconciled under the private approval manifest.
The absent phone unique index is reported as a legacy schema exception. Such a
run reports `REHEARSAL_PASS_WITH_LEGACY_EXCEPTIONS` and is not production-ready.

The reviewed account plan removes 14 accounts. Nine same-role merges are
`6740->6739`, `11695->9247`, `6162->6163`, `12628->12626`, `6453->6456`,
`8719->8720`, `3425->3393`, `5013->4840`, and proposed `5473->5472`. The last
proposal requires explicit owner approval because profile names differ. Five
accounts have separate retirement decisions: archive school profile and
settings for 11589 while preserving institute 11561 unchanged; retire 3897,
3898, 3899, and 1685 only if each is still profile-less `ocon`, has no
unexpected references, and has no capacity parent, packages, or audit rows. These four
are not merged into 3896 or 1684. Any unreviewed capacity difference blocks
apply; no entitlement is transferred or silently discarded. The reviewed capacity
inventory permits only school parent 2341 and 16 packages: unused AG=1 and SCL=1
allowances plus structural-zero PSY packages `22717=PSY_ANX`,
`22718=PSY_COPING_STRATEGIES`, `22719=PSY_DEP`, `22720=PSY_EQ_IQ`,
`22721=PSY_GARDNER`, `22722=PSY_INTERNET`, `22723=PSY_MBTI`,
`22724=PSY_MOTIVATION`, `22725=PSY_NEEDS`, `22726=PSY_NEO`,
`22727=PSY_OCD`, `22728=PSY_SCL90`, `22729=PSY_SOCIAL`, and
`22730=PSY_STUDY_SKILLS`. Every school
capacity package and its parent requires explicit preview-bound `archive_remove`
approval. Retirement archives preserve the complete capacity rows; capacity
audit history remains untouched.
Protected unresolved groups are
`9241/11468` and `5901/11926`; both accounts and relationships remain. The
approved institute transfer counts are 3 students, 1 consultant, and 3 student
access references from 11695; and 1 of each from 6740. Expected final student
ownership counts are 9247=5 and 6739=49. The target inventory is 18,836 users.

The original legacy duplicate phone groups are `6162/6163`, `9247/11695`,
`9241/11468`, `12626/12628`, `6453/6456`, `6739/6740`, `8719/8720`,
`11983/11984`, `5472/5473`, `12553/12554`, `11561/11589`,
`3896/3897/3898/3899`, `5901/11926`, `3393/3425`, `4840/5013`, and
`1684/1685`. The setting duplicate key is `(4768, AG, 3)`, IDs `1072/1073`.
The two consultant replacement numbers are supplied privately at runtime and
must never be committed. The generated approval checklist is bound to the exact
preview SHA-256 and covers removals, profile choices, ownership transfers,
phone identities, capacity balances, settings and deletions. The 11589 setting
must be archived; no cross-role transfer to institute 11561 is permitted. For capacity collisions, used
history is preserved and summed; source allowance is retained only when the
operator explicitly approves it as valid. No free grant is silently summed.
The private approval JSON contains `format_version`, `preview_sha256`, exact
`approved_account_removals`, `approved_merge_map`, and exact
`approved_account_retirements`,
`retirement_capacity_inventory_sha256` and per-parent/package
`retirement_capacity_decisions`,
`approved_unresolved_phone_groups`, `phone_corrections`,
`phone_account_identity_approvals`, `profile_decisions` (including acknowledged
differing fields), reference-inventory hashes, explicit ownership/capacity
history approvals, `capacity_decisions`, `setting_decisions`, and the reviewed
`1072`/`1073` deletion decision. All decisions are required; changing source data
invalidates the preview hash and requires a new preview and approval.

For setting `(4768, AG, 3)`, runtime checks require IDs 1072 and 1073 and equal
description, voice and editor_id values. The repair inspects incoming foreign
keys, likely `setting_id` references, SQL dependencies and triggers. The sole
name-only column exception is `dbo.setting_old.setting_id`: the migration code
uses this identity only to copy historical rows into `dbo.setting`, and the
application has no active reference to the old table. The exception is accepted
only while that column remains a non-null `int` identity with a single-column
unique key and no foreign keys or triggers. Any other possible dependency or
changed content stops the transaction. Before repair, the transaction hashes a
deterministically ordered full-row JSON projection of `setting_old`; it checks
the row count and digest again before commit and stores only that digest and
count as durable evidence. Completed verification recomputes them. Historical
rows are never updated, deleted, reassigned or dropped. If active setting checks
pass, the repair retains 1072, archives and deletes only 1073, adds the unique
setting index and records its idempotent marker in the same transaction. The
original two-row and retained-row evidence is also stored only as private
SHA-256 digests and row counts. No setting payload is copied into the evidence
table.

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
5. Run `python -u -m helper.db.sqlserver_purchase_smoke --expected-server "ACTUAL_SERVER_NAME"` on that target. It uses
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
set "AG_MELLAT_ENABLED=false"
set "AG_REHEARSAL_OTP_CACHE=AGB2B_REHEARSAL_OTP"
set "AG_REHEARSAL_REDIS_HOST=<isolated-cache-host>"
set "AG_REHEARSAL_REDIS_PORT=<isolated-cache-port>"
set "AG_REHEARSAL_REDIS_DB=<isolated-db-index-distinct-from-application>"
rem Inject AG_DB_UID and AG_DB_PWD from the approved Windows secret store.
rem Inject AG_REHEARSAL_REDIS_PASSWORD from the isolated cache secret store if required.
python helper\db\rebuild_database.py --dry-run --legacy-rehearsal-compatibility --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%"
```

Review the original 16 phone groups, capacity mapping and dynamic quiz counts.
Stop if any source inventory, balance, role, timestamp or audit reference
differs. After confirming no writers and verifying the independent backup, run
the pre-grant preparation:

```bat
python helper\db\rebuild_database.py --prepare-account-reconciliation --legacy-rehearsal-compatibility --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%" --confirm-offline-and-verified-backup
```

Create `%TEMP%\AGB2B-private\account-runtime.json` with the two operator-
supplied verified replacement phones. Keep it outside the checkout and limit
access to the operator. Example structure (replace both placeholders privately):

```json
{"phone_corrections":{"11984":"<verified-number-for-11984>","12554":"<verified-number-for-12554>"}}
```

Generate the private preview and approval checklist. Review the full preview,
including profile data, transfer counts, capacity decisions, setting actions,
and the proposed 5473-to-5472 removal. Edit the approval checklist only after
owner decisions are documented. Do not approve unknown blockers or select an
unreviewed capacity allowance:

```bat
if not exist "%TEMP%\AGB2B-private" mkdir "%TEMP%\AGB2B-private"
python helper\db\account_reconciliation.py --preview --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%" --runtime-manifest "%TEMP%\AGB2B-private\account-runtime.json" --preview-file "%TEMP%\AGB2B-private\account-preview.json" --approval-template "%TEMP%\AGB2B-private\account-approval.json"
```

After the owner signs off on the preview hash, fill every required approval
field in `account-approval.json`. This file includes the exact phone values and
profile identity hashes; keep it private. Configure the explicit rehearsal
Redis host, port, database index, and cache namespace shown above. The endpoint
and database must differ from the application Redis endpoint/database, and the
cache name must begin `AGB2B_REHEARSAL_` and differ from `REDIS_CACHE_OTP`.
The tool refuses to clear phone keys if any isolation setting is missing or
matches the application target. Apply once, then verify the durable marker and
hashes. It clears OTP entries only in that isolated cache and deletes bearer
tokens for removed or corrected accounts:

```bat
python helper\db\account_reconciliation.py --apply --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%" --runtime-manifest "%TEMP%\AGB2B-private\account-approval.json" --confirm-account-reconciliation
python helper\db\account_reconciliation.py --verify --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%" --runtime-manifest "%TEMP%\AGB2B-private\account-approval.json"
```

Record the four quiz counts printed by the initial dry-run, then enter them at
the prompts. Schema parity is verified before the apply stage counts/backfills
quiz data:

```bat
set /p QUIZ_ATTEMPTS=Reviewed quiz attempt count:
set /p QUIZ_ANSWERS=Reviewed question answer count:
set /p QUIZ_SKIPPED=Reviewed skipped attempt count:
set /p QUIZ_DUPLICATES=Reviewed duplicate count:
python helper\db\rebuild_database.py --apply --legacy-rehearsal-compatibility --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%" --confirm-offline-and-verified-backup --expected-attempts "%QUIZ_ATTEMPTS%" --expected-answers "%QUIZ_ANSWERS%" --expected-skipped "%QUIZ_SKIPPED%" --expected-duplicates "%QUIZ_DUPLICATES%"
python helper\db\rebuild_database.py --verify --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%"
python -u -m helper.db.sqlserver_purchase_smoke --expected-server "%AG_DB_SERVER%"
```

For the confirmed V3 post-grant/pre-setting checkpoint, validate the exact
generated SQL on SQL Server before any continuation writes. This uses a fresh,
target-guarded connection and `SET PARSEONLY`; it does not execute the batches
and does not prove that migrations will succeed when physically executed. Then
run the read-only inventory check. Only if both pass, `--apply` resumes after
the already committed grants and does not invoke either grant migration again:

```bat
python helper\db\rebuild_database.py --validate-sql-syntax --legacy-rehearsal-compatibility --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%"
python helper\db\rebuild_database.py --diagnose-post-grant --legacy-rehearsal-compatibility --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%"
python helper\db\rebuild_database.py --apply --legacy-rehearsal-compatibility --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%" --confirm-offline-and-verified-backup --expected-attempts "%QUIZ_ATTEMPTS%" --expected-answers "%QUIZ_ANSWERS%" --expected-skipped "%QUIZ_SKIPPED%" --expected-duplicates "%QUIZ_DUPLICATES%"
python helper\db\rebuild_database.py --verify --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%"
python -u -m helper.db.sqlserver_purchase_smoke --expected-server "%AG_DB_SERVER%"
```

The resume path requires the exact two-grant/pre-setting marker inventory,
matching reconciliation and pre-grant baseline digests, unchanged historical
capacity logs and archives, and exactly the expected per-purchaser grant
changes. It stops on any additional insertion, deletion, balance change, or
audit drift. Do not rerun account reconciliation or grant migrations. For any
other interrupted checkpoint, stop and collect read-only diagnostics; do not
remove markers or restore automatically.

If the exact post-backfill/pre-finalization checkpoint is reached, do not use
`--apply`. The product and purchase schemas, setting repair, and quiz rows are
already committed. The following diagnostic validates the exact marker set,
account reconciliation evidence, reconstructed setting inventory, historical
`setting_old` digest, pre-grant baseline, grant delta, product/purchase schema,
empty payment tables, quiz counts, and full quiz row integrity. Quiz verification
prints `VERIFY_PROGRESS` every 1,000 verified attempts. Finalization repeats the
checks, persists capacity and legacy evidence only if absent (and verifies it
without overwriting if already present), then independently verifies that
evidence before committing the completion marker.

```bat
python helper\db\rebuild_database.py --diagnose-post-backfill --legacy-rehearsal-compatibility --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%" --expected-attempts 64881 --expected-answers 5084474 --expected-skipped 1 --expected-duplicates 30
python helper\db\rebuild_database.py --finalize-post-backfill --legacy-rehearsal-compatibility --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%" --confirm-offline-and-verified-backup --expected-attempts 64881 --expected-answers 5084474 --expected-skipped 1 --expected-duplicates 30
python helper\db\rebuild_database.py --verify --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%"
```

For the reported checkpoint, the available verified backup is
`AGB2B_REHEARSAL_V3_POSTBACKFILL_20261207.bak`. Confirm the backup and stop if
the marker inventory differs. The finalization command invokes only read-only
quiz verification; it does not rerun grants, account reconciliation, setting
repair, product/purchase DDL, or quiz backfill.

For a quick, read-only purchase schema check that does not inspect quiz data,
run this before post-backfill finalization. It reports column, constraint,
default, index, and trigger mismatches together while retaining strict
verification semantics:

```bat
python helper\db\rebuild_database.py --diagnose-purchase-schema --target-database AGB2B_REHEARSAL_COPY --expected-server "%AG_DB_SERVER%"
```

The purchase smoke uses mock payment evidence and rolls its transaction back.
Capture the server/version query, all command output, marker inventory, and
schema inventory in the rehearsal record. Durable `rehearsal_rebuild_started`,
pre-grant preparation, account reconciliation, grant, repair, purchase and
completion markers are preserved. The exact V3 post-grant/pre-setting checkpoint
can resume only through the syntax-validation, diagnostic, and guarded apply
sequence above. For any other incomplete checkpoint, stop application writers,
retain markers, collect read-only diagnostics, and obtain operator review
before considering a separately restored rehearsal target. Never rerun grant
migrations manually or delete markers. A completed rerun is verification-only
and makes no schema or capacity writes.

The final verifier compares every table and column produced by
`db_creator.py` against the migrated database, including SQL type, length,
nullability, and column set. Purchase columns are checked against the canonical
purchase migration; its named foreign keys and ordered key columns, unique
constraints, check definitions, capacity indexes, and trigger ownership/status
are checked separately. The documented legacy exceptions are retained
`dbo.quiz_answer`, optional `dbo.capacity_old`, the workflow table
`dbo.schema_migrations`, `dbo.rebuild_capacity_evidence`,
`dbo.rebuild_capacity_baseline`, `dbo.rebuild_legacy_evidence`,
`dbo.reviewed_setting_repair_evidence`, `dbo.account_reconciliation_archive`,
`dbo.account_reconciliation_evidence`, and pre-existing
archived tables whose names end in `_old`. Unknown additional tables or columns
fail verification. A fresh empty
database is created from the same `db_creator.py` and purchase DDL, so this
manifest comparison checks the migrated target against that canonical fresh
schema without modifying either database. The setting repair evidence exception
has a separate strict catalog check for its three columns, primary key, two
trusted check constraints, and absence of unexpected indexes, foreign keys or
triggers; it is not a general parity bypass.

The final rehearsal output must be
`REHEARSAL_PASS_WITH_LEGACY_EXCEPTIONS`, with the explicitly reported missing
`users.phone` unique index and exact two retained duplicate phone groups. This
is a successful isolated rehearsal only. Production readiness remains blocked
until owners resolve those remaining account identities through reviewed
ownership processes and confirm the resulting authentication policy. The 14
approved account removals and two phone corrections are applied only after
preview-bound owner approval.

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

## Later production-data copy migration plan

The successful rehearsal does not authorize a production migration. Keep
`AGB2B` untouched. Before migrating current production data, use a separately
reviewed copy-target workflow:

1. Stop or coordinate production writers for a consistent snapshot. Create a
   new uniquely named `COPY_ONLY`/`CHECKSUM` backup of the latest `AGB2B` and
   verify it. Do not edit or replace any existing backup artifact.
2. Preserve the current `AGB2B_COPY` independently: create and verify a new
   uniquely named backup of it, retain that backup immutably, and obtain owner
   approval for its archival/displacement plan. Do not overwrite or drop the
   current copy while that plan is unresolved.
3. In an approved maintenance window, restore the latest production snapshot
   into `AGB2B_COPY` using fresh data/log paths and the separately approved
   preservation plan. Confirm server identity, `DB_NAME()`, restore checksum,
   and that `AGB2B` was not selected as a write target.
4. Run fresh read-only source inventories against this restored snapshot:
   accounts, duplicate phones, profile and reference ownership, capacity rows
   and audit history, settings and dependencies, migration markers, quiz
   inventory, payment/product schema, and all relevant timestamps. Do not
   reuse the rehearsal preview, backup baseline, approval manifest, or counts.
5. Review any changed mappings and produce a new deterministic preview and
   private runtime approval manifest. The account owner and database operator
   must approve its exact preview hash and each profile, ownership, phone,
   capacity, setting, and deletion decision before any apply step. Stop if the
   inventory contains any unreviewed difference.
6. Only after a separately reviewed copy-target implementation exists and its
   safety checks pass should the approved migration run on `AGB2B_COPY`.
   Verify durable markers, all source-to-target integrity evidence, capacity
   and audit deltas, strict phone uniqueness, purchase schema, and a rollback
   smoke before considering any later operational change.

The current runner is not that copy-target implementation. Its write target
is hard-guarded to `AGB2B_REHEARSAL_COPY` by `TARGET`, `validate_target()`,
`connect()`, CLI validation, and child-process environment checks. Do not
remove or broaden those guards in this PR. A separately reviewed adaptation
must also revisit these rehearsal-bound assumptions before it can process a
new production snapshot:

- Account reconciliation constants require exactly 18,850 starting users and
  18,836 after 14 approved removals; they pin the original 16 duplicate-phone
  groups, 14 account decisions, two private phone correction identities,
  ownership-transfer counts, final student counts, and protected groups.
- Capacity repair/reconciliation pins duplicate parent/package groups,
  retirement account 11589, its parent/package IDs 2341/2687/2688/22717–22730,
  the reviewed 14 PSY package names, balances, and preserve-sum decisions.
- Setting repair pins user 4768, key `(AG, quiz 3)`, survivor/deletion IDs
  1072/1073, and its archived content/dependency evidence. The migration
  markers encode the rehearsal dates and exact ordered checkpoints.
- `EXPECTED_PHONE_GROUPS` permits only the two rehearsal exceptions
  `9241/11468` and `5901/11926`; the V3 recovery commands also contain the
  rehearsal quiz counts 64,881 attempts, 5,084,474 answers, one skipped source,
  and 30 duplicates. These values describe that checkpoint only and must be
  freshly inventoried for a later snapshot.

These constants and inventories are intentional fail-closed rehearsal guards.
Do not edit them to make a new snapshot pass. The copy-target adaptation must
derive fresh inventories, require a newly reviewed mapping where data differs,
and bind all approvals to the new preview.

The two remaining duplicate-phone groups are `9241/11468` and `5901/11926`.
All four accounts and their relationships were preserved in rehearsal, but
the result is explicitly `REHEARSAL_PASS_WITH_LEGACY_EXCEPTIONS`, not
production-ready. Strict production readiness requires owner-resolved account
identity and recovery paths, no duplicate phone groups, an enabled trusted
unique `users.phone` index, and fail-closed authentication/recovery behavior.
No account may be selected, merged, or deleted based on phone lookup alone.

## Report template CI assets

Required report DOCX templates are ignored by Git (`*.docx`) and this repository
has no CI provisioning step or authorized asset registry. The original
templates exist in the local private `report_templates` directory; they are the
source used by local rendering checks and Report 1 embeds 360 by 1050 media.
The supplied rebuild ZIP does not contain report assets. The original local
inventory contains 49 DOCX files. Their relative paths and SHA-256 digests are
recorded in [`scripts/private_report_template_manifest.json`](../../scripts/private_report_template_manifest.json).
The full suite passed against that local inventory: 654 passed, 5 skipped.

CI now has a guarded provisioning step for a versioned asset in a separate
private GitHub release repository. It downloads the fixed asset name
`agb2b-report-templates.zip` with a read-only token, suppresses download output,
checks the configured archive SHA-256 and every manifest file SHA-256, rejects
extra/missing/unsafe entries, and stages files with owner-only permissions in
the ephemeral runner workspace. The workflow does not cache or upload the
private files. The provisioning tests exercise valid content, archive and
member checksum failures, inventory/path rejection, cleanup, and refusal to
overwrite an existing destination.

Owner setup required before GitHub's full-suite check can pass:

1. In an owner-controlled private repository, create an immutable release tag
   and add `agb2b-report-templates.zip`. The ZIP root must contain exactly the
   49 paths in the committed checksum manifest, with no wrapper directory or
   other files. Build it from the authorized templates; do not use synthetic
   documents.
2. Set repository variables `REPORT_TEMPLATE_SOURCE_REPOSITORY` (for example,
   `ORG/private-report-assets`), `REPORT_TEMPLATE_RELEASE_TAG` (the immutable
   tag), and `REPORT_TEMPLATE_ARCHIVE_SHA256` (the SHA-256 of that exact ZIP).
3. Add repository secret `REPORT_TEMPLATE_READ_TOKEN`, a fine-grained token
   limited to read-only Contents access on that private asset repository.
   Rotate it under the owner's normal credential policy.
4. Rerun PR #24 checks. The workflow fails with a configuration message when
   any setting is absent; it does not skip template tests. Never place the
   templates in this repository, a public release, or an unrestricted Actions
   artifact.

Codex did not upload the templates or create an external asset repository.
The release and token setup require owner action. Keep the report templates
outside Git and do not weaken the asset-dependent tests.
