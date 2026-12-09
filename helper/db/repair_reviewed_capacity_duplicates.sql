/* Reviewed repair mapping for an explicitly authorized isolated COPY restore.
   Stop test writers and verify a backup before enabling @Apply.
   Default: read-only preview. Explicit policy required for writes.
   keep_one: SCL remains 1 for each account (treat duplicates as copies).
   preserve_sum: SCL becomes 2 and 4 (preserve all recorded balances).
   Never run against production. Refuses unexpected rows or references. */
SET NOCOUNT ON;
SET XACT_ABORT ON;
DECLARE @ExpectedDatabase sysname = N'AGB2B_REHEARSAL_COPY'; -- central runner binds its validated exact target
DECLARE @Apply bit = 0;
DECLARE @SclPolicy nvarchar(20) = NULL; -- N'keep_one' or N'preserve_sum'
IF @ExpectedDatabase NOT IN (N'AGB2B_REHEARSAL_COPY',N'AGB2B_COPY')
   OR @ExpectedDatabase=N'AGB2B'
   OR DB_NAME()<>@ExpectedDatabase
BEGIN
   ;THROW 51001, 'Wrong or unauthorized database.', 1;
END;
IF @@TRANCOUNT <> 0 BEGIN ;THROW 51002, 'Run in a new SSMS session without an open transaction.', 1; END;
IF @Apply = 1 AND (@SclPolicy IS NULL OR @SclPolicy NOT IN (N'keep_one', N'preserve_sum'))
BEGIN
    ;THROW 51003, 'Choose an explicit SCL policy.', 1;
END;

DECLARE @Parents TABLE (user_id int, old_id int PRIMARY KEY, keep_id int);
INSERT INTO @Parents VALUES (1684,1117,1116),(3896,1282,1281),(3896,1283,1281),(3896,1284,1281);
DECLARE @Packages TABLE (user_id int, old_id int PRIMARY KEY, keep_id int, old_parent int, keep_parent int, package_name nvarchar(50));
INSERT INTO @Packages VALUES
 (1684,239,237,1117,1116,N'AG'), (1684,240,238,1117,1116,N'SCL'),
 (3896,569,567,1282,1281,N'AG'), (3896,570,568,1282,1281,N'SCL'),
 (3896,571,567,1283,1281,N'AG'), (3896,572,568,1283,1281,N'SCL'),
 (3896,573,567,1284,1281,N'AG'), (3896,574,568,1284,1281,N'SCL');
