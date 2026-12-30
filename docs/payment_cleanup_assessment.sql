-- READ-ONLY assessment for docs/payment_cleanup_plan.md. Every query returns counts and totals only:
-- no user IDs, phone numbers, tokens or bank references. Nothing here changes data.
-- Run the same file again after an approved cleanup and compare queries 7 to 10 and 13: they must be identical.
-- It runs on AGB2B_COPY only and stops on any other database.
SET NOCOUNT ON;
IF DB_NAME() <> N'AGB2B_COPY'
BEGIN
    RAISERROR (N'This assessment is approved for AGB2B_COPY only. Nothing was read.', 16, 1);
    SET NOEXEC ON;
END;
GO
-- 0. Which server and database is this? (SQL Server only)
SELECT @@SERVERNAME AS server_name, DB_NAME() AS database_name, SYSDATETIME() AS checked_at;
GO
-- 1. Size of every payment table
SELECT 'payment' AS table_name, COUNT(*) AS row_count, MAX(id) AS last_id, MIN(created_time) AS first_row, MAX(created_time) AS last_row FROM dbo.payment
UNION ALL SELECT 'payment_log', COUNT(*), MAX(id), MIN(created_time), MAX(created_time) FROM dbo.payment_log
UNION ALL SELECT 'purchase_order', COUNT(*), MAX(id), MIN(created_time), MAX(created_time) FROM dbo.purchase_order
UNION ALL SELECT 'purchase_order_item', COUNT(*), MAX(id), MIN(created_time), MAX(created_time) FROM dbo.purchase_order_item
UNION ALL SELECT 'payment_attempt', COUNT(*), MAX(id), MIN(created_time), MAX(created_time) FROM dbo.payment_attempt
UNION ALL SELECT 'payment_verification', COUNT(*), MAX(id), MIN(created_time), MAX(created_time) FROM dbo.payment_verification
UNION ALL SELECT 'capacity_allocation', COUNT(*), MAX(id), MIN(created_time), MAX(created_time) FROM dbo.capacity_allocation;
GO
-- 2. Old payments by result. A real, successful payment here would contradict "test data only".
--    changed_after_creation: no application code found in this repository updates these rows.
SELECT 'payment' AS table_name, state, status, COUNT(*) AS row_count, COUNT(DISTINCT user_id) AS accounts,
       SUM(CASE WHEN saleReferenceId IS NOT NULL AND saleReferenceId <> '' THEN 1 ELSE 0 END) AS with_bank_reference,
       SUM(CASE WHEN edited_time > created_time THEN 1 ELSE 0 END) AS changed_after_creation,
       MIN(created_time) AS first_row, MAX(created_time) AS last_row
FROM dbo.payment GROUP BY state, status
UNION ALL
SELECT 'payment_log', state, status, COUNT(*), COUNT(DISTINCT user_id),
       SUM(CASE WHEN saleReferenceId IS NOT NULL AND saleReferenceId <> '' THEN 1 ELSE 0 END),
       SUM(CASE WHEN edited_time > created_time THEN 1 ELSE 0 END), MIN(created_time), MAX(created_time)
