-- One-off correction for databases on which migration 2026_11_03_add_student_education
-- already ran with its earlier birth-year rule. Not registered as a migration and
-- never run automatically: review on an authorized copy, then run manually.
--
-- Policy: every student imported from the legacy system is first cycle with no
-- field. Registration validation has always required a field for second cycle, so
-- a second-cycle row without a field, or a row without a level, can only come from
-- the legacy backfill. Registered second-cycle students (with a field) are kept.
-- The education columns, the birth-year backfill and every rule requiring a field for
-- second cycle arrived together (commit 09270df), so these rows are exactly the legacy
-- rows the backfill set. Limitation: a legacy student later edited to second cycle WITH a
-- field (the old edit path allowed it) cannot be told apart from a registration and is
-- intentionally left unchanged.
-- Idempotent: a second run changes no rows. No reports are regenerated.

SET XACT_ABORT ON;
BEGIN TRANSACTION;

SELECT [education_level], COUNT(*) AS [rows_to_correct]
FROM [dbo].[stu]
WHERE [education_level] IS NULL
   OR ([education_level] = N'second' AND [education_field] IS NULL)
GROUP BY [education_level];

UPDATE [dbo].[stu]
SET [education_level] = N'first', [education_field] = NULL
WHERE [education_level] IS NULL
   OR ([education_level] = N'second' AND [education_field] IS NULL);

SELECT @@ROWCOUNT AS [corrected_rows];

-- Inspect the counts above, then COMMIT; otherwise ROLLBACK.
-- COMMIT TRANSACTION;
ROLLBACK TRANSACTION;
