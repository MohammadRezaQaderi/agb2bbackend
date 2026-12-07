/*
Source-only proposal. Do not execute until separately approved.

Apply in this order, in one SQL Server transaction:
  0. verify/add unique capacity_package (user_id, package_name) index
  1. purchase_order
  2. purchase_order_item, payment_attempt
  3. payment_verification
  4. capacity_allocation

Rollback: only after confirming all tables are empty and no application version
uses them, drop capacity_allocation, payment_verification, payment_attempt,
purchase_order_item, then purchase_order. Never drop or rewrite legacy payment,
payment_log, capacity_package, capacity_logs, or historical data.
Keep the capacity-package unique index if this script added it; it protects
existing entitlement consumers from duplicate purchaser/product rows.
No backfill is required; these tables contain only new purchases.
*/
SET XACT_ABORT ON;
BEGIN TRANSACTION;

IF EXISTS (
    SELECT 1
    FROM [dbo].[capacity_package]
    WHERE [user_id] IS NOT NULL AND [package_name] IS NOT NULL
    GROUP BY [user_id], [package_name]
    HAVING COUNT_BIG(*) > 1
)
BEGIN
    ;THROW 51000, 'Resolve duplicate capacity_package (user_id, package_name) rows before purchase-order migration.', 1;
END;

DECLARE @capacity_index_id INT;
SELECT TOP (1) @capacity_index_id = [index_id]
FROM sys.indexes
WHERE [object_id] = OBJECT_ID(N'[dbo].[capacity_package]')
  AND [name] = N'uq_capacity_package_user_package';

IF @capacity_index_id IS NOT NULL AND (
    NOT EXISTS (
        SELECT 1 FROM sys.indexes
        WHERE [object_id] = OBJECT_ID(N'[dbo].[capacity_package]')
          AND [index_id] = @capacity_index_id AND [is_unique] = 1
          AND [is_disabled] = 0
          AND (
              [filter_definition] IS NULL OR LOWER(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(
                  [filter_definition], '[', ''), ']', ''), '(', ''), ')', ''), ' ', ''))
                  = N'user_idisnotnullandpackage_nameisnotnull'
          )
    )
    OR (SELECT COUNT(*) FROM sys.index_columns
        WHERE [object_id] = OBJECT_ID(N'[dbo].[capacity_package]')
          AND [index_id] = @capacity_index_id AND [key_ordinal] > 0) <> 2
    OR NOT EXISTS (
        SELECT 1 FROM sys.index_columns ic
        JOIN sys.columns c ON c.[object_id] = ic.[object_id] AND c.[column_id] = ic.[column_id]
        WHERE ic.[object_id] = OBJECT_ID(N'[dbo].[capacity_package]')
          AND ic.[index_id] = @capacity_index_id AND ic.[key_ordinal] = 1 AND c.[name] = N'user_id'
    )
    OR NOT EXISTS (
        SELECT 1 FROM sys.index_columns ic
        JOIN sys.columns c ON c.[object_id] = ic.[object_id] AND c.[column_id] = ic.[column_id]
        WHERE ic.[object_id] = OBJECT_ID(N'[dbo].[capacity_package]')
          AND ic.[index_id] = @capacity_index_id AND ic.[key_ordinal] = 2 AND c.[name] = N'package_name'
    )
)
BEGIN
    ;THROW 51004, 'Existing capacity-package index has an unexpected definition.', 1;
END;

IF @capacity_index_id IS NULL
    CREATE UNIQUE INDEX [uq_capacity_package_user_package]
        ON [dbo].[capacity_package] ([user_id], [package_name])
        WHERE [user_id] IS NOT NULL AND [package_name] IS NOT NULL;

