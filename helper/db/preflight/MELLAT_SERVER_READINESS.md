# Mellat SQL Server readiness

## Status

**Migration readiness: UNVERIFIED.** No server inspection was run. No
explicitly authorized read-only SQL Server connection was evidenced in this
workspace; no database credentials were used. The SQL script below is prepared
for an owner or DBA to run against the intended SQL Server with a read-only
principal.

The inspected source migrations are:

- `helper/db/migrations/2026_12_02_purchase_orders.sql`
- `helper/db/migrations/2026_12_03_mellat_payment_references.sql`

They have not been executed. The frontend/backend features remain disabled.

## Read-only preflight

Run `helper/db/preflight/mellat_readonly_preflight.sql` in the intended target
database. It returns schema metadata and aggregate counts only. It does not
return user identifiers, phone numbers, order IDs, payment references, or
customer row samples. It uses no DDL/DML, temporary tables, or application
locks. A read-only SQL principal is still required; run off-peak because
aggregate scans can take ordinary shared locks.

The script reports capacity and capacity-package columns, indexes and
constraints; duplicate non-null `(user_id, package_name)` keys; null legacy
keys; allowance-counter consistency; target table and object-name conflicts;
foreign-key-compatible types; and the Mellat migration's prerequisite columns
and index name.

Every result is catalog metadata, a fixed diagnostic label, or an aggregate
count. It does not emit default/check/filter SQL definitions, customer row
values, IDs, payment references, or connection configuration. Conditional
`sp_executesql` calls contain only fixed aggregate `SELECT` statements.

## Static migration compatibility review

### Purchase-order foundation

The foundation migration assumes `dbo.users.user_id` is an `INT` and
`dbo.capacity_package.capacity_package_id` is an `INT` primary/unique key. It
adds a filtered unique index on non-null `capacity_package(user_id,
package_name)`. Any duplicate non-null pair blocks the migration. Null-key rows
are excluded by the filter, but require review because those rows do not gain
the new uniqueness protection.

The five purchase/payment/allocation tables are created unconditionally. Any
existing table or view with one of those names, or an incompatible named
object, is a conflict requiring a manual baseline comparison; the migration is
not a general schema reconciler. Its foreign keys also rely on the users and
capacity-package key shapes above. The triggers make order snapshots immutable
and prevent deletion.

The foundation migration's existing-index check accepts either the intended
filtered index or an unfiltered unique index with the same two key columns. It
does not reject a disabled or hypothetical index. If the preflight reports an
unfiltered, disabled, or hypothetical `uq_capacity_package_user_package`, treat
that as a blocker until the owner/DBA resolves it; otherwise legacy null-key
writes or duplicate protection may differ from the expected schema.

### Mellat references

The Mellat migration must follow the foundation migration. It requires both
`payment_attempt` and `payment_verification`. It conditionally adds
`initialization_started_at` and `provider_payment_id` when absent, but does not
verify an existing column's type. It unconditionally creates
`uq_payment_verification_provider_payment_id`; an existing index with that name
is a hard conflict and causes the migration to throw, even if its definition
matches. Inspect any existing columns or index before applying it.

## Explicit migration blockers

These are migration gates, not changes that this preflight will repair:

| Condition | Status/effect | Required action before migration approval |
| --- | --- | --- |
| Named capacity unique index is disabled or hypothetical, not unique, has wrong key order/columns, has an unexpected filter, or its filter definition cannot be read | **BLOCKED if found.** The foundation migration does not reject a disabled/hypothetical index and accepts an unfiltered unique index. | Review Result 5a and the index metadata. Require the exact enabled unique key `(user_id, package_name)` with the expected non-null filter, or separately review a migration correction. Do not silently rebuild or enable it. |
| Any `dbo` foundation target table/view/object already exists | **BLOCKED if found.** The migration issues unconditional `CREATE TABLE` statements and is not idempotent. | Compare the existing object with the complete expected schema and prepare a separately approved baseline/adoption plan. Do not drop or replace it. |
| `uq_payment_verification_provider_payment_id` already exists | **BLOCKED if found.** The Mellat migration throws on the name even if the existing index is correct. | Have the owner/DBA inspect the index metadata and approve a separate migration correction or adoption plan. Do not drop it merely to make the script pass. |
| Duplicate non-null `(user_id, package_name)` rows | **BLOCKED if found.** The foundation unique index cannot be created. | Follow the separate, non-destructive reconciliation review below. |
| Missing/incompatible users or capacity-package key prerequisites, Mellat base tables, or existing reference column types | **BLOCKED if found.** Foreign keys/ALTER TABLE/index creation may fail or differ from the ORM. | Compare the preflight metadata with the migration and model definitions; prepare a separately approved schema change if needed. |

Until an authorized preflight is run, each live-schema condition above remains
**UNVERIFIED**. This document and script do not authorize any repair, migration,
or database structural change.

**Compatibility with the live schema cannot be determined until the preflight
is run.** In particular, duplicate capacity keys, null-key populations,
existing target tables/objects, and allowance-counter inconsistencies are
unknown.

## Duplicate capacity-package reconciliation

Do not delete, merge, or rewrite historical rows during preflight. If duplicate
non-null `(user_id, package_name)` groups are reported:

