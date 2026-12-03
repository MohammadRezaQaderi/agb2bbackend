/*
AGB2B SQL Server readiness preflight for purchase-order and Mellat migrations.

READ ONLY. This file contains catalog SELECTs and aggregate SELECTs only. It
does not create temporary objects, take application locks, return customer
identifiers, or alter database objects/data. Run in the target database using
an explicitly approved read-only account. Run off-peak; data aggregates use
normal READ COMMITTED behavior and may take ordinary shared locks.

This inspects prerequisites for:
  helper/db/migrations/2026_12_02_purchase_orders.sql
  helper/db/migrations/2026_12_03_mellat_payment_references.sql

Review every result set. A zero conflict count is necessary, not sufficient,
for migration approval. This script does not certify application compatibility.
*/
SET NOCOUNT ON;
SET LOCK_TIMEOUT 5000;

/* Result 1: current database compatibility level and minimum feature context. */
SELECT
    N'DATABASE_COMPATIBILITY' AS [diagnostic],
    d.[compatibility_level] AS [compatibility_level]
FROM sys.databases AS d
WHERE d.[database_id] = DB_ID();

/* Result 2: presence of legacy and migration-owned tables; schema names only. */
WITH [target_tables] AS (
    SELECT [table_name]
    FROM (VALUES
        (N'users'),
        (N'capacity'),
        (N'capacity_package'),
        (N'capacity_logs'),
        (N'payment'),
        (N'payment_log'),
        (N'purchase_order'),
        (N'purchase_order_item'),
        (N'payment_attempt'),
        (N'payment_verification'),
        (N'capacity_allocation')
    ) AS v([table_name])
)
SELECT
    t.[table_name],
    s.[name] AS [schema_name],
    CASE WHEN o.[object_id] IS NULL THEN N'MISSING' ELSE N'PRESENT' END AS [presence],
    o.[type_desc] AS [object_type]
FROM [target_tables] AS t
LEFT JOIN sys.objects AS o
    ON o.[name] = t.[table_name]
   AND o.[type] IN ('U', 'V')
LEFT JOIN sys.schemas AS s ON s.[schema_id] = o.[schema_id]
ORDER BY t.[table_name], s.[name];

/* Result 3: schema metadata for capacity, payments, and migration tables. */
SELECT
    s.[name] AS [schema_name],
    t.[name] AS [table_name],
    c.[column_id],
    c.[name] AS [column_name],
    ty.[name] AS [type_name],
    c.[max_length],
    c.[precision],
    c.[scale],
    c.[is_nullable],
    c.[is_identity],
    CASE WHEN dc.[object_id] IS NULL THEN CONVERT(bit, 0) ELSE CONVERT(bit, 1) END AS [has_default]
FROM sys.tables AS t
JOIN sys.schemas AS s ON s.[schema_id] = t.[schema_id]
JOIN sys.columns AS c ON c.[object_id] = t.[object_id]
JOIN sys.types AS ty ON ty.[user_type_id] = c.[user_type_id]
LEFT JOIN sys.default_constraints AS dc
    ON dc.[parent_object_id] = c.[object_id]
   AND dc.[parent_column_id] = c.[column_id]
WHERE t.[name] IN (
    N'users', N'capacity', N'capacity_package', N'capacity_logs',
    N'payment', N'payment_log', N'purchase_order', N'purchase_order_item',
    N'payment_attempt', N'payment_verification', N'capacity_allocation'
)
ORDER BY s.[name], t.[name], c.[column_id];

/* Result 4: key/check/foreign-key constraints; definitions are schema only. */
SELECT
    s.[name] AS [schema_name],
    t.[name] AS [table_name],
    o.[name] AS [constraint_name],
    o.[type_desc] AS [constraint_type],
    kc.[type_desc] AS [key_type],
    CASE WHEN cc.[object_id] IS NULL THEN CONVERT(bit, 0) ELSE CONVERT(bit, 1) END AS [has_check_constraint],
    CASE WHEN fk.[referenced_object_id] IS NULL THEN NULL
         ELSE OBJECT_SCHEMA_NAME(fk.[referenced_object_id]) + N'.' + OBJECT_NAME(fk.[referenced_object_id])
    END AS [referenced_table],
    fk.[is_disabled] AS [foreign_key_disabled],
    fk.[is_not_trusted] AS [foreign_key_not_trusted]
