-- Read-only. Compares AGB2B_COPY with its backup after a test restore as AGB2B_COPY_PAYMENT_RESTORE.
-- Run it on AFRANET-1HD5S7I / AGB2B_COPY while the test APIs are still stopped (docs/payment_cleanup_plan.md).
-- It prints table names, counts, the backup file and time, and the fingerprint of the 21 payment rows.
SET NOCOUNT ON;
SET XACT_ABORT ON;
SET LOCK_TIMEOUT 15000;

DECLARE @live CHAR(64), @restored CHAR(64);
DECLARE @report TABLE (table_name SYSNAME, live_rows INT, backup_rows INT, result VARCHAR(20));

BEGIN TRY
    IF @@SERVERNAME <> N'AFRANET-1HD5S7I' THROW 51100, 'Stopped: this is not the reviewed server.', 1;
    IF DB_NAME() <> N'AGB2B_COPY' THROW 51101, 'Stopped: this is not AGB2B_COPY.', 1;
    IF DB_ID(N'AGB2B_COPY_PAYMENT_RESTORE') IS NULL
        THROW 51301, 'Stopped: the backup is not restored as AGB2B_COPY_PAYMENT_RESTORE.', 1;
    -- The latest recorded restore under that name must come from a backup of AGB2B_COPY on this server
    IF NOT EXISTS (
        SELECT 1 FROM msdb.dbo.restorehistory h JOIN msdb.dbo.backupset b ON b.backup_set_id = h.backup_set_id
        WHERE h.restore_history_id = (SELECT MAX(restore_history_id) FROM msdb.dbo.restorehistory
                                      WHERE destination_database_name = N'AGB2B_COPY_PAYMENT_RESTORE')
          AND b.database_name = N'AGB2B_COPY' AND b.server_name = @@SERVERNAME)
        THROW 51302, 'Stopped: AGB2B_COPY_PAYMENT_RESTORE was not restored from a backup of AGB2B_COPY.', 1;

    SET @live = CONVERT(CHAR(64), HASHBYTES('SHA2_256', CONCAT(
        CAST((SELECT * FROM dbo.payment WHERE id BETWEEN 1 AND 15 ORDER BY id FOR JSON PATH, INCLUDE_NULL_VALUES) AS NVARCHAR(MAX)), N'|',
        CAST((SELECT * FROM dbo.payment_log WHERE id BETWEEN 1 AND 6 ORDER BY id FOR JSON PATH, INCLUDE_NULL_VALUES) AS NVARCHAR(MAX)))), 2);
    SET @restored = CONVERT(CHAR(64), HASHBYTES('SHA2_256', CONCAT(
        CAST((SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment WHERE id BETWEEN 1 AND 15 ORDER BY id FOR JSON PATH, INCLUDE_NULL_VALUES) AS NVARCHAR(MAX)), N'|',
        CAST((SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment_log WHERE id BETWEEN 1 AND 6 ORDER BY id FOR JSON PATH, INCLUDE_NULL_VALUES) AS NVARCHAR(MAX)))), 2);
    INSERT INTO @report SELECT N'payment', (SELECT COUNT(*) FROM dbo.payment), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment),
        CASE WHEN @live = @restored THEN 'same' ELSE 'DIFFERENT' END;
    INSERT INTO @report SELECT N'payment_log', (SELECT COUNT(*) FROM dbo.payment_log), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment_log),
        CASE WHEN @live = @restored THEN 'same' ELSE 'DIFFERENT' END;
    INSERT INTO @report SELECT N'capacity', (SELECT COUNT(*) FROM dbo.capacity), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.capacity),
        CASE WHEN EXISTS (SELECT * FROM dbo.capacity EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.capacity)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.capacity EXCEPT SELECT * FROM dbo.capacity) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'capacity_package', (SELECT COUNT(*) FROM dbo.capacity_package), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.capacity_package),
        CASE WHEN EXISTS (SELECT * FROM dbo.capacity_package EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.capacity_package)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.capacity_package EXCEPT SELECT * FROM dbo.capacity_package) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'capacity_logs', (SELECT COUNT(*) FROM dbo.capacity_logs), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.capacity_logs),
        CASE WHEN EXISTS (SELECT * FROM dbo.capacity_logs EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.capacity_logs)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.capacity_logs EXCEPT SELECT * FROM dbo.capacity_logs) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'student_package_access', (SELECT COUNT(*) FROM dbo.student_package_access), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.student_package_access),
        CASE WHEN EXISTS (SELECT * FROM dbo.student_package_access EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.student_package_access)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.student_package_access EXCEPT SELECT * FROM dbo.student_package_access) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'purchase_order', (SELECT COUNT(*) FROM dbo.purchase_order), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.purchase_order),
        CASE WHEN EXISTS (SELECT * FROM dbo.purchase_order EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.purchase_order)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.purchase_order EXCEPT SELECT * FROM dbo.purchase_order) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'purchase_order_item', (SELECT COUNT(*) FROM dbo.purchase_order_item), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.purchase_order_item),
        CASE WHEN EXISTS (SELECT * FROM dbo.purchase_order_item EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.purchase_order_item)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.purchase_order_item EXCEPT SELECT * FROM dbo.purchase_order_item) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'payment_attempt', (SELECT COUNT(*) FROM dbo.payment_attempt), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment_attempt),
        CASE WHEN EXISTS (SELECT * FROM dbo.payment_attempt EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment_attempt)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment_attempt EXCEPT SELECT * FROM dbo.payment_attempt) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'payment_verification', (SELECT COUNT(*) FROM dbo.payment_verification), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment_verification),
        CASE WHEN EXISTS (SELECT * FROM dbo.payment_verification EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment_verification)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment_verification EXCEPT SELECT * FROM dbo.payment_verification) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'capacity_allocation', (SELECT COUNT(*) FROM dbo.capacity_allocation), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.capacity_allocation),
        CASE WHEN EXISTS (SELECT * FROM dbo.capacity_allocation EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.capacity_allocation)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.capacity_allocation EXCEPT SELECT * FROM dbo.capacity_allocation) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'nama_account_policy', (SELECT COUNT(*) FROM dbo.nama_account_policy), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_account_policy),
        CASE WHEN EXISTS (SELECT * FROM dbo.nama_account_policy EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_account_policy)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_account_policy EXCEPT SELECT * FROM dbo.nama_account_policy) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'nama_request', (SELECT COUNT(*) FROM dbo.nama_request), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_request),
        CASE WHEN EXISTS (SELECT * FROM dbo.nama_request EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_request)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_request EXCEPT SELECT * FROM dbo.nama_request) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'nama_assignment', (SELECT COUNT(*) FROM dbo.nama_assignment), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_assignment),
        CASE WHEN EXISTS (SELECT * FROM dbo.nama_assignment EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_assignment)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_assignment EXCEPT SELECT * FROM dbo.nama_assignment) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'nama_entitlement', (SELECT COUNT(*) FROM dbo.nama_entitlement), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_entitlement),
        CASE WHEN EXISTS (SELECT * FROM dbo.nama_entitlement EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_entitlement)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_entitlement EXCEPT SELECT * FROM dbo.nama_entitlement) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'nama_package_attempt', (SELECT COUNT(*) FROM dbo.nama_package_attempt), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_package_attempt),
        CASE WHEN EXISTS (SELECT * FROM dbo.nama_package_attempt EXCEPT SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_package_attempt)
               OR EXISTS (SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.nama_package_attempt EXCEPT SELECT * FROM dbo.nama_package_attempt) THEN 'DIFFERENT' ELSE 'same' END;
    INSERT INTO @report SELECT N'stu.access', (SELECT COUNT(*) FROM dbo.stu), (SELECT COUNT(*) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.stu),
        CASE WHEN EXISTS (SELECT user_id, CAST(access AS NVARCHAR(MAX)) FROM dbo.stu EXCEPT SELECT user_id, CAST(access AS NVARCHAR(MAX)) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.stu)
               OR EXISTS (SELECT user_id, CAST(access AS NVARCHAR(MAX)) FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.stu EXCEPT SELECT user_id, CAST(access AS NVARCHAR(MAX)) FROM dbo.stu) THEN 'DIFFERENT' ELSE 'same' END;
    SELECT table_name, live_rows, backup_rows, result FROM @report;
    IF EXISTS (SELECT 1 FROM @report WHERE result <> 'same' OR live_rows <> backup_rows)
        THROW 51303, 'Stopped: the restored backup differs from AGB2B_COPY.', 1;
END TRY
BEGIN CATCH
    THROW;
END CATCH;

SELECT TOP (1) 'BACKUP MATCHES AGB2B_COPY' AS outcome, @restored AS fingerprint, b.backup_finish_date, f.physical_device_name AS backup_file
FROM msdb.dbo.restorehistory h JOIN msdb.dbo.backupset b ON b.backup_set_id = h.backup_set_id
JOIN msdb.dbo.backupmediafamily f ON f.media_set_id = b.media_set_id
WHERE h.destination_database_name = N'AGB2B_COPY_PAYMENT_RESTORE' ORDER BY h.restore_history_id DESC;
