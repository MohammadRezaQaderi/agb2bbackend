# Package capacity entitlement policy

## New registrations

The public signup flow creates `ins`, `sch`, and `ocon` accounts. Every new signup receives one initial unit of every key in `PACKAGES_DATA`:

- `AG`
- `SCL`
- Every package in `PSY_PACKAGE_NAMES` (currently 14 independent PSY packages)

Each new package row starts with `total_allowed=1`, `allowed=1`, and `used=0`.

## Existing accounts

Live migration `2026_12_04_grant_psy_capacity_to_ins_ocon` grants one additional unit of each of the 14 new PSY packages to every existing `ins` and `ocon` account.

- Existing PSY balances are incremented; `used` is never changed.
- If an eligible account has no capacity parent, one parent row is created. Missing PSY package rows are then created with one unit.
- A `capacity_logs` row is written for each grant, linked to the actual package row and its parent capacity.
- Duplicate PSY rows or a missing capacity parent stop the migration.
- Existing `sch` accounts are not included; new `sch` signups still receive all packages.
- Existing zero AG/SCL balances are not backfilled. Existing AG/SCL duplicates and counter anomalies are outside this migration.

## Deployment order

1. Review the migration source and take the normal database backup.
2. Run `python helper/db/live_migration.py --dry-run` against the intended database and inspect the counts.
3. Schedule the actual migration in a short maintenance window; its serializable transaction can temporarily block capacity writes.
4. Run the live migration **before** deploying the updated signup code. This prevents a newly registered account from receiving the PSY grant from both the migration and the new signup path.
5. Deploy the updated backend signup code.

The migration is tracked in `dbo.schema_migrations`. Its package updates, audit-log inserts, and migration marker are committed together. No live database operation is performed by this source change.