FROM sys.objects AS o
JOIN sys.tables AS t ON t.[object_id] = o.[parent_object_id]
JOIN sys.schemas AS s ON s.[schema_id] = t.[schema_id]
LEFT JOIN sys.key_constraints AS kc ON kc.[object_id] = o.[object_id]
LEFT JOIN sys.check_constraints AS cc ON cc.[object_id] = o.[object_id]
LEFT JOIN sys.foreign_keys AS fk ON fk.[object_id] = o.[object_id]
WHERE t.[name] IN (
    N'capacity', N'capacity_package', N'capacity_logs', N'payment', N'payment_log',
    N'purchase_order', N'purchase_order_item', N'payment_attempt',
    N'payment_verification', N'capacity_allocation'
)
  AND o.[type] IN ('PK', 'UQ', 'F', 'C')
ORDER BY s.[name], t.[name], o.[name];

/* Result 5: indexes and ordered key/include columns, including filters. */
SELECT
    s.[name] AS [schema_name],
    t.[name] AS [table_name],
    i.[name] AS [index_name],
    i.[type_desc] AS [index_type],
    i.[is_unique],
    i.[is_primary_key],
    i.[is_unique_constraint],
    i.[is_disabled],
    i.[is_hypothetical],
    i.[has_filter],
    CASE
        WHEN t.[name] = N'capacity_package' AND i.[name] = N'uq_capacity_package_user_package'
             AND i.[has_filter] = 0 THEN N'NO_FILTER'
        WHEN t.[name] = N'capacity_package' AND i.[name] = N'uq_capacity_package_user_package'
         AND LOWER(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(
                 i.[filter_definition], '[', ''), ']', ''), '(', ''), ')', ''), ' ', ''))
                 = N'user_idisnotnullandpackage_nameisnotnull' THEN N'EXPECTED_FILTER'
        WHEN t.[name] = N'capacity_package' AND i.[name] = N'uq_capacity_package_user_package'
             AND i.[has_filter] = 1 THEN N'OTHER_FILTER'
        WHEN t.[name] = N'payment_verification' AND i.[name] = N'uq_payment_verification_provider_payment_id'
             AND i.[has_filter] = 0 THEN N'NO_FILTER'
        WHEN t.[name] = N'payment_verification' AND i.[name] = N'uq_payment_verification_provider_payment_id'
         AND LOWER(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(
                 i.[filter_definition], '[', ''), ']', ''), '(', ''), ')', ''), ' ', ''))
                 = N'provider_payment_idisnotnull' THEN N'EXPECTED_FILTER'
        WHEN t.[name] = N'payment_verification' AND i.[name] = N'uq_payment_verification_provider_payment_id'
             AND i.[has_filter] = 1 THEN N'OTHER_FILTER'
        ELSE NULL
    END AS [known_migration_filter_status],
    ic.[key_ordinal],
    ic.[is_included_column],
    c.[name] AS [column_name],
    ic.[is_descending_key]
FROM sys.indexes AS i
JOIN sys.tables AS t ON t.[object_id] = i.[object_id]
JOIN sys.schemas AS s ON s.[schema_id] = t.[schema_id]
LEFT JOIN sys.index_columns AS ic
    ON ic.[object_id] = i.[object_id]
   AND ic.[index_id] = i.[index_id]
LEFT JOIN sys.columns AS c
    ON c.[object_id] = ic.[object_id]
   AND c.[column_id] = ic.[column_id]
WHERE t.[name] IN (
    N'capacity', N'capacity_package', N'capacity_logs', N'payment', N'payment_log',
    N'purchase_order', N'purchase_order_item', N'payment_attempt',
    N'payment_verification', N'capacity_allocation'
)
  AND i.[index_id] > 0
ORDER BY s.[name], t.[name], i.[name], ic.[key_ordinal], ic.[index_column_id];

