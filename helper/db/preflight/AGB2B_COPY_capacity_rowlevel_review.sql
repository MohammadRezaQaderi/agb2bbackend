/*
AGB2B_COPY — DBA-only row-level review, READ-ONLY.
Purpose: determine whether the duplicate natural-key rows are isolated duplicate
provisioning or legitimate entitlements, and trace the 16 counter anomalies.

Run ONLY in SSMS against AGB2B_COPY with a read-only principal.
This script intentionally emits internal numeric IDs and timestamps for DBA
inspection. Do NOT paste raw results into chat, tickets, email, or Git.
Share only a redacted conclusion. It contains SELECT/metadata queries only.
No transaction, temp table, dynamic SQL, DDL, DML, or application call.
*/
USE [AGB2B_COPY];
SET NOCOUNT ON;
SET LOCK_TIMEOUT 5000;
SET TRANSACTION ISOLATION LEVEL READ COMMITTED;

IF DB_NAME() <> N'AGB2B_COPY'
    THROW 51230, 'DBA review requires AGB2B_COPY.', 1;

IF OBJECT_ID(N'dbo.capacity_package', N'U') IS NULL
 OR OBJECT_ID(N'dbo.capacity', N'U') IS NULL
 OR OBJECT_ID(N'dbo.capacity_logs', N'U') IS NULL
    THROW 51231, 'Expected legacy capacity tables are missing.', 1;

/* 1. Exact duplicate package rows and every sibling under each row's parent.
   Read the parent package sets as a whole; do not delete parent rows. */
;WITH duplicate_keys AS (
    SELECT user_id, package_name
    FROM dbo.capacity_package
    WHERE user_id IS NOT NULL AND package_name IS NOT NULL
    GROUP BY user_id, package_name
    HAVING COUNT_BIG(*) > 1
), duplicate_rows AS (
    SELECT cp.*
    FROM dbo.capacity_package AS cp
    JOIN duplicate_keys AS dk
      ON dk.user_id = cp.user_id AND dk.package_name = cp.package_name
), log_counts AS (
    SELECT capacity_package_id, COUNT_BIG(*) AS direct_log_count
    FROM dbo.capacity_logs
    WHERE capacity_package_id IS NOT NULL
    GROUP BY capacity_package_id
)
SELECT
    d.user_id AS DBA_ONLY_user_id,
    d.package_name AS duplicate_natural_key,
    d.capacity_package_id AS duplicate_capacity_package_id,
    d.capacity_id AS duplicate_parent_capacity_id,
    d.allowed AS duplicate_allowed,
    d.used AS duplicate_used,
    d.total_allowed AS duplicate_total_allowed,
    d.created_time AS duplicate_created_time,
    d.edited_time AS duplicate_edited_time,
    parent.user_id AS parent_owner_user_id,
    parent.created_time AS parent_created_time,
    parent.edited_time AS parent_edited_time,
    sibling.capacity_package_id AS sibling_capacity_package_id,
    sibling.package_name AS sibling_package_name,
    sibling.allowed AS sibling_allowed,
    sibling.used AS sibling_used,
    sibling.total_allowed AS sibling_total_allowed,
    sibling.created_time AS sibling_created_time,
    COALESCE(lc.direct_log_count, 0) AS sibling_direct_log_count,
    (SELECT COUNT_BIG(*)
       FROM dbo.capacity_package AS all_siblings
      WHERE all_siblings.capacity_id = d.capacity_id) AS parent_package_row_count
FROM duplicate_rows AS d
LEFT JOIN dbo.capacity AS parent
  ON parent.capacity_id = d.capacity_id
LEFT JOIN dbo.capacity_package AS sibling
  ON sibling.capacity_id = d.capacity_id
LEFT JOIN log_counts AS lc
  ON lc.capacity_package_id = sibling.capacity_package_id
ORDER BY d.user_id, d.package_name, d.capacity_package_id, sibling.package_name;

/* 2. All 16 counter anomalies with IDs for private DBA traceability.
   This query deliberately includes every log matching either the package row
   ID or its natural key/parent, including legacy logs without package FK. */
