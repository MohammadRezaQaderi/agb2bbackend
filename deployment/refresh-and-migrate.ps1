[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('Refresh', 'Resume')]
    [string]$Mode,
    [string]$RepositoryRoot = (Split-Path -Parent $PSScriptRoot),
    [string]$EnvironmentFile = (Join-Path (Split-Path -Parent $PSScriptRoot) '.env'),
    [string]$PrivatePolicy = 'C:\ProgramData\AGB2B\refresh-policy.json'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$SourceDatabase = 'AGB2B'
$DestinationDatabase = 'AGB2B_COPY'
$AllowedApiNames = @('ag-test-api-primary-1', 'ags-test-student-api-primary-1')
$StateRoot = 'C:\ProgramData\AGB2B'
$StateFile = Join-Path $StateRoot 'refresh-state.json'
$LockFile = Join-Path $StateRoot 'refresh.lock'
$HeldLock = $null
$StoppedApis = $false
$MigrationSucceeded = $false
$SqlConnection = $null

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

function Set-PrivateStateAcl([string]$Path) {
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
    & icacls $Path /inheritance:r /grant:r "$($identity):(OI)(CI)F" 'SYSTEM:(OI)(CI)F' 'BUILTIN\Administrators:(OI)(CI)F' | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not restrict the migration state directory ACL.' }
}

function Save-State($State) {
    $temporary = "$StateFile.tmp"
    $json = $State | ConvertTo-Json -Depth 20
    [IO.File]::WriteAllText($temporary, $json, [Text.UTF8Encoding]::new($false))
    Assert-PrivateAcl $temporary
    Move-Item -LiteralPath $temporary -Destination $StateFile -Force
}

function Invoke-RefreshRestore($Connection, $Policy, $State) {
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
        [string]$header.Rows[0]['ServerName'] -ine [string]$Policy.sql_server -or [string]$header.Rows[0]['BackupSetGUID'] -eq '' -or
        -not $header.Columns.Contains('IsCopyOnly') -or -not [bool]$header.Rows[0]['IsCopyOnly'] -or
        -not $header.Columns.Contains('HasBackupChecksums') -or -not [bool]$header.Rows[0]['HasBackupChecksums'] -or
        [datetime]$header.Rows[0]['DatabaseCreationDate'] -ne [datetime]$sourceIdentityBefore['create_date']) {
        throw 'Verified backup header does not identify a full AGB2B database backup.'
    }
    $sourceIdentityAfter = Get-DatabaseIdentity $Connection $SourceDatabase
    if ($sourceIdentityBefore['database_name'] -ne $sourceIdentityAfter['database_name'] -or
        [string]$sourceIdentityBefore['create_date'] -ne [string]$sourceIdentityAfter['create_date'] -or
        [string]$sourceIdentityBefore['database_guid'] -ne [string]$sourceIdentityAfter['database_guid']) {
        throw 'Source database identity changed while its backup was being created.'
    }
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
    Push-Location $RepositoryRoot
    try { & $Python -u -m helper.db.refresh_safety --validate-move-plan $movePlanPath; if ($LASTEXITCODE -ne 0) { throw 'Restore target path validation failed.' } } finally { Pop-Location }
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
    $State.backup_path = $backupPath
    $State.backup_set_guid = [string]$header.Rows[0]['BackupSetGUID']
    $State.source_server = Get-ServerIdentity $Connection
    $State.source_database = $SourceDatabase
    $State.source_database_guid = [string]$sourceIdentityBefore['database_guid']
    $State.destination_database = $DestinationDatabase
    $restoredBackup = Invoke-Reader $Connection ("SELECT TOP (1) bs.backup_set_uuid FROM msdb.dbo.restorehistory rh LEFT JOIN msdb.dbo.backupset bs ON bs.backup_set_id=rh.backup_set_id WHERE rh.destination_database_name=N'AGB2B_COPY' ORDER BY rh.restore_history_id DESC")
    if ($restoredBackup.Rows.Count -ne 1 -or [string]$restoredBackup.Rows[0]['backup_set_uuid'] -ine [string]$header.Rows[0]['BackupSetGUID']) { throw 'Destination restore history does not identify the just-verified source backup.' }
    $State.stage = 'restored'
    Save-State $State
    Write-Host 'STAGE_PASS backup_verified_restore_snapshot_isolation'
}