/* Result 5a: exact gate for the named capacity-package unique index. */
SELECT
    CASE
        WHEN OBJECT_ID(N'dbo.capacity_package', N'U') IS NULL THEN N'TABLE_MISSING'
        WHEN i.[index_id] IS NULL THEN N'ABSENT_MIGRATION_WILL_CREATE'
        WHEN i.[is_disabled] = 1 THEN N'BLOCK_DISABLED_INDEX'
        WHEN i.[is_hypothetical] = 1 THEN N'BLOCK_HYPOTHETICAL_INDEX'
        WHEN i.[is_unique] <> 1 OR k.[key_column_count] <> 2
          OR k.[first_key_is_user_id] <> 1 OR k.[second_key_is_package_name] <> 1
            THEN N'BLOCK_INCORRECT_UNIQUE_INDEX'
        WHEN i.[has_filter] = 0 THEN N'BLOCK_REVIEW_UNFILTERED_INDEX'
        WHEN i.[filter_definition] IS NULL THEN N'BLOCK_FILTER_UNAVAILABLE'
        WHEN LOWER(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(
             i.[filter_definition], '[', ''), ']', ''), '(', ''), ')', ''), ' ', ''))
             <> N'user_idisnotnullandpackage_nameisnotnull'
            THEN N'BLOCK_WRONG_FILTER'
        ELSE N'EXPECTED_FILTERED_UNIQUE_INDEX'
    END AS [capacity_package_unique_index_status],
    i.[is_unique],
    i.[is_disabled],
    i.[is_hypothetical],
    i.[has_filter],
    k.[key_column_count],
    k.[first_key_is_user_id],
    k.[second_key_is_package_name]
FROM (VALUES (1)) AS anchor([one])
LEFT JOIN sys.indexes AS i
    ON i.[object_id] = OBJECT_ID(N'dbo.capacity_package', N'U')
   AND i.[name] = N'uq_capacity_package_user_package'
OUTER APPLY (
    SELECT
        COUNT(*) AS [key_column_count],
        MAX(CASE WHEN ic.[key_ordinal] = 1 AND c.[name] = N'user_id' THEN 1 ELSE 0 END) AS [first_key_is_user_id],
        MAX(CASE WHEN ic.[key_ordinal] = 2 AND c.[name] = N'package_name' THEN 1 ELSE 0 END) AS [second_key_is_package_name]
    FROM sys.index_columns AS ic
    JOIN sys.columns AS c
      ON c.[object_id] = ic.[object_id]
     AND c.[column_id] = ic.[column_id]
    WHERE ic.[object_id] = OBJECT_ID(N'dbo.capacity_package', N'U')
      AND ic.[index_id] = i.[index_id]
      AND ic.[key_ordinal] > 0
) AS k;

/* Result 6: migration-owned object-name collisions anywhere in dbo. */
SELECT
    s.[name] AS [schema_name],
    o.[name] AS [object_name],
    o.[type_desc] AS [object_type],
    OBJECT_NAME(o.[parent_object_id]) AS [parent_table]
FROM sys.objects AS o
JOIN sys.schemas AS s ON s.[schema_id] = o.[schema_id]
WHERE s.[name] = N'dbo'
  AND o.[name] IN (
    N'uq_capacity_package_user_package',
    N'purchase_order', N'purchase_order_item', N'payment_attempt',
    N'payment_verification', N'capacity_allocation',
    N'uq_purchase_order_order_id', N'uq_purchase_order_id_purchaser',
    N'uq_purchase_order_purchaser_idempotency', N'fk_purchase_order_purchaser',
    N'ck_purchase_order_total_nonnegative', N'ck_purchase_order_purchaser_role',
    N'ck_purchase_order_state', N'ck_purchase_order_currency',
    N'ix_purchase_order_purchaser_created', N'ix_purchase_order_state_expires',
    N'fk_purchase_order_item_order', N'uq_purchase_order_item_product',
    N'uq_purchase_order_item_order_id', N'ck_purchase_order_item_quantity_positive',
    N'ck_purchase_order_item_amounts_nonnegative',
    N'ck_purchase_order_item_total_matches_quantity', N'ck_purchase_order_item_category',
    N'ix_purchase_order_item_order', N'uq_payment_attempt_id',
    N'uq_payment_attempt_order_number', N'uq_payment_attempt_order_idempotency',
    N'uq_payment_attempt_order_id', N'fk_payment_attempt_order',
    N'ck_payment_attempt_amount_nonnegative', N'ck_payment_attempt_state',
    N'uq_payment_attempt_provider_payment', N'ix_payment_attempt_order_state',
    N'fk_payment_verification_attempt', N'fk_payment_verification_attempt_order',
    N'fk_payment_verification_order', N'uq_payment_verification_attempt',
    N'uq_payment_verification_order_id', N'uq_payment_verification_provider_reference',
    N'ck_payment_verification_amount_nonnegative', N'ck_payment_verification_outcome',
    N'ck_payment_verification_currency', N'ix_payment_verification_order',
    N'fk_capacity_allocation_item_order', N'fk_capacity_allocation_order_purchaser',
    N'fk_capacity_allocation_package', N'fk_capacity_allocation_verification_order',
    N'uq_capacity_allocation_order_item', N'uq_capacity_allocation_idempotency',
    N'ck_capacity_allocation_quantity_positive', N'ix_capacity_allocation_order',
    N'trg_purchase_order_item_immutable', N'trg_purchase_order_snapshot_immutable',
    N'trg_purchase_order_no_delete', N'initialization_started_at',
    N'uq_payment_verification_provider_payment_id'
  )
