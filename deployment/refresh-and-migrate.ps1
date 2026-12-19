[CmdletBinding()]
param(
    [ValidateSet('', 'Refresh', 'Resume')]
    [string]$Mode = '',
    [switch]$InitializePolicy,
    [switch]$LockAfterCutover,
    [switch]$BackupExistingCopy,
    [switch]$StartApplications,
    [switch]$TestMode,
    [string]$RepositoryRoot = (Split-Path -Parent $PSScriptRoot),
    [string]$EnvironmentFile = (Join-Path (Split-Path -Parent $PSScriptRoot) '.env'),
    [string]$PrivatePolicy = 'C:\ProgramData\AGB2B\refresh-policy.json',
    [string]$PriorPreview = 'C:\migration-private\refresh-20261209-144036\preview.json',
    [string]$PriorManifest = 'C:\migration-private\refresh-20261209-144036\runtime-approved.json',
    [string]$RedisPasswordFile = 'C:\Users\Administrator\AppData\Local\AGB2B-private\redis-password.txt',
    [string]$StateDirectory = 'C:\ProgramData\AGB2B'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SourceDatabase = 'AGB2B'
$DestinationDatabase = 'AGB2B_COPY'
$AllowedApiNames = @('ag-test-api-primary-1', 'ags-test-student-api-primary-1')
$StateRoot = $StateDirectory
$StateFile = Join-Path $StateRoot 'refresh-state.json'
$LockFile = Join-Path $StateRoot 'refresh.lock'
$CutoverLockFile = Join-Path $StateRoot 'production-cutover.lock'
$HeldLock = $null
$StoppedApis = $false
$MigrationSucceeded = $false
$SqlConnection = $null
$WorkflowCompleted = $false
$ApiStartupAttempted = $false

function Read-LocalEnvironment([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw 'Required local environment file is missing.' }
    foreach ($line in Get-Content -LiteralPath $Path) {
        if ($line -match '^\s*(?:#|$)') { continue }
        if ($line -notmatch '^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$') { throw 'Environment file contains an invalid assignment.' }
        $name = $Matches[1]; $value = $Matches[2]
        if ($value.Length -ge 2 -and (($value.StartsWith('"') -and $value.EndsWith('"')) -or ($value.StartsWith("'") -and $value.EndsWith("'")))) {
            $value = $value.Substring(1, $value.Length - 2)
        }
        [Environment]::SetEnvironmentVariable($name, $value, 'Process')
    }
}

function Assert-PrivateAcl([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw 'A required private file is missing.' }
    if ((Get-Item -LiteralPath $Path).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Private configuration files cannot be reparse points.' }
    $acl = Get-Acl -LiteralPath $Path
    $broadSids = @('S-1-1-0', 'S-1-5-11', 'S-1-5-32-545')
    foreach ($rule in $acl.Access) {
        $sid = ''
        try { $sid = $rule.IdentityReference.Translate([System.Security.Principal.SecurityIdentifier]).Value } catch { }
        if ($rule.AccessControlType -eq 'Allow' -and $sid -in $broadSids -and
            ($rule.FileSystemRights.ToString() -match 'Read|Write|Modify|FullControl')) {
            throw 'Private environment or migration policy ACL grants access to a broad user group.'
        }
    }
}

function Read-JsonPrivate([string]$Path) {
    Assert-PrivateAcl $Path
    return Get-Content -LiteralPath $Path -Raw | ConvertFrom-Json
}

function Assert-ApplicationEnvironment() {
    $required = @{
        AG_ENV = 'production'
        AG_DB_DATABASE = 'AGB2B_COPY'
        AG_BASE_PATH = 'D:\WebSites\TestProjects'
        AG_REDIS_CACHE_OTP = 'verify_cache_AGB2B_COPY'
        AG_REDIS_QUEUE_NAME = 'userAGB2BCOPYReport'
        AG_LIBREOFFICE_PATH = 'D:\Program Files\LibreOffice\program\soffice.exe'
    }
    foreach ($name in $required.Keys) {
        $actual = [Environment]::GetEnvironmentVariable($name, 'Process')
        if ([string]$actual -ine [string]$required[$name]) { throw "Required production COPY application setting $name differs from its verified value." }
    }
    # Earlier NAMA test activation in .env never blocks a COPY rebuild: every process this
    # script starts runs with real payments and NAMA disabled.
    if ($env:AG_MELLAT_ENABLED -match '^(?i:true|yes|1|on)$' -or $env:AG_NAMA_ENABLED -match '^(?i:true|yes|1|on)$') { Write-Host 'FLAGS_FORCED_OFF: AG_MELLAT_ENABLED and AG_NAMA_ENABLED are disabled for this run' }
    $env:AG_MELLAT_ENABLED = 'false'; $env:AG_NAMA_ENABLED = '0'
    foreach ($name in @('AG_DB_SERVER', 'AG_DB_UID', 'AG_DB_PWD', 'AG_PASSWORD_SECRET_KEY', 'AG_KAVENEGAR_API_KEY', 'AG_REDIS_HOST', 'AG_REDIS_PORT', 'AG_REDIS_DB')) {
        if ([string]::IsNullOrWhiteSpace([Environment]::GetEnvironmentVariable($name, 'Process'))) { throw "Required application setting $name is missing." }
    }
}

function Open-Sql([string]$Catalog = 'master') {
    $builder = [System.Data.SqlClient.SqlConnectionStringBuilder]::new()
    $builder['Data Source'] = $env:AG_DB_SERVER
    $builder['Initial Catalog'] = $Catalog
    $builder['User ID'] = $env:AG_DB_UID
    $builder['Password'] = $env:AG_DB_PWD
    $builder['Encrypt'] = $true
    $builder['TrustServerCertificate'] = ($env:AG_DB_TRUST_CERT -match '^(?i:yes|true|1)$')
    $builder['Connect Timeout'] = 15
    $connection = [System.Data.SqlClient.SqlConnection]::new($builder.ConnectionString)
    $connection.Open()
    return $connection
}

function Invoke-Reader($Connection, [string]$Sql) {
    $command = $Connection.CreateCommand(); $command.CommandText = $Sql; $command.CommandTimeout = 0
    $reader = $command.ExecuteReader()
    try {
        $table = [System.Data.DataTable]::new(); $table.Load($reader); return ,$table
    } finally { $reader.Dispose(); $command.Dispose() }
}

function Invoke-NonQuery($Connection, [string]$Sql) {
    $command = $Connection.CreateCommand(); $command.CommandText = $Sql; $command.CommandTimeout = 0
    try { [void]$command.ExecuteNonQuery() } finally { $command.Dispose() }
}

function Quote-SqlLiteral([string]$Value) { return "N'" + $Value.Replace("'", "''") + "'" }
function Quote-SqlIdentifier([string]$Value) { return '[' + $Value.Replace(']', ']]') + ']' }

function Get-ServerIdentity($Connection) {
    $table = Invoke-Reader $Connection "SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')) AS server_name"
    return [string]$table.Rows[0]['server_name']
}

function Get-DatabaseIdentity($Connection, [string]$Database, [switch]$AllowMissing) {
    $table = Invoke-Reader $Connection ("SELECT d.name AS database_name, d.create_date, d.state_desc, drs.database_guid FROM sys.databases d JOIN sys.database_recovery_status drs ON drs.database_id=d.database_id WHERE d.name=" + (Quote-SqlLiteral $Database))
    if ($table.Rows.Count -eq 0 -and $AllowMissing) { return $null }
    if ($table.Rows.Count -ne 1 -or $table.Rows[0]['state_desc'] -ne 'ONLINE') { throw "Database identity/state validation failed for $Database." }
    return $table.Rows[0]
}

function Get-VerifiedRestoreRecord($Connection, [string]$BackupSetGuid, [long]$BaselineRestoreId, [switch]$AllowMissing) {
    $guid = Quote-SqlLiteral $BackupSetGuid
    $table = Invoke-Reader $Connection ("SELECT rh.restore_history_id,rh.restore_date,bs.backup_set_uuid,rh.destination_database_name FROM msdb.dbo.restorehistory rh JOIN msdb.dbo.backupset bs ON bs.backup_set_id=rh.backup_set_id WHERE rh.destination_database_name=N'AGB2B_COPY' AND bs.backup_set_uuid=" + $guid + " ORDER BY rh.restore_history_id")
    $latest = Invoke-Reader $Connection "SELECT TOP (1) rh.restore_history_id,bs.backup_set_uuid,rh.destination_database_name FROM msdb.dbo.restorehistory rh LEFT JOIN msdb.dbo.backupset bs ON bs.backup_set_id=rh.backup_set_id WHERE rh.destination_database_name=N'AGB2B_COPY' ORDER BY rh.restore_history_id DESC"
    if ($table.Rows.Count -eq 0 -and $AllowMissing) {
        $latestId = if ($latest.Rows.Count -eq 0) { 0L } else { [long]$latest.Rows[0]['restore_history_id'] }
        if ($latestId -ne $BaselineRestoreId) { throw 'Another restore occurred after this workflow saved its pre-restore checkpoint.' }
        return $null
    }
    if ($table.Rows.Count -ne 1) { throw 'The verified backup must have exactly one COPY restore-history record.' }
    if ($latest.Rows.Count -ne 1 -or [string]$latest.Rows[0]['backup_set_uuid'] -ine $BackupSetGuid -or
        [long]$latest.Rows[0]['restore_history_id'] -ne [long]$table.Rows[0]['restore_history_id']) {
        throw 'A different or repeated restore replaced the expected COPY restore operation.'
    }
    return $table.Rows[0]
}

function Get-LatestCopyRestoreId($Connection) {
    $latest = Invoke-Reader $Connection "SELECT TOP (1) restore_history_id FROM msdb.dbo.restorehistory WHERE destination_database_name=N'AGB2B_COPY' ORDER BY restore_history_id DESC"
    if ($latest.Rows.Count -eq 0) { return 0L }
    return [long]$latest.Rows[0]['restore_history_id']
}

function Complete-RestoreGenerationCapture($Connection, $State, [string]$Python, [string]$Root) {
    $restore = Get-VerifiedRestoreRecord $Connection ([string]$State.backup_set_guid) ([long]$State.restore_history_baseline_id)
    if ($State.restore_history_id -and [long]$State.restore_history_id -ne [long]$restore['restore_history_id']) {
        throw 'COPY restore history no longer matches the durable restore operation.'
    }
    $destination = Get-DatabaseIdentity $Connection $DestinationDatabase
    if ($State.destination_database_guid -and [string]$State.destination_database_guid -ine [string]$destination['database_guid']) {
        throw 'COPY database identity changed after the recorded restore.'
    }
    Invoke-NonQuery $Connection 'ALTER DATABASE [AGB2B_COPY] SET ALLOW_SNAPSHOT_ISOLATION ON;'
    $snapshot = Invoke-Reader $Connection "SELECT snapshot_isolation_state FROM sys.databases WHERE name=N'AGB2B_COPY'"
    if ($snapshot.Rows.Count -ne 1 -or [int]$snapshot.Rows[0]['snapshot_isolation_state'] -ne 1) { throw 'COPY snapshot isolation could not be verified after restore/recovery.' }
    $State.restore_history_id = [long]$restore['restore_history_id']
    $State.restore_date_utc = ([datetime]$restore['restore_date']).ToUniversalTime().ToString('o')
    $State.destination_database_guid = [string]$destination['database_guid']
    Set-RefreshStage $State 'restore_verified'
    Save-State $State
    $generation = Get-DatabaseGeneration $Python $Root
    $confirm = Get-VerifiedRestoreRecord $Connection ([string]$State.backup_set_guid) ([long]$State.restore_history_baseline_id)
    if ([long]$confirm['restore_history_id'] -ne [long]$State.restore_history_id) {
        throw 'Another restore occurred while capturing the restored database generation.'
    }
    $State.generation = $generation
    $State.generation_captured_utc = [DateTime]::UtcNow.ToString('o')
    Set-RefreshStage $State 'restored'
    Save-State $State
}

function Set-PrivateStateAcl([string]$Path) {
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    & icacls $Path /inheritance:r /grant:r "$($identity):(OI)(CI)F" 'SYSTEM:(OI)(CI)F' 'BUILTIN\Administrators:(OI)(CI)F' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not restrict the migration state directory ACL.' }
}

function Set-PrivateFileAcl([string]$Path) {
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    & icacls $Path /inheritance:r /grant:r "$($identity):F" 'SYSTEM:F' 'BUILTIN\Administrators:F' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not restrict a private migration file ACL.' }
}

function Save-State($State) {
    Assert-StateSchema $State
    $temporary = "$StateFile.tmp"
    $json = $State | ConvertTo-Json -Depth 20
    [IO.File]::WriteAllText($temporary, $json, [Text.UTF8Encoding]::new($false))
    Assert-PrivateAcl $temporary
    [void](Move-Item -LiteralPath $temporary -Destination $StateFile -Force)
}

function Get-RefreshStateProperties() {
    return @(
        'workflow_id', 'mode', 'source_database', 'destination_database',
        'sql_connection_address', 'expected_server_name', 'source_database_guid',
        'destination_database_guid', 'backup_path', 'backup_set_guid',
        'restore_history_baseline_id', 'restore_history_id', 'restore_date_utc', 'generation', 'generation_captured_utc',
        'stage', 'previous_stage', 'started_utc', 'completed_utc', 'account_policy_path',
        'destination_existed', 'rollback_backup_path', 'rollback_backup_set_guid',
        'conversion_plan_path', 'pre_conversion_backup_path', 'pre_conversion_backup_set_guid', 'checkpoints'
    )
}

function New-RefreshState([string]$ModeValue, $Policy, [string]$AccountPolicyPath) {
    return [pscustomobject][ordered]@{
        workflow_id = [guid]::NewGuid().ToString('N')
        mode = $ModeValue
        source_database = $SourceDatabase
        destination_database = $DestinationDatabase
        sql_connection_address = [string]$Policy.sql_connection_address
        expected_server_name = [string]$Policy.expected_server_name
        source_database_guid = $null
        destination_database_guid = $null
        backup_path = $null
        backup_set_guid = $null
        restore_history_baseline_id = $null
        restore_history_id = $null
        restore_date_utc = $null
        generation = $null
        generation_captured_utc = $null
        stage = 'preflight'
        previous_stage = $null
        started_utc = [DateTime]::UtcNow.ToString('o')
        completed_utc = $null
        account_policy_path = $AccountPolicyPath
        destination_existed = $null
        rollback_backup_path = $null
        rollback_backup_set_guid = $null
        conversion_plan_path = $null
        pre_conversion_backup_path = $null
        pre_conversion_backup_set_guid = $null
        checkpoints = [string[]]@()
    }
}

function Set-RefreshStage($State, [string]$NextStage) {
    $transitions = @{
        preflight = @('backup_verified')
        backup_verified = @('restore_verified')
        restore_verified = @('restored')
        restored = @('migration_in_progress')
        migration_in_progress = @('migration_verified')
        migration_verified = @('complete')
        complete = @()
    }
    if ($NextStage -eq $State.stage) { return }
    if ($NextStage -notin $transitions[[string]$State.stage]) { throw 'Illegal durable refresh stage transition.' }
    $State.previous_stage = [string]$State.stage
    $State.stage = $NextStage
}

function Assert-StateSchema($State) {
    if ($null -eq $State) { throw 'Durable refresh state is missing.' }
    $actual = @($State.PSObject.Properties.Name | Sort-Object)
    $expected = @(Get-RefreshStateProperties | Sort-Object)
    if (Compare-Object $actual $expected) { throw 'Durable refresh state schema is incomplete or contains unknown fields.' }
    if ($State.source_database -ne $SourceDatabase -or $State.destination_database -ne $DestinationDatabase -or
        -not $State.workflow_id -or -not $State.sql_connection_address -or
        $State.expected_server_name -ne 'AFRANET-1HD5S7I' -or
        $State.stage -notin @('preflight', 'backup_verified', 'restore_verified', 'restored', 'migration_in_progress', 'migration_verified', 'complete')) {
        throw 'Durable refresh state target, generation, or stage is invalid.'
    }
    $expectedPrevious = @{
        preflight = $null; backup_verified = 'preflight'; restore_verified = 'backup_verified'
        restored = 'restore_verified'; migration_in_progress = 'restored'
        migration_verified = 'migration_in_progress'; complete = 'migration_verified'
    }
    if ($State.previous_stage -ne $expectedPrevious[[string]$State.stage]) {
        throw 'Durable refresh state stage transition evidence is invalid.'
    }
    if ($State.stage -in @('restore_verified', 'restored', 'migration_in_progress', 'migration_verified', 'complete') -and
        (-not $State.backup_path -or -not $State.backup_set_guid -or -not $State.source_database_guid)) {
        throw 'Durable refresh state is missing the verified source backup identity.'
    }
    if ($State.stage -in @('backup_verified', 'restore_verified', 'restored', 'migration_in_progress', 'migration_verified', 'complete') -and
        $null -eq $State.restore_history_baseline_id) { throw 'Durable refresh state is missing its pre-restore history checkpoint.' }
    if ($State.stage -in @('restored', 'migration_in_progress', 'migration_verified', 'complete') -and
        (-not $State.restore_history_id -or -not $State.destination_database_guid -or -not $State.generation)) {
        throw 'Durable post-restore state is missing backup or exact restore identity evidence.'
    }
    if ($State.stage -eq 'restore_verified' -and (-not $State.restore_history_id -or -not $State.destination_database_guid)) {
        throw 'Durable restore checkpoint is missing exact SQL Server restore evidence.'
    }
    if ($State.stage -ne 'preflight' -and $null -eq $State.destination_existed) { throw 'Durable state does not record whether AGB2B_COPY existed before the refresh.' }
    if ([bool]$State.rollback_backup_path -ne [bool]$State.rollback_backup_set_guid -or ($State.rollback_backup_path -and -not $State.destination_existed)) {
        throw 'Durable state has incomplete rollback backup evidence for the previous AGB2B_COPY.'
    }
    $known = @(Get-MigrationCheckpointNames); $recorded = @($State.checkpoints)
    if ($recorded.Count -gt $known.Count) { throw 'Durable state contains unknown migration checkpoints.' }
    for ($i = 0; $i -lt $recorded.Count; $i++) { if ([string]$recorded[$i] -cne $known[$i]) { throw 'Durable migration checkpoints are not the ordered NAMA-09.0 chain.' } }
    if ($recorded.Count -gt 0 -and $State.stage -notin @('migration_in_progress', 'migration_verified', 'complete')) { throw 'Migration checkpoints exist before the migration stage.' }
    if ((@($State.checkpoints) -contains 'conversion_applied') -and (-not $State.pre_conversion_backup_path -or -not $State.pre_conversion_backup_set_guid -or -not $State.conversion_plan_path)) {
        throw 'Durable state records a NAMA conversion without its verified pre-conversion backup and plan.'
    }
}

function Get-MigrationCheckpointNames() {
    # The ordered NAMA-09.0 chain after the restore; each name is recorded once its stage passed.
    return @('copy_migrated', 'nama_schema', 'conversion_preflight', 'pre_conversion_backup', 'conversion_applied',
        'conversion_verified', 'reports_verified', 'completion_gates')
}

function Test-Checkpoint($State, [string]$Name) { return (@($State.checkpoints) -contains $Name) }

function Add-Checkpoint($State, [string]$Name) {
    if (Test-Checkpoint $State $Name) { return }
    $names = @(Get-MigrationCheckpointNames)
    $index = [Array]::IndexOf($names, $Name)
    if ($index -lt 0) { throw 'Unknown migration checkpoint.' }
    for ($i = 0; $i -lt $index; $i++) {
        if (-not (Test-Checkpoint $State $names[$i])) { throw "Migration checkpoint $Name cannot precede $($names[$i])." }
    }
    $State.checkpoints = [string[]](@($State.checkpoints) + $Name)
    Write-Host "CHECKPOINT $Name"
}

function New-VerifiedCopyBackup($Connection, $Policy, [string]$Prefix) {
    # A COPY_ONLY, checksummed full backup of AGB2B_COPY that is verified before anything relies on it.
    $destination = Get-DatabaseIdentity $Connection $DestinationDatabase
    $backupPath = Join-Path $Policy.backup_directory ($Prefix + (Get-Date -Format 'yyyyMMdd_HHmmss_fff') + '.bak')
    if (Test-Path -LiteralPath $backupPath) { throw 'AGB2B_COPY backup path already exists; refusing to overwrite.' }
    Invoke-NonQuery $Connection ('BACKUP DATABASE ' + (Quote-SqlIdentifier $DestinationDatabase) + ' TO DISK=' + (Quote-SqlLiteral $backupPath) + ' WITH COPY_ONLY,CHECKSUM,COMPRESSION,INIT,STATS=5;')
    $guid = Assert-VerifiedCopyBackup $Connection $Policy $backupPath $null
    $after = Get-DatabaseIdentity $Connection $DestinationDatabase
    if ([string]$after['database_guid'] -ine [string]$destination['database_guid']) { throw 'AGB2B_COPY identity changed while it was being backed up.' }
    return @{ path = $backupPath; guid = $guid }
}

function Assert-VerifiedCopyBackup($Connection, $Policy, [string]$BackupPath, [string]$ExpectedGuid) {
    if (-not (Test-Path -LiteralPath $BackupPath -PathType Leaf)) { throw 'A recorded AGB2B_COPY backup file is missing.' }
    Invoke-NonQuery $Connection ('RESTORE VERIFYONLY FROM DISK=' + (Quote-SqlLiteral $BackupPath) + ' WITH CHECKSUM;')
    $header = Invoke-Reader $Connection ('RESTORE HEADERONLY FROM DISK=' + (Quote-SqlLiteral $BackupPath) + ';')
    if ($header.Rows.Count -ne 1 -or [string]$header.Rows[0]['DatabaseName'] -ne $DestinationDatabase -or [int]$header.Rows[0]['BackupType'] -ne 1 -or
        [string]$header.Rows[0]['ServerName'] -ine [string]$Policy.expected_server_name -or [string]$header.Rows[0]['BackupSetGUID'] -eq '' -or
        -not [bool]$header.Rows[0]['IsCopyOnly'] -or -not [bool]$header.Rows[0]['HasBackupChecksums'] -or
        ($ExpectedGuid -and [string]$header.Rows[0]['BackupSetGUID'] -ine $ExpectedGuid)) {
        throw 'AGB2B_COPY backup header does not identify the expected verified full COPY_ONLY backup.'
    }
    return [string]$header.Rows[0]['BackupSetGUID']
}

function Invoke-RollbackBackup($Connection, $Policy, $State) {
    $existing = Get-DatabaseIdentity $Connection $DestinationDatabase -AllowMissing
    $State.destination_existed = ($null -ne $existing)
    if ($existing -and $BackupExistingCopy) {
        Write-Host 'STAGE_START previous_copy_rollback_backup'
        $rollback = New-VerifiedCopyBackup $Connection $Policy 'AGB2B_COPY_ROLLBACK_'
        $State.rollback_backup_path = $rollback.path
        $State.rollback_backup_set_guid = $rollback.guid
        Write-Host 'STAGE_PASS previous_copy_rollback_backup'
    } elseif ($existing) {
        Write-Host 'COPY_REPLACED_WITHOUT_ROLLBACK: the disposable AGB2B_COPY is rebuilt from scratch (add -BackupExistingCopy to keep a rollback backup)'
    } else {
        Write-Host 'COPY_ABSENT: the fresh AGB2B backup will be restored as a new AGB2B_COPY'
    }
    Save-State $State
}

function Invoke-RefreshRestore($Connection, $Policy, $State, [string]$Python, [string]$Root) {
    Invoke-RollbackBackup $Connection $Policy $State
    $sourceIdentityBefore = Get-DatabaseIdentity $Connection $SourceDatabase
    $sourceFiles = Invoke-Reader $Connection ("SELECT physical_name FROM sys.master_files WHERE database_id=DB_ID(" + (Quote-SqlLiteral $SourceDatabase) + ")")
    $backupPath = Join-Path $Policy.backup_directory ("AGB2B_FINAL_" + (Get-Date -Format 'yyyyMMdd_HHmmss_fff') + '.bak')
    if (Test-Path -LiteralPath $backupPath) { throw 'Fresh source backup path already exists; refusing to overwrite.' }
    $backupSql = 'BACKUP DATABASE ' + (Quote-SqlIdentifier $SourceDatabase) + ' TO DISK=' + (Quote-SqlLiteral $backupPath) + ' WITH COPY_ONLY,CHECKSUM,COMPRESSION,INIT,STATS=5;'
    Write-Host 'STAGE_START source_copy_only_checksum_backup'
    Invoke-NonQuery $Connection $backupSql
    Invoke-NonQuery $Connection ('RESTORE VERIFYONLY FROM DISK=' + (Quote-SqlLiteral $backupPath) + ' WITH CHECKSUM;')
    $header = Invoke-Reader $Connection ('RESTORE HEADERONLY FROM DISK=' + (Quote-SqlLiteral $backupPath) + ';')
    if ($header.Rows.Count -ne 1 -or $header.Rows[0]['DatabaseName'] -ne $SourceDatabase -or [int]$header.Rows[0]['BackupType'] -ne 1 -or
        [string]$header.Rows[0]['ServerName'] -ine [string]$Policy.expected_server_name -or [string]$header.Rows[0]['BackupSetGUID'] -eq '' -or
        -not $header.Columns.Contains('IsCopyOnly') -or -not [bool]$header.Rows[0]['IsCopyOnly'] -or
        -not $header.Columns.Contains('HasBackupChecksums') -or -not [bool]$header.Rows[0]['HasBackupChecksums'] -or
        [datetime]$header.Rows[0]['DatabaseCreationDate'] -ne [datetime]$sourceIdentityBefore['create_date']) {
        throw 'Verified backup header does not identify a full AGB2B database backup.'
    }
    $State.backup_path = $backupPath
    $State.backup_set_guid = [string]$header.Rows[0]['BackupSetGUID']
    $State.source_database_guid = [string]$sourceIdentityBefore['database_guid']
    $State.restore_history_baseline_id = Get-LatestCopyRestoreId $Connection
    Set-RefreshStage $State 'backup_verified'
    Save-State $State
    $sourceIdentityAfter = Get-DatabaseIdentity $Connection $SourceDatabase
    if ($sourceIdentityBefore['database_name'] -ne $sourceIdentityAfter['database_name'] -or
        [string]$sourceIdentityBefore['create_date'] -ne [string]$sourceIdentityAfter['create_date'] -or
        [string]$sourceIdentityBefore['database_guid'] -ne [string]$sourceIdentityAfter['database_guid']) {
        throw 'Source database identity changed while its backup was being created.'
    }
    Invoke-RestoreVerifiedBackup $Connection $Policy $State $Python $Root
}

function Invoke-RestoreVerifiedBackup($Connection, $Policy, $State, [string]$Python, [string]$Root) {
    $backupPath = [string]$State.backup_path
    Invoke-NonQuery $Connection ('RESTORE VERIFYONLY FROM DISK=' + (Quote-SqlLiteral $backupPath) + ' WITH CHECKSUM;')
    $header = Invoke-Reader $Connection ('RESTORE HEADERONLY FROM DISK=' + (Quote-SqlLiteral $backupPath) + ';')
    if ($header.Rows.Count -ne 1 -or $header.Rows[0]['DatabaseName'] -ne $SourceDatabase -or
        [string]$header.Rows[0]['BackupSetGUID'] -ine [string]$State.backup_set_guid -or
        [string]$header.Rows[0]['ServerName'] -ine [string]$State.expected_server_name -or
        -not [bool]$header.Rows[0]['IsCopyOnly'] -or -not [bool]$header.Rows[0]['HasBackupChecksums']) {
        throw 'Saved source backup no longer matches the durable verified backup identity.'
    }
    $sourceFiles = Invoke-Reader $Connection ("SELECT physical_name FROM sys.master_files WHERE database_id=DB_ID(" + (Quote-SqlLiteral $SourceDatabase) + ")")
    $list = Invoke-Reader $Connection ('RESTORE FILELISTONLY FROM DISK=' + (Quote-SqlLiteral $backupPath) + ';')
    if ($list.Rows.Count -lt 1) { throw 'Backup contains no physical database files.' }
    $moves = [Collections.Generic.List[string]]::new()
    $movePaths = [Collections.Generic.List[string]]::new()
    $moveOwners = [Collections.Generic.List[object]]::new()
    $sourcePathArray = [Collections.Generic.List[string]]::new()
    foreach ($sourceRow in $sourceFiles.Rows) { $sourcePathArray.Add([string]$sourceRow['physical_name']) }
    $paths = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
    foreach ($row in $sourceFiles.Rows) { [void]$paths.Add([IO.Path]::GetFullPath([string]$row['physical_name'])) }
    $fileOrdinal = 0
    foreach ($file in $list.Rows) {
        $type = [string]$file['Type']; $logical = [string]$file['LogicalName']
        if ($type -eq 'L') { $folder = [string]$Policy.log_directory; $extension = '.ldf' }
        elseif ($type -eq 'D') { $folder = [string]$Policy.data_directory; $extension = if ($fileOrdinal -eq 0) { '.mdf' } else { '.ndf' } }
        else { throw 'Backup contains an unsupported SQL Server file type.' }
        if (-not [IO.Path]::IsPathRooted($folder) -or -not (Test-Path -LiteralPath $folder -PathType Container)) { throw 'Configured destination file directory is invalid.' }
        $safe = [regex]::Replace($logical, '[^A-Za-z0-9_.-]', '_')
        $destinationPath = [IO.Path]::GetFullPath((Join-Path $folder ("AGB2B_COPY_" + $safe + $extension)))
        if (-not $paths.Add($destinationPath)) { throw 'Destination file mapping collides with a source or another destination path.' }
        $existing = Invoke-Reader $Connection ('SELECT DB_NAME(database_id) AS database_name FROM sys.master_files WHERE physical_name=' + (Quote-SqlLiteral $destinationPath))
        foreach ($ownerRow in $existing.Rows) { if ([string]$ownerRow['database_name'] -ne $DestinationDatabase) { throw 'A COPY restore file path belongs to an unrelated database.' } }
        if ((Test-Path -LiteralPath $destinationPath) -and $existing.Rows.Count -eq 0) { throw 'Refusing to overwrite an unregistered destination file.' }
        $moveOwner = if ($existing.Rows.Count -gt 0) { $DestinationDatabase } else { $null }
        $movePaths.Add($destinationPath)
        $moveOwners.Add($moveOwner)
        $moves.Add(('MOVE ' + (Quote-SqlLiteral $logical) + ' TO ' + (Quote-SqlLiteral $destinationPath)))
        if ($type -eq 'D') { $fileOrdinal++ }
    }
    $movePlanPath = Join-Path $StateRoot 'restore-move-plan.json'
    $movePlan = [ordered]@{ destination_database = $DestinationDatabase; source_paths = @($sourcePathArray); move_paths = @($movePaths); owners = @($moveOwners) } | ConvertTo-Json -Depth 10 -Compress
    [IO.File]::WriteAllText($movePlanPath, $movePlan, [Text.UTF8Encoding]::new($false))
    Assert-PrivateAcl $movePlanPath
    [void](Invoke-PythonModule $Python $Root 'helper.db.refresh_safety' @('--validate-move-plan', $movePlanPath))
    $target = Get-DatabaseIdentity $Connection $DestinationDatabase -AllowMissing
    $targetName = Quote-SqlIdentifier $DestinationDatabase
    if ($target) { Invoke-NonQuery $Connection ("ALTER DATABASE $targetName SET SINGLE_USER WITH ROLLBACK IMMEDIATE;") }
    try {
        $restoreSql = 'RESTORE DATABASE ' + $targetName + ' FROM DISK=' + (Quote-SqlLiteral $backupPath) + ' WITH REPLACE,CHECKSUM,RECOVERY,' + ($moves -join ',') + ',STATS=5;'
        Write-Host 'STAGE_START restore_verified_source_to_copy'
        Invoke-NonQuery $Connection $restoreSql
    } finally {
        try { Invoke-NonQuery $Connection "ALTER DATABASE $targetName SET MULTI_USER;" } catch { }
    }
    Invoke-NonQuery $Connection "ALTER DATABASE $targetName SET ALLOW_SNAPSHOT_ISOLATION ON;"
    Complete-RestoreGenerationCapture $Connection $State $Python $Root
    Write-Host 'STAGE_PASS backup_verified_restore_snapshot_isolation'
}

function Assert-TargetedPm2Processes([string]$Python, [string]$Root) {
    [void](Invoke-PythonModule $Python $Root 'helper.db.refresh_safety' @('--validate-ecosystem', '--repository-root', $Root))
    [void](Get-Pm2TargetStates $Python $Root -AllowMissing)
}

function Get-Pm2TargetStates([string]$Python, [string]$Root, [switch]$AllowMissing) {
    $processJson = @(& pm2 jlist 2>$null) -join [Environment]::NewLine
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($processJson)) { throw 'Could not inspect PM2 process identities.' }
    $jsonPath = Join-Path $StateRoot 'pm2-processes.json'
    [IO.File]::WriteAllText($jsonPath, $processJson, [Text.UTF8Encoding]::new($false))
    Assert-PrivateAcl $jsonPath
    try {
        Push-Location $Root
        try {
            $arguments = @('--validate-pm2-json', $jsonPath, '--repository-root', $Root)
            if ($AllowMissing) { $arguments += '--allow-missing-targets' }
            $validated = Invoke-PythonModule $Python $Root 'helper.db.refresh_safety' $arguments
        } finally { Pop-Location }
        return ([string]($validated -join '') | ConvertFrom-Json)
    } finally { Remove-Item -LiteralPath $jsonPath -Force -ErrorAction SilentlyContinue }
}

function Assert-Pm2Status([string]$ExpectedStatus, [string]$Python, [string]$Root, [switch]$AllowMissing) {
    $states = Get-Pm2TargetStates $Python $Root -AllowMissing:$AllowMissing
    foreach ($name in $AllowedApiNames) {
        if (-not ($states.PSObject.Properties.Name -contains $name)) {
            if ($AllowMissing) { continue }
            throw "Approved COPY API process $name is missing from PM2."
        }
        if ([string]$states.$name -ne $ExpectedStatus) { throw "Approved COPY API did not reach expected PM2 status $ExpectedStatus." }
    }
}

function Invoke-Pm2Native([string[]]$Arguments) {
    $output = @(& pm2 @Arguments 2>$null)
    $exitCode = [int]$LASTEXITCODE
    foreach ($line in $output) { Write-Host $line }
    return $exitCode
}

function Invoke-TargetedPm2([string]$Action, [string]$Python, [string]$Root) {
    if ($Action -notin @('stop', 'start-fresh')) { throw 'Unsupported targeted PM2 action.' }
    $env:PYTHON_PATH = $Python
    if ($Action -eq 'start-fresh') {
        [void](Invoke-PythonModule $Python $Root 'helper.db.refresh_safety' @('--validate-ecosystem', '--repository-root', $Root))
    }
    $states = Get-Pm2TargetStates $Python $Root -AllowMissing
    foreach ($name in $AllowedApiNames) {
        if ($Action -eq 'start-fresh') {
            if ($states.PSObject.Properties.Name -contains $name) {
                $pm2ExitCode = Invoke-Pm2Native @('delete', $name)
                if ($pm2ExitCode -ne 0) { throw 'PM2 could not remove an existing approved COPY API before ecosystem startup.' }
            }
            Push-Location $Root
            try {
                $pm2ExitCode = Invoke-Pm2Native @('start', (Join-Path $Root 'deployment\ecosystem.config.js'), '--only', $name, '--update-env')
                if ($pm2ExitCode -ne 0) { throw 'Ecosystem-based targeted COPY API startup failed.' }
            } finally { Pop-Location }
        } else {
            if (($states.PSObject.Properties.Name -contains $name) -and [string]$states.$name -ne 'stopped') {
                $pm2ExitCode = Invoke-Pm2Native @('stop', $name)
                if ($pm2ExitCode -ne 0) { throw "PM2 failed the targeted $Action action for an approved COPY API." }
            }
        }
    }
    if ($Action -eq 'stop') {
        $stopped = $false
        for ($attempt = 0; $attempt -lt 20; $attempt++) {
            try { Assert-Pm2Status 'stopped' $Python $Root -AllowMissing; $stopped = $true; break } catch { Start-Sleep -Seconds 1 }
        }
        if (-not $stopped) { throw 'Both approved COPY APIs were not confirmed stopped before database operations.' }
    }
    if ($Action -eq 'start-fresh') { Assert-Pm2Status 'online' $Python $Root }
}

function Stop-TargetedApisBestEffort([string]$Python, [string]$Root) {
    $stopErrors = New-Object 'System.Collections.Generic.List[string]'
    try { $states = Get-Pm2TargetStates $Python $Root -AllowMissing } catch { throw 'Failure cleanup could not safely identify COPY API processes.' }
    foreach ($name in $AllowedApiNames) {
        if (-not ($states.PSObject.Properties.Name -contains $name)) { continue }
        $stopped = $false
        for ($attempt = 0; $attempt -lt 3; $attempt++) {
            try {
                $pm2ExitCode = Invoke-Pm2Native @('stop', $name)
                if ($pm2ExitCode -eq 0) { $stopped = $true; break }
            } catch { }
            Start-Sleep -Seconds 1
        }
        if (-not $stopped) { $stopErrors.Add($name) }
    }
    if ($stopErrors.Count -gt 0) { throw ('Could not stop approved COPY API process(es): ' + ($stopErrors -join ', ')) }
    $verified = $false
    for ($attempt = 0; $attempt -lt 10; $attempt++) {
        try { Assert-Pm2Status 'stopped' $Python $Root -AllowMissing; $verified = $true; break } catch { Start-Sleep -Seconds 1 }
    }
    if (-not $verified) { throw 'Failure cleanup could not confirm both approved COPY APIs stopped.' }
}

function Get-TargetSummary([string]$ExpectedServerName) {
    $connection = Open-Sql $DestinationDatabase
    try {
        if ((Get-ServerIdentity $connection) -ine $ExpectedServerName) { throw 'Final report target server differs from the authorized server.' }
        $query = "SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')) AS server_name, DB_NAME() AS database_name, (SELECT COUNT_BIG(*) FROM dbo.users) AS users, (SELECT COUNT_BIG(*) FROM dbo.quiz_attempt) AS attempts, (SELECT COUNT_BIG(*) FROM dbo.quiz_question_answer) AS answers; SELECT u.role,COUNT_BIG(*) AS grant_rows FROM dbo.capacity_logs l JOIN dbo.users u ON u.user_id=l.user_id WHERE l.package_name LIKE 'PSY[_]%' AND l.[change]=1 GROUP BY u.role ORDER BY u.role;"
        $command = $connection.CreateCommand(); $command.CommandText = $query; $command.CommandTimeout = 0
        $reader = $command.ExecuteReader()
        try {
            $reader.Read() | Out-Null
            if ([string]$reader['database_name'] -ne $DestinationDatabase -or [string]$reader['server_name'] -ine $ExpectedServerName) { throw 'Final report database identity differs from authorized COPY.' }
            $summary = [ordered]@{ users = [long]$reader['users']; quiz_attempts = [long]$reader['attempts']; quiz_answers = [long]$reader['answers']; psy_grant_rows_by_role = @() }
            if ($reader.NextResult()) { while ($reader.Read()) { $summary.psy_grant_rows_by_role += [ordered]@{ role = [string]$reader['role']; rows = [long]$reader['grant_rows'] } } }
            return $summary
        } finally { $reader.Dispose(); $command.Dispose() }
    } finally { $connection.Dispose() }
}

function Get-DatabaseGeneration([string]$Python, [string]$Root) {
    Push-Location $Root
    try { $output = & $Python -u -m helper.db.refresh_generation 2>$null } finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) { throw 'Could not read the restored database generation fingerprint.' }
    $token = ([string]$output).Trim()
    if ($token -notmatch '^[0-9a-f]{64}$') { throw 'Generation command returned an invalid token.' }
    return $token
}

