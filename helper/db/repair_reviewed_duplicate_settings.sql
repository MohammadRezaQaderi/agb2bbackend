/* Reviewed SQL Server 2022 repair. The guarded runner binds and explicitly opts in. */
SET XACT_ABORT ON;
DECLARE @ExpectedDatabase sysname = N'AGB2B_REHEARSAL_COPY'; -- central runner binds its validated exact target
IF @ExpectedDatabase NOT IN (N'AGB2B_REHEARSAL_COPY',N'AGB2B_COPY')
   OR @ExpectedDatabase=N'AGB2B'
   OR DB_NAME()<>@ExpectedDatabase
BEGIN
    ;THROW 51100, 'Setting repair target is wrong or unauthorized.', 1;
END;
IF @@TRANCOUNT <> 0
BEGIN
    ;THROW 51101, 'Setting repair must own its transaction.', 1;
END;
DECLARE @Apply bit = 0;
DECLARE @AllowReviewedDuplicate bit = 0;
DECLARE @Marker nvarchar(255) = N'2026_12_06_repair_reviewed_duplicate_setting';
DECLARE @ArchivePreviewHash char(64);
DECLARE @ArchivePayload nvarchar(max);
DECLARE @HistoricalJson nvarchar(max);
DECLARE @HistoricalRows bigint;
DECLARE @HistoricalHash char(64);

IF OBJECT_ID(N'dbo.schema_migrations', N'U') IS NULL
BEGIN
    ;THROW 51102, 'Migration marker table is missing.', 1;
END;

