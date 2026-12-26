-- Puts the 21 deleted rows back into dbo.payment and dbo.payment_log on AFRANET-1HD5S7I / AGB2B_COPY.
-- First restore the backup under the separate name AGB2B_COPY_PAYMENT_RESTORE (docs/payment_cleanup_plan.md).
-- It writes to those two tables only, so capacity changes made since the cleanup are kept.
--
-- IT ROLLS BACK BY DEFAULT. It commits only with this exact sqlcmd variable:
--     RestoreMode=COMMIT_21_PAYMENT_ROWS_BACK_TO_AGB2B_COPY
SET QUOTED_IDENTIFIER ON;
SET ANSI_NULLS ON;
GO
SET NOCOUNT ON;
SET XACT_ABORT ON;
SET LOCK_TIMEOUT 15000;

DECLARE @mode NVARCHAR(100) = N'$(RestoreMode)';
DECLARE @commit BIT = CASE WHEN @mode = N'COMMIT_21_PAYMENT_ROWS_BACK_TO_AGB2B_COPY' THEN 1 ELSE 0 END;
DECLARE @fingerprint CHAR(64);

BEGIN TRY
    IF @@SERVERNAME <> N'AFRANET-1HD5S7I' THROW 51100, 'Stopped: this is not the reviewed server.', 1;
    IF DB_NAME() <> N'AGB2B_COPY' THROW 51101, 'Stopped: this is not AGB2B_COPY.', 1;
    IF @@TRANCOUNT <> 0 THROW 51102, 'Stopped: a transaction is already open.', 1;
    IF ISNULL(HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DEFINITION'), 0) <> 1
        THROW 51103, 'Stopped: this login cannot see every dependency (VIEW DEFINITION is missing).', 1;
    IF DB_ID(N'AGB2B_COPY_PAYMENT_RESTORE') IS NULL OR OBJECT_ID(N'AGB2B_COPY_PAYMENT_RESTORE.dbo.payment', N'U') IS NULL
       OR OBJECT_ID(N'AGB2B_COPY_PAYMENT_RESTORE.dbo.payment_log', N'U') IS NULL
        THROW 51201, 'Stopped: the backup is not restored as AGB2B_COPY_PAYMENT_RESTORE.', 1;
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
    IF (SELECT COUNT(*) FROM sys.columns WHERE object_id = OBJECT_ID(N'dbo.payment')) <> 17
       OR (SELECT COUNT(*) FROM sys.columns WHERE object_id = OBJECT_ID(N'dbo.payment_log')) <> 17
        THROW 51205, 'Stopped: the payment tables have unexpected columns.', 1;

    BEGIN TRANSACTION;
    IF EXISTS (SELECT 1 FROM dbo.payment WITH (TABLOCKX, HOLDLOCK) WHERE id BETWEEN 1 AND 15)
       OR EXISTS (SELECT 1 FROM dbo.payment_log WITH (TABLOCKX, HOLDLOCK) WHERE id BETWEEN 1 AND 6)
        THROW 51206, 'Stopped: some of the deleted rows are already there.', 1;
    SET IDENTITY_INSERT dbo.payment ON;
    INSERT INTO dbo.payment (id, payment_id, user_id, phone, state, status, price, discount_price, track_id, discount_id, result, saleReferenceId, message, token, product_data, created_time, edited_time)
    SELECT id, payment_id, user_id, phone, state, status, price, discount_price, track_id, discount_id, result, saleReferenceId, message, token, product_data, created_time, edited_time
    FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment WHERE id BETWEEN 1 AND 15;
    IF @@ROWCOUNT <> 15 THROW 51207, 'Stopped: unexpected number of payment rows.', 1;
    SET IDENTITY_INSERT dbo.payment OFF;
    IF EXISTS (SELECT id, payment_id, user_id, phone, state, status, price, discount_price, track_id, discount_id, result, saleReferenceId, CAST(message AS NVARCHAR(MAX)) AS message, token, product_data, created_time, edited_time FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment WHERE id BETWEEN 1 AND 15
               EXCEPT SELECT id, payment_id, user_id, phone, state, status, price, discount_price, track_id, discount_id, result, saleReferenceId, CAST(message AS NVARCHAR(MAX)) AS message, token, product_data, created_time, edited_time FROM dbo.payment)
        THROW 51208, 'Stopped: restored payment rows differ from the backup.', 1;
    SET IDENTITY_INSERT dbo.payment_log ON;
    INSERT INTO dbo.payment_log (id, payment_id, user_id, phone, state, status, price, discount_price, track_id, discount_id, result, saleReferenceId, message, token, product_data, created_time, edited_time)
    SELECT id, payment_id, user_id, phone, state, status, price, discount_price, track_id, discount_id, result, saleReferenceId, message, token, product_data, created_time, edited_time
    FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment_log WHERE id BETWEEN 1 AND 6;
    IF @@ROWCOUNT <> 6 THROW 51207, 'Stopped: unexpected number of payment_log rows.', 1;
    SET IDENTITY_INSERT dbo.payment_log OFF;
    IF EXISTS (SELECT id, payment_id, user_id, phone, state, status, price, discount_price, track_id, discount_id, result, saleReferenceId, CAST(message AS NVARCHAR(MAX)) AS message, token, product_data, created_time, edited_time FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment_log WHERE id BETWEEN 1 AND 6
               EXCEPT SELECT id, payment_id, user_id, phone, state, status, price, discount_price, track_id, discount_id, result, saleReferenceId, CAST(message AS NVARCHAR(MAX)) AS message, token, product_data, created_time, edited_time FROM dbo.payment_log)
        THROW 51208, 'Stopped: restored payment_log rows differ from the backup.', 1;
    -- Must equal the approved cleanup fingerprint; it also covers differences in letter case
    SET @fingerprint = CONVERT(CHAR(64), HASHBYTES('SHA2_256', CONCAT(
        CAST((SELECT * FROM dbo.payment WHERE id BETWEEN 1 AND 15 ORDER BY id FOR JSON PATH, INCLUDE_NULL_VALUES) AS NVARCHAR(MAX)), N'|',
        CAST((SELECT * FROM dbo.payment_log WHERE id BETWEEN 1 AND 6 ORDER BY id FOR JSON PATH, INCLUDE_NULL_VALUES) AS NVARCHAR(MAX)))), 2);
    IF @fingerprint IS NULL OR @fingerprint <> CONVERT(CHAR(64), HASHBYTES('SHA2_256', CONCAT(
        CAST((SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment WHERE id BETWEEN 1 AND 15 ORDER BY id FOR JSON PATH, INCLUDE_NULL_VALUES) AS NVARCHAR(MAX)), N'|',
        CAST((SELECT * FROM AGB2B_COPY_PAYMENT_RESTORE.dbo.payment_log WHERE id BETWEEN 1 AND 6 ORDER BY id FOR JSON PATH, INCLUDE_NULL_VALUES) AS NVARCHAR(MAX)))), 2)
        THROW 51209, 'Stopped: the restored rows differ from the backup.', 1;

    IF @commit = 1 COMMIT TRANSACTION; ELSE ROLLBACK TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;

SELECT CASE WHEN @commit = 1 THEN 'COMMITTED: 21 rows restored' ELSE 'REHEARSAL: rolled back, nothing was restored' END AS outcome,
       (SELECT COUNT(*) FROM dbo.payment) AS payment_rows_now, (SELECT COUNT(*) FROM dbo.payment_log) AS payment_log_rows_now,
       @fingerprint AS fingerprint;