function Assert-SqlPermissions($Connection) {
    $result = Invoke-Reader $Connection "SELECT ISNULL(HAS_PERMS_BY_NAME(N'AGB2B',N'DATABASE',N'BACKUP DATABASE'),0) AS source_backup, ISNULL(IS_SRVROLEMEMBER(N'sysadmin'),0) AS is_sysadmin, ISNULL(IS_SRVROLEMEMBER(N'dbcreator'),0) AS is_dbcreator, CASE WHEN DB_ID(N'AGB2B_COPY') IS NULL THEN 1 ELSE ISNULL(HAS_PERMS_BY_NAME(N'AGB2B_COPY',N'DATABASE',N'CONTROL'),0) END AS copy_control"
    if ($result.Rows.Count -ne 1) { throw 'Could not verify backup, restore, and migration permissions.' }
    $row = $result.Rows[0]
    if ([int]$row['source_backup'] -ne 1 -and [int]$row['is_sysadmin'] -ne 1) { throw 'SQL login lacks BACKUP DATABASE permission on AGB2B.' }
    if ([int]$row['is_sysadmin'] -ne 1 -and [int]$row['is_dbcreator'] -ne 1) { throw 'SQL login requires sysadmin or dbcreator membership for the guarded COPY restore.' }
    if ([int]$row['copy_control'] -ne 1 -and [int]$row['is_sysadmin'] -ne 1) { throw 'SQL login lacks CONTROL permission on AGB2B_COPY for existing migrations.' }
    [void](Invoke-Reader $Connection 'SELECT TOP (0) restore_history_id FROM msdb.dbo.restorehistory;')
    [void](Invoke-Reader $Connection 'SELECT TOP (0) backup_set_uuid FROM msdb.dbo.backupset;')
}