FROM dbo.payment_log GROUP BY state, status
ORDER BY table_name, state, status;
GO
-- 3. New purchase orders by state and by what depends on them
SELECT state, COUNT(*) AS orders, SUM(allocated) AS with_allocated_capacity, SUM(confirmed) AS confirmed_by_bank
FROM (
    SELECT o.state,
           CASE WHEN EXISTS (SELECT 1 FROM dbo.capacity_allocation a WHERE a.order_id = o.order_id) THEN 1 ELSE 0 END AS allocated,
           CASE WHEN EXISTS (SELECT 1 FROM dbo.payment_verification v WHERE v.order_id = o.order_id AND v.outcome = 'succeeded' AND v.verified = 1) THEN 1 ELSE 0 END AS confirmed
    FROM dbo.purchase_order o
) orders_with_flags GROUP BY state ORDER BY state;
GO
-- 4. Payment attempts by provider and state
SELECT provider, state, COUNT(*) AS attempts FROM dbo.payment_attempt GROUP BY provider, state ORDER BY provider, state;
GO
-- 5. Capacity that purchases added, and how much of it can be traced to a ledger line
--    (the ledger keeps DATETIME and allocations DATETIME2, so both are compared as DATETIME)
SELECT product_id, COUNT(*) AS allocations, SUM(quantity) AS units, SUM(in_ledger) AS with_ledger_line
FROM (
    SELECT a.product_id, a.quantity,
           CASE WHEN EXISTS (
               SELECT 1 FROM dbo.capacity_logs l
               WHERE l.capacity_package_id = a.capacity_package_id AND l.[change] = a.quantity AND CAST(l.created_time AS DATETIME) = CAST(a.created_time AS DATETIME)
           ) THEN 1 ELSE 0 END AS in_ledger
    FROM dbo.capacity_allocation a
) allocations_with_flags GROUP BY product_id ORDER BY product_id;
GO
-- 6. Events of the new payment flow in api_logs
SELECT func_name AS step, COUNT(*) AS events, MIN(created_time) AS first_event, MAX(created_time) AS last_event
FROM dbo.api_logs WHERE end_point = 'payment/mellat' GROUP BY func_name ORDER BY func_name;
GO
-- 7. MUST NOT CHANGE: balances per package
SELECT package_name, COUNT(*) AS balance_rows, SUM(allowed) AS allowed, SUM(used) AS used, SUM(total_allowed) AS total_allowed
FROM dbo.capacity_package GROUP BY package_name ORDER BY package_name;
GO
-- 8. MUST NOT CHANGE: ledger per package
SELECT package_name, COUNT(*) AS ledger_rows, MAX(id) AS last_id, SUM([change]) AS net_change,
       SUM(CASE WHEN [change] > 0 THEN [change] ELSE 0 END) AS added, SUM(CASE WHEN [change] < 0 THEN -[change] ELSE 0 END) AS consumed
FROM dbo.capacity_logs GROUP BY package_name ORDER BY package_name;
GO
-- 9. MUST NOT CHANGE: student access
SELECT package_name, COUNT(*) AS student_rows, SUM(CASE WHEN permission = 1 THEN 1 ELSE 0 END) AS may_start,
       SUM(CASE WHEN [limit] = 1 THEN 1 ELSE 0 END) AS may_view_reports
FROM dbo.student_package_access GROUP BY package_name ORDER BY package_name;
GO
-- 10. MUST NOT CHANGE: capacity parents and purchase allocations
SELECT 'capacity' AS table_name, COUNT(*) AS row_count FROM dbo.capacity
UNION ALL SELECT 'capacity_allocation', COUNT(*) FROM dbo.capacity_allocation;
GO
-- 11. Foreign keys that point to or from a payment table (SQL Server only).
--     Expected: none for payment and payment_log. Any other result stops the plan.
SELECT OBJECT_NAME(parent_object_id) AS from_table, OBJECT_NAME(referenced_object_id) AS to_table, name, delete_referential_action_desc
FROM sys.foreign_keys
WHERE OBJECT_NAME(parent_object_id) IN ('payment', 'payment_log', 'purchase_order', 'purchase_order_item', 'payment_attempt', 'payment_verification', 'capacity_allocation')
   OR OBJECT_NAME(referenced_object_id) IN ('payment', 'payment_log', 'purchase_order', 'purchase_order_item', 'payment_attempt', 'payment_verification', 'capacity_allocation')
ORDER BY from_table, name;
GO
-- 12. Triggers on payment tables, and other database code that mentions the old tables (SQL Server only).
--     Expected: three triggers on the purchase tables, nothing on payment or payment_log.
SELECT 'trigger' AS kind, OBJECT_NAME(parent_id) AS on_table, name, is_disabled FROM sys.triggers
WHERE OBJECT_NAME(parent_id) IN ('payment', 'payment_log', 'purchase_order', 'purchase_order_item', 'payment_attempt', 'payment_verification', 'capacity_allocation')
UNION ALL
SELECT 'mentions', referenced_entity_name, OBJECT_NAME(referencing_id), NULL FROM sys.sql_expression_dependencies
WHERE referenced_entity_name IN ('payment', 'payment_log');
GO
-- 13. MUST NOT CHANGE: NAMA. Last, because it fails with "Invalid object name" when this copy has no NAMA tables yet.
SELECT 'nama_account_policy' AS table_name, COUNT(*) AS row_count FROM dbo.nama_account_policy
UNION ALL SELECT 'nama_request', COUNT(*) FROM dbo.nama_request
UNION ALL SELECT 'nama_assignment', COUNT(*) FROM dbo.nama_assignment
UNION ALL SELECT 'nama_entitlement', COUNT(*) FROM dbo.nama_entitlement;
GO
SET NOEXEC OFF;