ORDER BY s.[name], o.[name];

/* Result 7: required schema-shape checks, including FK-compatible SQL types. */
SELECT N'dbo.users table' AS check_name,
       CASE WHEN OBJECT_ID(N'dbo.users', N'U') IS NULL THEN N'MISSING' ELSE N'PRESENT' END AS check_status
UNION ALL
SELECT N'dbo.users.user_id INT', CASE WHEN EXISTS (
        SELECT 1 FROM sys.columns c JOIN sys.types ty ON ty.user_type_id = c.user_type_id
        WHERE c.object_id = OBJECT_ID(N'dbo.users', N'U') AND c.name = N'user_id' AND ty.name = N'int'
    ) THEN N'OK' ELSE N'MISSING_OR_INCOMPATIBLE' END
UNION ALL
SELECT N'dbo.capacity_package table', CASE WHEN OBJECT_ID(N'dbo.capacity_package', N'U') IS NULL THEN N'MISSING' ELSE N'PRESENT' END
UNION ALL
SELECT N'dbo.capacity_package.capacity_package_id INT', CASE WHEN EXISTS (
        SELECT 1 FROM sys.columns c JOIN sys.types ty ON ty.user_type_id = c.user_type_id
        WHERE c.object_id = OBJECT_ID(N'dbo.capacity_package', N'U') AND c.name = N'capacity_package_id' AND ty.name = N'int'
    ) THEN N'OK' ELSE N'MISSING_OR_INCOMPATIBLE' END
UNION ALL
SELECT N'dbo.capacity_package.user_id', CASE WHEN COL_LENGTH(N'dbo.capacity_package', N'user_id') IS NULL THEN N'MISSING' ELSE N'PRESENT' END
UNION ALL
SELECT N'dbo.capacity_package.package_name', CASE WHEN COL_LENGTH(N'dbo.capacity_package', N'package_name') IS NULL THEN N'MISSING' ELSE N'PRESENT' END
UNION ALL
SELECT N'dbo.capacity_package.capacity_id', CASE WHEN COL_LENGTH(N'dbo.capacity_package', N'capacity_id') IS NULL THEN N'MISSING' ELSE N'PRESENT' END
UNION ALL
SELECT N'dbo.capacity_package.total_allowed', CASE WHEN COL_LENGTH(N'dbo.capacity_package', N'total_allowed') IS NULL THEN N'MISSING' ELSE N'PRESENT' END
UNION ALL
SELECT N'dbo.capacity_package.allowed', CASE WHEN COL_LENGTH(N'dbo.capacity_package', N'allowed') IS NULL THEN N'MISSING' ELSE N'PRESENT' END
UNION ALL
SELECT N'dbo.capacity_package.used', CASE WHEN COL_LENGTH(N'dbo.capacity_package', N'used') IS NULL THEN N'MISSING' ELSE N'PRESENT' END
UNION ALL
SELECT N'purchase_order migration target tables absent', CASE WHEN
        OBJECT_ID(N'dbo.purchase_order', N'U') IS NULL AND
        OBJECT_ID(N'dbo.purchase_order_item', N'U') IS NULL AND
        OBJECT_ID(N'dbo.payment_attempt', N'U') IS NULL AND
        OBJECT_ID(N'dbo.payment_verification', N'U') IS NULL AND
        OBJECT_ID(N'dbo.capacity_allocation', N'U') IS NULL
        THEN N'OK' ELSE N'CONFLICT_REQUIRES_MANUAL_REVIEW' END