function Test-MigrationRedis([string]$Python) {
    Write-Host 'STAGE_START isolated_migration_redis_preflight'
    $result = & $Python -u -c "from walrus import Database; import os; d=Database(host=os.environ['AG_REHEARSAL_REDIS_HOST'], port=int(os.environ['AG_REHEARSAL_REDIS_PORT']), db=int(os.environ['AG_REHEARSAL_REDIS_DB']), password=os.environ.get('AG_REHEARSAL_REDIS_PASSWORD') or None); ok=d.ping(); d.close(); print('PING_OK' if ok else 'PING_FAILED')" 2>$null
    if ($LASTEXITCODE -ne 0 -or $result -notcontains 'PING_OK') { throw 'Isolated migration Redis PING failed; no data was cleared.' }
    Write-Host 'STAGE_PASS isolated_migration_redis_preflight'
}

function Invoke-PythonModule([string]$Python, [string]$Root, [string]$Module, [string[]]$Arguments, [switch]$StreamOutput) {
    Push-Location $Root
    try {
        if ($StreamOutput) {
            & $Python -u -m $Module @Arguments | Out-Host
            $exitCode = $LASTEXITCODE
            $result = @()
        } else {
            $result = & $Python -u -m $Module @Arguments
            $exitCode = $LASTEXITCODE
        }
    } finally { Pop-Location }
    if ($exitCode -ne 0) { throw "Python stage $Module failed." }
    if (-not $StreamOutput) { return $result }
}

