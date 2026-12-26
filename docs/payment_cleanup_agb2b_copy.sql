-- Deletes the 21 reviewed rows of dbo.payment (ids 1-15) and dbo.payment_log (ids 1-6) on
-- AFRANET-1HD5S7I / AGB2B_COPY, and nothing else. See docs/payment_cleanup_plan.md.
--
-- IT ROLLS BACK BY DEFAULT, but a rehearsal really runs the DELETE inside its transaction and holds
-- table locks until it rolls back. It commits only with both of these sqlcmd variables:
--     CleanupMode=COMMIT_21_PAYMENT_ROWS_ON_AGB2B_COPY
--     ApprovedFingerprint=<the 64 characters printed by the approved rehearsal>
-- For a rehearsal use CleanupMode=REHEARSAL ApprovedFingerprint=NONE.
--
-- The fingerprint is one SHA-256 over every column of the 21 rows. The assessment recorded only counts,
-- so it proves "unchanged since the rehearsal", not "unchanged since the assessment".
-- The backup check below reads msdb records only. It does not prove that the file exists, passes
-- RESTORE VERIFYONLY or can be restored; docs/payment_cleanup_plan.md has the steps for that.
-- The output holds only table names, counts and the fingerprint.
SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO
SET NOCOUNT ON;
SET XACT_ABORT ON;
SET LOCK_TIMEOUT 15000;

DECLARE @mode NVARCHAR(100) = N'$(CleanupMode)';
DECLARE @commit BIT = CASE WHEN @mode = N'COMMIT_21_PAYMENT_ROWS_ON_AGB2B_COPY' THEN 1 ELSE 0 END;
DECLARE @approved NVARCHAR(100) = N'$(ApprovedFingerprint)', @fingerprint CHAR(64);
DECLARE @payments INT, @logs INT, @before INT, @after INT;
DECLARE @report TABLE (table_name SYSNAME, rows_before INT, rows_after INT, result VARCHAR(20));

