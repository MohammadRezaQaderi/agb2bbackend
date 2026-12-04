/*
AGB2B_COPY — OPTIONAL read-only capacity reconciliation corroboration.
SOURCE-ONLY: NOT A REPAIR. Does not select customer IDs, capacity row IDs,
payment references, student names or telephone numbers.

Run only after separate permission to use a read-only SQL Server principal on
AGB2B_COPY. It intentionally does not suggest which row should be kept.
Off-peak only: aggregate SELECTs can take shared locks. No DDL/DML, dynamic
SQL, temp tables, explicit transactions or application locks.
*/
USE [AGB2B_COPY];
SET NOCOUNT ON;
SET LOCK_TIMEOUT 5000;
SET TRANSACTION ISOLATION LEVEL READ COMMITTED;

IF DB_NAME() <> N'AGB2B_COPY'
    THROW 51220, 'READ-ONLY preview requires AGB2B_COPY.', 1;

IF OBJECT_ID(N'dbo.capacity_package', N'U') IS NULL
 OR OBJECT_ID(N'dbo.capacity', N'U') IS NULL
 OR OBJECT_ID(N'dbo.capacity_logs', N'U') IS NULL
    THROW 51221, 'Expected legacy capacity tables are missing.', 1;

/* A. Environment and totals. No raw identifiers. */
SELECT
    DB_NAME() AS inspected_database,
    (SELECT COUNT_BIG(*) FROM dbo.capacity_package) AS capacity_package_rows,
    (SELECT COUNT_BIG(*) FROM dbo.capacity) AS capacity_parent_rows,
    (SELECT COUNT_BIG(*) FROM dbo.capacity_logs) AS capacity_log_rows;

/* B. Anonymous duplicate groups with parent lineage and log references.
   Group numbers are arbitrary presentation labels and not durable IDs.
   A parent with sibling package rows MUST NOT be deleted as a side effect. */
;WITH parent_counts AS (
    SELECT capacity_id, COUNT_BIG(*) AS child_package_count
    FROM dbo.capacity_package
    WHERE capacity_id IS NOT NULL
    GROUP BY capacity_id
), package_log_counts AS (
    SELECT capacity_package_id, COUNT_BIG(*) AS log_count
    FROM dbo.capacity_logs
    WHERE capacity_package_id IS NOT NULL
    GROUP BY capacity_package_id
), grouped AS (
    SELECT
        cp.user_id,
        cp.package_name,
        COUNT_BIG(*) AS package_rows,
        COUNT(DISTINCT cp.capacity_id) AS distinct_parent_capacity_ids,
        SUM(CASE
            WHEN c.capacity_id IS NULL OR c.user_id IS NULL OR c.user_id <> cp.user_id
            THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0)
        END) AS missing_or_wrong_owner_parent_rows,
        SUM(CASE WHEN ISNULL(pc.child_package_count, 0) > 1
            THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0)
        END) AS child_rows_whose_parent_has_other_packages,
        SUM(CASE WHEN ISNULL(pl.log_count, 0) > 0
            THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0)
        END) AS child_rows_with_logs,
        SUM(CONVERT(bigint, ISNULL(pl.log_count, 0))) AS referenced_capacity_log_rows,
        SUM(CASE WHEN ISNULL(cp.allowed, 0) = 0 AND
                      ISNULL(cp.used, 0) = 0 AND ISNULL(cp.total_allowed, 0) = 0
            THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0)
        END) AS zero_counter_rows,
        SUM(CONVERT(bigint, ISNULL(cp.allowed, 0))) AS sum_allowed,
        SUM(CONVERT(bigint, ISNULL(cp.used, 0))) AS sum_used,
        SUM(CONVERT(bigint, ISNULL(cp.total_allowed, 0))) AS sum_total_allowed,
        MIN(cp.created_time) AS oldest_package_created_time,
        MAX(cp.created_time) AS newest_package_created_time
    FROM dbo.capacity_package AS cp
    LEFT JOIN dbo.capacity AS c
      ON c.capacity_id = cp.capacity_id
    LEFT JOIN parent_counts AS pc
      ON pc.capacity_id = cp.capacity_id
    LEFT JOIN package_log_counts AS pl
      ON pl.capacity_package_id = cp.capacity_package_id
    WHERE cp.user_id IS NOT NULL AND cp.package_name IS NOT NULL
    GROUP BY cp.user_id, cp.package_name
    HAVING COUNT_BIG(*) > 1
)
SELECT
    ROW_NUMBER() OVER (ORDER BY package_name, user_id) AS anonymous_group_number,
    package_name,
    package_rows,
    package_rows - 1 AS excess_rows,
    distinct_parent_capacity_ids,
    missing_or_wrong_owner_parent_rows,
    child_rows_whose_parent_has_other_packages,
    child_rows_with_logs,
    referenced_capacity_log_rows,
    zero_counter_rows,
    sum_allowed,
    sum_used,
    sum_total_allowed,
    DATEDIFF(day, oldest_package_created_time, newest_package_created_time)
      AS first_to_last_package_creation_days