;WITH mismatches AS (
    SELECT cp.*
    FROM dbo.capacity_package AS cp
    WHERE cp.total_allowed IS NOT NULL
      AND CONVERT(bigint, cp.total_allowed) <>
        CONVERT(bigint, ISNULL(cp.allowed, 0)) +
        CONVERT(bigint, ISNULL(cp.used, 0))
)
SELECT
    cp.capacity_package_id AS DBA_ONLY_capacity_package_id,
    cp.user_id AS DBA_ONLY_user_id,
    cp.package_name,
    cp.capacity_id,
    cp.allowed,
    cp.used,
    cp.total_allowed,
    cp.created_time AS package_created_time,
    cp.edited_time AS package_edited_time,
    parent.created_time AS parent_created_time,
    log.id AS DBA_ONLY_capacity_log_id,
    log.capacity_package_id AS log_capacity_package_id,
    log.capacity_id AS log_capacity_id,
    log.package_name AS log_package_name,
    log.allowed AS log_allowed,
    log.used AS log_used,
    log.[change] AS log_change,
    log.created_time AS log_created_time
FROM mismatches AS cp
LEFT JOIN dbo.capacity AS parent
  ON parent.capacity_id = cp.capacity_id
LEFT JOIN dbo.capacity_logs AS log
  ON log.capacity_package_id = cp.capacity_package_id
  OR (
       log.user_id = cp.user_id
       AND log.package_name = cp.package_name
       AND (log.capacity_id = cp.capacity_id OR log.capacity_id IS NULL)
     )
ORDER BY cp.package_name, cp.user_id, cp.capacity_package_id, log.created_time;

/* 3. Declared foreign keys that reference capacity_package or capacity.
   A zero-row result means no declared FK was found, not that no code uses IDs. */
SELECT
    fk.name AS foreign_key_name,
    OBJECT_SCHEMA_NAME(fk.parent_object_id) AS referencing_schema,
    OBJECT_NAME(fk.parent_object_id) AS referencing_table,
    pc.name AS referencing_column,
    OBJECT_SCHEMA_NAME(fk.referenced_object_id) AS referenced_schema,
    OBJECT_NAME(fk.referenced_object_id) AS referenced_table,
    rc.name AS referenced_column,
    fk.delete_referential_action_desc,
    fk.update_referential_action_desc,
    fk.is_disabled,
    fk.is_not_trusted
FROM sys.foreign_keys AS fk
JOIN sys.foreign_key_columns AS fkc
  ON fkc.constraint_object_id = fk.object_id
JOIN sys.columns AS pc
  ON pc.object_id = fkc.parent_object_id
 AND pc.column_id = fkc.parent_column_id
JOIN sys.columns AS rc
  ON rc.object_id = fkc.referenced_object_id
 AND rc.column_id = fkc.referenced_column_id
WHERE fk.referenced_object_id IN (
    OBJECT_ID(N'dbo.capacity_package'),
    OBJECT_ID(N'dbo.capacity')
)
ORDER BY referenced_table, referencing_table, foreign_key_name;

/* 4. Database modules that mention these legacy table names.
   Review definitions locally; do not send raw definitions or secrets. */
SELECT
    OBJECT_SCHEMA_NAME(o.object_id) AS module_schema,
    o.name AS module_name,
    o.type_desc AS module_type,
    OBJECTPROPERTYEX(o.object_id, 'IsEncrypted') AS is_encrypted
FROM sys.sql_modules AS sm
JOIN sys.objects AS o ON o.object_id = sm.object_id
WHERE sm.definition LIKE N'%capacity_package%'
   OR sm.definition LIKE N'%capacity_logs%'
   OR sm.definition LIKE N'%capacity_id%'
ORDER BY module_type, module_schema, module_name;

/* 5. Triggers directly attached to the capacity tables. */
SELECT
    OBJECT_SCHEMA_NAME(tr.parent_id) AS parent_schema,
    OBJECT_NAME(tr.parent_id) AS parent_table,
    tr.name AS trigger_name,
    tr.is_disabled,
    tr.is_instead_of_trigger
FROM sys.triggers AS tr
WHERE tr.parent_id IN (
    OBJECT_ID(N'dbo.capacity_package'),
    OBJECT_ID(N'dbo.capacity'),
    OBJECT_ID(N'dbo.capacity_logs')
)
ORDER BY parent_table, trigger_name;

/* END: SELECT/metadata only. No repair is performed. */
