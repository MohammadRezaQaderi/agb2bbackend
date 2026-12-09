# AGB2B_COPY final migration runbook

## Physical final-copy acceptance record

The operator completed the production snapshot migration into `AGB2B_COPY` on
2026-12-09 using the workflow validated at commit
`044a4a00d5a80a86d55822fb3e3cc62c07330a7e`. The completed database backup is
`AGB2B_COPY_COMPLETED_20261209.bak`; `RESTORE VERIFYONLY WITH CHECKSUM` passed.
The operator reported `FINAL_COPY_MIGRATION_COMPLETE`, durable completion and
independent verification, and confirmed production `AGB2B` remained untouched.

Accepted physical results:

- Account reconciliation passed; final user count: 18,900.
- Eligible purchasers: 1,993; PSY capacity grants: 27,902.
- Quiz attempts: 65,254; quiz answers: 5,117,864; independent full quiz
  verification passed.
- Purchase schema verification passed. Purchase smoke, replay/idempotency and
  rollback verification passed for `ins`, `sch`, and `ocon`.
- The completed backup passed checksum verification.

The two retained duplicate-phone groups are `9241/11468` and `5901/11926`.
They are accepted compatibility exceptions for this COPY migration only. All
four accounts and their relationships remain preserved. This acceptance does
not establish strict production-ready identity verification or authorize
phone-based account selection, merging, or deletion. Strict production
readiness still requires owner-resolved identities and recovery paths, unique
phone ownership, and an enabled trusted unique phone index.

This record describes the operator-reported physical outcome; it does not
change the migration implementation, approval rules, or target guards.

Run the existing guarded migration implementation through one entrypoint:
`helper.db.rebuild_database --final-copy`. The runner derives current quiz counts,
checks the actual SQL Server/database identity on its connection and every child,
requires snapshot isolation on `AGB2B_COPY`, and always rejects production
`AGB2B`. It reuses the architecture, live migration, account reconciliation,
capacity repair, grant, quiz, product, purchase, verification, and rollback-only
smoke implementations. It does not change `AGB2B_REHEARSAL_COPY`.

## Before starting

The operator has already restored the fresh production backup into `AGB2B_COPY`.
Confirm a separately verified COPY_ONLY backup of that restored copy exists,
application writers are stopped, and the expected SQL Server instance is known.
Keep credentials and the runtime manifest out of the repository. The manifest
must contain the two operator-verified phone replacements and remain private.
Configure the explicitly isolated OTP cache required by reconciliation
(`AG_REHEARSAL_OTP_CACHE`, `AG_REHEARSAL_REDIS_HOST`,
`AG_REHEARSAL_REDIS_PORT`, and `AG_REHEARSAL_REDIS_DB`) to a dedicated
non-production endpoint/database distinct from the application's Redis. Never
set the real Mellat gateway on.

Use the reviewed legacy compatibility flag only for the exact existing duplicate
phone groups accepted by the reconciliation implementation. New or changed
duplicate, capacity, setting, ownership, schema, or migration-marker inventory
stops the workflow for review. The two unresolved duplicate-phone groups remain
explicitly reported; this result is not strict production-ready phone uniqueness.

## Windows CMD

Set values through the approved secret/configuration mechanism. Do not type a
password into command history or echo it. `AG_DB_UID` and `AG_DB_PWD` must refer
to the migration login; `AG_DB_SERVER` must be the exact server name returned by
SQL Server.

Before the first invocation, create the private runtime manifest with only the
two verified replacements (insert the operator-held values locally; never send
them through source control):

```json
{"phone_corrections":{"11984":"<verified replacement>","12554":"<verified replacement>"}}
```

```cmd
cd /d C:\work\agb2bbackend
set AG_DB_SERVER=<verified SQL Server instance>
set AG_DB_DATABASE=AGB2B_COPY
set AG_DB_UID=<migration login>
set AG_MELLAT_ENABLED=false
rem Inject AG_DB_PWD from the protected secret store without echoing it.
set AG_REHEARSAL_OTP_CACHE=AGB2B_REHEARSAL_COPY_OTP
set AG_REHEARSAL_REDIS_HOST=<isolated Redis host>
set AG_REHEARSAL_REDIS_PORT=<isolated Redis port>
set AG_REHEARSAL_REDIS_DB=<isolated Redis database number>
rem Inject AG_REHEARSAL_REDIS_PASSWORD from the protected secret store if required.
if not exist C:\migration-private mkdir C:\migration-private
python -u -m helper.db.rebuild_database --final-copy --target-database AGB2B_COPY --expected-server "%AG_DB_SERVER%" --confirm-offline-and-verified-backup --legacy-rehearsal-compatibility --runtime-manifest C:\migration-private\agb2b-copy-account-approval.json --preview-file C:\migration-private\agb2b-copy-account-preview.json --approval-template C:\migration-private\agb2b-copy-account-approval-template.json
```

The runner reports each stage. On the first run it performs read-only preflight,
derives current source and quiz inventories, then applies architecture/live
schema changes and the reviewed capacity repair. It then generates a fresh
account preview. If the private runtime manifest does not approve that exact
preview digest, the command prints `FINAL_COPY_PAUSED_FOR_CURRENT_ACCOUNT_APPROVAL`
and exits before account reconciliation or grants. Review the private preview,
complete every field in the generated approval template, and replace the runtime
manifest with that complete template while retaining its private phone
corrections. Rerun the **same command**. The preview hash is
recomputed on every run; stale approval is rejected.

Once approved, the same command performs reconciliation and verification,
commits/verifies the capacity baseline, runs the existing idempotent PSY grants,
repairs the reviewed setting duplicate, installs product/purchase schema,
backfills and fully verifies quizzes, commits final evidence and completion,
then performs independent final verification and rollback-only purchase smoke
for `ins`, `sch`, and `ocon`. If interrupted, rerun the same command: committed
markers select the validated continuation path; a partial grant or unknown
checkpoint fails closed for read-only operator review. A completed rerun performs
verification and smoke only.

Success is reported as `FINAL_COPY_MIGRATION_COMPLETE`. With the two reviewed
phone groups retained, the verification status is
`FINAL_COPY_PASS_WITH_REVIEWED_PHONE_EXCEPTIONS`, not strict production-ready
identity verification. No manual per-script migration commands are required.