FROM grouped
ORDER BY anonymous_group_number;

/* C. Counter mismatch classification with optional log evidence, by product
   FAMILY only. Single customer's counters, IDs and package names are omitted. */
;WITH package_log_counts AS (
    SELECT capacity_package_id, COUNT_BIG(*) AS log_count
    FROM dbo.capacity_logs
    WHERE capacity_package_id IS NOT NULL
    GROUP BY capacity_package_id
), anomalies AS (
    SELECT
        CASE
            WHEN cp.package_name LIKE N'PSY[_]%' THEN N'PSY'
            WHEN cp.package_name = N'AG' THEN N'AG'
            WHEN cp.package_name = N'SCL' THEN N'SCL'
            ELSE N'OTHER'
        END AS product_family,
        COALESCE(pl.log_count, CONVERT(bigint, 0)) AS log_count,
        CONVERT(bigint, ISNULL(cp.allowed, 0)) AS allowed_count,
        CONVERT(bigint, ISNULL(cp.used, 0)) AS used_count,
        CONVERT(bigint, cp.total_allowed) AS total_count
    FROM dbo.capacity_package AS cp
    LEFT JOIN package_log_counts AS pl
      ON pl.capacity_package_id = cp.capacity_package_id
    WHERE cp.total_allowed IS NOT NULL
      AND CONVERT(bigint, cp.total_allowed) <>
        CONVERT(bigint, ISNULL(cp.allowed, 0)) +
        CONVERT(bigint, ISNULL(cp.used, 0))
)
SELECT
    product_family,
    COUNT_BIG(*) AS mismatch_rows,
    SUM(CASE WHEN log_count > 0 THEN CONVERT(bigint, 1)
        ELSE CONVERT(bigint, 0) END) AS mismatch_rows_with_capacity_logs,
    SUM(CASE WHEN total_count < allowed_count + used_count
        THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END)
        AS total_below_allowed_plus_used,
    SUM(CASE WHEN total_count > allowed_count + used_count
        THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END)
        AS total_above_allowed_plus_used,
    SUM(CASE WHEN total_count = 0 AND (allowed_count > 0 OR used_count > 0)
        THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END)
        AS zero_total_with_entitlements
FROM anomalies
GROUP BY product_family
ORDER BY product_family;

/* D. Parent lineage quality across all capacity-package rows. */
SELECT
    COUNT_BIG(*) AS capacity_package_rows,
    SUM(CASE WHEN cp.capacity_id IS NULL THEN CONVERT(bigint, 1)
        ELSE CONVERT(bigint, 0) END) AS rows_without_parent_id,
    SUM(CASE WHEN cp.capacity_id IS NOT NULL AND c.capacity_id IS NULL
        THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END) AS rows_with_missing_parent,
    SUM(CASE WHEN cp.capacity_id IS NOT NULL AND c.capacity_id IS NOT NULL
                  AND (c.user_id IS NULL OR cp.user_id IS NULL OR c.user_id <> cp.user_id)
        THEN CONVERT(bigint, 1) ELSE CONVERT(bigint, 0) END)
        AS rows_with_parent_owner_mismatch
FROM dbo.capacity_package AS cp
LEFT JOIN dbo.capacity AS c ON c.capacity_id = cp.capacity_id;

/* END: no remediation, migration, INSERT, UPDATE, DELETE, CREATE or ALTER. */