BEGIN TRANSACTION;
BEGIN TRY
    IF OBJECT_ID(N'dbo.setting_old',N'U') IS NULL
    BEGIN
        ;THROW 51121, 'Reviewed historical dbo.setting_old table is missing.', 1;
    END;
    IF NOT EXISTS (
        SELECT 1 FROM sys.columns c
        JOIN sys.tables t ON t.object_id=c.object_id
        JOIN sys.schemas s ON s.schema_id=t.schema_id
        LEFT JOIN sys.identity_columns ic ON ic.object_id=c.object_id AND ic.column_id=c.column_id
        WHERE s.name=N'dbo' AND t.name=N'setting_old' AND c.name=N'setting_id'
          AND TYPE_NAME(c.user_type_id)=N'int' AND c.is_nullable=0 AND ic.column_id IS NOT NULL
          AND EXISTS (
              SELECT 1 FROM sys.indexes i
              JOIN sys.index_columns ix ON ix.object_id=i.object_id AND ix.index_id=i.index_id
              JOIN sys.columns k ON k.object_id=ix.object_id AND k.column_id=ix.column_id
              WHERE i.object_id=t.object_id AND i.is_unique=1 AND i.is_disabled=0 AND i.has_filter=0
                AND ix.key_ordinal=1 AND k.name=N'setting_id'
                AND (SELECT COUNT(*) FROM sys.index_columns all_ix
                     WHERE all_ix.object_id=i.object_id AND all_ix.index_id=i.index_id
                       AND all_ix.key_ordinal>0)=1
          )
    )
    BEGIN
        ;THROW 51122, 'Historical setting_old identity or unique-key semantics differ from reviewed schema.', 1;
    END;
    IF EXISTS (
        SELECT 1 FROM sys.foreign_keys
        WHERE parent_object_id=OBJECT_ID(N'dbo.setting_old')
           OR referenced_object_id=OBJECT_ID(N'dbo.setting_old')
    )
    BEGIN
        ;THROW 51123, 'Historical setting_old foreign-key dependencies require manual review.', 1;
    END;
    IF EXISTS (SELECT 1 FROM sys.triggers WHERE parent_id=OBJECT_ID(N'dbo.setting_old'))
    BEGIN
        ;THROW 51124, 'Historical setting_old triggers require manual review.', 1;
    END;
    IF EXISTS (
        SELECT 1 FROM sys.columns c JOIN sys.tables t ON t.object_id=c.object_id
        JOIN sys.schemas s ON s.schema_id=t.schema_id
        WHERE t.object_id<>OBJECT_ID(N'dbo.setting')
          AND c.name IN (N'setting_id',N'settingId')
          AND NOT (s.name=N'dbo' AND t.name=N'setting_old' AND c.name=N'setting_id')
    )
    BEGIN
        ;THROW 51110, 'Unexpected possible setting_id references require manual dependency review.', 1;
    END;

    SELECT @HistoricalRows=COUNT_BIG(*) FROM dbo.setting_old WITH (TABLOCKX,HOLDLOCK);
    SELECT @HistoricalJson=(SELECT * FROM dbo.setting_old ORDER BY setting_id FOR JSON PATH, INCLUDE_NULL_VALUES);
    SET @HistoricalHash=CONVERT(char(64),HASHBYTES('SHA2_256',CONVERT(varbinary(max),COALESCE(@HistoricalJson,N'[]'))),2);

    IF OBJECT_ID(N'dbo.reviewed_setting_repair_evidence',N'U') IS NULL
    BEGIN
        CREATE TABLE dbo.reviewed_setting_repair_evidence (
            evidence_id tinyint NOT NULL CONSTRAINT PK_reviewed_setting_repair_evidence PRIMARY KEY,
            historical_rows bigint NOT NULL,
            historical_sha256 char(64) NOT NULL,
            CONSTRAINT CK_reviewed_setting_repair_evidence_id CHECK (evidence_id=1),
            CONSTRAINT CK_reviewed_setting_repair_evidence_rows CHECK (historical_rows>=0)
        );
    END;
    IF (SELECT COUNT(*) FROM sys.columns WHERE object_id=OBJECT_ID(N'dbo.reviewed_setting_repair_evidence'))<>3
       OR NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id=OBJECT_ID(N'dbo.reviewed_setting_repair_evidence')
                      AND name=N'evidence_id' AND TYPE_NAME(user_type_id)=N'tinyint' AND is_nullable=0
                      AND is_identity=0 AND is_computed=0 AND default_object_id=0)
       OR NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id=OBJECT_ID(N'dbo.reviewed_setting_repair_evidence')
                      AND name=N'historical_rows' AND TYPE_NAME(user_type_id)=N'bigint' AND is_nullable=0
                      AND is_identity=0 AND is_computed=0 AND default_object_id=0)
       OR NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id=OBJECT_ID(N'dbo.reviewed_setting_repair_evidence')
                      AND name=N'historical_sha256' AND TYPE_NAME(user_type_id)=N'char' AND max_length=64 AND is_nullable=0
                      AND is_identity=0 AND is_computed=0 AND default_object_id=0)
       OR NOT EXISTS (
           SELECT 1 FROM sys.key_constraints k
           JOIN sys.indexes i ON i.object_id=k.parent_object_id AND i.index_id=k.unique_index_id
           JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id
           JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id
           WHERE k.parent_object_id=OBJECT_ID(N'dbo.reviewed_setting_repair_evidence')
             AND k.name=N'PK_reviewed_setting_repair_evidence' AND k.type=N'PK'
             AND i.is_unique=1 AND i.is_disabled=0 AND c.name=N'evidence_id' AND ic.key_ordinal=1
             AND (SELECT COUNT(*) FROM sys.index_columns all_ic
                  WHERE all_ic.object_id=i.object_id AND all_ic.index_id=i.index_id
                    AND all_ic.key_ordinal>0)=1
       )
       OR (SELECT COUNT(*) FROM sys.indexes
           WHERE object_id=OBJECT_ID(N'dbo.reviewed_setting_repair_evidence')
             AND index_id>0 AND is_hypothetical=0)<>1
       OR (SELECT COUNT(*) FROM sys.check_constraints
           WHERE parent_object_id=OBJECT_ID(N'dbo.reviewed_setting_repair_evidence'))<>2
       OR NOT EXISTS (
           SELECT 1 FROM sys.check_constraints
           WHERE parent_object_id=OBJECT_ID(N'dbo.reviewed_setting_repair_evidence')
             AND name=N'CK_reviewed_setting_repair_evidence_id' AND is_disabled=0 AND is_not_trusted=0
             AND LOWER(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(definition,N'[',N''),N']',N''),N'(',N''),N')',N''),N' ',N''))=N'evidence_id=1'
       )
       OR NOT EXISTS (
           SELECT 1 FROM sys.check_constraints
           WHERE parent_object_id=OBJECT_ID(N'dbo.reviewed_setting_repair_evidence')
             AND name=N'CK_reviewed_setting_repair_evidence_rows' AND is_disabled=0 AND is_not_trusted=0
             AND LOWER(REPLACE(REPLACE(REPLACE(REPLACE(REPLACE(definition,N'[',N''),N']',N''),N'(',N''),N')',N''),N' ',N''))=N'historical_rows>=0'
       )
       OR EXISTS (SELECT 1 FROM sys.foreign_keys
                  WHERE parent_object_id=OBJECT_ID(N'dbo.reviewed_setting_repair_evidence')
                     OR referenced_object_id=OBJECT_ID(N'dbo.reviewed_setting_repair_evidence'))
       OR EXISTS (SELECT 1 FROM sys.triggers WHERE parent_id=OBJECT_ID(N'dbo.reviewed_setting_repair_evidence'))
       OR (SELECT COUNT_BIG(*) FROM dbo.reviewed_setting_repair_evidence)>1
    BEGIN
        ;THROW 51125, 'Historical setting repair evidence schema or inventory differs from the required shape.', 1;
    END;
    IF EXISTS (SELECT 1 FROM dbo.reviewed_setting_repair_evidence WHERE evidence_id<>1)
    BEGIN
        ;THROW 51125, 'Historical setting repair evidence contains an unknown identity.', 1;
    END;
    IF EXISTS (SELECT 1 FROM dbo.reviewed_setting_repair_evidence)
       AND NOT EXISTS (SELECT 1 FROM dbo.reviewed_setting_repair_evidence
                       WHERE evidence_id=1 AND historical_rows=@HistoricalRows
                         AND historical_sha256=@HistoricalHash)
    BEGIN
        ;THROW 51126, 'Historical setting_old rows differ from their committed preservation digest.', 1;
    END;
    IF EXISTS (SELECT 1 FROM dbo.reviewed_setting_repair_evidence)
       AND NOT EXISTS (SELECT 1 FROM dbo.schema_migrations WHERE name=@Marker)
    BEGIN
        ;THROW 51130, 'Historical preservation evidence exists without its atomic setting repair marker.', 1;
    END;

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
        IF NOT EXISTS (SELECT 1 FROM dbo.reviewed_setting_repair_evidence WHERE evidence_id=1)
        BEGIN
            ;THROW 51127, 'Setting repair marker exists without historical preservation evidence.', 1;
        END;
        IF @DuplicateGroups <> 0
        BEGIN
            ;THROW 51103, 'Setting repair marker exists but duplicate keys remain.', 1;
        END;
        IF (SELECT COUNT_BIG(*) FROM dbo.account_reconciliation_archive
            WHERE source_table=N'setting' AND source_key=N'1073'
              AND record_type=N'reviewed_setting_duplicate') <> 1
        BEGIN
            ;THROW 51116, 'Setting repair marker exists without its exact archived source row.', 1;
        END;
    END
    ELSE IF @DuplicateGroups <> 0
    BEGIN
        IF @Apply <> 1 OR @AllowReviewedDuplicate <> 1 OR @DuplicateGroups <> 1
        BEGIN
            ;THROW 51104, 'Unreviewed setting duplicates; no rows changed.', 1;
        END;
        IF (SELECT COUNT_BIG(*) FROM dbo.setting WHERE user_id=4768 AND package_name='AG' AND quiz_id=3) <> 2
        BEGIN
            ;THROW 51105, 'Reviewed setting key does not contain exactly two rows.', 1;
        END;
        IF (SELECT COUNT_BIG(*) FROM dbo.setting WHERE setting_id IN (1072,1073)) <> 2
        BEGIN
            ;THROW 51106, 'Reviewed setting IDs do not both exist.', 1;
        END;
        IF (SELECT COUNT_BIG(*) FROM dbo.setting WHERE setting_id IN (1072,1073)
             AND user_id=4768 AND package_name='AG' AND quiz_id=3) <> 2
        BEGIN
            ;THROW 51114, 'Reviewed setting IDs do not match the approved key.', 1;
        END;
        IF EXISTS (
            SELECT user_id,package_name,quiz_id,description,voice,editor_id FROM dbo.setting WHERE setting_id=1072
            EXCEPT
            SELECT user_id,package_name,quiz_id,description,voice,editor_id FROM dbo.setting WHERE setting_id=1073
        ) OR EXISTS (
            SELECT user_id,package_name,quiz_id,description,voice,editor_id FROM dbo.setting WHERE setting_id=1073
            EXCEPT
            SELECT user_id,package_name,quiz_id,description,voice,editor_id FROM dbo.setting WHERE setting_id=1072
        )
        BEGIN
            ;THROW 51107, 'Reviewed setting content differs; no rows changed.', 1;
        END;
        IF EXISTS (
            SELECT 1 FROM sys.foreign_key_columns WHERE referenced_object_id=OBJECT_ID(N'dbo.setting')
        )
        BEGIN
            ;THROW 51108, 'Foreign key references to setting require manual dependency review.', 1;
        END;
        IF EXISTS (
            SELECT 1 FROM sys.triggers WHERE parent_id=OBJECT_ID(N'dbo.setting')
        )
        BEGIN
            ;THROW 51109, 'Setting triggers require manual side-effect review.', 1;
        END;
        IF EXISTS (
            SELECT 1 FROM sys.sql_expression_dependencies
            WHERE referenced_id=OBJECT_ID(N'dbo.setting') AND referencing_id<>OBJECT_ID(N'dbo.setting')
        )
        BEGIN
            ;THROW 51111, 'SQL object dependencies on setting require manual review.', 1;
        END;
        IF EXISTS (
            SELECT 1 FROM sys.sql_modules m JOIN sys.objects o ON o.object_id=m.object_id
            WHERE o.object_id<>OBJECT_ID(N'dbo.setting')
              AND (LOWER(m.definition) LIKE N'%setting_id%' OR LOWER(m.definition) LIKE N'%settingid%')
        )
        BEGIN
            ;THROW 51115, 'Module text may reference setting IDs; manual dependency review required.', 1;
        END;
        IF OBJECT_ID(N'dbo.account_reconciliation_archive',N'U') IS NULL
           OR NOT EXISTS (SELECT 1 FROM dbo.account_reconciliation_evidence WHERE evidence_id=1)
        BEGIN
            ;THROW 51117, 'Account reconciliation archive/evidence is required before setting repair.', 1;
        END;
        IF EXISTS (
            SELECT 1 FROM dbo.account_reconciliation_archive
            WHERE source_table=N'setting' AND source_key=N'1073'
              AND record_type=N'reviewed_setting_duplicate'
        )
        BEGIN
            ;THROW 51118, 'Unexpected prior archive for setting_id 1073; inspect before repair.', 1;
        END;
        SELECT @ArchivePreviewHash=preview_sha256
        FROM dbo.account_reconciliation_evidence WHERE evidence_id=1;
        SET @ArchivePayload = (
            SELECT setting_id,user_id,package_name,quiz_id,description,voice,editor_id,created_time,edited_time
            FROM dbo.setting WHERE setting_id=1073
            FOR JSON PATH, WITHOUT_ARRAY_WRAPPER, INCLUDE_NULL_VALUES
        );
        IF @ArchivePreviewHash IS NULL OR @ArchivePayload IS NULL
        BEGIN
            ;THROW 51119, 'Exact setting archive payload or preview evidence is unavailable.', 1;
        END;
        INSERT dbo.account_reconciliation_archive
            (source_user_id,keeper_user_id,source_table,source_key,record_type,payload_json,preview_sha256)
        VALUES
            (4768,4768,N'setting',N'1073',N'reviewed_setting_duplicate',@ArchivePayload,@ArchivePreviewHash);
        IF @@ROWCOUNT <> 1
        BEGIN
            ;THROW 51120, 'Reviewed setting archive did not insert exactly one row.', 1;
        END;
        DELETE dbo.setting WHERE setting_id=1073 AND user_id=4768 AND package_name='AG' AND quiz_id=3;
        IF @@ROWCOUNT <> 1
        BEGIN
            ;THROW 51112, 'Reviewed setting deletion did not remove exactly setting_id 1073.', 1;
        END;
    END;

    SELECT @HistoricalJson=(SELECT * FROM dbo.setting_old ORDER BY setting_id FOR JSON PATH, INCLUDE_NULL_VALUES);
    IF (SELECT COUNT_BIG(*) FROM dbo.setting_old)<>@HistoricalRows
       OR CONVERT(char(64),HASHBYTES('SHA2_256',CONVERT(varbinary(max),COALESCE(@HistoricalJson,N'[]'))),2)<>@HistoricalHash
    BEGIN
        ;THROW 51128, 'Historical setting_old row count or content changed during repair.', 1;
    END;
    IF NOT EXISTS (SELECT 1 FROM dbo.reviewed_setting_repair_evidence WHERE evidence_id=1)
    BEGIN
        INSERT dbo.reviewed_setting_repair_evidence(evidence_id,historical_rows,historical_sha256)
        VALUES (1,@HistoricalRows,@HistoricalHash);
        IF @@ROWCOUNT<>1
        BEGIN
            ;THROW 51129, 'Historical setting preservation evidence did not insert exactly once.', 1;
        END;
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
        BEGIN
            ;THROW 51113, 'Existing setting index differs from required unique key.', 1;
        END;
    END
    ELSE
    BEGIN
        CREATE UNIQUE INDEX ux_setting_user_package_quiz ON dbo.setting(user_id,package_name,quiz_id);
    END;

    IF NOT EXISTS (SELECT 1 FROM dbo.schema_migrations WHERE name=@Marker)
    BEGIN
        INSERT dbo.schema_migrations(name) VALUES (@Marker);
    END;
    COMMIT TRANSACTION;
END TRY
BEGIN CATCH
    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;
    ;THROW;
END CATCH;