function Invoke-PythonScript([string]$Python, [string]$Root, [string]$Script, [string[]]$Arguments) {
    Push-Location $Root
    try { & $Python -u (Join-Path $Root $Script) @Arguments | Out-Host; $exitCode = $LASTEXITCODE } finally { Pop-Location }
    if ($exitCode -ne 0) { throw "Python script $Script stopped (exit $exitCode)." }
}

function Assert-NoProductionCutover() {
    # AGB2B_COPY is a disposable test database. Its NAMA test data (assignments, attempts,
    # admin sessions, test orders, pricing) and any earlier test activation never block a
    # refresh; only the explicit lock written at an approved production cutover does.
    if (Test-Path -LiteralPath $CutoverLockFile) { throw 'Production cutover lock is present: AGB2B_COPY was declared the production database and is never refreshed from AGB2B. Remove the lock deliberately only if that decision is reversed.' }
}

function Assert-ReportQueueEmpty([string]$Python, [string]$Root) {
    try { [void](Invoke-PythonModule $Python $Root 'helper.db.refresh_nama' @('--check-report-queue') -StreamOutput) }
    catch { throw 'Report jobs for AGB2B_COPY are still queued (or the queue could not be read); let them finish before refreshing. Nothing was discarded.' }
}

function Get-AffectedWorkerStates([string]$Python, [string]$Root) {
    $processJson = @(& pm2 jlist 2>$null) -join [Environment]::NewLine
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($processJson)) { throw 'Could not inspect PM2 processes for AGB2B_COPY workers.' }
    $jsonPath = Join-Path $StateRoot 'pm2-workers.json'
    [IO.File]::WriteAllText($jsonPath, $processJson, [Text.UTF8Encoding]::new($false))
    Assert-PrivateAcl $jsonPath
    try {
        $listed = Invoke-PythonModule $Python $Root 'helper.db.refresh_nama' @('--affected-pm2-json', $jsonPath, '--repository-root', $Root)
        return ([string]($listed -join '') | ConvertFrom-Json)
    } finally { Remove-Item -LiteralPath $jsonPath -Force -ErrorAction SilentlyContinue }
}