CREATE TABLE [dbo].[purchase_order] (
    [id] INT IDENTITY(1,1) NOT NULL PRIMARY KEY,
    [order_id] VARCHAR(36) NOT NULL,
    [purchaser_user_id] INT NOT NULL,
    [purchaser_role] NVARCHAR(20) NOT NULL,
    [purchaser_profile_id] INT NOT NULL,
    [idempotency_key] VARCHAR(100) NOT NULL,
    [request_fingerprint] CHAR(64) NOT NULL,
    [currency] CHAR(3) NOT NULL,
    [total_amount_toman] INT NOT NULL,
    [price_schedule_version] VARCHAR(100) NOT NULL,
    [state] VARCHAR(20) NOT NULL,
    [expires_at] DATETIME2 NULL,
    [paid_at] DATETIME2 NULL,
    [canceled_at] DATETIME2 NULL,
    [created_time] DATETIME2 NOT NULL CONSTRAINT [df_purchase_order_created] DEFAULT SYSUTCDATETIME(),
    [edited_time] DATETIME2 NOT NULL CONSTRAINT [df_purchase_order_edited] DEFAULT SYSUTCDATETIME(),
    CONSTRAINT [uq_purchase_order_order_id] UNIQUE ([order_id]),
    CONSTRAINT [uq_purchase_order_id_purchaser] UNIQUE ([order_id], [purchaser_user_id]),
    CONSTRAINT [uq_purchase_order_purchaser_idempotency] UNIQUE ([purchaser_user_id], [idempotency_key]),
    CONSTRAINT [fk_purchase_order_purchaser] FOREIGN KEY ([purchaser_user_id]) REFERENCES [dbo].[users]([user_id]),
    CONSTRAINT [ck_purchase_order_total_nonnegative] CHECK ([total_amount_toman] >= 0),
    CONSTRAINT [ck_purchase_order_purchaser_role] CHECK ([purchaser_role] IN ('ins','sch','ocon')),
    CONSTRAINT [ck_purchase_order_state] CHECK ([state] IN ('draft','pending','paid','failed','canceled','expired')),
    CONSTRAINT [ck_purchase_order_currency] CHECK ([currency] = 'IRT')
);
CREATE INDEX [ix_purchase_order_purchaser_created] ON [dbo].[purchase_order] ([purchaser_user_id], [created_time] DESC);
CREATE INDEX [ix_purchase_order_state_expires] ON [dbo].[purchase_order] ([state], [expires_at]);

CREATE TABLE [dbo].[purchase_order_item] (
    [id] INT IDENTITY(1,1) NOT NULL PRIMARY KEY,
    [order_id] VARCHAR(36) NOT NULL,
    [category] VARCHAR(10) NOT NULL,
    [product_id] VARCHAR(50) NOT NULL,
    [product_name] NVARCHAR(200) NOT NULL,
    [quantity] INT NOT NULL,
    [unit_price_toman] INT NOT NULL,
    [line_total_toman] INT NOT NULL,
    [currency] CHAR(3) NOT NULL,
    [price_source] VARCHAR(50) NOT NULL,
    [price_schedule_version] VARCHAR(100) NOT NULL,
    [created_time] DATETIME2 NOT NULL CONSTRAINT [df_purchase_order_item_created] DEFAULT SYSUTCDATETIME(),
    [edited_time] DATETIME2 NOT NULL CONSTRAINT [df_purchase_order_item_edited] DEFAULT SYSUTCDATETIME(),
    CONSTRAINT [fk_purchase_order_item_order] FOREIGN KEY ([order_id]) REFERENCES [dbo].[purchase_order]([order_id]),
    CONSTRAINT [uq_purchase_order_item_product] UNIQUE ([order_id], [category], [product_id]),
    CONSTRAINT [uq_purchase_order_item_order_id] UNIQUE ([order_id], [id]),
    CONSTRAINT [ck_purchase_order_item_quantity_positive] CHECK ([quantity] > 0),
    CONSTRAINT [ck_purchase_order_item_amounts_nonnegative] CHECK ([unit_price_toman] >= 0 AND [line_total_toman] >= 0),
    CONSTRAINT [ck_purchase_order_item_total_matches_quantity] CHECK ([line_total_toman] = [unit_price_toman] * [quantity]),
    CONSTRAINT [ck_purchase_order_item_category] CHECK ([category] IN ('AG','SCL','PSY'))
);
CREATE INDEX [ix_purchase_order_item_order] ON [dbo].[purchase_order_item] ([order_id]);