UNION ALL
SELECT N'Mellat migration prerequisite payment_attempt present', CASE WHEN OBJECT_ID(N'dbo.payment_attempt', N'U') IS NULL THEN N'MISSING' ELSE N'PRESENT' END
UNION ALL
SELECT N'Mellat migration prerequisite payment_verification present', CASE WHEN OBJECT_ID(N'dbo.payment_verification', N'U') IS NULL THEN N'MISSING' ELSE N'PRESENT' END
ORDER BY check_name;

/* Result 8: duplicate capacity_package key aggregate; no keys are returned. */
IF OBJECT_ID(N'dbo.capacity_package', N'U') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_package', N'user_id') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_package', N'package_name') IS NOT NULL
BEGIN
    EXEC sys.sp_executesql N'
        SELECT N''CAPACITY_PACKAGE_DUPLICATES'' AS diagnostic,
               COUNT_BIG(*) AS duplicate_key_groups,
               COALESCE(SUM(d.duplicate_rows - 1), 0) AS duplicate_excess_rows,
               COALESCE(MAX(d.duplicate_rows), 0) AS maximum_rows_per_duplicate_key
        FROM (
            SELECT COUNT_BIG(*) AS duplicate_rows
            FROM dbo.capacity_package
            WHERE user_id IS NOT NULL AND package_name IS NOT NULL
            GROUP BY user_id, package_name
            HAVING COUNT_BIG(*) > 1
        ) AS d;';
END
ELSE
BEGIN
    SELECT N'CAPACITY_PACKAGE_DUPLICATES' AS diagnostic,
           N'NOT_CHECKED_MISSING_TABLE_OR_COLUMNS' AS check_status;
END;

