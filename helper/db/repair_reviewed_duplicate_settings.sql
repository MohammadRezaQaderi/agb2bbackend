/* Reviewed SQL Server 2022 rehearsal repair. The runner explicitly opts in. */
SET XACT_ABORT ON;
IF DB_NAME() <> N'AGB2B_REHEARSAL_COPY'
    THROW 51100, 'Setting repair is restricted to AGB2B_REHEARSAL_COPY.', 1;
IF @@TRANCOUNT <> 0
    THROW 51101, 'Setting repair must own its transaction.', 1;
DECLARE @Apply bit = 0;
DECLARE @AllowReviewedDuplicate bit = 0;
DECLARE @Marker nvarchar(255) = N'2026_12_06_repair_reviewed_duplicate_setting';

IF OBJECT_ID(N'dbo.schema_migrations', N'U') IS NULL
    THROW 51102, 'Migration marker table is missing.', 1;

BEGIN TRANSACTION;
BEGIN TRY
    DECLARE @DuplicateGroups bigint;
    SELECT @DuplicateGroups=COUNT_BIG(*) FROM (
        SELECT user_id,package_name,quiz_id FROM dbo.setting WITH (TABLOCKX,HOLDLOCK)
        GROUP BY user_id,package_name,quiz_id HAVING COUNT_BIG(*)>1
    ) d;

    IF @Apply = 0
    BEGIN
        SELECT @DuplicateGroups AS duplicate_group_count,
               N'READ_ONLY_PREVIEW; no rows, indexes, or markers changed' AS status;
        ROLLBACK TRANSACTION;
        RETURN;
    END;

    IF EXISTS (SELECT 1 FROM dbo.schema_migrations WHERE name=@Marker)
    BEGIN
        IF @DuplicateGroups <> 0
            THROW 51103, 'Setting repair marker exists but duplicate keys remain.', 1;
    END
    ELSE IF @DuplicateGroups = 0
    BEGIN
        /* Clean databases still receive the required unique index and marker. */
    END
    ELSE
    BEGIN
        IF @Apply <> 1 OR @AllowReviewedDuplicate <> 1 OR @DuplicateGroups <> 1
            THROW 51104, 'Unreviewed setting duplicates; no rows changed.', 1;
        IF (SELECT COUNT_BIG(*) FROM dbo.setting WHERE user_id=4768 AND package_name='AG' AND quiz_id=3) <> 2
            THROW 51105, 'Reviewed setting key does not contain exactly two rows.', 1;
        IF (SELECT COUNT_BIG(*) FROM dbo.setting WHERE setting_id IN (1072,1073)) <> 2
            THROW 51106, 'Reviewed setting IDs do not both exist.', 1;
        IF (SELECT COUNT_BIG(*) FROM dbo.setting WHERE setting_id IN (1072,1073)
             AND user_id=4768 AND package_name='AG' AND quiz_id=3) <> 2
            THROW 51114, 'Reviewed setting IDs do not match the approved key.', 1;
        IF EXISTS (
            SELECT user_id,package_name,quiz_id,description,voice,editor_id FROM dbo.setting WHERE setting_id=1072
            EXCEPT
            SELECT user_id,package_name,quiz_id,description,voice,editor_id FROM dbo.setting WHERE setting_id=1073
        ) OR EXISTS (
            SELECT user_id,package_name,quiz_id,description,voice,editor_id FROM dbo.setting WHERE setting_id=1073
            EXCEPT
            SELECT user_id,package_name,quiz_id,description,voice,editor_id FROM dbo.setting WHERE setting_id=1072
        )
            THROW 51107, 'Reviewed setting content differs; no rows changed.', 1;
        IF EXISTS (
            SELECT 1 FROM sys.foreign_key_columns WHERE referenced_object_id=OBJECT_ID(N'dbo.setting')
        )
            THROW 51108, 'Foreign key references to setting require manual dependency review.', 1;
        IF EXISTS (
            SELECT 1 FROM sys.triggers WHERE parent_id=OBJECT_ID(N'dbo.setting')
        )
            THROW 51109, 'Setting triggers require manual side-effect review.', 1;
        IF EXISTS (
            SELECT 1 FROM sys.columns c JOIN sys.tables t ON t.object_id=c.object_id
            JOIN sys.schemas s ON s.schema_id=t.schema_id
            WHERE t.object_id<>OBJECT_ID(N'dbo.setting') AND c.name IN (N'setting_id',N'settingId')
        )
            THROW 51110, 'Possible setting_id references require manual dependency review.', 1;
        IF EXISTS (
            SELECT 1 FROM sys.sql_expression_dependencies
            WHERE referenced_id=OBJECT_ID(N'dbo.setting') AND referencing_id<>OBJECT_ID(N'dbo.setting')
        )
            THROW 51111, 'SQL object dependencies on setting require manual review.', 1;
        IF EXISTS (
            SELECT 1 FROM sys.sql_modules m JOIN sys.objects o ON o.object_id=m.object_id
            WHERE o.object_id<>OBJECT_ID(N'dbo.setting')
              AND (LOWER(m.definition) LIKE N'%setting_id%' OR LOWER(m.definition) LIKE N'%settingid%')
        )
            THROW 51115, 'Module text may reference setting IDs; manual dependency review required.', 1;
        DELETE dbo.setting WHERE setting_id=1073 AND user_id=4768 AND package_name='AG' AND quiz_id=3;
        IF @@ROWCOUNT <> 1
            THROW 51112, 'Reviewed setting deletion did not remove exactly setting_id 1073.', 1;
    END;

    IF EXISTS (SELECT 1 FROM sys.indexes WHERE object_id=OBJECT_ID(N'dbo.setting') AND name=N'ux_setting_user_package_quiz')
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM sys.indexes i
            WHERE i.object_id=OBJECT_ID(N'dbo.setting') AND i.name=N'ux_setting_user_package_quiz'
              AND i.is_unique=1 AND i.is_disabled=0 AND i.has_filter=0
              AND (SELECT COUNT(*) FROM sys.index_columns ic WHERE ic.object_id=i.object_id AND ic.index_id=i.index_id AND ic.key_ordinal>0)=3
              AND EXISTS (SELECT 1 FROM sys.index_columns ic JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id WHERE ic.object_id=i.object_id AND ic.index_id=i.index_id AND ic.key_ordinal=1 AND c.name=N'user_id')
              AND EXISTS (SELECT 1 FROM sys.index_columns ic JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id WHERE ic.object_id=i.object_id AND ic.index_id=i.index_id AND ic.key_ordinal=2 AND c.name=N'package_name')
              AND EXISTS (SELECT 1 FROM sys.index_columns ic JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id WHERE ic.object_id=i.object_id AND ic.index_id=i.index_id AND ic.key_ordinal=3 AND c.name=N'quiz_id')
        )
            THROW 51113, 'Existing setting index differs from required unique key.', 1;
    END
    ELSE
        CREATE UNIQUE INDEX ux_setting_user_package_quiz ON dbo.setting(user_id,package_name,quiz_id);

    IF NOT EXISTS (SELECT 1 FROM dbo.schema_migrations WHERE name=@Marker)
        INSERT dbo.schema_migrations(name) VALUES (@Marker);
    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    THROW;
END CATCH;
