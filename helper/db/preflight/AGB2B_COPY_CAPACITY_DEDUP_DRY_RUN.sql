/*
AGB2B_COPY — guarded duplicate capacity-package cleanup
Owner-confirmed rule: one AG + one SCL entitlement per account at signup.

IMPORTANT
- This script is restricted to AGB2B_COPY. It refuses any other database.
- Default @Apply = 0: preview only; transaction is rolled back.
- For a controlled apply, set @ExpectedServerName to the exact SQL Server
  instance name verified by the DBA, change @Apply to 1, and run in a
  dedicated SSMS session. The script performs the deletes and validation but intentionally
  leaves the transaction OPEN. Review all result sets, then execute either:
      COMMIT TRANSACTION;
  or:
      ROLLBACK TRANSACTION;
  in the SAME SSMS session. Closing the connection before COMMIT rolls back.
- Do not run against production.
- This script does not touch dbo.capacity parent rows, PSY sibling rows, or
  the separate counter anomalies reported for user 50.
*/

USE [AGB2B_COPY];
GO

SET NOCOUNT ON;
SET XACT_ABORT ON;
SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;

DECLARE @Apply bit = 0; -- SAFETY DEFAULT: preview only
DECLARE @ExpectedServerName sysname = NULL; -- required for @Apply = 1
DECLARE @LockCount bigint;

SELECT
    CONVERT(sysname, SERVERPROPERTY('ServerName')) AS connected_server,
    DB_NAME() AS connected_database;
DECLARE @DeletedCount int = 0;

IF DB_NAME() <> N'AGB2B_COPY'
    THROW 51000, 'Safety stop: this script may run only in AGB2B_COPY.', 1;

IF @Apply = 1
   AND
   (
       @ExpectedServerName IS NULL
       OR CONVERT(sysname, SERVERPROPERTY('ServerName')) <> @ExpectedServerName
   )
    THROW 51014, 'Safety stop: set @ExpectedServerName to the DBA-verified COPY SQL Server instance before applying.', 1;

IF OBJECT_ID(N'dbo.capacity', N'U') IS NULL
   OR OBJECT_ID(N'dbo.capacity_package', N'U') IS NULL
   OR OBJECT_ID(N'dbo.capacity_logs', N'U') IS NULL
    THROW 51001, 'Safety stop: one or more required dbo capacity tables are missing.', 1;

