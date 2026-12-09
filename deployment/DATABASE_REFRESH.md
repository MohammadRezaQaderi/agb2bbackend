# AGB2B production snapshot refresh into COPY

`refresh-and-migrate.ps1` is the only supported operator entry point for refreshing `AGB2B_COPY` from `AGB2B` and running the existing guarded migration pipeline. The script is intentionally Windows-only and was not executed against a SQL Server by this change. A successful script run is required before physical acceptance is claimed.

## Preconditions

- Run from the canonical repository checkout on the SQL Server/application Windows host, using the account that owns the two COPY PM2 applications.
- Keep production writers for `AGB2B` online. The script only stops `ag-test-api-primary-1` and `ags-test-student-api-primary-1`.
- No operator or automation may issue an external `RESTORE DATABASE` against `AGB2B_COPY` from the start of Refresh through final verification. The file lock and SQL application lock coordinate cooperating refresh runners; a SQL administrator can bypass them. The destination's restore history and database generation are checked on each guarded connection, between child stages, and during quiz batches. Any mismatch fails closed.
- Do not use the script to modify `AGB2B`, the previous application directory, other PM2 applications, SQL Agent, Nginx, shared Redis keys, or the report scheduler. Mellat remains disabled.
- Maintain a private local `.env` with the repository's existing runtime configuration. At minimum the migration process needs `AG_DB_SERVER`, `AG_DB_UID`, `AG_DB_PWD`, and `AG_DB_TRUST_CERT`. The existing application runtime keys (including Fernet, SMS, and Redis settings) remain loaded as configured. Do not copy the secrets into this repository.
- Provision `C:\ProgramData\AGB2B\refresh-policy.json` and its `account_policy_path` as owner-controlled files. The parent policy contains: exact `sql_server`, `source_database`=`AGB2B`, `destination_database`=`AGB2B_COPY`; existing absolute backup/data/log directories; the path to the private account policy; and a dedicated migration Redis host, port, database, password, and OTP namespace. The directories must already exist and destination MDF/LDF paths must not be used by another database. Both files and `.env` must have restrictive ACLs.
- The private account policy is the approved semantic policy, not a snapshot-specific approval manifest. It uses `format_version: 1` and fields `approved_account_removals`, `approved_merge_map`, `approved_account_retirements`, `approved_unresolved_phone_groups`, private `phone_corrections`, `phone_account_identity_approvals`, `profile_decisions`, `operational_reference_inventory_sha256`, `profile_id_reference_inventory_sha256`, `capacity_audit_inventory_sha256`, and `approved_inventory_fingerprints` (`profiles`, `capacity_transfers`, `settings`). It also contains `capacity_collisions` keyed by reviewed merge/package with `source` and `target` business counters plus explicit `preserve_source_entitlement`; `setting_decisions` keyed by `user:package:quiz`; `approve_ownership_transfers`, `approve_capacity_history_preservation`, `approve_capacity_transfers`, `approve_reviewed_setting_pair`, `approve_phone_corrections`; and `retirement_capacity_policy` set to `archive_remove_only_when_zero_usage_and_reviewed_inventory_matches`. The parent JSON policy uses `sql_server`, `source_database`, `destination_database`, `backup_directory`, `data_directory`, `log_directory`, `account_policy_path`, and `migration_redis` (`host`, `port`, `database`, `password`, `otp_namespace`). The runner validates these private files and compares their reviewed decisions/fingerprints against the fresh preview, then generates a new preview-bound manifest in the protected ProgramData directory. A missing, changed, or out-of-policy anomaly stops before account reconciliation. Do not put phone values or these policy files in Git, logs, backups published outside the owner boundary, or tickets.
- The migration Redis endpoint/database must differ from the application Redis endpoint/database, and its cache namespace must be a dedicated `AGB2B_REHEARSAL_*` name. The script only PINGs it. Account recovery invalidation deletes exact reviewed phone keys; it never flushes the database or keys outside that namespace.

## Commands

Run in an elevated or otherwise appropriately authorized PowerShell session from the repository root:

```powershell
Set-Location <repository-checkout>
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\deployment\refresh-and-migrate.ps1 -Mode Refresh
```

`Refresh` creates a new unique COPY_ONLY/CHECKSUM backup of the current production source, verifies its header and checksum, then restores it over `AGB2B_COPY` with explicit `MOVE` mappings. It does not back up the old COPY. This is the one intentional destructive step and is permitted only after the private configuration and target checks pass.

After an interruption, use the same command with `-Mode Resume`:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\deployment\refresh-and-migrate.ps1 -Mode Resume
```

Resume requires the protected state file and the exact database-generation fingerprint saved after restore. It verifies the source backup remains readable, refuses unexpected restore/generation changes, and delegates to the durable markers/checkpoints in `helper.db.rebuild_database`. It does not restore again. If interruption happened before the post-restore generation was durably captured, Resume stops and an operator must make a deliberate new `Refresh` after confirming the state.

The central Python runner derives user/role, capacity, setting, and quiz inventories from the restored snapshot. It runs architecture and Live schema changes, reviewed capacity duplicate repair, preparation, current policy-bound account reconciliation, the independently marked INS/OCON and SCH grants, setting repair, product/purchase schema, restartable quiz backfill, durable final evidence, complete verification, and rollback-only purchase smoke. Already committed markers and fully verified quiz batches are skipped. Existing AG/SCL balances and audit records are checked and preserved; each eligible existing INS/OCON/SCH receives one additional unit of each of the 14 new PSY packages. Registration allocation remains governed by the existing application policy.

The two accepted duplicate-phone groups remain explicitly reported COPY compatibility exceptions. A successful run does not mean strict phone uniqueness or strict production identity readiness. Phone-based authentication remains fail-closed for ambiguous numbers. Mellat and the report scheduler are not activated.

## Failure and recovery

- On any migration, generation, policy, verification, or smoke failure, both target APIs stay stopped. Preserve the ProgramData state, private policy, current preview, and the newly created source backup. Do not issue an ad hoc restore or manually insert markers.
- If the database generation still matches, rerun with `-Mode Resume`. Each migration marker and quiz batch is independently durable. Partial committed grant markers are validated against the pre-grant baseline; only the missing grant migration is run.
- If generation or restore history differs, stop. The existing run is not resumable. Determine who/what restored COPY, then after authorization run a new `Refresh` from a newly generated source backup. Never restore into or write to `AGB2B`.
- If the APIs fail health checks after migration passes, the database remains verified and APIs stay in their observed PM2 state. Diagnose only the two named COPY API processes; do not start the scheduler or restart unrelated PM2 apps.
- The runner's SQL application lock and the PowerShell exclusive file lock protect cooperating runs, not privileged external restores. Windows operations must prohibit external restores to COPY during the workflow.

The final report shows dynamically derived current inventory through the Python stage output, final generation fingerprint, strict-phone compatibility status, and explicit completion marker. Secret values and phone numbers are never printed by the coordinator.
