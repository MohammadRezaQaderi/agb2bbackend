# Package capacity entitlement policy

## New registrations

The public signup flow creates `ins`, `sch`, and `ocon` accounts. Every new signup receives one initial unit of every key in `PACKAGES_DATA`:

- `AG`
- `SCL`
- Every package in `PSY_PACKAGE_NAMES` (currently 15 independent PSY packages)

Each new package row starts with `total_allowed=1`, `allowed=1`, and `used=0`.

## Existing accounts

The live migration grants one additional unit of each package in `PSY_PACKAGE_NAMES` (15 since `PSY_PARENTS` was added) to every existing eligible `ins`, `ocon`, and `sch` account. The grants use two existing, independently marked migrations: `2026_12_04_grant_psy_capacity_to_ins_ocon` covers `ins` and `ocon`, and `2026_12_05_grant_psy_capacity_to_sch` explicitly covers `sch`.

- Existing PSY balances are incremented; `used` is never changed.
- If an eligible account has no capacity parent, one parent row is created. Missing PSY package rows are then created with one unit.
- A `capacity_logs` row is written for each grant, linked to the actual package row and its parent capacity.
- Duplicate PSY rows or a missing capacity parent stop the migration.
- Existing `sch` accounts are explicitly included by the second migration; new `sch` signups receive one unit of every available package through the signup path.
- Existing zero AG/SCL balances are not backfilled. Existing AG/SCL duplicates and counter anomalies are outside this migration.

## Deployment order

1. Review the migration source and take the normal database backup.
2. Run `python helper/db/live_migration.py --dry-run` against the intended database and inspect the counts.
3. Schedule the actual migration in a short maintenance window; its serializable transaction can temporarily block capacity writes.
4. Run the live migration **before** deploying the updated signup code. This prevents a newly registered account from receiving the PSY grant from both the migration and the new signup path.
5. Deploy the updated backend signup code.

Each migration is tracked in `dbo.schema_migrations`. Its package updates, audit-log inserts, and migration marker are committed together. The markers are not replayed: a database migrated before `PSY_PARENTS` was added keeps its 14 packages. The final-copy verifier now expects 15, so an interrupted Refresh that began on older code stops there; start a new Refresh instead of using Resume.

The final verifier compares expected and actual package and audit grants separately for INS, OCON, and SCH. A completed COPY already carrying both grant markers and durable grant evidence is verified in place; the runner does not replay either historical grant migration or alter the completed database. No live database operation is performed by this source change.