function Stop-AffectedWorkers([string]$Python, [string]$Root) {
    # Report schedulers and other writers bound to AGB2B_COPY or this checkout. They are stopped
    # and verified stopped, and the workflow never restarts them (report generation waits for cutover).
    $states = Get-AffectedWorkerStates $Python $Root
    $names = New-Object 'System.Collections.Generic.List[string]'
    foreach ($property in @($states.PSObject.Properties)) { $names.Add([string]$property.Name) }
    foreach ($name in $names) {
        if ([string]$states.$name -ne 'stopped') {
            if ((Invoke-Pm2Native @('stop', $name)) -ne 0) { throw "PM2 could not stop the AGB2B_COPY worker $name." }
        }
    }
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        $after = Get-AffectedWorkerStates $Python $Root
        $running = @($after.PSObject.Properties | Where-Object { [string]$_.Value -ne 'stopped' })
        if ($running.Count -eq 0) { Write-Host ('STAGE_PASS copy_workers_stopped count=' + $names.Count); return }
        Start-Sleep -Seconds 1
    }
    throw 'AGB2B_COPY workers were not confirmed stopped.'
}

function Assert-GenerationUnchanged($State, [string]$Python, [string]$Root, [string]$Stage) {
    if ((Get-DatabaseGeneration $Python $Root) -ne $State.generation) { throw "Database generation changed during $Stage." }
}

