/*
Source-only additive migration for the Mellat adapter. Apply only after the
purchase-order foundation migration has been separately reviewed and approved.
This file has not been executed.

Rollback is safe only before any Mellat attempt/verification data exists. After
provider traffic begins, retain both references as audit evidence; do not drop
these columns or the uniqueness index.
*/
SET XACT_ABORT ON;
BEGIN TRANSACTION;

IF OBJECT_ID(N'[dbo].[payment_attempt]', N'U') IS NULL
    ;THROW 51100, 'Apply the purchase-order foundation migration first.', 1;

IF COL_LENGTH(N'dbo.payment_attempt', N'initialization_started_at') IS NULL
    ALTER TABLE [dbo].[payment_attempt]
        ADD [initialization_started_at] DATETIME2 NULL;

IF COL_LENGTH(N'dbo.payment_verification', N'provider_payment_id') IS NULL
    ALTER TABLE [dbo].[payment_verification]
        ADD [provider_payment_id] VARCHAR(150) NULL;

IF EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE [object_id] = OBJECT_ID(N'[dbo].[payment_verification]')
      AND [name] = N'uq_payment_verification_provider_payment_id'
)
    ;THROW 51101, 'Mellat provider-reference index already exists; inspect its definition before continuing.', 1;

CREATE UNIQUE INDEX [uq_payment_verification_provider_payment_id]
    ON [dbo].[payment_verification] ([provider], [provider_payment_id])
    WHERE [provider_payment_id] IS NOT NULL;

COMMIT TRANSACTION;