1. Keep the migration blocked and have the data owner/DBA produce a restricted,
   row-level inventory in the secured database environment. Do not copy customer
   identifiers into tickets or this repository.
2. Compare each group against `capacity`, `capacity_logs`, access records, and
   the semantics of `allowed`, `used`, and `total_allowed`. Preserve the source
   rows and audit history while the owner reviews a proposed canonical mapping.
3. If one canonical row cannot be selected without losing entitlement or audit
   meaning, do not force the unique index. Prepare a separate additive schema
and application reconciliation design, then review and test that change.
4. Only after an explicit data-owner decision may a separate reconciliation
   change be drafted. It is not part of either migration and must not run as an
   unreviewed cleanup step.

The migration as written cannot create its unique index while duplicate
non-null pairs remain. A non-destructive inventory alone does not remove that
blocker.

## Frontend return route

The frontend route is `/payment/result`. Configure backend
`AG_MELLAT_RETURN_URL` as the **absolute HTTPS frontend URL** ending in that
path, for example `https://<approved-frontend-host>/payment/result`. The Mellat
callback appends only `order_id` when it resolves a valid order. Configure the
frontend host to rewrite direct requests for `/payment/result` to the SPA
`index.html`; otherwise a browser return or refresh may receive a host-level
404. The frontend independently requests authenticated order status.

Keep `REACT_APP_MELLAT_CHECKOUT_ENABLED=false` and `AG_MELLAT_ENABLED=false`
until the owner approves controlled integration and the required server-side
setup. Do not put bank references, tokens, or credentials in the frontend URL.

## Future migration and server-integration checklist

1. Obtain owner approval for the target database, read-only preflight access,
   maintenance window, deployment plan, backup/restore point, and named DBA.
2. Have the DBA run `mellat_readonly_preflight.sql` against the intended
   database. Store only aggregate results and schema metadata in the review
   record. Do not run migration files at this stage.
3. Review all capacity duplicates, null keys, orphan counts, counter
   inconsistencies, table/object collisions, index definitions, and SQL types.
   Resolve any duplicate-key blocker through a separately approved plan.
4. Verify a restorable backup and rehearse the exact scripts on an approved
   non-production SQL Server copy. Do not create a local Docker/SQL Server
   environment for this work.
5. After separate approval, apply
   `2026_12_02_purchase_orders.sql` as its own transaction. Capture success and
   verify all five tables, FKs, checks, indexes, triggers, and the capacity
   unique index with catalog-only queries.
6. Only after step 5 succeeds and is reviewed, separately approve and apply
   `2026_12_03_mellat_payment_references.sql`. Verify both columns and the
   filtered unique index definition; confirm the index has the intended key
   columns and filter.
7. Deploy the backend code with Mellat still disabled. Set and validate the
   approved HTTPS `AG_MELLAT_RETURN_URL`; confirm the frontend API base URL,
   HTTPS, and SPA rewrite for `/payment/result`.
8. Deploy the frontend with `REACT_APP_MELLAT_CHECKOUT_ENABLED=false`. Verify
   authenticated order-status retrieval and generic result handling without
   initiating a payment.
9. Run separately approved SQL Server integration tests and controlled
   non-production gateway acceptance. Reconcile all pending/uncertain attempts
   before any production activation.
10. Obtain explicit owner approval for activation, then change payment flags
    only in the approved environment and window. Monitor payment attempts,
    verified settlements, allocations, and reconciliation exceptions.

### Rollback order

Rollback requires a separate owner/DBA approval and a verified recovery point.
Disable Mellat first and stop the backend version that uses the new schema.

1. Roll back the Mellat-reference migration only if no Mellat traffic or
   attempt/verification data exists: drop
   `uq_payment_verification_provider_payment_id`, then only columns confirmed
   by the pre-migration snapshot to have been added by that migration:
   `payment_verification.provider_payment_id` and/or
   `payment_attempt.initialization_started_at`. Never drop a pre-existing
   column merely because it has the same name.
2. Roll back the foundation only if all five new tables are empty and no
   deployed application version uses them. Drop in FK-safe order:
   `capacity_allocation`, `payment_verification`, `payment_attempt`,
   `purchase_order_item`, `purchase_order`. Their attached triggers disappear
   with their parent tables.
3. Keep `uq_capacity_package_user_package`, even if the foundation migration
   originally created it; the migration explicitly treats it as protection
   for existing entitlement consumers. Never drop or rewrite legacy payment,
   capacity, capacity-log, or historical data as rollback.
4. If any Mellat attempts, provider references, or verification records exist,
   do not roll back the added reference fields or uniqueness index. Preserve
   them as audit evidence and use a reviewed forward repair instead.

## Owner approvals still required

- Authorize a DBA-managed read-only connection and review of aggregate output.
- Approve any duplicate-capacity reconciliation plan and its separate change.
- Approve both migrations, backup/recovery plan, rehearsal, and production
  maintenance window.
- Approve the HTTPS return host/path, SPA rewrite, backend/frontend
  configuration, and any feature-flag activation.
- Review credential-like defaults in tracked repository configuration before
  any future server connection; do not use repository defaults as server
  credentials.