function Assert-TargetedPm2Processes() {
    $processJson = & pm2 jlist 2>$null
    if ($LASTEXITCODE -ne 0) { throw 'Could not inspect PM2 process identities.' }
    $processes = ([string]$processJson | ConvertFrom-Json)
    foreach ($name in $AllowedApiNames) {
        $matches = @($processes | Where-Object { $_.name -eq $name })
        if ($matches.Count -ne 1) { throw 'Expected exactly one process for each approved COPY API.' }
        $process = $matches[0]
        $cwd = [IO.Path]::GetFullPath([string]$process.pm2_env.pm_cwd).TrimEnd('\')
        if ($cwd -ieq 'D:\WebSites\AGB2B' -or $cwd.StartsWith('D:\WebSites\AGB2B\', [System.StringComparison]::OrdinalIgnoreCase)) { throw 'Refusing to stop/restart an API hosted from the protected old application directory.' }
        $configuredDb = ''
        if ($process.pm2_env.env -and $process.pm2_env.env.PSObject.Properties['AG_DB_DATABASE']) { $configuredDb = [string]$process.pm2_env.env.AG_DB_DATABASE }
        if ($configuredDb -and $configuredDb -ne $DestinationDatabase) { throw 'A named API is not configured for AGB2B_COPY.' }
    }
}

function Invoke-TargetedPm2([string]$Action) {
    foreach ($name in $AllowedApiNames) {
        if ($Action -eq 'restart') { & pm2 restart $name --update-env 2>$null } else { & pm2 stop $name 2>$null }
        if ($LASTEXITCODE -ne 0) { throw "PM2 failed the targeted $Action action for an approved COPY API." }
    }
}

function Get-TargetSummary() {
    $connection = Open-Sql $DestinationDatabase
    try {
        if ((Get-ServerIdentity $connection) -ine [string]$env:AG_DB_SERVER) { throw 'Final report target server differs from the authorized server.' }
        $query = "SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')) AS server_name, DB_NAME() AS database_name, (SELECT COUNT_BIG(*) FROM dbo.users) AS users, (SELECT COUNT_BIG(*) FROM dbo.quiz_attempt) AS attempts, (SELECT COUNT_BIG(*) FROM dbo.quiz_question_answer) AS answers; SELECT u.role,COUNT_BIG(*) AS grant_rows FROM dbo.capacity_logs l JOIN dbo.users u ON u.user_id=l.user_id WHERE l.package_name LIKE 'PSY[_]%' AND l.[change]=1 GROUP BY u.role ORDER BY u.role;"
        $command = $connection.CreateCommand(); $command.CommandText = $query; $command.CommandTimeout = 0
        $reader = $command.ExecuteReader()
        try {
            $reader.Read() | Out-Null
            if ([string]$reader['database_name'] -ne $DestinationDatabase -or [string]$reader['server_name'] -ine [string]$env:AG_DB_SERVER) { throw 'Final report database identity differs from authorized COPY.' }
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

try {
    Add-Type -AssemblyName System.Data
    $RepositoryRoot = [IO.Path]::GetFullPath($RepositoryRoot)
    if ($RepositoryRoot.TrimEnd('\') -ieq 'D:\WebSites\AGB2B') { throw 'Do not run the migration coordinator from the protected old application directory.' }
    New-Item -ItemType Directory -Path $StateRoot -Force | Out-Null
    if ((Get-Item -LiteralPath $StateRoot).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Migration state directory cannot be a reparse point.' }
    Set-PrivateStateAcl $StateRoot
    Assert-PrivateAcl $EnvironmentFile
    Read-LocalEnvironment $EnvironmentFile
    $policy = Read-JsonPrivate $PrivatePolicy
    if ($env:AG_DB_UID -eq '' -or $env:AG_DB_PWD -eq '' -or $env:AG_DB_SERVER -eq '') { throw 'Database environment credentials or server are not configured.' }
    if ($env:AG_PASSWORD_SECRET_KEY -eq '' -or $env:AG_KAVENEGAR_API_KEY -eq '') { throw 'Required existing application encryption or SMS configuration is missing.' }
    if ($env:AG_MELLAT_ENABLED -match '^(?i:true|yes|1|on)$') { throw 'Mellat must remain disabled during refresh and migration.' }
    if ($policy.source_database -ne $SourceDatabase -or $policy.destination_database -ne $DestinationDatabase -or
        $policy.sql_server -ne $env:AG_DB_SERVER) { throw 'Private migration policy target does not exactly match the authorized source, destination, and server.' }
    foreach ($directory in @($policy.backup_directory, $policy.data_directory, $policy.log_directory)) {
        if (-not [IO.Path]::IsPathRooted([string]$directory)) { throw 'Private policy file paths must be absolute.' }
    }
    if (-not (Test-Path -LiteralPath (Split-Path -Parent $policy.backup_directory) -PathType Container)) { throw 'Backup parent directory is unavailable.' }
    if (-not [IO.Path]::IsPathRooted([string]$policy.account_policy_path) -or ([IO.Path]::GetFullPath([string]$policy.account_policy_path)).StartsWith([IO.Path]::GetFullPath($RepositoryRoot), [System.StringComparison]::OrdinalIgnoreCase)) { throw 'Private account policy must be an absolute path outside the repository.' }
    $accountPolicy = Read-JsonPrivate ([string]$policy.account_policy_path)
    if ($accountPolicy.format_version -ne 1) { throw 'Unsupported private account migration policy format.' }
    $Python = Join-Path $RepositoryRoot 'venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { $Python = 'python' }
    $env:AG_DB_DATABASE = $DestinationDatabase
    $env:AG_FINAL_COPY_MODE = '1'
    $env:AG_REBUILD_EXPECTED_DATABASE = $DestinationDatabase
    $env:AG_REBUILD_EXPECTED_SERVER = [string]$env:AG_DB_SERVER
    $env:AG_MELLAT_ENABLED = 'false'
    $env:AG_REHEARSAL_REDIS_HOST = [string]$policy.migration_redis.host
    $env:AG_REHEARSAL_REDIS_PORT = [string]$policy.migration_redis.port
    $env:AG_REHEARSAL_REDIS_DB = [string]$policy.migration_redis.database
    $env:AG_REHEARSAL_REDIS_PASSWORD = [string]$policy.migration_redis.password
    $env:AG_REHEARSAL_OTP_CACHE = [string]$policy.migration_redis.otp_namespace
    if ($env:AG_REHEARSAL_OTP_CACHE -notmatch '^AGB2B_REHEARSAL_[A-Za-z0-9_]+$' -or $env:AG_REHEARSAL_OTP_CACHE -eq $env:AG_REDIS_CACHE_OTP) { throw 'Migration OTP cache namespace is not isolated.' }
    if (($env:AG_REHEARSAL_REDIS_HOST -ieq $env:AG_REDIS_HOST) -and [int]$env:AG_REHEARSAL_REDIS_PORT -eq [int]$env:AG_REDIS_PORT -and [int]$env:AG_REHEARSAL_REDIS_DB -eq [int]$env:AG_REDIS_DB) { throw 'Migration Redis endpoint/database must be isolated from application Redis.' }
    Push-Location $RepositoryRoot
    try {
        & $Python -u -m helper.db.refresh_safety --validate-policy $PrivatePolicy --account-policy ([string]$policy.account_policy_path)
        if ($LASTEXITCODE -ne 0) { throw 'Private migration policy preflight failed.' }
    } finally { Pop-Location }
    if ([IO.Path]::GetFullPath($PrivatePolicy).StartsWith([IO.Path]::GetFullPath($RepositoryRoot), [System.StringComparison]::OrdinalIgnoreCase)) { throw 'Private refresh policy must be outside the repository.' }

    if ((Test-Path -LiteralPath $LockFile -PathType Leaf) -and ((Get-Item -LiteralPath $LockFile).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Workflow lock cannot be a reparse point.' }
    $HeldLock = [IO.File]::Open($LockFile, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::ReadWrite, [IO.FileShare]::None)
    Write-Host "STAGE_START preflight mode=$Mode"
    $SqlConnection = Open-Sql 'master'
    if ((Get-ServerIdentity $SqlConnection) -ine [string]$policy.sql_server) { throw 'Connected SQL Server identity differs from the private policy.' }
    $source = Get-DatabaseIdentity $SqlConnection $SourceDatabase
    if ($null -eq $source) { throw 'Protected AGB2B source database is unavailable.' }
    $destinationPreflight = Get-DatabaseIdentity $SqlConnection $DestinationDatabase -AllowMissing
    if ((Test-Path -LiteralPath $StateFile -PathType Leaf) -and ((Get-Item -LiteralPath $StateFile).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Refresh state file cannot be a reparse point.' }
    if ($Mode -eq 'Resume') {
        if (-not (Test-Path -LiteralPath $StateFile -PathType Leaf)) { throw 'Resume requested without a durable refresh state.' }
        Assert-PrivateAcl $StateFile
        $State = Get-Content -LiteralPath $StateFile -Raw | ConvertFrom-Json
        if ($State.stage -notin @('restored', 'migration_in_progress', 'migration_verified', 'complete') -or -not $State.generation) { throw 'Refresh did not persist a complete restore generation; run an explicit Refresh.' }
        if ($State.destination_database -ne $DestinationDatabase -or $State.source_database -ne $SourceDatabase -or $State.source_server -ine [string]$policy.sql_server) { throw 'Stored refresh state target identity differs.' }
        if (-not (Test-Path -LiteralPath ([string]$State.backup_path) -PathType Leaf)) { throw 'The verified source snapshot needed for recovery is missing.' }
        Invoke-NonQuery $SqlConnection ('RESTORE VERIFYONLY FROM DISK=' + (Quote-SqlLiteral ([string]$State.backup_path)) + ' WITH CHECKSUM;')
        $resumeHeader = Invoke-Reader $SqlConnection ('RESTORE HEADERONLY FROM DISK=' + (Quote-SqlLiteral ([string]$State.backup_path)) + ';')
        if ($resumeHeader.Rows.Count -ne 1 -or [string]$resumeHeader.Rows[0]['BackupSetGUID'] -ine [string]$State.backup_set_guid -or $resumeHeader.Rows[0]['DatabaseName'] -ne $SourceDatabase) { throw 'Saved source backup identity differs from durable refresh state.' }
        if (-not (Get-DatabaseIdentity $SqlConnection $DestinationDatabase)) { throw 'Resume destination is unavailable.' }
    } else {
        $State = [pscustomobject]@{ workflow_id = [guid]::NewGuid().ToString('N'); mode = 'Refresh'; source_database = $SourceDatabase; destination_database = $DestinationDatabase; source_server = [string]$policy.sql_server; stage = 'preflight'; backup_path = $null; generation = $null; started_utc = [DateTime]::UtcNow.ToString('o') }
        Save-State $State
    }
    $accountPolicyJson = $accountPolicy | ConvertTo-Json -Depth 30 -Compress
    $accountPolicyTemp = Join-Path $StateRoot ("active-account-policy-$($State.workflow_id).json")
    if ((Test-Path -LiteralPath $accountPolicyTemp -PathType Leaf) -and ((Get-Item -LiteralPath $accountPolicyTemp).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'Private active policy file cannot be a reparse point.' }
    [IO.File]::WriteAllText($accountPolicyTemp, $accountPolicyJson, [Text.UTF8Encoding]::new($false))
    Assert-PrivateAcl $accountPolicyTemp
    if (-not (Test-Path -LiteralPath $policy.backup_directory -PathType Container) -or
        -not (Test-Path -LiteralPath $policy.data_directory -PathType Container) -or
        -not (Test-Path -LiteralPath $policy.log_directory -PathType Container)) { throw 'Backup/data/log destinations must already exist.' }
    Assert-TargetedPm2Processes
    Invoke-TargetedPm2 'stop'; $StoppedApis = $true
    if ($Mode -eq 'Refresh') { Invoke-RefreshRestore $SqlConnection $policy $State }

    $env:AG_REBUILD_EXPECTED_GENERATION = Get-DatabaseGeneration $Python $RepositoryRoot
    if ($Mode -eq 'Resume' -and $State.generation -and $State.generation -ne $env:AG_REBUILD_EXPECTED_GENERATION) { throw 'Destination database generation changed since the saved migration checkpoint.' }
    $State.generation = $env:AG_REBUILD_EXPECTED_GENERATION
    $State.mode = $Mode
    Save-State $State

    Write-Host 'STAGE_START isolated_migration_redis_preflight'
    $redisCheck = & $Python -c "from walrus import Database; import os; d=Database(host=os.environ['AG_REHEARSAL_REDIS_HOST'], port=int(os.environ['AG_REHEARSAL_REDIS_PORT']), db=int(os.environ['AG_REHEARSAL_REDIS_DB']), password=os.environ.get('AG_REHEARSAL_REDIS_PASSWORD') or None); print(d.ping()); d.close()" 2>$null
    if ($LASTEXITCODE -ne 0 -or $redisCheck -notcontains 'True') { throw 'Isolated migration Redis PING failed; no data was cleared.' }
    Write-Host 'STAGE_PASS isolated_migration_redis_preflight'

    $State.stage = 'migration_in_progress'; Save-State $State
    Push-Location $RepositoryRoot
    try {
        & $Python -u -m helper.db.rebuild_database --final-copy --target-database $DestinationDatabase --expected-server $env:AG_DB_SERVER --confirm-offline-and-verified-backup --legacy-rehearsal-compatibility --runtime-manifest (Join-Path $StateRoot 'runtime-account-manifest.json') --approval-policy $accountPolicyTemp --preview-file (Join-Path $StateRoot 'current-account-preview.json') --approval-template (Join-Path $StateRoot 'current-account-approval.json')
        if ($LASTEXITCODE -ne 0) { throw 'Central guarded database migration workflow failed; APIs remain stopped.' }
    } finally { Pop-Location }
    if ((Get-DatabaseGeneration $Python $RepositoryRoot) -ne $State.generation) { throw 'COPY generation changed after final verification; do not restart APIs.' }
    $FinalInventory = Get-TargetSummary
    if ((Get-DatabaseGeneration $Python $RepositoryRoot) -ne $State.generation) { throw 'COPY generation changed while collecting the final report.' }
    $State.stage = 'migration_verified'; Save-State $State
    $MigrationSucceeded = $true
    foreach ($name in @('AG_REHEARSAL_REDIS_HOST','AG_REHEARSAL_REDIS_PORT','AG_REHEARSAL_REDIS_DB','AG_REHEARSAL_REDIS_PASSWORD','AG_REHEARSAL_OTP_CACHE','AG_FINAL_COPY_MODE','AG_REBUILD_EXPECTED_DATABASE','AG_REBUILD_EXPECTED_SERVER','AG_REBUILD_EXPECTED_GENERATION')) { Remove-Item -Path ("Env:\$name") -ErrorAction SilentlyContinue }
    $env:AG_DB_DATABASE = $DestinationDatabase
    $env:AG_MELLAT_ENABLED = 'false'
    Invoke-TargetedPm2 'restart'
    $StoppedApis = $false
    foreach ($url in @('http://localhost:5559/ag_api/health', 'http://localhost:5560/ags_api/health')) {
        $healthy = $false
        for ($attempt = 0; $attempt -lt 12; $attempt++) {
            try {
                $response = Invoke-RestMethod -Uri $url -TimeoutSec 5
                if ($response.status -eq 'healthy') { $healthy = $true; break }
            } catch { Start-Sleep -Seconds 5 }
        }
        if (-not $healthy) { throw 'A targeted COPY API failed its health check; migration is complete but service recovery needs operator attention.' }
    }
    if ((Get-DatabaseGeneration $Python $RepositoryRoot) -ne $State.generation) { throw 'COPY generation changed during health checks.' }
    $State.stage = 'complete'; $State.completed_utc = [DateTime]::UtcNow.ToString('o'); Save-State $State
    Write-Host 'FINAL_COPY_REFRESH_AND_MIGRATION_COMPLETE'
    Write-Host ('Report: ' + ($FinalInventory | ConvertTo-Json -Compress) + " source=$SourceDatabase destination=$DestinationDatabase stage=$($State.stage) generation=$($State.generation) strict_phone_uniqueness=UNRESOLVED_REVIEWED_EXCEPTIONS Mellat=disabled report_scheduler=not_started")
} catch {
    Write-Error ('Refresh/migration stopped safely: ' + $_.Exception.Message)
    if ($MigrationSucceeded -and $State.stage -eq 'migration_verified') {
        try { Invoke-TargetedPm2 'stop'; $StoppedApis = $true } catch { Write-Warning 'Could not stop a targeted API after finalization verification failed.' }
    }
    if ($StoppedApis -and -not $MigrationSucceeded) { Write-Warning 'The two COPY APIs remain stopped. Do not start them until the destination is verified or restored from the just-created source backup.' }
    exit 1
} finally {
    if ($SqlConnection) { $SqlConnection.Dispose() }
    if ($HeldLock) { $HeldLock.Dispose() }
}