/* Result 9: null legacy key aggregates. No IDs or key values are returned. */
IF OBJECT_ID(N'dbo.capacity', N'U') IS NOT NULL AND COL_LENGTH(N'dbo.capacity', N'user_id') IS NOT NULL
    EXEC sys.sp_executesql N'
        SELECT N''capacity'' AS table_name, COUNT_BIG(*) AS total_rows,
               COALESCE(SUM(CASE WHEN user_id IS NULL THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS null_user_id_rows
        FROM dbo.capacity;';
IF OBJECT_ID(N'dbo.capacity_package', N'U') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_package', N'user_id') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_package', N'package_name') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_package', N'capacity_id') IS NOT NULL
    EXEC sys.sp_executesql N'
        SELECT N''capacity_package'' AS table_name, COUNT_BIG(*) AS total_rows,
               COALESCE(SUM(CASE WHEN user_id IS NULL THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS null_user_id_rows,
               COALESCE(SUM(CASE WHEN package_name IS NULL THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS null_package_name_rows,
               COALESCE(SUM(CASE WHEN user_id IS NULL OR package_name IS NULL THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS rows_excluded_from_filtered_unique_index,
               COALESCE(SUM(CASE WHEN capacity_id IS NULL THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS null_capacity_id_rows
        FROM dbo.capacity_package;';
IF OBJECT_ID(N'dbo.capacity_logs', N'U') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_logs', N'user_id') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_logs', N'capacity_id') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_logs', N'capacity_package_id') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_logs', N'package_name') IS NOT NULL
    EXEC sys.sp_executesql N'
        SELECT N''capacity_logs'' AS table_name, COUNT_BIG(*) AS total_rows,
               COALESCE(SUM(CASE WHEN user_id IS NULL THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS null_user_id_rows,
               COALESCE(SUM(CASE WHEN capacity_id IS NULL THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS null_capacity_id_rows,
               COALESCE(SUM(CASE WHEN capacity_package_id IS NULL THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS null_capacity_package_id_rows,
               COALESCE(SUM(CASE WHEN package_name IS NULL THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS null_package_name_rows
        FROM dbo.capacity_logs;';

/* Result 10: negative/null counters and allowed+used=total_allowed consistency. */
IF OBJECT_ID(N'dbo.capacity_package', N'U') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_package', N'allowed') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_package', N'used') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_package', N'total_allowed') IS NOT NULL
    EXEC sys.sp_executesql N'
        SELECT COUNT_BIG(*) AS total_rows,
               COALESCE(SUM(CASE WHEN allowed IS NULL THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS null_allowed_rows,
               COALESCE(SUM(CASE WHEN used IS NULL THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS null_used_rows,
               COALESCE(SUM(CASE WHEN total_allowed IS NULL THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS null_total_allowed_rows,
               COALESCE(SUM(CASE WHEN ISNULL(allowed, 0) < 0 OR ISNULL(used, 0) < 0 OR ISNULL(total_allowed, 0) < 0 THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS negative_counter_rows,
               COALESCE(SUM(CASE WHEN total_allowed IS NOT NULL AND
                         CONVERT(bigint, total_allowed) <> CONVERT(bigint, ISNULL(allowed, 0)) + CONVERT(bigint, ISNULL(used, 0))
                        THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS total_mismatch_rows,
               COALESCE(SUM(CASE WHEN total_allowed = 0 AND (ISNULL(allowed, 0) > 0 OR ISNULL(used, 0) > 0)
                        THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END), 0) AS zero_total_with_entitlements_rows
        FROM dbo.capacity_package;';

/* Result 11: aggregate orphan checks for legacy capacity relations. */
IF OBJECT_ID(N'dbo.capacity_package', N'U') IS NOT NULL
   AND OBJECT_ID(N'dbo.users', N'U') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_package', N'user_id') IS NOT NULL
   AND COL_LENGTH(N'dbo.users', N'user_id') IS NOT NULL
    EXEC sys.sp_executesql N'
        SELECT COUNT_BIG(*) AS orphan_capacity_package_user_rows
        FROM dbo.capacity_package AS cp
        WHERE cp.user_id IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM dbo.users AS u WHERE u.user_id = cp.user_id);';
IF OBJECT_ID(N'dbo.capacity_package', N'U') IS NOT NULL
   AND OBJECT_ID(N'dbo.capacity', N'U') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity_package', N'capacity_id') IS NOT NULL
   AND COL_LENGTH(N'dbo.capacity', N'capacity_id') IS NOT NULL
    EXEC sys.sp_executesql N'
        SELECT COUNT_BIG(*) AS orphan_capacity_package_capacity_rows
        FROM dbo.capacity_package AS cp
        WHERE cp.capacity_id IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM dbo.capacity AS c WHERE c.capacity_id = cp.capacity_id);';

/* Result 13: exact pre-existing Mellat alteration/index conditions. */
SELECT
    N'payment_attempt.initialization_started_at' AS [check_name],
    CASE WHEN COL_LENGTH(N'dbo.payment_attempt', N'initialization_started_at') IS NULL THEN N'ABSENT_WILL_BE_ADDED' ELSE N'PRESENT_MIGRATION_SKIPS_COLUMN' END AS [check_status]
WHERE OBJECT_ID(N'dbo.payment_attempt', N'U') IS NOT NULL
UNION ALL
SELECT
    N'payment_verification.provider_payment_id',
    CASE WHEN COL_LENGTH(N'dbo.payment_verification', N'provider_payment_id') IS NULL THEN N'ABSENT_WILL_BE_ADDED' ELSE N'PRESENT_MIGRATION_SKIPS_COLUMN' END
WHERE OBJECT_ID(N'dbo.payment_verification', N'U') IS NOT NULL
UNION ALL
SELECT
    N'uq_payment_verification_provider_payment_id index',
    CASE WHEN EXISTS (
        SELECT 1 FROM sys.indexes
        WHERE object_id = OBJECT_ID(N'dbo.payment_verification')
          AND name = N'uq_payment_verification_provider_payment_id'
    ) THEN N'NAME_COLLISION_MIGRATION_THROWS_51101' ELSE N'ABSENT' END
WHERE OBJECT_ID(N'dbo.payment_verification', N'U') IS NOT NULL;

/*
Interpretation:
 - Any duplicate key groups block the purchase-order migration's unique index.
 - Any existing purchase-order/payment target table blocks its unconditional
   CREATE TABLE statements until an owner-approved baseline comparison exists.
 - The Mellat migration requires payment_attempt and payment_verification; an
   existing named index is a hard conflict even when its definition is correct.
 - NULL capacity_package user_id/package_name rows are excluded by the filtered
   unique index, but still need aggregate review before app writes begin.
 - This script intentionally emits no user IDs, phone numbers, order IDs,
   payment references, credential data, or sample data rows.
*/