function Invoke-MigrationChain($Connection, $Policy, $State, [string]$Python, [string]$Root, [string]$ActivePolicy) {
    # NAMA-09.0 order: final-copy migrations, the staged NAMA steps, conversion preflight,
    # verified pre-conversion backup, apply, verify, Reports, completion gates. Each passed
    # stage is a durable checkpoint, so Resume continues the same generation where it stopped.
    if (-not (Test-Checkpoint $State 'copy_migrated')) {
        $preview = Join-Path $StateRoot 'current-account-preview.json'; $approval = Join-Path $StateRoot 'current-account-approval.json'
        Invoke-PythonModule $Python $Root 'helper.db.rebuild_database' @('--final-copy', '--target-database', 'AGB2B_COPY', '--expected-server', [string]$Policy.expected_server_name, '--confirm-offline-and-verified-backup', '--legacy-rehearsal-compatibility', '--runtime-manifest', [string]$Policy.runtime_manifest_path, '--approval-policy', $ActivePolicy, '--preview-file', $preview, '--approval-template', $approval) -StreamOutput
        Assert-GenerationUnchanged $State $Python $Root 'the final-copy migrations'
        Add-Checkpoint $State 'copy_migrated'; Save-State $State
    }
    Write-Host 'STAGE_START nama_schema_steps'
    Invoke-PythonModule $Python $Root 'helper.db.nama_migration' @() -StreamOutput
    Assert-GenerationUnchanged $State $Python $Root 'the NAMA schema steps'
    Add-Checkpoint $State 'nama_schema'; Save-State $State
    $conversion = @('--source-database', $SourceDatabase, '--target-database', $DestinationDatabase, '--expected-server', [string]$Policy.expected_server_name)
    if (-not (Test-Checkpoint $State 'conversion_applied')) {
        if (-not (Test-Checkpoint $State 'conversion_preflight')) {
            $State.conversion_plan_path = Join-Path $StateRoot ('nama-conversion-plan-' + $State.workflow_id + '.json')
            Write-Host 'STAGE_START nama_conversion_preflight'
            Invoke-PythonModule $Python $Root 'helper.db.nama_conversion' (@('--preflight') + $conversion + @('--plan-file', [string]$State.conversion_plan_path)) -StreamOutput
            Set-PrivateFileAcl ([string]$State.conversion_plan_path)
            Add-Checkpoint $State 'conversion_preflight'; Save-State $State
        }
        if (-not (Test-Checkpoint $State 'pre_conversion_backup')) {
            Write-Host 'STAGE_START pre_conversion_copy_backup'
            $backup = New-VerifiedCopyBackup $Connection $Policy 'AGB2B_COPY_PRE_NAMA_'
            $State.pre_conversion_backup_path = $backup.path; $State.pre_conversion_backup_set_guid = $backup.guid
            Add-Checkpoint $State 'pre_conversion_backup'; Save-State $State
        } else {
            [void](Assert-VerifiedCopyBackup $Connection $Policy ([string]$State.pre_conversion_backup_path) ([string]$State.pre_conversion_backup_set_guid))
        }
        Assert-GenerationUnchanged $State $Python $Root 'the pre-conversion backup'
        Write-Host 'STAGE_START nama_conversion_apply'
        Invoke-PythonModule $Python $Root 'helper.db.nama_conversion' (@('--apply', '--confirm-verified-backup') + $conversion + @('--plan-file', [string]$State.conversion_plan_path)) -StreamOutput
        Assert-GenerationUnchanged $State $Python $Root 'the NAMA conversion'
        Add-Checkpoint $State 'conversion_applied'; Save-State $State
    }
    Write-Host 'STAGE_START nama_conversion_verify'
    Invoke-PythonModule $Python $Root 'helper.db.nama_conversion' (@('--verify') + $conversion + @('--plan-file', [string]$State.conversion_plan_path)) -StreamOutput
    Assert-GenerationUnchanged $State $Python $Root 'the NAMA conversion verification'
    Add-Checkpoint $State 'conversion_verified'; Save-State $State
    Write-Host 'STAGE_START reports_folder'
    Invoke-PythonScript $Python $Root 'scripts\reorganize_reports.py' @('--ensure')
    Add-Checkpoint $State 'reports_verified'; Save-State $State
    Invoke-PythonModule $Python $Root 'helper.db.refresh_nama' @('--completion-gates') -StreamOutput
    Assert-GenerationUnchanged $State $Python $Root 'the completion gates'
    Add-Checkpoint $State 'completion_gates'; Save-State $State
}