CREATE TABLE [dbo].[payment_attempt] (
    [id] INT IDENTITY(1,1) NOT NULL PRIMARY KEY,
    [attempt_id] VARCHAR(36) NOT NULL,
    [order_id] VARCHAR(36) NOT NULL,
    [attempt_number] INT NOT NULL,
    [idempotency_key] VARCHAR(100) NOT NULL,
    [provider] VARCHAR(50) NULL,
    [provider_payment_id] VARCHAR(150) NULL,
    [redirect_url_sha256] CHAR(64) NULL,
    [amount_toman] INT NOT NULL,
    [currency] CHAR(3) NOT NULL,
    [state] VARCHAR(20) NOT NULL,
    [expires_at] DATETIME2 NULL,
    [completed_at] DATETIME2 NULL,
    [created_time] DATETIME2 NOT NULL CONSTRAINT [df_payment_attempt_created] DEFAULT SYSUTCDATETIME(),
    [edited_time] DATETIME2 NOT NULL CONSTRAINT [df_payment_attempt_edited] DEFAULT SYSUTCDATETIME(),
    CONSTRAINT [uq_payment_attempt_id] UNIQUE ([attempt_id]),
    CONSTRAINT [uq_payment_attempt_order_number] UNIQUE ([order_id], [attempt_number]),
    CONSTRAINT [uq_payment_attempt_order_idempotency] UNIQUE ([order_id], [idempotency_key]),
    CONSTRAINT [uq_payment_attempt_order_id] UNIQUE ([order_id], [id]),
    CONSTRAINT [fk_payment_attempt_order] FOREIGN KEY ([order_id]) REFERENCES [dbo].[purchase_order]([order_id]),
    CONSTRAINT [ck_payment_attempt_amount_nonnegative] CHECK ([amount_toman] >= 0),
    CONSTRAINT [ck_payment_attempt_state] CHECK ([state] IN ('created','initialized','verified','failed','canceled','expired'))
);
CREATE UNIQUE INDEX [uq_payment_attempt_provider_payment]
    ON [dbo].[payment_attempt] ([provider], [provider_payment_id])
    WHERE [provider] IS NOT NULL AND [provider_payment_id] IS NOT NULL;
CREATE INDEX [ix_payment_attempt_order_state] ON [dbo].[payment_attempt] ([order_id], [state]);

CREATE TABLE [dbo].[payment_verification] (
    [id] INT IDENTITY(1,1) NOT NULL PRIMARY KEY,
    [payment_attempt_id] INT NOT NULL,
    [order_id] VARCHAR(36) NOT NULL,
    [provider] VARCHAR(50) NOT NULL,
    [provider_reference] VARCHAR(150) NOT NULL,
    [outcome] VARCHAR(20) NOT NULL,
    [amount_toman] INT NOT NULL,
    [currency] CHAR(3) NOT NULL,
    [verified] BIT NOT NULL,
    [verification_payload_hash] CHAR(64) NULL,
    [verified_at] DATETIME2 NOT NULL,
    [created_time] DATETIME2 NOT NULL CONSTRAINT [df_payment_verification_created] DEFAULT SYSUTCDATETIME(),
    [edited_time] DATETIME2 NOT NULL CONSTRAINT [df_payment_verification_edited] DEFAULT SYSUTCDATETIME(),
    CONSTRAINT [fk_payment_verification_attempt] FOREIGN KEY ([payment_attempt_id]) REFERENCES [dbo].[payment_attempt]([id]),
    CONSTRAINT [fk_payment_verification_attempt_order] FOREIGN KEY ([order_id], [payment_attempt_id]) REFERENCES [dbo].[payment_attempt]([order_id], [id]),
    CONSTRAINT [fk_payment_verification_order] FOREIGN KEY ([order_id]) REFERENCES [dbo].[purchase_order]([order_id]),
    CONSTRAINT [uq_payment_verification_attempt] UNIQUE ([payment_attempt_id]),
    CONSTRAINT [uq_payment_verification_order_id] UNIQUE ([order_id], [id]),
    CONSTRAINT [uq_payment_verification_provider_reference] UNIQUE ([provider], [provider_reference]),
    CONSTRAINT [ck_payment_verification_amount_nonnegative] CHECK ([amount_toman] >= 0),
    CONSTRAINT [ck_payment_verification_outcome] CHECK ([outcome] IN ('succeeded','failed','canceled','expired')),
    CONSTRAINT [ck_payment_verification_currency] CHECK ([currency] = 'IRT')
);
CREATE INDEX [ix_payment_verification_order] ON [dbo].[payment_verification] ([order_id]);