BEGIN TRY
    -- 1. The reviewed place, seen with enough rights
    IF @@SERVERNAME <> N'AFRANET-1HD5S7I' THROW 51100, 'Stopped: this is not the reviewed server.', 1;
    IF DB_NAME() <> N'AGB2B_COPY' THROW 51101, 'Stopped: this is not AGB2B_COPY.', 1;
    IF @@TRANCOUNT <> 0 THROW 51102, 'Stopped: a transaction is already open.', 1;
    IF ISNULL(HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DEFINITION'), 0) <> 1
        THROW 51103, 'Stopped: this login cannot see every dependency (VIEW DEFINITION is missing).', 1;
    IF EXISTS (SELECT 1 FROM (VALUES
        (N'capacity'),
        (N'capacity_package'),
        (N'capacity_logs'),
        (N'student_package_access'),
        (N'purchase_order'),
        (N'purchase_order_item'),
        (N'payment_attempt'),
        (N'payment_verification'),
        (N'capacity_allocation'),
        (N'nama_account_policy'),
        (N'nama_request'),
        (N'nama_assignment'),
        (N'nama_entitlement'),
        (N'nama_package_attempt'),
        (N'stu')) AS needed(name) WHERE OBJECT_ID(N'dbo.' + name, N'U') IS NULL)
        THROW 51108, 'Stopped: a protected table is missing.', 1;

    -- 2. No unexpected dependencies
    IF OBJECT_ID(N'dbo.payment', N'U') IS NULL OR OBJECT_ID(N'dbo.payment_log', N'U') IS NULL
        THROW 51104, 'Stopped: payment or payment_log is not a table of this database.', 1;
    IF EXISTS (SELECT 1 FROM sys.foreign_keys
               WHERE parent_object_id IN (OBJECT_ID(N'dbo.payment'), OBJECT_ID(N'dbo.payment_log'))
                  OR referenced_object_id IN (OBJECT_ID(N'dbo.payment'), OBJECT_ID(N'dbo.payment_log')))
        THROW 51105, 'Stopped: a foreign key now involves payment or payment_log.', 1;
    IF EXISTS (SELECT 1 FROM sys.triggers WHERE parent_id IN (OBJECT_ID(N'dbo.payment'), OBJECT_ID(N'dbo.payment_log')))
        THROW 51106, 'Stopped: a trigger now exists on payment or payment_log.', 1;
    IF EXISTS (SELECT 1 FROM sys.sql_expression_dependencies WHERE referenced_entity_name IN (N'payment', N'payment_log'))
        THROW 51107, 'Stopped: other database code now uses payment or payment_log.', 1;
    IF EXISTS (SELECT 1 FROM sys.tables WHERE object_id IN (OBJECT_ID(N'dbo.payment'), OBJECT_ID(N'dbo.payment_log'))
               AND (is_published = 1 OR is_tracked_by_cdc = 1 OR temporal_type <> 0))
        THROW 51109, 'Stopped: payment or payment_log is replicated, tracked or versioned.', 1;

    -- 3. A commit needs a recent backup on record (metadata only; the file itself is not checked here)
    IF @commit = 1 AND NOT EXISTS (
        SELECT 1 FROM msdb.dbo.backupset b JOIN sys.databases d ON d.name = b.database_name
        WHERE b.database_name = DB_NAME() AND b.server_name = @@SERVERNAME AND b.type = 'D'
          AND b.is_copy_only = 1 AND b.has_backup_checksums = 1 AND b.is_damaged = 0
          AND b.backup_start_date >= d.create_date AND b.backup_finish_date >= DATEADD(HOUR, -24, GETDATE()))
        THROW 51110, 'Stopped: no COPY_ONLY backup with CHECKSUM on record from the last 24 hours.', 1;

    BEGIN TRANSACTION;

    -- 4. Lock the two tables, then check ids and result counts against the assessment
    SELECT @payments = COUNT(*) FROM dbo.payment WITH (TABLOCKX, HOLDLOCK);
    SELECT @logs = COUNT(*) FROM dbo.payment_log WITH (TABLOCKX, HOLDLOCK);
    IF @payments <> 15 OR @logs <> 6
       OR (SELECT COUNT(*) FROM dbo.payment WHERE id BETWEEN 1 AND 15) <> 15
       OR (SELECT COUNT(*) FROM dbo.payment_log WHERE id BETWEEN 1 AND 6) <> 6
       OR (SELECT COUNT(*) FROM dbo.payment WHERE state = N'MellatNotPay' AND status = N'FAILED') <> 5
       OR (SELECT COUNT(*) FROM dbo.payment WHERE state = N'MellatSettle' AND status = N'SUCCESS') <> 1
       OR (SELECT COUNT(*) FROM dbo.payment WHERE state = N'SendPaymentGateway' AND status = N'PEND') <> 9
       OR (SELECT COUNT(*) FROM dbo.payment_log WHERE state = N'MellatNotPay' AND status = N'FAILED') <> 5
       OR (SELECT COUNT(*) FROM dbo.payment_log WHERE state = N'MellatSettle' AND status = N'SUCCESS') <> 1
        THROW 51111, 'Stopped: payment or payment_log ids or result counts differ from the assessment.', 1;
    -- Every column of the 21 rows must be what the approved rehearsal saw
    SET @fingerprint = CONVERT(CHAR(64), HASHBYTES('SHA2_256', CONCAT(
        CAST((SELECT * FROM dbo.payment WHERE id BETWEEN 1 AND 15 ORDER BY id FOR JSON PATH, INCLUDE_NULL_VALUES) AS NVARCHAR(MAX)), N'|',
        CAST((SELECT * FROM dbo.payment_log WHERE id BETWEEN 1 AND 6 ORDER BY id FOR JSON PATH, INCLUDE_NULL_VALUES) AS NVARCHAR(MAX)))), 2);
    IF @fingerprint IS NULL THROW 51116, 'Stopped: the fingerprint could not be calculated.', 1;
    IF (@commit = 1 OR @approved <> N'NONE') AND @approved <> @fingerprint
        THROW 51117, 'Stopped: the 21 rows are not the ones in the approved rehearsal.', 1;

    -- 5. Copy every protected table; the shared locks keep others from changing them until the end
    SELECT * INTO #capacity FROM dbo.capacity WITH (TABLOCK, HOLDLOCK);
    SELECT * INTO #capacity_package FROM dbo.capacity_package WITH (TABLOCK, HOLDLOCK);
    SELECT * INTO #capacity_logs FROM dbo.capacity_logs WITH (TABLOCK, HOLDLOCK);
    SELECT * INTO #student_package_access FROM dbo.student_package_access WITH (TABLOCK, HOLDLOCK);
    SELECT * INTO #purchase_order FROM dbo.purchase_order WITH (TABLOCK, HOLDLOCK);
    SELECT * INTO #purchase_order_item FROM dbo.purchase_order_item WITH (TABLOCK, HOLDLOCK);
    SELECT * INTO #payment_attempt FROM dbo.payment_attempt WITH (TABLOCK, HOLDLOCK);
    SELECT * INTO #payment_verification FROM dbo.payment_verification WITH (TABLOCK, HOLDLOCK);
    SELECT * INTO #capacity_allocation FROM dbo.capacity_allocation WITH (TABLOCK, HOLDLOCK);
    SELECT * INTO #nama_account_policy FROM dbo.nama_account_policy WITH (TABLOCK, HOLDLOCK);
    SELECT * INTO #nama_request FROM dbo.nama_request WITH (TABLOCK, HOLDLOCK);
    SELECT * INTO #nama_assignment FROM dbo.nama_assignment WITH (TABLOCK, HOLDLOCK);
    SELECT * INTO #nama_entitlement FROM dbo.nama_entitlement WITH (TABLOCK, HOLDLOCK);
    SELECT * INTO #nama_package_attempt FROM dbo.nama_package_attempt WITH (TABLOCK, HOLDLOCK);
    SELECT user_id, CAST(access AS NVARCHAR(MAX)) AS access INTO #stu FROM dbo.stu WITH (TABLOCK, HOLDLOCK);
    IF EXISTS (SELECT 1 FROM #purchase_order) OR EXISTS (SELECT 1 FROM #purchase_order_item)
       OR EXISTS (SELECT 1 FROM #payment_attempt) OR EXISTS (SELECT 1 FROM #payment_verification)
       OR EXISTS (SELECT 1 FROM #capacity_allocation)
        THROW 51112, 'Stopped: the purchase tables are no longer empty.', 1;

    -- 6. Delete the reviewed rows only
    DELETE FROM dbo.payment WHERE id BETWEEN 1 AND 15;
    IF @@ROWCOUNT <> 15 THROW 51113, 'Stopped: unexpected number of payment rows.', 1;
    DELETE FROM dbo.payment_log WHERE id BETWEEN 1 AND 6;
    IF @@ROWCOUNT <> 6 THROW 51114, 'Stopped: unexpected number of payment_log rows.', 1;
    SELECT @after = COUNT(*) FROM dbo.payment;
    INSERT INTO @report VALUES (N'payment', @payments, @after, CASE WHEN @after = 0 THEN 'deleted' ELSE 'CHANGED' END);
    SELECT @after = COUNT(*) FROM dbo.payment_log;
    INSERT INTO @report VALUES (N'payment_log', @logs, @after, CASE WHEN @after = 0 THEN 'deleted' ELSE 'CHANGED' END);

    -- 7. Compare every protected table row by row, in both directions
    SELECT @before = COUNT(*) FROM #capacity; SELECT @after = COUNT(*) FROM dbo.capacity;
    INSERT INTO @report VALUES (N'capacity', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #capacity EXCEPT SELECT * FROM dbo.capacity)
        AND NOT EXISTS (SELECT * FROM dbo.capacity EXCEPT SELECT * FROM #capacity) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #capacity_package; SELECT @after = COUNT(*) FROM dbo.capacity_package;
    INSERT INTO @report VALUES (N'capacity_package', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #capacity_package EXCEPT SELECT * FROM dbo.capacity_package)
        AND NOT EXISTS (SELECT * FROM dbo.capacity_package EXCEPT SELECT * FROM #capacity_package) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #capacity_logs; SELECT @after = COUNT(*) FROM dbo.capacity_logs;
    INSERT INTO @report VALUES (N'capacity_logs', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #capacity_logs EXCEPT SELECT * FROM dbo.capacity_logs)
        AND NOT EXISTS (SELECT * FROM dbo.capacity_logs EXCEPT SELECT * FROM #capacity_logs) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #student_package_access; SELECT @after = COUNT(*) FROM dbo.student_package_access;
    INSERT INTO @report VALUES (N'student_package_access', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #student_package_access EXCEPT SELECT * FROM dbo.student_package_access)
        AND NOT EXISTS (SELECT * FROM dbo.student_package_access EXCEPT SELECT * FROM #student_package_access) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #purchase_order; SELECT @after = COUNT(*) FROM dbo.purchase_order;
    INSERT INTO @report VALUES (N'purchase_order', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #purchase_order EXCEPT SELECT * FROM dbo.purchase_order)
        AND NOT EXISTS (SELECT * FROM dbo.purchase_order EXCEPT SELECT * FROM #purchase_order) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #purchase_order_item; SELECT @after = COUNT(*) FROM dbo.purchase_order_item;
    INSERT INTO @report VALUES (N'purchase_order_item', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #purchase_order_item EXCEPT SELECT * FROM dbo.purchase_order_item)
        AND NOT EXISTS (SELECT * FROM dbo.purchase_order_item EXCEPT SELECT * FROM #purchase_order_item) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #payment_attempt; SELECT @after = COUNT(*) FROM dbo.payment_attempt;
    INSERT INTO @report VALUES (N'payment_attempt', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #payment_attempt EXCEPT SELECT * FROM dbo.payment_attempt)
        AND NOT EXISTS (SELECT * FROM dbo.payment_attempt EXCEPT SELECT * FROM #payment_attempt) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #payment_verification; SELECT @after = COUNT(*) FROM dbo.payment_verification;
    INSERT INTO @report VALUES (N'payment_verification', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #payment_verification EXCEPT SELECT * FROM dbo.payment_verification)
        AND NOT EXISTS (SELECT * FROM dbo.payment_verification EXCEPT SELECT * FROM #payment_verification) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #capacity_allocation; SELECT @after = COUNT(*) FROM dbo.capacity_allocation;
    INSERT INTO @report VALUES (N'capacity_allocation', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #capacity_allocation EXCEPT SELECT * FROM dbo.capacity_allocation)
        AND NOT EXISTS (SELECT * FROM dbo.capacity_allocation EXCEPT SELECT * FROM #capacity_allocation) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #nama_account_policy; SELECT @after = COUNT(*) FROM dbo.nama_account_policy;
    INSERT INTO @report VALUES (N'nama_account_policy', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #nama_account_policy EXCEPT SELECT * FROM dbo.nama_account_policy)
        AND NOT EXISTS (SELECT * FROM dbo.nama_account_policy EXCEPT SELECT * FROM #nama_account_policy) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #nama_request; SELECT @after = COUNT(*) FROM dbo.nama_request;
    INSERT INTO @report VALUES (N'nama_request', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #nama_request EXCEPT SELECT * FROM dbo.nama_request)
        AND NOT EXISTS (SELECT * FROM dbo.nama_request EXCEPT SELECT * FROM #nama_request) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #nama_assignment; SELECT @after = COUNT(*) FROM dbo.nama_assignment;
    INSERT INTO @report VALUES (N'nama_assignment', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #nama_assignment EXCEPT SELECT * FROM dbo.nama_assignment)
        AND NOT EXISTS (SELECT * FROM dbo.nama_assignment EXCEPT SELECT * FROM #nama_assignment) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #nama_entitlement; SELECT @after = COUNT(*) FROM dbo.nama_entitlement;
    INSERT INTO @report VALUES (N'nama_entitlement', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #nama_entitlement EXCEPT SELECT * FROM dbo.nama_entitlement)
        AND NOT EXISTS (SELECT * FROM dbo.nama_entitlement EXCEPT SELECT * FROM #nama_entitlement) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #nama_package_attempt; SELECT @after = COUNT(*) FROM dbo.nama_package_attempt;
    INSERT INTO @report VALUES (N'nama_package_attempt', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT * FROM #nama_package_attempt EXCEPT SELECT * FROM dbo.nama_package_attempt)
        AND NOT EXISTS (SELECT * FROM dbo.nama_package_attempt EXCEPT SELECT * FROM #nama_package_attempt) THEN 'unchanged' ELSE 'CHANGED' END);
    SELECT @before = COUNT(*) FROM #stu; SELECT @after = COUNT(*) FROM dbo.stu;
    INSERT INTO @report VALUES (N'stu.access', @before, @after, CASE WHEN @before = @after
        AND NOT EXISTS (SELECT user_id, access FROM #stu EXCEPT SELECT user_id, CAST(access AS NVARCHAR(MAX)) FROM dbo.stu)
        AND NOT EXISTS (SELECT user_id, CAST(access AS NVARCHAR(MAX)) FROM dbo.stu EXCEPT SELECT user_id, access FROM #stu)
        THEN 'unchanged' ELSE 'CHANGED' END);
    IF EXISTS (SELECT 1 FROM @report WHERE result = 'CHANGED')
        THROW 51115, 'Stopped: a protected table changed.', 1;

    -- 8. Keep the deletion only when it was explicitly requested
    IF @commit = 1 COMMIT TRANSACTION; ELSE ROLLBACK TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;

SELECT table_name, rows_before, rows_after, result FROM @report;
SELECT CASE WHEN @commit = 1 THEN 'COMMITTED: 21 rows deleted' ELSE 'REHEARSAL: rolled back, nothing was deleted' END AS outcome,
       (SELECT COUNT(*) FROM dbo.payment) AS payment_rows_now, (SELECT COUNT(*) FROM dbo.payment_log) AS payment_log_rows_now,
       @fingerprint AS fingerprint;