function Set-CutoverLock() {
    # Run once, at the approved production cutover, before AGB2B_COPY takes real NAMA writes.
    New-Item -ItemType Directory -Path $StateRoot -Force | Out-Null
    if (Test-Path -LiteralPath $CutoverLockFile) { throw 'The production cutover lock already exists.' }
    if (-not (Test-Path -LiteralPath $StateFile -PathType Leaf)) { throw 'No refresh state: the cutover lock needs a completed refresh.' }
    $state = Get-Content -LiteralPath $StateFile -Raw | ConvertFrom-Json; Assert-StateSchema $state
    if ($state.stage -ne 'complete') { throw 'The last refresh is not complete; finish it before locking the cutover.' }
    $lock = [ordered]@{ locked_utc = [DateTime]::UtcNow.ToString('o'); workflow_id = [string]$state.workflow_id; destination_database = $DestinationDatabase; generation = [string]$state.generation; locked_by = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name }
    [IO.File]::WriteAllText($CutoverLockFile, ($lock | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
    Set-PrivateFileAcl $CutoverLockFile
    Write-Host 'PRODUCTION_CUTOVER_LOCKED: Refresh and Resume now refuse to replace AGB2B_COPY.'
}

function Initialize-RefreshPolicy() {
    Add-Type -AssemblyName System.Data
    Assert-PrivateAcl $EnvironmentFile; Read-LocalEnvironment $EnvironmentFile; Assert-ApplicationEnvironment
    $RepositoryRoot=[IO.Path]::GetFullPath($RepositoryRoot)
    if ($RepositoryRoot.TrimEnd('\') -ine 'D:\WebSites\TestProjects\agb2bbackend') { throw 'Initialize from D:\WebSites\TestProjects\agb2bbackend.' }
    $Python=Join-Path $RepositoryRoot 'venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'Repository venv Python is required.' }
    Assert-PrivateAcl $PriorPreview; Assert-PrivateAcl $PriorManifest; Assert-PrivateAcl $RedisPasswordFile
    $redisPassword=(Get-Content -LiteralPath $RedisPasswordFile -Raw).Trim()
    if ([string]::IsNullOrWhiteSpace($redisPassword)) { throw 'Migration Redis password file is empty.' }
    $sql=Open-Sql 'master'
    try {
        if ((Get-ServerIdentity $sql) -cne 'AFRANET-1HD5S7I') { throw 'Unexpected SQL Server SERVERPROPERTY identity.' }
        Assert-SqlPermissions $sql
        $files=Invoke-Reader $sql "SELECT DB_NAME(database_id) AS database_name,type_desc,physical_name FROM sys.master_files WHERE database_id IN (DB_ID(N'AGB2B'),DB_ID(N'AGB2B_COPY')) ORDER BY database_id,file_id"
        $src=@($files.Rows|Where-Object { $_['database_name'] -eq 'AGB2B' -and $_['type_desc'] -eq 'ROWS' })
        $data=@($files.Rows|Where-Object { $_['database_name'] -eq 'AGB2B_COPY' -and $_['type_desc'] -eq 'ROWS' })
        $logs=@($files.Rows|Where-Object { $_['database_name'] -eq 'AGB2B_COPY' -and $_['type_desc'] -eq 'LOG' })
        if (!$src.Count -or !$data.Count -or !$logs.Count) { throw 'Could not derive the existing SQL data/log directories.' }
        $env:AG_REHEARSAL_REDIS_HOST='127.0.0.1';$env:AG_REHEARSAL_REDIS_PORT='16389';$env:AG_REHEARSAL_REDIS_DB='0';$env:AG_REHEARSAL_REDIS_PASSWORD=$redisPassword;$env:AG_REHEARSAL_OTP_CACHE='AGB2B_REHEARSAL_OTP'
        Test-MigrationRedis $Python
        New-Item -ItemType Directory -Path $StateRoot -Force|Out-Null; Set-PrivateStateAcl $StateRoot
        if ($env:AG_REDIS_HOST -ieq '127.0.0.1' -and [int]$env:AG_REDIS_PORT -eq 16389 -and [int]$env:AG_REDIS_DB -eq 0) { throw 'Migration Redis endpoint overlaps the application Redis endpoint/database.' }
        $accountPath=Join-Path $StateRoot 'account-policy.json'
        [void](Invoke-PythonModule $Python $RepositoryRoot 'helper.db.refresh_safety' @('--initialize-account-policy', '--prior-preview', $PriorPreview, '--prior-manifest', $PriorManifest, '--output-policy', $accountPath))
        Set-PrivateFileAcl $accountPath
        $policy=[ordered]@{
            sql_connection_address=[string]$env:AG_DB_SERVER; expected_server_name='AFRANET-1HD5S7I'; source_database='AGB2B'; destination_database='AGB2B_COPY'
            backup_directory=[IO.Path]::GetDirectoryName([string]$src[0]['physical_name'])
            data_directory=[IO.Path]::GetDirectoryName([string]$data[0]['physical_name'])
            log_directory=[IO.Path]::GetDirectoryName([string]$logs[0]['physical_name'])
            account_policy_path=$accountPath; runtime_manifest_path='C:\Users\Administrator\AppData\Local\AGB2B-private\final-copy-runtime.json'
            migration_redis=[ordered]@{host='127.0.0.1';port=16389;database=0;password=$redisPassword;otp_namespace='AGB2B_REHEARSAL_OTP'}
        }
        if (Test-Path -LiteralPath $PrivatePolicy -PathType Leaf) { throw 'Refresh policy already exists; initialization will not overwrite it.' }
        [IO.File]::WriteAllText($PrivatePolicy,($policy|ConvertTo-Json -Depth 20),[Text.UTF8Encoding]::new($false)); Set-PrivateFileAcl $PrivatePolicy
        Write-Host 'PRIVATE_REFRESH_POLICY_INITIALIZED; prior approval validated; private values were not displayed.'
    } finally { $sql.Dispose() }
}

function Invoke-RefreshWorkflow() {
    $errorText=$null;$sql=$null;$lock=$null;$state=$null;$apiStartAttempted=$false;$apiStopAttempted=$false;$completed=$false
    try {
        Add-Type -AssemblyName System.Data
        $RepositoryRoot=[IO.Path]::GetFullPath($RepositoryRoot)
        if (-not $TestMode -and $RepositoryRoot.TrimEnd('\') -ine 'D:\WebSites\TestProjects\agb2bbackend') { throw 'Run from D:\WebSites\TestProjects\agb2bbackend.' }
        if ($RepositoryRoot.TrimEnd('\') -ieq 'D:\WebSites\AGB2B') { throw 'Protected old application directory is not a migration checkout.' }
        New-Item -ItemType Directory -Path $StateRoot -Force|Out-Null
        if ((Get-Item $StateRoot).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'State directory cannot be a reparse point.' }
        Set-PrivateStateAcl $StateRoot; Assert-PrivateAcl $EnvironmentFile; Read-LocalEnvironment $EnvironmentFile; Assert-ApplicationEnvironment
        $Python=Join-Path $RepositoryRoot 'venv\Scripts\python.exe'; if (-not (Test-Path $Python -PathType Leaf)) { throw 'Repository venv Python is required.' }
        if (-not (Test-Path $PrivatePolicy -PathType Leaf)) { throw 'Run -InitializePolicy once before Refresh or Resume.' }
        $policy=Read-JsonPrivate $PrivatePolicy
        if ($policy.source_database -ne 'AGB2B' -or $policy.destination_database -ne 'AGB2B_COPY' -or $policy.sql_connection_address -ine $env:AG_DB_SERVER -or $policy.expected_server_name -cne 'AFRANET-1HD5S7I') { throw 'Private source/destination/connection/actual-server policy differs.' }
        if ([string]$policy.runtime_manifest_path -cne 'C:\Users\Administrator\AppData\Local\AGB2B-private\final-copy-runtime.json' -or
            [string]$policy.migration_redis.host -cne '127.0.0.1' -or [int]$policy.migration_redis.port -ne 16389 -or
            [int]$policy.migration_redis.database -ne 0 -or [string]$policy.migration_redis.otp_namespace -cne 'AGB2B_REHEARSAL_OTP') {
            throw 'Private runtime manifest or isolated migration Redis identity differs from the approved local configuration.'
        }
        Assert-PrivateAcl ([string]$policy.runtime_manifest_path)
        foreach ($d in @($policy.backup_directory,$policy.data_directory,$policy.log_directory)) { if (-not [IO.Path]::IsPathRooted([string]$d) -or -not (Test-Path $d -PathType Container)) { throw 'Private SQL directories must exist and be absolute.' } }
        $account=Read-JsonPrivate ([string]$policy.account_policy_path)
        $env:AG_DB_DATABASE='AGB2B_COPY';$env:AG_MELLAT_ENABLED='false';$env:AG_NAMA_ENABLED='0';$env:AG_FINAL_COPY_MODE='1';$env:AG_REBUILD_EXPECTED_DATABASE='AGB2B_COPY';$env:AG_REBUILD_EXPECTED_SERVER=[string]$policy.expected_server_name
        $env:AG_REHEARSAL_REDIS_HOST=[string]$policy.migration_redis.host;$env:AG_REHEARSAL_REDIS_PORT=[string]$policy.migration_redis.port;$env:AG_REHEARSAL_REDIS_DB=[string]$policy.migration_redis.database;$env:AG_REHEARSAL_REDIS_PASSWORD=[string]$policy.migration_redis.password;$env:AG_REHEARSAL_OTP_CACHE=[string]$policy.migration_redis.otp_namespace
        if ($env:AG_REHEARSAL_OTP_CACHE -ne 'AGB2B_REHEARSAL_OTP' -or $env:AG_REHEARSAL_OTP_CACHE -eq $env:AG_REDIS_CACHE_OTP) { throw 'Migration OTP namespace is not isolated.' }
        if (($env:AG_REHEARSAL_REDIS_HOST -ieq $env:AG_REDIS_HOST) -and [int]$env:AG_REHEARSAL_REDIS_PORT -eq [int]$env:AG_REDIS_PORT -and [int]$env:AG_REHEARSAL_REDIS_DB -eq [int]$env:AG_REDIS_DB) { throw 'Migration Redis endpoint overlaps application Redis.' }
        [void](Invoke-PythonModule $Python $RepositoryRoot 'helper.db.refresh_safety' @('--validate-policy', $PrivatePolicy, '--account-policy', [string]$policy.account_policy_path))
        if ((Test-Path $LockFile -PathType Leaf) -and ((Get-Item $LockFile).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Lock cannot be a reparse point.' }
        $lock=[IO.File]::Open($LockFile,[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
        $sql=Open-Sql 'master';if ((Get-ServerIdentity $sql) -cne [string]$policy.expected_server_name) { throw 'Connected SQL Server identity differs from expected SERVERPROPERTY name.' }
        $source=Get-DatabaseIdentity $sql 'AGB2B';if ($null -eq $source) { throw 'Protected source AGB2B is unavailable.' }
        $dest=Get-DatabaseIdentity $sql 'AGB2B_COPY' -AllowMissing;Assert-SqlPermissions $sql
        Assert-NoProductionCutover
        if ($Mode -eq 'Resume') {
            if (-not (Test-Path $StateFile -PathType Leaf)) { throw 'No durable state; use -Mode Refresh.' };Assert-PrivateAcl $StateFile;$state=Get-Content $StateFile -Raw|ConvertFrom-Json;Assert-StateSchema $state
            if ($state.stage -notin @('backup_verified','restore_verified','restored','migration_in_progress','migration_verified','complete') -or
                $state.sql_connection_address -ine $env:AG_DB_SERVER -or $state.expected_server_name -cne $policy.expected_server_name -or
                $state.account_policy_path -ine $policy.account_policy_path) { throw 'State is not a valid resumable checkpoint.' }
            if (-not (Test-Path ([string]$state.backup_path) -PathType Leaf) -or [string]$source['database_guid'] -ine [string]$state.source_database_guid) { throw 'Verified backup or protected source identity changed.' }
            Invoke-NonQuery $sql ('RESTORE VERIFYONLY FROM DISK='+ (Quote-SqlLiteral ([string]$state.backup_path)) +' WITH CHECKSUM;')
            $h=Invoke-Reader $sql ('RESTORE HEADERONLY FROM DISK='+ (Quote-SqlLiteral ([string]$state.backup_path)) +';')
            if ($h.Rows.Count -ne 1 -or [string]$h.Rows[0]['BackupSetGUID'] -ine [string]$state.backup_set_guid -or [string]$h.Rows[0]['ServerName'] -ine [string]$policy.expected_server_name) { throw 'Saved backup identity differs from durable state.' }
        } else { $state=New-RefreshState $Mode $policy ([string]$policy.account_policy_path);Save-State $state }
        $activePolicy=Join-Path $StateRoot ('active-policy-'+$state.workflow_id+'.json');[IO.File]::WriteAllText($activePolicy,($account|ConvertTo-Json -Depth 30 -Compress),[Text.UTF8Encoding]::new($false));Set-PrivateFileAcl $activePolicy
        Assert-TargetedPm2Processes $Python $RepositoryRoot;Test-MigrationRedis $Python;Assert-ReportQueueEmpty $Python $RepositoryRoot
        $apiStopAttempted=$true;Invoke-TargetedPm2 'stop' $Python $RepositoryRoot;Stop-AffectedWorkers $Python $RepositoryRoot;Assert-ReportQueueEmpty $Python $RepositoryRoot
        if ($Mode -eq 'Refresh') { Invoke-RefreshRestore $sql $policy $state $Python $RepositoryRoot }
        elseif ($state.stage -eq 'backup_verified') {
            $record=Get-VerifiedRestoreRecord $sql ([string]$state.backup_set_guid) ([long]$state.restore_history_baseline_id) -AllowMissing
            if ($null -eq $record) { Invoke-RestoreVerifiedBackup $sql $policy $state $Python $RepositoryRoot } else { Complete-RestoreGenerationCapture $sql $state $Python $RepositoryRoot }
        } elseif ($state.stage -eq 'restore_verified') { Complete-RestoreGenerationCapture $sql $state $Python $RepositoryRoot }
        else {
            $record=Get-VerifiedRestoreRecord $sql ([string]$state.backup_set_guid) ([long]$state.restore_history_baseline_id)
            if ([long]$record['restore_history_id'] -ne [long]$state.restore_history_id -or (Get-DatabaseGeneration $Python $RepositoryRoot) -ne $state.generation) { throw 'COPY restore generation changed since the saved checkpoint.' }
        }
        $env:AG_REBUILD_EXPECTED_GENERATION=[string]$state.generation;$state.mode=$Mode;Save-State $state;Test-MigrationRedis $Python
        $alreadyComplete = $state.stage -eq 'complete'
        if ($state.stage -notin @('migration_verified', 'complete')) { Set-RefreshStage $state 'migration_in_progress' }
        Save-State $state
        Invoke-MigrationChain $sql $policy $state $Python $RepositoryRoot $activePolicy
        if ((Get-DatabaseGeneration $Python $RepositoryRoot) -ne $state.generation) { throw 'Database generation changed after final verification.' }
        $report=Get-TargetSummary ([string]$policy.expected_server_name)
        if ((Get-DatabaseGeneration $Python $RepositoryRoot) -ne $state.generation) { throw 'Database generation changed while collecting report.' }
        if (-not $alreadyComplete -and $state.stage -eq 'migration_in_progress') { Set-RefreshStage $state 'migration_verified';Save-State $state }
        foreach ($n in @('AG_REHEARSAL_REDIS_HOST','AG_REHEARSAL_REDIS_PORT','AG_REHEARSAL_REDIS_DB','AG_REHEARSAL_REDIS_PASSWORD','AG_REHEARSAL_OTP_CACHE','AG_FINAL_COPY_MODE','AG_REBUILD_EXPECTED_DATABASE','AG_REBUILD_EXPECTED_SERVER','AG_REBUILD_EXPECTED_GENERATION')) { Remove-Item -Path ("Env:\$n") -ErrorAction SilentlyContinue }
        $env:AG_DB_DATABASE='AGB2B_COPY';$env:AG_MELLAT_ENABLED='false';$env:AG_NAMA_ENABLED='0'
        if ($StartApplications) {
            $apiStartAttempted=$true;Invoke-TargetedPm2 'start-fresh' $Python $RepositoryRoot
            foreach ($url in @('http://localhost:5559/ag_api/health','http://localhost:5560/ags_api/health')) { $ok=$false;for ($j=0;$j -lt 12;$j++) { try { if ((Invoke-RestMethod -Uri $url -TimeoutSec 5).status -eq 'healthy') {$ok=$true;break} } catch {Start-Sleep -Seconds 5} };if (-not $ok) {throw 'A target COPY API failed health verification.'} }
            if ((Get-DatabaseGeneration $Python $RepositoryRoot) -ne $state.generation) { throw 'Database generation changed during health checks.' }
            $apiResult='started_legacy_mode'
        } else { $apiResult='left_stopped_pending_cutover_approval' }
        if (-not $alreadyComplete) { Set-RefreshStage $state 'complete';$state.completed_utc=[DateTime]::UtcNow.ToString('o');Save-State $state }
        $completed=$true
        Write-Host 'FINAL_COPY_REFRESH_AND_MIGRATION_COMPLETE';Write-Host ('Report: '+($report|ConvertTo-Json -Compress)+" strict_phone_uniqueness=UNRESOLVED_REVIEWED_EXCEPTIONS nama_conversion=verified reports=verified pricing=unconfigured nama=off Mellat=disabled report_scheduler=not_started apis=$apiResult")
    } catch { $errorText=$_.Exception.Message }
    finally {
        if (-not $completed -and ($apiStartAttempted -or $apiStopAttempted)) {
            try { Stop-TargetedApisBestEffort $Python $RepositoryRoot }
            catch { $cleanupError = $_.Exception.Message; if ($errorText) { $errorText += ' Cleanup verification also failed: ' + $cleanupError } else { $errorText = $cleanupError } }
        }
        if ($sql) { try { $sql.Dispose() } catch { } }
        if ($lock) { try { $lock.Dispose() } catch { } }
    }
    if ($errorText) {[Console]::Error.WriteLine('Refresh/migration stopped safely: '+$errorText);return [int]1};return [int]0
}

if (-not $TestMode) {
    try { if ($InitializePolicy) { if ($Mode -or $LockAfterCutover) { throw '-InitializePolicy cannot be combined with a migration mode.' };Initialize-RefreshPolicy;exit 0 }
          if ($LockAfterCutover) { if ($Mode -or $StartApplications -or $BackupExistingCopy) { throw '-LockAfterCutover cannot be combined with a migration mode.' };Set-CutoverLock;exit 0 };if ($Mode -notin @('Refresh','Resume')) {throw 'Specify -Mode Refresh, -Mode Resume, or -InitializePolicy.'};$rc=Invoke-RefreshWorkflow;if($rc -isnot [int]){throw 'Workflow returned an invalid non-integer result.'};if($rc -ne 0){exit $rc} }
    catch {[Console]::Error.WriteLine('Refresh setup stopped safely: '+$_.Exception.Message);exit 1}
}