BEGIN TRY
 BEGIN TRANSACTION;
 IF @Apply=1
 BEGIN
   DECLARE @lock_count bigint;
   SELECT @lock_count=COUNT_BIG(*) FROM dbo.capacity WITH (TABLOCKX,HOLDLOCK);
   SELECT @lock_count=COUNT_BIG(*) FROM dbo.capacity_package WITH (TABLOCKX,HOLDLOCK);
   SELECT @lock_count=COUNT_BIG(*) FROM dbo.capacity_logs WITH (TABLOCKX,HOLDLOCK);
 END;
 -- The inspected legacy table has its own identity capacity_id.
 -- Allow only this exact column, and only if it is not an outgoing FK column.
 -- Do not modify capacity_old or bypass any other reference guard.
 DECLARE @legacy_object_id int = OBJECT_ID(N'dbo.capacity_old', N'U');
 DECLARE @legacy_identity_column_id int = NULL;
 IF @legacy_object_id IS NOT NULL
 BEGIN
   SELECT @legacy_identity_column_id = c.column_id
   FROM sys.columns c
   WHERE c.object_id = @legacy_object_id AND c.name = N'capacity_id'
     AND c.is_identity = 1 AND c.is_nullable = 0
     AND c.system_type_id = TYPE_ID(N'int') AND c.user_type_id = TYPE_ID(N'int');
   IF @legacy_identity_column_id IS NULL
   BEGIN
     ;THROW 51023, 'capacity_old.capacity_id is not the inspected INT identity column.', 1;
   END;
   IF EXISTS (
     SELECT 1 FROM sys.foreign_key_columns fkc
     WHERE fkc.parent_object_id = @legacy_object_id
       AND fkc.parent_column_id = @legacy_identity_column_id
   ) BEGIN ;THROW 51024, 'Legacy identity participates in a foreign key; inspect before repair.', 1; END;
   SELECT N'dbo.capacity_old.capacity_id' AS inspected_legacy_identity,
          N'EXCLUDED_FROM_NAME_ONLY_CHECK; LEGACY TABLE UNCHANGED' AS legacy_policy;
 END;
 -- Refuse unknown declared references or potential conventional ID columns.
 IF EXISTS (
   SELECT 1 FROM sys.foreign_keys f
   WHERE f.referenced_object_id IN (OBJECT_ID(N'dbo.capacity'),OBJECT_ID(N'dbo.capacity_package'))
     AND NOT (f.parent_object_id=OBJECT_ID(N'dbo.capacity_package') AND f.referenced_object_id=OBJECT_ID(N'dbo.capacity'))
     AND f.parent_object_id<>OBJECT_ID(N'dbo.capacity_logs')
 ) BEGIN ;THROW 51004, 'Unexpected incoming foreign key; inspect references.', 1; END;
 IF EXISTS (
   SELECT 1 FROM sys.tables t JOIN sys.columns c ON c.object_id=t.object_id
   WHERE t.is_ms_shipped=0 AND c.name IN (N'capacity_id',N'capacity_package_id')
     AND t.object_id NOT IN (OBJECT_ID(N'dbo.capacity'),OBJECT_ID(N'dbo.capacity_package'),OBJECT_ID(N'dbo.capacity_logs'))
     AND NOT (t.object_id = ISNULL(@legacy_object_id, -1)
              AND c.column_id = ISNULL(@legacy_identity_column_id, -1))
 )
 BEGIN
   SELECT SCHEMA_NAME(t.schema_id) AS schema_name,t.name AS table_name,c.name AS reference_column
   FROM sys.tables t JOIN sys.columns c ON c.object_id=t.object_id
   WHERE t.is_ms_shipped=0 AND c.name IN (N'capacity_id',N'capacity_package_id')
     AND t.object_id NOT IN (OBJECT_ID(N'dbo.capacity'),OBJECT_ID(N'dbo.capacity_package'),OBJECT_ID(N'dbo.capacity_logs'))
     AND NOT (t.object_id = ISNULL(@legacy_object_id, -1)
              AND c.column_id = ISNULL(@legacy_identity_column_id, -1));
   ;THROW 51005, 'Unexpected possible reference columns; inspect before repair.', 1;
 END;
 IF EXISTS (SELECT 1 FROM sys.triggers WHERE parent_id IN (OBJECT_ID(N'dbo.capacity'),OBJECT_ID(N'dbo.capacity_package')) AND is_disabled=0)
 BEGIN
   ;THROW 51006, 'Enabled capacity triggers require review.', 1;
 END;
 IF EXISTS (
   SELECT 1 FROM @Parents m
   LEFT JOIN dbo.capacity p ON p.capacity_id=m.old_id
   LEFT JOIN dbo.capacity k ON k.capacity_id=m.keep_id
   WHERE p.capacity_id IS NULL OR k.capacity_id IS NULL OR p.user_id IS NULL OR k.user_id IS NULL
      OR p.user_id<>m.user_id OR k.user_id<>m.user_id
 ) BEGIN ;THROW 51007, 'Parent mapping changed or already repaired.', 1; END;
 IF (SELECT COUNT_BIG(*) FROM dbo.capacity WHERE user_id IN (1684,3896))<>6
 BEGIN
   ;THROW 51008, 'Unexpected number of parents.', 1;
 END;
 IF (SELECT COUNT_BIG(*) FROM dbo.users WHERE user_id IN (1684,3896) AND role=N'ocon')<>2
 BEGIN
   ;THROW 51009, 'User role changed.', 1;
 END;
 IF EXISTS (
   SELECT 1 FROM @Packages m
   LEFT JOIN dbo.capacity_package p ON p.capacity_package_id=m.old_id
   LEFT JOIN dbo.capacity_package k ON k.capacity_package_id=m.keep_id
   WHERE p.capacity_package_id IS NULL OR k.capacity_package_id IS NULL
      OR p.user_id IS NULL OR k.user_id IS NULL OR p.user_id<>m.user_id OR k.user_id<>m.user_id
      OR p.capacity_id IS NULL OR k.capacity_id IS NULL OR p.capacity_id<>m.old_parent OR k.capacity_id<>m.keep_parent
      OR p.package_name IS NULL OR k.package_name IS NULL OR p.package_name<>m.package_name OR k.package_name<>m.package_name
      OR p.allowed IS NULL OR k.allowed IS NULL OR p.used IS NULL OR k.used IS NULL
      OR p.total_allowed IS NULL OR k.total_allowed IS NULL
      OR p.allowed<>CASE WHEN m.package_name=N'SCL' THEN 1 ELSE 0 END
      OR k.allowed<>p.allowed OR p.used<>0 OR k.used<>0 OR p.total_allowed<>p.allowed OR k.total_allowed<>k.allowed
      OR p.created_time IS NULL OR k.created_time IS NULL OR p.created_time<>k.created_time
      OR p.edited_time IS NULL OR k.edited_time IS NULL OR p.edited_time<>k.edited_time
 ) BEGIN ;THROW 51010, 'Duplicate package rows differ from inspected evidence.', 1; END;
 IF EXISTS (SELECT 1 FROM dbo.capacity_package p JOIN @Parents m ON m.old_id=p.capacity_id
            WHERE NOT EXISTS (SELECT 1 FROM @Packages x WHERE x.old_id=p.capacity_package_id))
 BEGIN
   ;THROW 51011, 'An extra parent contains an unexpected package.', 1;
 END;
 IF EXISTS (SELECT 1 FROM dbo.capacity_logs l WHERE l.capacity_id IN (SELECT old_id FROM @Parents)
               OR l.capacity_package_id IN (SELECT old_id FROM @Packages)
               OR (l.user_id IN (1684,3896) AND l.package_name IN (N'AG',N'SCL')))
 BEGIN
   ;THROW 51012, 'Historical capacity log found; review before repair.', 1;
 END;
 -- Ensure the only duplicate groups are the ones this script is designed for.
 IF EXISTS (SELECT user_id FROM dbo.capacity GROUP BY user_id HAVING COUNT_BIG(*)>1 AND user_id NOT IN (1684,3896))
 BEGIN
   ;THROW 51013, 'Unexpected duplicate parents elsewhere.', 1;
 END;
 IF EXISTS (SELECT user_id,package_name FROM dbo.capacity_package GROUP BY user_id,package_name
            HAVING COUNT_BIG(*)>1 AND (user_id NOT IN (1684,3896) OR package_name NOT IN (N'AG',N'SCL')))
 BEGIN
   ;THROW 51014, 'Unexpected duplicate packages elsewhere.', 1;
 END;
 IF EXISTS (SELECT 1 FROM dbo.capacity WHERE user_id IS NULL) OR EXISTS (SELECT 1 FROM dbo.capacity_package WHERE user_id IS NULL OR package_name IS NULL)
 BEGIN
   ;THROW 51015, 'Null capacity key found.', 1;
 END;
 SELECT user_id,COUNT_BIG(*) AS current_scl_rows,SUM(CAST(allowed AS bigint)) AS current_scl_sum,
        CAST(1 AS int) AS scl_if_keep_one,SUM(CAST(allowed AS bigint)) AS scl_if_preserve_sum
 FROM dbo.capacity_package WHERE user_id IN (1684,3896) AND package_name=N'SCL' GROUP BY user_id ORDER BY user_id;
 SELECT * FROM @Parents ORDER BY user_id,old_id;
 SELECT * FROM @Packages ORDER BY user_id,old_id;
 IF @Apply=0
 BEGIN
   ROLLBACK TRANSACTION;
   SELECT N'READ_ONLY_PREVIEW_COMPLETE' AS result;
   RETURN;
 END;
 IF @SclPolicy=N'preserve_sum'
 BEGIN
   UPDATE dbo.capacity_package SET allowed=CASE capacity_package_id WHEN 238 THEN 2 WHEN 568 THEN 4 END,
     total_allowed=CASE capacity_package_id WHEN 238 THEN 2 WHEN 568 THEN 4 END,edited_time=GETDATE()
   WHERE capacity_package_id IN (238,568);
   IF @@ROWCOUNT<>2 BEGIN ;THROW 51016, 'Unexpected SCL update count.', 1; END;
 END;
 DELETE p FROM dbo.capacity_package p JOIN @Packages m ON m.old_id=p.capacity_package_id;
 IF @@ROWCOUNT<>8 BEGIN ;THROW 51017, 'Unexpected deleted package count.', 1; END;
 DELETE p FROM dbo.capacity p JOIN @Parents m ON m.old_id=p.capacity_id;
 IF @@ROWCOUNT<>4 BEGIN ;THROW 51018, 'Unexpected deleted parent count.', 1; END;
 IF EXISTS (SELECT user_id FROM dbo.capacity GROUP BY user_id HAVING COUNT_BIG(*)>1)
    OR EXISTS (SELECT user_id,package_name FROM dbo.capacity_package GROUP BY user_id,package_name HAVING COUNT_BIG(*)>1)
   BEGIN ;THROW 51019, 'Duplicate key remains.', 1; END;
 IF EXISTS (SELECT 1 FROM dbo.capacity_package p LEFT JOIN dbo.capacity c ON c.capacity_id=p.capacity_id
             WHERE c.capacity_id IS NULL OR c.user_id<>p.user_id)
   BEGIN ;THROW 51020, 'Parent reference or owner mismatch.', 1; END;
 IF EXISTS (SELECT 1 FROM dbo.capacity_package WHERE allowed IS NULL OR used IS NULL OR total_allowed IS NULL
             OR CAST(total_allowed AS bigint)<>CAST(allowed AS bigint)+CAST(used AS bigint))
   BEGIN ;THROW 51021, 'Capacity counter mismatch.', 1; END;
 -- Existing inspected database has neither index. Fail rather than silently accept wrong index definition.
 IF EXISTS (SELECT 1 FROM sys.indexes WHERE object_id=OBJECT_ID(N'dbo.capacity') AND name=N'ux_capacity_user_id')
    OR EXISTS (SELECT 1 FROM sys.indexes WHERE object_id=OBJECT_ID(N'dbo.capacity_package') AND name=N'uq_capacity_package_user_package')
   BEGIN ;THROW 51022, 'Expected index names already exist; review definitions.', 1; END;
 CREATE UNIQUE INDEX ux_capacity_user_id ON dbo.capacity(user_id) WHERE user_id IS NOT NULL;
 CREATE UNIQUE INDEX uq_capacity_package_user_package ON dbo.capacity_package(user_id,package_name)
   WHERE user_id IS NOT NULL AND package_name IS NOT NULL;
 COMMIT TRANSACTION;
 SELECT N'REPAIR_COMMITTED' AS result,@SclPolicy AS scl_policy,4 AS parents_removed,8 AS packages_removed;
 SELECT user_id,package_name,allowed,used,total_allowed FROM dbo.capacity_package
 WHERE user_id IN (1684,3896) AND package_name IN (N'AG',N'SCL') ORDER BY user_id,package_name;
END TRY
BEGIN CATCH
 IF @@TRANCOUNT>0 ROLLBACK TRANSACTION;
 ;THROW;
END CATCH;