BEGIN TRY
    BEGIN TRANSACTION;

    /*
      Acquire stable table locks for the COPY reconciliation window. This
      prevents concurrent changes to the rows being inspected/deleted.
    */
    SELECT @LockCount = COUNT_BIG(*)
    FROM dbo.capacity WITH (TABLOCKX, HOLDLOCK);

    SELECT @LockCount = COUNT_BIG(*)
    FROM dbo.capacity_package WITH (TABLOCKX, HOLDLOCK);

    SELECT @LockCount = COUNT_BIG(*)
    FROM dbo.capacity_logs WITH (TABLOCKX, HOLDLOCK);

    CREATE TABLE #Targets
    (
        user_id int NOT NULL PRIMARY KEY,
        expected_parent_count int NOT NULL,
        expected_child_count int NOT NULL
    );

    INSERT INTO #Targets (user_id, expected_parent_count, expected_child_count)
    VALUES (1684, 2, 18), (3896, 4, 22);

    /*
      Do not delete package rows if another table has a declared FK to them.
      (The package->parent FK is the opposite direction and is expected.)
    */
    IF EXISTS
    (
        SELECT 1
        FROM sys.foreign_keys fk
        WHERE fk.referenced_object_id = OBJECT_ID(N'dbo.capacity_package')
          AND fk.parent_object_id <> OBJECT_ID(N'dbo.capacity_package')
    )
        THROW 51002, 'Safety stop: another table has a foreign key referencing dbo.capacity_package. Resolve/review it first.', 1;

    IF EXISTS
    (
        SELECT 1
        FROM sys.triggers
        WHERE parent_id = OBJECT_ID(N'dbo.capacity_package')
    )
        THROW 51003, 'Safety stop: dbo.capacity_package has a trigger; manual review is required.', 1;

    CREATE TABLE #ParentSummary
    (
        user_id int NOT NULL,
        capacity_id int NOT NULL,
        child_count int NOT NULL,
        ag_count int NOT NULL,
        scl_count int NOT NULL,
        other_package_count int NOT NULL,
        mismatched_owner_count int NOT NULL,
        CONSTRAINT PK_ParentSummary PRIMARY KEY (user_id, capacity_id)
    );

    INSERT INTO #ParentSummary
        (user_id, capacity_id, child_count, ag_count, scl_count, other_package_count, mismatched_owner_count)
    SELECT
        c.user_id,
        c.capacity_id,
        COUNT(cp.capacity_package_id),
        SUM(CASE WHEN cp.package_name = N'AG' THEN 1 ELSE 0 END),
        SUM(CASE WHEN cp.package_name = N'SCL' THEN 1 ELSE 0 END),
        SUM(CASE WHEN cp.package_name IS NOT NULL
                      AND cp.package_name NOT IN (N'AG', N'SCL')
                 THEN 1 ELSE 0 END),
        SUM(CASE WHEN cp.capacity_package_id IS NOT NULL
                      AND (cp.user_id IS NULL OR cp.user_id <> c.user_id)
                 THEN 1 ELSE 0 END)
    FROM dbo.capacity c WITH (UPDLOCK, HOLDLOCK)
    LEFT JOIN dbo.capacity_package cp WITH (UPDLOCK, HOLDLOCK)
        ON cp.capacity_id = c.capacity_id
    INNER JOIN #Targets t
        ON t.user_id = c.user_id
    GROUP BY c.user_id, c.capacity_id;

    /*
      Expected lineage from the supplied DBA output:
      user 1684: one 16-child parent + one 2-child parent.
      user 3896: one 16-child parent + three 2-child parents.
      The 16-child parent contains AG, SCL, and all 14 PSY package rows.
      Each additional parent contains only AG and SCL.
    */
    IF EXISTS
    (
        SELECT 1
        FROM #Targets t
        LEFT JOIN
        (
            SELECT
                user_id,
                COUNT(*) AS parent_count,
                SUM(child_count) AS total_child_count,
                SUM(CASE WHEN child_count = 16
                              AND ag_count = 1
                              AND scl_count = 1
                              AND other_package_count = 14
                         THEN 1 ELSE 0 END) AS canonical_parent_count,
                SUM(CASE WHEN child_count = 2
                              AND ag_count = 1
                              AND scl_count = 1
                              AND other_package_count = 0
                         THEN 1 ELSE 0 END) AS duplicate_parent_count,
                SUM(CASE WHEN (child_count = 16
                                    AND ag_count = 1
                                    AND scl_count = 1
                                    AND other_package_count = 14)
                               OR (child_count = 2
                                    AND ag_count = 1
                                    AND scl_count = 1
                                    AND other_package_count = 0)
                         THEN 0 ELSE 1 END) AS invalid_parent_count,
                SUM(mismatched_owner_count) AS mismatched_owner_count
            FROM #ParentSummary
            GROUP BY user_id
        ) p
            ON p.user_id = t.user_id
        WHERE ISNULL(p.parent_count, 0) <> t.expected_parent_count
           OR ISNULL(p.total_child_count, 0) <> t.expected_child_count
           OR ISNULL(p.canonical_parent_count, 0) <> 1
           OR ISNULL(p.duplicate_parent_count, 0) <> t.expected_parent_count - 1
           OR ISNULL(p.invalid_parent_count, 0) <> 0
           OR ISNULL(p.mismatched_owner_count, 0) <> 0
    )
        THROW 51004, 'Safety stop: capacity parent/child lineage differs from the reviewed snapshot.', 1;

    CREATE TABLE #CanonicalParent
    (
        user_id int NOT NULL PRIMARY KEY,
        capacity_id int NOT NULL UNIQUE
    );

    INSERT INTO #CanonicalParent (user_id, capacity_id)
    SELECT user_id, MIN(capacity_id)
    FROM #ParentSummary
    WHERE child_count = 16
      AND ag_count = 1
      AND scl_count = 1
      AND other_package_count = 14
    GROUP BY user_id
    HAVING COUNT(*) = 1;

    IF (SELECT COUNT(*) FROM #CanonicalParent) <> 2
        THROW 51005, 'Safety stop: could not identify exactly one canonical parent for each reviewed account.', 1;

    IF EXISTS
    (
        SELECT cp.user_id, cp.package_name
        FROM dbo.capacity_package cp WITH (UPDLOCK, HOLDLOCK)
        INNER JOIN #Targets t ON t.user_id = cp.user_id
        WHERE cp.package_name NOT IN (N'AG', N'SCL')
        GROUP BY cp.user_id, cp.package_name
        HAVING COUNT(*) > 1
    )
        THROW 51013, 'Safety stop: a duplicate non-AG/SCL package key exists for a reviewed account.', 1;

    /*
      Validate every AG/SCL copy before deciding which child rows are extras.
      Owner-confirmed signup rule: both AG and SCL must represent one unused unit.
    */
    IF EXISTS
    (
        SELECT 1
        FROM #Targets t
        CROSS JOIN (VALUES (N'AG'), (N'SCL')) v(package_name)
        LEFT JOIN
        (
            SELECT
                cp.user_id,
                cp.package_name,
                COUNT(*) AS copy_count,
                SUM
                (
                    CASE
                        WHEN cp.package_name = N'AG'
                             AND ISNULL(cp.total_allowed, -999) = 1
                             AND ISNULL(cp.allowed, -999) = 1
                             AND ISNULL(cp.used, -999) = 0 THEN 0
                        WHEN cp.package_name = N'SCL'
                             AND ISNULL(cp.total_allowed, -999) = 1
                             AND ISNULL(cp.allowed, -999) = 1
                             AND ISNULL(cp.used, -999) = 0 THEN 0
                        ELSE 1
                    END
                ) AS invalid_balance_count
            FROM dbo.capacity_package cp WITH (UPDLOCK, HOLDLOCK)
            INNER JOIN #Targets tt ON tt.user_id = cp.user_id
            WHERE cp.package_name IN (N'AG', N'SCL')
            GROUP BY cp.user_id, cp.package_name
        ) s
            ON s.user_id = t.user_id
           AND s.package_name = v.package_name
        WHERE ISNULL(s.copy_count, 0) <> t.expected_parent_count
           OR ISNULL(s.invalid_balance_count, 0) <> 0
    )
        THROW 51006, 'Safety stop: expected one unused AG and one unused SCL signup entitlement per account; current rows do not match the owner-confirmed rule.', 1;

    /*
      Confirm the 14 PSY children on each canonical parent still have zero
      initial capacity. These rows are never candidates for deletion.
    */
    IF EXISTS
    (
        SELECT 1
        FROM dbo.capacity_package cp WITH (UPDLOCK, HOLDLOCK)
        INNER JOIN #CanonicalParent c
            ON c.user_id = cp.user_id
           AND c.capacity_id = cp.capacity_id
        WHERE cp.package_name NOT IN (N'AG', N'SCL')
          AND
          (
              ISNULL(cp.total_allowed, -999) <> 0
              OR ISNULL(cp.allowed, -999) <> 0
              OR ISNULL(cp.used, -999) <> 0
          )
    )
        THROW 51007, 'Safety stop: a PSY sibling on a canonical parent has a nonzero or NULL balance.', 1;

    CREATE TABLE #DeleteCandidates
    (
        capacity_package_id int NOT NULL PRIMARY KEY,
        user_id int NOT NULL,
        capacity_id int NOT NULL,
        package_name nvarchar(50) NOT NULL,
        total_allowed int NULL,
        allowed int NULL,
        used int NULL
    );

    INSERT INTO #DeleteCandidates
        (capacity_package_id, user_id, capacity_id, package_name, total_allowed, allowed, used)
    SELECT
        cp.capacity_package_id,
        cp.user_id,
        cp.capacity_id,
        cp.package_name,
        cp.total_allowed,
        cp.allowed,
        cp.used
    FROM dbo.capacity_package cp WITH (UPDLOCK, HOLDLOCK)
    INNER JOIN #CanonicalParent c
        ON c.user_id = cp.user_id
    WHERE cp.package_name IN (N'AG', N'SCL')
      AND cp.capacity_id <> c.capacity_id;

    IF (SELECT COUNT(*) FROM #DeleteCandidates) <> 8
        THROW 51008, 'Safety stop: expected exactly eight extra AG/SCL child rows; candidate count differs.', 1;

    IF EXISTS
    (
        SELECT 1
        FROM dbo.capacity_logs l
        INNER JOIN #DeleteCandidates d
            ON d.capacity_package_id = l.capacity_package_id
    )
        THROW 51009, 'Safety stop: a candidate package row is referenced by dbo.capacity_logs.', 1;

    /*
      If the future payment-allocation table exists without a declared FK,
      still check for direct references to candidate package IDs.
    */
    IF OBJECT_ID(N'dbo.capacity_allocation', N'U') IS NOT NULL
    BEGIN
        DECLARE @AllocationReferenceSql nvarchar(max) =
            N'IF EXISTS
              (
                  SELECT 1
                  FROM dbo.capacity_allocation a
                  INNER JOIN #DeleteCandidates d
                      ON d.capacity_package_id = a.capacity_package_id
              )
              THROW 51010, ''Safety stop: a candidate package row is referenced by dbo.capacity_allocation.'', 1;';
        EXEC sys.sp_executesql @AllocationReferenceSql;
    END;

    CREATE TABLE #DeletedRows
    (
        capacity_package_id int NOT NULL,
        user_id int NOT NULL,
        capacity_id int NOT NULL,
        package_name nvarchar(50) NOT NULL,
        total_allowed int NULL,
        allowed int NULL,
        used int NULL
    );

    SELECT
        N'PREVIEW CANDIDATE — no rows deleted yet' AS result_type,
        capacity_package_id,
        user_id,
        capacity_id,
        package_name,
        total_allowed,
        allowed,
        used
    FROM #DeleteCandidates
    ORDER BY user_id, package_name, capacity_package_id;

    IF @Apply = 1
    BEGIN
        DELETE cp
        OUTPUT
            DELETED.capacity_package_id,
            DELETED.user_id,
            DELETED.capacity_id,
            DELETED.package_name,
            DELETED.total_allowed,
            DELETED.allowed,
            DELETED.used
        INTO #DeletedRows
        FROM dbo.capacity_package cp
        INNER JOIN #DeleteCandidates d
            ON d.capacity_package_id = cp.capacity_package_id;

        SET @DeletedCount = @@ROWCOUNT;

        IF @DeletedCount <> 8
            THROW 51011, 'Safety stop: deleted row count was not exactly eight.', 1;

        /*
          Post-delete assertion: exactly one AG and one SCL remain per account,
          with the owner-confirmed initial balances.
        */
        IF EXISTS
        (
            SELECT 1
            FROM #Targets t
            CROSS JOIN (VALUES (N'AG'), (N'SCL')) v(package_name)
            LEFT JOIN
            (
                SELECT
                    user_id,
                    package_name,
                    COUNT(*) AS remaining_count,
                    MAX(total_allowed) AS total_allowed,
                    MAX(allowed) AS allowed,
                    MAX(used) AS used
                FROM dbo.capacity_package
                WHERE user_id IN (SELECT user_id FROM #Targets)
                  AND package_name IN (N'AG', N'SCL')
                GROUP BY user_id, package_name
            ) r
                ON r.user_id = t.user_id
               AND r.package_name = v.package_name
            WHERE ISNULL(r.remaining_count, 0) <> 1
               OR (v.package_name = N'AG' AND
                   (ISNULL(r.total_allowed, -999) <> 0
                    OR ISNULL(r.allowed, -999) <> 0
                    OR ISNULL(r.used, -999) <> 0))
               OR (v.package_name = N'SCL' AND
                   (ISNULL(r.total_allowed, -999) <> 1
                    OR ISNULL(r.allowed, -999) <> 1
                    OR ISNULL(r.used, -999) <> 0))
        )
            THROW 51012, 'Safety stop: post-delete AG/SCL validation failed.', 1;
    END;

    SELECT
        CASE WHEN @Apply = 1 THEN N'DELETED — transaction still open'
             ELSE N'PREVIEW ONLY — transaction will be rolled back'
        END AS result_type,
        @Apply AS apply_mode,
        @DeletedCount AS deleted_rows,
        @@TRANCOUNT AS open_transaction_count;

    SELECT
        N'BEFORE-IMAGE / DELETED ROWS' AS result_type,
        capacity_package_id,
        user_id,
        capacity_id,
        package_name,
        total_allowed,
        allowed,
        used
    FROM #DeletedRows
    ORDER BY user_id, package_name, capacity_package_id;

    SELECT
        N'CURRENT AG/SCL ROWS INSIDE THIS TRANSACTION' AS result_type,
        cp.capacity_package_id,
        cp.user_id,
        cp.capacity_id,
        cp.package_name,
        cp.total_allowed,
        cp.allowed,
        cp.used
    FROM dbo.capacity_package cp
    INNER JOIN #Targets t ON t.user_id = cp.user_id
    WHERE cp.package_name IN (N'AG', N'SCL')
    ORDER BY cp.user_id, cp.package_name, cp.capacity_package_id;

    SELECT
        N'PARENT ROWS — ALL PRESERVED' AS result_type,
        user_id,
        capacity_id,
        child_count,
        ag_count,
        scl_count,
        other_package_count
    FROM #ParentSummary
    ORDER BY user_id, capacity_id;

    SELECT
        N'REMAINING GLOBAL DUPLICATE NATURAL KEYS — MIGRATION GATE' AS result_type,
        user_id,
        package_name,
        COUNT(*) AS duplicate_count
    FROM dbo.capacity_package
    WHERE user_id IS NOT NULL
      AND package_name IS NOT NULL
    GROUP BY user_id, package_name
    HAVING COUNT(*) > 1
    ORDER BY user_id, package_name;

    IF @Apply = 0
    BEGIN
        ROLLBACK TRANSACTION;
        SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
        PRINT 'Preview completed. No database rows were changed; transaction rolled back.';
    END
    ELSE
    BEGIN
        PRINT 'Eight package rows were deleted inside an OPEN transaction. Inspect results, then COMMIT or ROLLBACK in this same session.';
        PRINT 'Do not close this connection before deciding. Closing it will roll back the open transaction.';
        SELECT @@TRANCOUNT AS transaction_count_must_remain_open;
    END;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0
        ROLLBACK TRANSACTION;

    THROW;
END CATCH;
GO

/*
After an @Apply = 1 run, execute ONE of these in the same SSMS session:

    COMMIT TRANSACTION;

or

    ROLLBACK TRANSACTION;

After the transaction is resolved, restore the session isolation level:

    SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
*/