CREATE TABLE [dbo].[capacity_allocation] (
    [id] INT IDENTITY(1,1) NOT NULL PRIMARY KEY,
    [order_id] VARCHAR(36) NOT NULL,
    [order_item_id] INT NOT NULL,
    [purchaser_user_id] INT NOT NULL,
    [capacity_package_id] INT NOT NULL,
    [product_id] VARCHAR(50) NOT NULL,
    [quantity] INT NOT NULL,
    [idempotency_key] VARCHAR(120) NOT NULL,
    [payment_verification_id] INT NOT NULL,
    [created_time] DATETIME2 NOT NULL CONSTRAINT [df_capacity_allocation_created] DEFAULT SYSUTCDATETIME(),
    [edited_time] DATETIME2 NOT NULL CONSTRAINT [df_capacity_allocation_edited] DEFAULT SYSUTCDATETIME(),
    CONSTRAINT [fk_capacity_allocation_item_order] FOREIGN KEY ([order_id], [order_item_id]) REFERENCES [dbo].[purchase_order_item]([order_id], [id]),
    CONSTRAINT [fk_capacity_allocation_order_purchaser] FOREIGN KEY ([order_id], [purchaser_user_id]) REFERENCES [dbo].[purchase_order]([order_id], [purchaser_user_id]),
    CONSTRAINT [fk_capacity_allocation_package] FOREIGN KEY ([capacity_package_id]) REFERENCES [dbo].[capacity_package]([capacity_package_id]),
    CONSTRAINT [fk_capacity_allocation_verification_order] FOREIGN KEY ([order_id], [payment_verification_id]) REFERENCES [dbo].[payment_verification]([order_id], [id]),
    CONSTRAINT [uq_capacity_allocation_order_item] UNIQUE ([order_item_id]),
    CONSTRAINT [uq_capacity_allocation_idempotency] UNIQUE ([idempotency_key]),
    CONSTRAINT [ck_capacity_allocation_quantity_positive] CHECK ([quantity] > 0)
);
CREATE INDEX [ix_capacity_allocation_order] ON [dbo].[capacity_allocation] ([order_id]);

EXEC(N'CREATE TRIGGER [dbo].[trg_purchase_order_item_immutable]
ON [dbo].[purchase_order_item] AFTER UPDATE, DELETE AS
BEGIN
    SET NOCOUNT ON;
    ;THROW 51001, ''Purchase order items are immutable.'', 1;
END;');

EXEC(N'CREATE TRIGGER [dbo].[trg_purchase_order_snapshot_immutable]
ON [dbo].[purchase_order] AFTER UPDATE AS
BEGIN
    SET NOCOUNT ON;
    IF UPDATE([order_id]) OR UPDATE([purchaser_user_id]) OR UPDATE([purchaser_role])
       OR UPDATE([purchaser_profile_id]) OR UPDATE([idempotency_key])
       OR UPDATE([request_fingerprint]) OR UPDATE([currency])
       OR UPDATE([total_amount_toman]) OR UPDATE([price_schedule_version])
    BEGIN
        ;THROW 51002, ''Purchase order price and ownership snapshots are immutable.'', 1;
    END;
END;');

EXEC(N'CREATE TRIGGER [dbo].[trg_purchase_order_no_delete]
ON [dbo].[purchase_order] AFTER DELETE AS
BEGIN
    SET NOCOUNT ON;
    ;THROW 51003, ''Purchase orders cannot be deleted.'', 1;
END;');

COMMIT TRANSACTION;
