[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$script:Repository = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$script:Coordinator = Join-Path $script:Repository 'deployment\refresh-and-migrate.ps1'
$script:Root = Join-Path ([IO.Path]::GetTempPath()) ('agb2b-refresh-test-' + [guid]::NewGuid().ToString('N'))
$script:Events = New-Object 'System.Collections.Generic.List[string]'
$script:Failure = ''
$script:GenerationCalls = 0
$script:RestoreCount = 1
$script:StartFailure = $false
$script:FailCompleteSave = $false
$script:SaveStateOriginal = $null
$script:InvokeTargetedPm2Original = $null
$script:Pm2State = @{}
$script:Pm2StatePath = $null
$script:InterruptAfterDelete = $false
$script:CopyMissing = $false
$script:WorkerStates = @{}
$script:AtServerName = 'AFRANET-1HD5S7I'
$script:HeaderCreationDate = [datetime]'2026-12-09'
$script:SourceGuid = [guid]'11111111-1111-1111-1111-111111111111'
$script:CopyGuid = [guid]'22222222-2222-2222-2222-222222222222'

function Initialize-TestFiles() {
    $repo = Join-Path $script:Root 'repo'
    $state = Join-Path $script:Root 'private'
    New-Item -ItemType Directory -Path (Join-Path $repo 'venv\Scripts') -Force | Out-Null
    New-Item -ItemType Directory -Path $state -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $repo 'venv\Scripts\python.exe'), '')
    [IO.File]::WriteAllText((Join-Path $script:Root '.env'), '')
    [IO.File]::WriteAllText((Join-Path $script:Root 'policy.json'), '{}')
    [IO.File]::WriteAllText((Join-Path $script:Root 'account-policy.json'), '{}')
}
Initialize-TestFiles
$initialRepo = Join-Path $script:Root 'repo'
$initialState = Join-Path $script:Root 'private'
. $script:Coordinator -TestMode -Mode Refresh -RepositoryRoot $initialRepo `
    -EnvironmentFile (Join-Path $script:Root '.env') -PrivatePolicy (Join-Path $script:Root 'policy.json') `
    -StateDirectory $initialState -PriorPreview (Join-Path $script:Root '.env') `
    -PriorManifest (Join-Path $script:Root '.env') -RedisPasswordFile (Join-Path $script:Root '.env')
$script:RepositoryRoot = $initialRepo
$script:StateRoot = $initialState
$script:StateFile = Join-Path $initialState 'refresh-state.json'
$script:LockFile = Join-Path $initialState 'refresh.lock'
$script:TestMode = $true
$script:InvokeTargetedPm2Original = (Get-Command Invoke-TargetedPm2).ScriptBlock

function Assert-Equal($Actual, $Expected, [string]$Message) {
    if ($Actual -ne $Expected) { throw "$Message (actual=$Actual expected=$Expected)" }
}
function Assert-True([bool]$Value, [string]$Message) { if (-not $Value) { throw $Message } }
function Add-Event([string]$Name) { [void]$script:Events.Add($Name) }

function New-TestEnvironment([string]$Mode = 'Refresh') {
    if (Test-Path $script:Root) { Remove-Item $script:Root -Recurse -Force }
    $repo = Join-Path $script:Root 'repo'
    $state = Join-Path $script:Root 'private'
    $venv = Join-Path $repo 'venv\Scripts'
    New-Item -ItemType Directory -Path $venv -Force | Out-Null
    New-Item -ItemType Directory -Path $state -Force | Out-Null
    [IO.File]::WriteAllText((Join-Path $venv 'python.exe'), '')
    $envFile = Join-Path $script:Root '.env'
    $policyPath = Join-Path $script:Root 'policy.json'
    [IO.File]::WriteAllText($envFile, '')
    [IO.File]::WriteAllText($policyPath, '{}')
    $script:Policy = [pscustomobject]@{
        source_database='AGB2B'; destination_database='AGB2B_COPY'; sql_connection_address='server-alias'
        expected_server_name='AFRANET-1HD5S7I'; backup_directory=$script:Root; data_directory=$script:Root
        log_directory=$script:Root; account_policy_path=(Join-Path $script:Root 'account-policy.json')
        runtime_manifest_path='C:\Users\Administrator\AppData\Local\AGB2B-private\final-copy-runtime.json'
        migration_redis=[pscustomobject]@{host='127.0.0.1';port=16389;database=0;password='synthetic';otp_namespace='AGB2B_REHEARSAL_OTP'}
    }
    $script:AccountPolicy = [pscustomobject]@{format_version=1}
    [IO.File]::WriteAllText($script:Policy.account_policy_path, '{}')
    $script:RepositoryRoot = $repo
    $script:StateRoot = $state
    $script:StateFile = Join-Path $state 'refresh-state.json'
    $script:LockFile = Join-Path $state 'refresh.lock'
    $RepositoryRoot = $repo
    $EnvironmentFile = $envFile
    $PrivatePolicy = $policyPath
    $StateDirectory = $state
    $script:Mode = $Mode
    $script:Events.Clear()
    $script:Failure = ''
    $script:GenerationCalls = 0
    $script:RestoreCount = 1
    $script:StartFailure = $false
    $script:FailCompleteSave = $false
    $script:InterruptAfterDelete = $false
    $script:CopyMissing = $false
    $script:StartApplications = $false
    $script:BackupExistingCopy = $false
    $script:AtServerName = 'AFRANET-1HD5S7I'
    $script:HeaderCreationDate = [datetime]'2026-12-09'
    $script:ChildFlags = New-Object 'System.Collections.Generic.List[string]'
    $script:SqlLog = New-Object 'System.Collections.Generic.List[string]'
    $script:ConversionSource = 'AGB2B'
    $script:ConversionArgs = ''
    $script:SnapshotExists = $false
    $script:SnapshotProofGuid = '{backup-guid}'
    $script:WorkerStates = @{}
    $env:AG_NAMA_ENABLED = $null
    $script:CutoverLockFile = Join-Path $state 'production-cutover.lock'
    $script:Pm2State = @{}
    foreach ($name in @('ag-test-api-primary-1', 'ags-test-student-api-primary-1')) {
        $script:Pm2State[$name] = [pscustomobject]@{status='online';cwd=$repo;python=(Join-Path $venv 'python.exe');database='AGB2B_COPY'}
    }
    $script:Pm2StatePath = Join-Path $script:Root 'pm2-state.json'
}

function Assert-PrivateAcl([string]$Path) {
    if ($Path -ceq 'C:\Users\Administrator\AppData\Local\AGB2B-private\final-copy-runtime.json') { Add-Event 'runtime-private-acl'; return }
    if (-not (Test-Path $Path)) { throw 'Mock private file missing.' }
}
function Set-PrivateStateAcl([string]$Path) { Add-Event 'state-acl' }
function Set-PrivateFileAcl([string]$Path) { Add-Event 'file-acl' }
function Read-LocalEnvironment([string]$Path) {
    $env:AG_DB_SERVER='server-alias'; $env:AG_DB_DATABASE='AGB2B_COPY'; $env:AG_MELLAT_ENABLED='false'
    $env:AG_REDIS_HOST='app-redis'; $env:AG_REDIS_PORT='6379'; $env:AG_REDIS_DB='1'
}
function Assert-ApplicationEnvironment() { Add-Event 'app-env' }
function Read-JsonPrivate([string]$Path) { if ($Path -like '*account-policy*') { return $script:AccountPolicy }; return $script:Policy }
function Open-Sql([string]$Catalog='master') {
    Add-Event 'sql-open'
    $connection=[pscustomobject]@{catalog=$Catalog}
    $connection | Add-Member -MemberType ScriptMethod -Name Dispose -Value { Add-Event 'sql-dispose' }
    return $connection
}
function Get-ServerIdentity($Connection) { return 'AFRANET-1HD5S7I' }
function Get-DatabaseIdentity($Connection, [string]$Database, [switch]$AllowMissing) {
    if ($Database -eq 'AGB2B_SOURCE_SNAPSHOT' -and -not $script:SnapshotExists -and -not ($script:Events -contains 'snapshot-restore')) {
        if ($AllowMissing) { return $null }; throw 'Database identity/state validation failed for AGB2B_SOURCE_SNAPSHOT.'
    }
    if ($Database -eq 'AGB2B_COPY' -and $script:CopyMissing -and -not ($script:Events -contains 'restore')) {
        if ($AllowMissing) { return $null }; throw 'Database identity/state validation failed for AGB2B_COPY.'
    }
    return @{database_name=$Database;database_guid=if ($Database -eq 'AGB2B') {$script:SourceGuid} else {$script:CopyGuid};create_date=[datetime]'2026-12-09 00:00:00.570';state_desc='ONLINE'}
}
function Assert-SqlPermissions($Connection) { Add-Event 'sql-permissions' }
function Assert-TargetedPm2Processes([string]$Python, [string]$Root) { Add-Event 'pm2-identity' }
function Test-MigrationRedis([string]$Python) { Add-Event 'redis-ping' }
function Invoke-TargetedPm2([string]$Action, [string]$Python, [string]$Root) {
    Add-Event "pm2-$Action"
    if ($Action -eq 'start-fresh' -and $script:StartFailure) { Add-Event 'pm2-partial-start'; throw 'synthetic partial startup failure' }
}
function Stop-TargetedApisBestEffort([string]$Python, [string]$Root) { Add-Event 'cleanup-stop' }
function Get-AffectedWorkerStates([string]$Python, [string]$Root) { return ([pscustomobject]$script:WorkerStates) }
function Invoke-PythonScript([string]$Python, [string]$Root, [string]$Script, [string[]]$Arguments) {
    Assert-True ($Script -eq 'scripts\reorganize_reports.py' -and ($Arguments -join ' ') -eq '--ensure') 'Reports stage must run the existing reorganizer in --ensure mode'
    Add-Event 'reports'
    if ($script:Failure -eq 'reports-conflict') { throw 'Python script scripts\reorganize_reports.py stopped (exit 1).' }
}
function Invoke-NonQuery($Connection, [string]$Sql) {
    Add-Event 'sql-write-mock'
    if ($null -ne $script:SqlLog) { [void]$script:SqlLog.Add($Sql) }
    if ($Sql -match '^BACKUP DATABASE .* TO DISK=N''([^'']+)''') {
        [IO.File]::WriteAllText($Matches[1], 'synthetic verified backup')
        if ($Matches[1] -match 'AGB2B_COPY_ROLLBACK_') { Add-Event 'rollback-backup' }
        elseif ($Matches[1] -match 'AGB2B_COPY_PRE_NAMA_') { Add-Event 'pre-conversion-backup' }
        else { Add-Event 'source-backup' }
    }
    if ($Sql -match 'SET SINGLE_USER') { Add-Event 'single-user' }
    if ($Sql -match '^RESTORE DATABASE') { Add-Event 'restore' }
    if ($Sql -match '^RESTORE DATABASE \[AGB2B_SOURCE_SNAPSHOT\]') { Add-Event 'snapshot-restore' }
}
function Invoke-Reader($Connection, [string]$Sql) {
    if ($Sql -match '@@SERVERNAME') {
        $table=New-Object System.Data.DataTable
        foreach ($c in @('server_name','at_servername','machine_name')) { [void]$table.Columns.Add($c,[string]) }
        $row=$table.NewRow();$row['server_name']='AFRANET-1HD5S7I';$row['at_servername']=$script:AtServerName;$row['machine_name']='AFRANET-1HD5S7I';$table.Rows.Add($row);return ,$table
    }
    if ($Sql -match 'sys.master_files WHERE database_id=DB_ID') {
        $table=New-Object System.Data.DataTable;[void]$table.Columns.Add('physical_name',[string])
        $row=$table.NewRow();$row['physical_name']=Join-Path $script:Root 'source.mdf';$table.Rows.Add($row);return ,$table
    }
    if ($Sql -match 'SELECT DB_NAME\(database_id\) AS database_name FROM sys.master_files WHERE physical_name=') {
        $table=New-Object System.Data.DataTable;[void]$table.Columns.Add('database_name',[string]);return ,$table
    }
    if ($Sql -match 'RESTORE FILELISTONLY') {
        $table=New-Object System.Data.DataTable;[void]$table.Columns.Add('LogicalName',[string]);[void]$table.Columns.Add('Type',[string])
        foreach ($file in @(@('AGB2B','D'),@('AGB2B_log','L'))) { $row=$table.NewRow();$row['LogicalName']=$file[0];$row['Type']=$file[1];$table.Rows.Add($row) };return ,$table
    }
    if ($Sql -match 'WHERE rh.destination_database_name=N''AGB2B_COPY'' AND bs.backup_set_uuid=') {
        $table=New-Object System.Data.DataTable
        [void]$table.Columns.Add('restore_history_id',[long]);[void]$table.Columns.Add('restore_date',[datetime])
        [void]$table.Columns.Add('backup_set_uuid',[string]);[void]$table.Columns.Add('destination_database_name',[string])
        for ($i=1;$i -le $script:RestoreCount;$i++) { $row=$table.NewRow();$row['restore_history_id']=[long](4+$i);$row['restore_date']=[DateTime]::UtcNow;$row['backup_set_uuid']='backup-guid';$row['destination_database_name']='AGB2B_COPY';$table.Rows.Add($row) }
        return ,$table
    }
    if ($Sql -match 'SELECT TOP \(1\) rh.restore_history_id,bs.backup_set_uuid') {
        $table=New-Object System.Data.DataTable
        [void]$table.Columns.Add('restore_history_id',[long]);[void]$table.Columns.Add('backup_set_uuid',[string]);[void]$table.Columns.Add('destination_database_name',[string])
        $row=$table.NewRow();$row['restore_history_id']=[long](4+$script:RestoreCount);$row['backup_set_uuid']='backup-guid';$row['destination_database_name']='AGB2B_COPY';$table.Rows.Add($row);return ,$table
    }
    if ($Sql -match 'SELECT TOP \(1\) restore_history_id FROM msdb\.dbo\.restorehistory') {
        $table=New-Object System.Data.DataTable;[void]$table.Columns.Add('restore_history_id',[long])
        $row=$table.NewRow();$row['restore_history_id']=[long]4;$table.Rows.Add($row);return ,$table
    }
    if ($Sql -match 'RESTORE HEADERONLY') {
        $table=New-Object System.Data.DataTable
        [void]$table.Columns.Add('DatabaseName',[string]);[void]$table.Columns.Add('BackupType',[int])
        [void]$table.Columns.Add('BackupSetGUID',[string]);[void]$table.Columns.Add('ServerName',[string])
        [void]$table.Columns.Add('IsCopyOnly',[bool]);[void]$table.Columns.Add('HasBackupChecksums',[bool]);[void]$table.Columns.Add('DatabaseCreationDate',[datetime]);[void]$table.Columns.Add('BindingID',[guid])
        $isCopy=($Sql -match 'AGB2B_COPY_(ROLLBACK|PRE_NAMA)_')
        $row=$table.NewRow();$row['DatabaseName']=if ($isCopy) {'AGB2B_COPY'} else {'AGB2B'};$row['BackupType']=1;$row['BackupSetGUID']=if ($isCopy) {'copy-backup-guid'} else {'backup-guid'}
        $row['ServerName']=$script:AtServerName;$row['IsCopyOnly']=$true;$row['HasBackupChecksums']=$true;$row['DatabaseCreationDate']=$script:HeaderCreationDate
        $row['BindingID']=if ($isCopy) {$script:CopyGuid} else {$script:SourceGuid};$table.Rows.Add($row)
        return ,$table
    }
    if ($Sql -match 'd.is_read_only FROM msdb') {
        $table=New-Object System.Data.DataTable;[void]$table.Columns.Add('guid',[string]);[void]$table.Columns.Add('database_name',[string]);[void]$table.Columns.Add('is_read_only',[bool])
        $row=$table.NewRow();$row['guid']=$script:SnapshotProofGuid;$row['database_name']='AGB2B';$row['is_read_only']=$true;$table.Rows.Add($row);return ,$table
    }
    if ($Sql -match 'snapshot_isolation_state') {
        $table=New-Object System.Data.DataTable;[void]$table.Columns.Add('snapshot_isolation_state',[int])
        $row=$table.NewRow();$row['snapshot_isolation_state']=1;$table.Rows.Add($row);return ,$table
    }
    return ,(New-Object System.Data.DataTable)
}
function Get-DatabaseGeneration([string]$Python, [string]$Root) {
    $script:GenerationCalls++
    if ($script:Failure -eq 'generation-drift' -and $script:GenerationCalls -ge 3) { return ('b' * 64) }
    return ('a' * 64)
}
function Get-TargetSummary([string]$ExpectedServerName) { Add-Event 'summary'; return @{users=123} }
function Invoke-PythonModule([string]$Python, [string]$Root, [string]$Module, [string[]]$Arguments, [switch]$StreamOutput) {
    if ($Module -eq 'helper.db.refresh_safety' -and $Arguments -contains '--validate-ecosystem') { Add-Event 'ecosystem-validated'; return @('APPROVED_COPY_ECOSYSTEM_VALID') }
    if ($Module -eq 'helper.db.refresh_safety' -and $Arguments -contains '--validate-pm2-json') {
        $path=$Arguments[[Array]::IndexOf($Arguments,'--validate-pm2-json') + 1]
        $raw=[IO.File]::ReadAllText($path)
        if ($raw -notmatch '"USERNAME"\s*:' -or $raw -notmatch '"username"\s*:') { throw 'Simulated PM2 JSON did not retain case-distinct environment keys.' }
        $processNames=@([regex]::Split((Get-Content -LiteralPath $script:Pm2StatePath -Raw).Trim(), '\s+') | Where-Object { $_ })
        $states=[ordered]@{}
        if ($processNames -contains 'A') { $states['ag-test-api-primary-1']='online' }
        if ($processNames -contains 'B') { $states['ags-test-student-api-primary-1']='online' }
        return @(($states | ConvertTo-Json -Compress))
    }
    if ($Module -eq 'helper.db.refresh_nama') {
        if ($Arguments -contains '--check-report-queue') { Add-Event 'queue-check'; if ($script:Failure -eq 'queue-busy') { throw 'Python stage helper.db.refresh_nama failed.' } }
        if ($Arguments -contains '--completion-gates') { Add-Event 'completion-gates'; if ($Arguments -contains '--legacy-payments-cleared') { Add-Event 'legacy-gate' }; if ($script:Failure -eq 'gates') { throw 'Python stage helper.db.refresh_nama failed.' } }
        return @()
    }
    if ($Module -eq 'helper.db.legacy_payment_cleanup') {
        $text=$Arguments -join ' ';$saved=Get-Content $script:StateFile -Raw | ConvertFrom-Json
        Assert-True ($text -match ('--workflow-id ' + $saved.workflow_id)) 'The cleanup is bound to the saved workflow'
        Assert-Equal $env:AG_REBUILD_EXPECTED_GENERATION ('a' * 64) 'The cleanup receives the restored generation'
        Assert-Equal "$($env:AG_DB_DATABASE)|$($env:AG_NAMA_ENABLED)|$($env:AG_MELLAT_ENABLED)" 'AGB2B_COPY|0|false' 'The cleanup only sees AGB2B_COPY with NAMA and Mellat off'
        foreach ($step in @('plan','apply','verify')) {
            if ($Arguments -contains "--$step") {
                if ($step -ne 'verify') { Assert-True ($text -match [regex]::Escape('legacy-payment-plan-' + $saved.workflow_id + '.json')) 'The plan file belongs to the workflow' }
                if ($step -eq 'apply') { Assert-True ($Arguments -contains '--confirm-verified-backup') 'Apply needs the verified backup confirmation' }
                Add-Event "legacy-$step"
                if ($script:Failure -eq "legacy-$step") { throw 'Python stage helper.db.legacy_payment_cleanup failed.' }
            }
        }
        return @()
    }
    if ($Module -eq 'helper.db.nama_migration') { Add-Event 'nama-schema'; return @() }
    if ($Module -eq 'helper.db.nama_conversion') {
        [void]$script:ChildFlags.Add("nama=$($env:AG_NAMA_ENABLED);mellat=$($env:AG_MELLAT_ENABLED)")
        $script:ConversionArgs = ($Arguments -join ' ')
        Assert-True ($script:ConversionArgs -match ('--source-database ' + $script:ConversionSource + ' --target-database AGB2B_COPY --expected-server AFRANET-1HD5S7I')) 'Conversion must name its source and AGB2B_COPY as destination'
        Assert-True (($script:ConversionArgs -match '--source-backup-set-guid backup-guid') -eq ($script:ConversionSource -eq 'AGB2B_SOURCE_SNAPSHOT')) 'Only the snapshot source carries the backup-set proof'
        if ($Arguments -contains '--preflight') { Add-Event 'conversion-preflight'; if ($script:Failure -eq 'preflight-blocked') { throw 'Python stage helper.db.nama_conversion failed.' } }
        if ($Arguments -contains '--apply') { Assert-True ($Arguments -contains '--confirm-verified-backup') 'Apply needs the verified backup confirmation'; Add-Event 'conversion-apply' }
        if ($Arguments -contains '--verify') { Add-Event 'conversion-verify'; if ($script:Failure -eq 'verify-failed') { throw 'Python stage helper.db.nama_conversion failed.' } }
        return @()
    }
    if ($Module -eq 'helper.db.rebuild_database') {
        Add-Event 'migration'
        if ($script:Failure -eq 'migration') { throw 'synthetic migration failure' }
        if ($StreamOutput) { Write-Host 'SIMULATED_MIGRATION_PROGRESS' }
    }
    return @()
}
function Invoke-RestMethod($Uri, $TimeoutSec) { Add-Event 'health'; return @{status='healthy'} }

$script:SaveStateOriginal = (Get-Command Save-State).ScriptBlock
function Save-State($State) {
    if ($script:FailCompleteSave -and $State.stage -eq 'complete') { throw 'synthetic final state persistence failure' }
    & $script:SaveStateOriginal $State
}

function New-StateAt([string]$Stage, [string[]]$Checkpoints = @()) {
    $state=New-RefreshState 'Refresh' $script:Policy $script:Policy.account_policy_path
    $state.backup_path=Join-Path $script:Root 'verified-source.bak';[IO.File]::WriteAllText($state.backup_path,'synthetic')
    $state.backup_set_guid='backup-guid';$state.source_database_guid=[string]$script:SourceGuid;$state.restore_history_baseline_id=[long]4
    $state.destination_existed=$true
    $state.rollback_backup_path=Join-Path $script:Root 'AGB2B_COPY_ROLLBACK_test.bak';[IO.File]::WriteAllText($state.rollback_backup_path,'synthetic')
    $state.rollback_backup_set_guid='copy-backup-guid'
    Set-RefreshStage $state 'backup_verified'
    if ($Stage -eq 'backup_verified') { return $state }
    $state.restore_history_id=[long]5;$state.restore_date_utc='2026-12-09T00:00:00.0000000Z';$state.destination_database_guid=[string]$script:CopyGuid
    $state.generation=('a' * 64);$state.generation_captured_utc=[DateTime]::UtcNow.ToString('o')
    Set-RefreshStage $state 'restore_verified';Set-RefreshStage $state 'restored';Set-RefreshStage $state 'migration_in_progress'
    if ($Checkpoints -contains 'conversion_preflight') { $state.conversion_plan_path=Join-Path $script:Root 'plan.json' }
    if ($Checkpoints -contains 'pre_conversion_backup') {
        $state.pre_conversion_backup_path=Join-Path $script:Root 'AGB2B_COPY_PRE_NAMA_test.bak';[IO.File]::WriteAllText($state.pre_conversion_backup_path,'synthetic')
        $state.pre_conversion_backup_set_guid='copy-backup-guid'
    }
    $state.checkpoints=[string[]]@($Checkpoints)
    if ($Stage -eq 'complete') { Set-RefreshStage $state 'migration_verified';Set-RefreshStage $state 'complete';$state.completed_utc=[DateTime]::UtcNow.ToString('o') }
    return $state
}

function Assert-Order([string[]]$Names) {
    $events=@($script:Events)
    for ($i=0;$i -lt $Names.Count;$i++) { Assert-True ($events -contains $Names[$i]) "Missing stage $($Names[$i])" }
    for ($i=1;$i -lt $Names.Count;$i++) {
        Assert-True ([Array]::IndexOf($events,$Names[$i-1]) -lt [Array]::IndexOf($events,$Names[$i])) "$($Names[$i-1]) must precede $($Names[$i])"
    }
}

function Invoke-TestCase([string]$Name, [scriptblock]$Body) {
    try { & $Body; Write-Output "PASS $Name" }
    catch { Write-Error "FAIL $Name :: $($_.Exception.Message)"; throw }
}

Invoke-TestCase 'Refresh rebuilds an existing COPY from scratch, runs the whole chain in order and leaves the APIs stopped' {
    New-TestEnvironment
    $result=Invoke-RefreshWorkflow
    Assert-True ($result -is [int]) 'Workflow must return exactly an integer exit code'
    Assert-Equal $result 0 'Refresh should complete'
    Assert-Order @('sql-permissions','queue-check','pm2-stop','source-backup','single-user','restore','migration','nama-schema','conversion-preflight','legacy-plan','pre-conversion-backup','conversion-apply','conversion-verify','legacy-apply','legacy-verify','reports','completion-gates','summary')
    Assert-True ([Array]::IndexOf(@($script:Events),'redis-ping') -lt [Array]::IndexOf(@($script:Events),'restore')) 'Redis preflight must precede restore'
    Assert-True ($script:Events -notcontains 'pm2-start-fresh') 'APIs stay stopped until the cutover approval'
    $saved=Get-Content $script:StateFile -Raw | ConvertFrom-Json
    Assert-Equal $saved.stage 'complete' 'Complete state must persist'
    Assert-True ([bool]$saved.destination_existed) 'State must record that COPY existed'
    Assert-True ($script:Events -notcontains 'rollback-backup') 'The disposable COPY is replaced without a rollback backup by default'
    Assert-Equal $saved.rollback_backup_path $null 'No rollback backup by default'
    Assert-True ([string]$saved.pre_conversion_backup_path -match 'AGB2B_COPY_PRE_NAMA_') 'The conversion safety backup is always kept'
    Assert-Equal (@($saved.checkpoints) -join ',') ((@('copy_migrated','nama_schema','conversion_preflight','legacy_payments_planned','pre_conversion_backup','conversion_applied','conversion_verified','legacy_payments_cleared','reports_verified','completion_gates')) -join ',') 'Every NAMA-09.0 stage must be checkpointed in order'
}
Invoke-TestCase 'Refresh restores a fresh COPY when none exists, without a rollback backup' {
    New-TestEnvironment
    $script:CopyMissing=$true
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Refresh into a missing COPY should complete'
    Assert-True ($script:Events -notcontains 'rollback-backup') 'There is nothing to roll back to'
    Assert-True ($script:Events -notcontains 'single-user') 'A missing COPY is not switched to single-user'
    Assert-Order @('source-backup','restore','migration','conversion-apply','reports')
    $saved=Get-Content $script:StateFile -Raw | ConvertFrom-Json
    Assert-True (-not [bool]$saved.destination_existed) 'State must record that COPY was absent'
    Assert-Equal $saved.rollback_backup_path $null 'No rollback backup path'
}
Invoke-TestCase 'StartApplications starts the APIs only after every verification' {
    New-TestEnvironment
    $script:StartApplications=$true
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Refresh with API start should complete'
    Assert-Order @('completion-gates','pm2-start-fresh','health')
}
Invoke-TestCase 'BackupExistingCopy keeps a verified rollback backup of the old COPY before replacing it' {
    New-TestEnvironment
    $script:BackupExistingCopy=$true
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Refresh with rollback backup should complete'
    Assert-Order @('pm2-stop','rollback-backup','source-backup','restore')
    Assert-True ([string](Get-Content $script:StateFile -Raw | ConvertFrom-Json).rollback_backup_path -match 'AGB2B_COPY_ROLLBACK_') 'Rollback backup recorded'
}
Invoke-TestCase 'A production cutover lock file refuses Refresh before anything is stopped' {
    New-TestEnvironment
    [IO.File]::WriteAllText($script:CutoverLockFile,'{}')
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Locked COPY must refuse Refresh'
    foreach ($e in @('pm2-stop','rollback-backup','source-backup','restore','migration')) { Assert-True ($script:Events -notcontains $e) "Locked refresh must not reach $e" }
    $script:Mode='Resume'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Locked COPY must refuse Resume too'
}
Invoke-TestCase 'Earlier NAMA test activation never blocks a rebuild and every stage runs with NAMA and Mellat off' {
    New-TestEnvironment
    $env:AG_NAMA_ENABLED='1'
    try { Assert-Equal (Invoke-RefreshWorkflow) 0 'A COPY used for NAMA testing is rebuilt' } finally { $env:AG_NAMA_ENABLED=$null }
    Assert-True ($script:Events -contains 'restore') 'COPY is restored from the fresh backup'
    Assert-True ($script:ChildFlags.Count -ge 3) 'Conversion stages ran'
    foreach ($flags in $script:ChildFlags) { Assert-Equal $flags 'nama=0;mellat=false' 'Migration processes run with NAMA and Mellat disabled' }
}
Invoke-TestCase 'Queued report jobs stop the refresh before the APIs are stopped' {
    New-TestEnvironment
    $script:Failure='queue-busy'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Pending jobs must stop Refresh'
    foreach ($e in @('pm2-stop','source-backup','restore')) { Assert-True ($script:Events -notcontains $e) "Must not reach $e" }
}
Invoke-TestCase 'Affected COPY workers are stopped, verified and never restarted' {
    New-TestEnvironment
    $script:WorkerStates=@{ 'ag-report-scheduler'='online' }
    $script:Pm2Stops=New-Object 'System.Collections.Generic.List[string]'
    function Invoke-Pm2Native([string[]]$Arguments) { [void]$script:Pm2Stops.Add($Arguments -join ' '); if ($Arguments[0] -eq 'stop') { $script:WorkerStates[$Arguments[1]]='stopped' }; return 0 }
    Stop-AffectedWorkers 'python' $script:RepositoryRoot
    Assert-Equal ($script:Pm2Stops -join ';') 'stop ag-report-scheduler' 'Only the affected worker is stopped'
}
Invoke-TestCase 'A blocked conversion preflight stops before the backup and apply' {
    New-TestEnvironment
    $script:Failure='preflight-blocked'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Blocked preflight must fail'
    foreach ($e in @('pre-conversion-backup','conversion-apply','reports','pm2-start-fresh')) { Assert-True ($script:Events -notcontains $e) "Must not reach $e" }
    Assert-True ($script:Events -contains 'cleanup-stop') 'APIs must be left stopped'
    Assert-Equal (Get-Content $script:StateFile -Raw | ConvertFrom-Json).stage 'migration_in_progress' 'Never marked complete'
}
Invoke-TestCase 'Resume from nama_schema after a blocked preflight reuses the migrated COPY' {
    New-TestEnvironment
    $script:Failure='preflight-blocked'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Blocked preflight must fail'
    $saved=Get-Content $script:StateFile -Raw | ConvertFrom-Json
    Assert-True ((@($saved.checkpoints) -join ',') -eq 'copy_migrated,nama_schema') "Stopped at nama_schema ($(@($saved.checkpoints) -join ','))"
    $script:Failure='';$script:Events.Clear();$script:Mode='Resume'
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Resume should finish'
    foreach ($e in @('restore','single-user','source-backup','rollback-backup','migration')) { Assert-True ($script:Events -notcontains $e) "Resume from nama_schema must not repeat $e" }
    Assert-Order @('nama-schema','conversion-preflight','pre-conversion-backup','conversion-apply','conversion-verify','reports','completion-gates')
    $final=Get-Content $script:StateFile -Raw | ConvertFrom-Json
    Assert-Equal $final.workflow_id $saved.workflow_id 'Resume continues the same run'
    Assert-Equal $final.generation $saved.generation 'Resume keeps the same COPY generation'
    Assert-Equal $final.stage 'complete' 'Resume completes the same run'
}
Invoke-TestCase 'Resume can compare the conversion with the read-only snapshot of the same backup' {
    New-TestEnvironment
    $script:Failure='preflight-blocked'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Blocked preflight must fail'
    $script:Failure='';$script:Events.Clear();$script:Mode='Resume';$script:ConversionSource='AGB2B_SOURCE_SNAPSHOT'
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Resume against the snapshot should finish'
    Assert-True ($script:ConversionArgs -match '--source-database AGB2B_SOURCE_SNAPSHOT .*--source-backup-set-guid backup-guid') "Snapshot source and its backup set are passed ($script:ConversionArgs)"
    Assert-True ($script:Events -notcontains 'migration') 'No migration is repeated'
    Assert-Order @('snapshot-restore','conversion-preflight','conversion-apply','conversion-verify')
}
Invoke-TestCase 'Refresh converts from its own read-only snapshot, restored once before the preflight' {
    New-TestEnvironment
    $script:ConversionSource='AGB2B_SOURCE_SNAPSHOT'
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Refresh against the snapshot should finish'
    Assert-Order @('migration','nama-schema','snapshot-restore','conversion-preflight','pre-conversion-backup','conversion-apply','conversion-verify','reports','completion-gates')
    $restores=@($script:SqlLog | Where-Object { $_ -match '^RESTORE DATABASE \[AGB2B_SOURCE_SNAPSHOT\]' })
    Assert-Equal $restores.Count 1 'The snapshot is restored exactly once'
    $run=Get-Content $script:StateFile -Raw | ConvertFrom-Json
    Assert-True ([bool]$run.backup_path -and [bool]$run.backup_set_guid) 'The run recorded its verified source backup'
    Assert-True ($restores[0].StartsWith('RESTORE DATABASE [AGB2B_SOURCE_SNAPSHOT] FROM DISK=N''' + ([string]$run.backup_path).Replace("'","''") + ''' WITH CHECKSUM, RECOVERY, MOVE')) "From exactly this run's verified backup ($($restores[0]))"
    Assert-True ($restores[0] -notmatch 'REPLACE') 'Never REPLACE'
    Assert-True ($restores[0] -notmatch '\[AGB2B\]|\[AGB2B_COPY\]') 'The restore targets only the snapshot'
    # [AGB2B] matches only the exact production identifier (not [AGB2B_COPY] or [AGB2B_SOURCE_SNAPSHOT]).
    # The only statement allowed to name it is the run's single read-only COPY_ONLY verified source backup.
    $production=@($script:SqlLog | Where-Object { $_ -match '\[AGB2B\]' })
    Assert-Equal $production.Count 1 "Production AGB2B is named only by its one source backup ($($production -join ' | '))"
    Assert-Equal $production[0] ('BACKUP DATABASE [AGB2B] TO DISK=N''' + ([string]$run.backup_path).Replace("'","''") + ''' WITH COPY_ONLY,CHECKSUM,COMPRESSION,INIT,STATS=5;') 'Production AGB2B is only read by a COPY_ONLY backup to this run''s backup file'
    Assert-True (@($script:SqlLog | Where-Object { $_ -match '^(RESTORE|ALTER|DROP|CREATE) DATABASE \[AGB2B\]|^BACKUP LOG|^USE \[AGB2B\]' }).Count -eq 0) 'Production AGB2B is never restored, altered, dropped, created or log-backed-up'
    Assert-True ($script:ConversionArgs -match ('--source-backup-set-guid ' + [regex]::Escape(([string]$run.backup_set_guid).Trim('{}')))) "The conversion proves the run's backup set ($script:ConversionArgs)"
    Assert-True (@($script:SqlLog | Where-Object { $_ -match 'ALTER DATABASE \[AGB2B_SOURCE_SNAPSHOT\] SET READ_ONLY' }).Count -eq 1) 'The snapshot is read-only'
    Assert-True ($script:ConversionArgs -match '--source-database AGB2B_SOURCE_SNAPSHOT .*--source-backup-set-guid backup-guid') "Verify reads the snapshot ($script:ConversionArgs)"
    Assert-Equal (Get-Content $script:StateFile -Raw | ConvertFrom-Json).stage 'complete' 'The run completes'
}
Invoke-TestCase 'Resume after a failed verification reuses the proven snapshot and never re-applies' {
    New-TestEnvironment
    $script:ConversionSource='AGB2B_SOURCE_SNAPSHOT';$script:Failure='verify-failed'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'A failed verification stops the run'
    $saved=Get-Content $script:StateFile -Raw | ConvertFrom-Json
    Assert-True (@($saved.checkpoints) -contains 'conversion_applied') 'The applied conversion is checkpointed'
    $script:Failure='';$script:Events.Clear();$script:SqlLog.Clear();$script:Mode='Resume';$script:SnapshotExists=$true
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Resume should finish'
    foreach ($e in @('migration','snapshot-restore','conversion-preflight','conversion-apply')) { Assert-True ($script:Events -notcontains $e) "Resume must not repeat $e" }
    Assert-Order @('conversion-verify','reports','completion-gates')

    New-TestEnvironment
    $script:ConversionSource='AGB2B_SOURCE_SNAPSHOT';$script:Failure='verify-failed'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'A failed verification stops the run'
    $script:Failure='';$script:Events.Clear();$script:Mode='Resume';$script:SnapshotExists=$false
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Without its snapshot an applied conversion is not verified against another source'
    foreach ($e in @('snapshot-restore','conversion-verify')) { Assert-True ($script:Events -notcontains $e) "Missing snapshot must not $e" }
}
Invoke-TestCase 'A snapshot that is not proven to be this run''s backup blocks the conversion' {
    New-TestEnvironment
    $script:Failure='preflight-blocked'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Blocked preflight must fail'
    $script:Failure='';$script:Events.Clear();$script:Mode='Resume';$script:ConversionSource='AGB2B_SOURCE_SNAPSHOT'
    $script:SnapshotExists=$true;$script:SnapshotProofGuid='{another-backup}'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'A foreign snapshot is refused'
    foreach ($e in @('snapshot-restore','conversion-preflight')) { Assert-True ($script:Events -notcontains $e) "Foreign snapshot must not $e" }
}
Invoke-TestCase 'The source snapshot is restored new and read-only, and never replaces anything' {
    New-TestEnvironment 'Resume'
    Save-State (New-StateAt 'migration_in_progress' @('copy_migrated','nama_schema'))
    Assert-Equal (Invoke-SourceSnapshotRestore) 0 'Snapshot restore should succeed'
    $restore=@($script:SqlLog | Where-Object { $_ -match '^RESTORE DATABASE' })
    Assert-Equal $restore.Count 1 'Exactly one restore'
    Assert-True ($restore[0] -match '^RESTORE DATABASE \[AGB2B_SOURCE_SNAPSHOT\] FROM DISK=N''[^'']*verified-source\.bak'' WITH CHECKSUM, RECOVERY, MOVE') "Restores the saved verified backup into the snapshot only ($($restore[0]))"
    Assert-True ($restore[0] -notmatch 'REPLACE|AGB2B_COPY') 'Never REPLACE and never the COPY'
    Assert-True (@($script:SqlLog | Where-Object { $_ -match 'ALTER DATABASE \[AGB2B_SOURCE_SNAPSHOT\] SET READ_ONLY' }).Count -eq 1) 'The snapshot is made read-only'
    Assert-True (@($script:SqlLog | Where-Object { $_ -match 'SINGLE_USER|BACKUP DATABASE|DROP DATABASE|\[AGB2B\]|\[AGB2B_COPY\]' }).Count -eq 0) 'AGB2B and AGB2B_COPY are untouched'
    foreach ($e in @('pm2-stop','migration','conversion-preflight')) { Assert-True ($script:Events -notcontains $e) "Snapshot restore must not $e" }

    New-TestEnvironment 'Resume'
    Save-State (New-StateAt 'migration_in_progress' @('copy_migrated','nama_schema'))
    $script:SnapshotExists=$true
    $failed=$false;try { [void](Invoke-SourceSnapshotRestore) } catch { $failed=($_.Exception.Message -match 'already exists') }
    Assert-True $failed 'An existing snapshot is never replaced'
    Assert-True (@($script:SqlLog | Where-Object { $_ -match '^RESTORE DATABASE' }).Count -eq 0) 'Nothing restored over it'

    New-TestEnvironment 'Resume'
    Save-State (New-StateAt 'migration_in_progress' @('copy_migrated','nama_schema','conversion_preflight','legacy_payments_planned','pre_conversion_backup','conversion_applied'))
    $failed=$false;try { [void](Invoke-SourceSnapshotRestore) } catch { $failed=($_.Exception.Message -match 'already applied') }
    Assert-True $failed 'The source cannot change after the conversion is applied'
}
Invoke-TestCase 'The temporary snapshot is removed only when it is proven to be the run''s read-only snapshot' {
    New-TestEnvironment 'Resume'
    Save-State (New-StateAt 'complete' @('copy_migrated','nama_schema','conversion_preflight','legacy_payments_planned','pre_conversion_backup','conversion_applied','conversion_verified','legacy_payments_cleared','reports_verified','completion_gates'))
    $script:SnapshotExists=$true
    Assert-Equal (Remove-SourceSnapshot) 0 'Removal should succeed'
    $drops=@($script:SqlLog | Where-Object { $_ -match 'DROP DATABASE' })
    Assert-Equal $drops.Count 1 'Exactly one drop'
    Assert-Equal $drops[0] 'DROP DATABASE [AGB2B_SOURCE_SNAPSHOT];' 'Only the snapshot is dropped'
    Assert-True (@($script:SqlLog | Where-Object { $_ -match '\[AGB2B\]|\[AGB2B_COPY\]|RESTORE|BACKUP' }).Count -eq 0) 'AGB2B and AGB2B_COPY are untouched'

    New-TestEnvironment 'Resume'
    Save-State (New-StateAt 'complete' @('copy_migrated','nama_schema','conversion_preflight','legacy_payments_planned','pre_conversion_backup','conversion_applied','conversion_verified','legacy_payments_cleared','reports_verified','completion_gates'))
    $script:SnapshotExists=$true;$script:SnapshotProofGuid='{another-backup}'
    $failed=$false;try { [void](Remove-SourceSnapshot) } catch { $failed=($_.Exception.Message -match 'left alone') }
    Assert-True $failed 'A snapshot from another backup is left alone'
    Assert-Equal @($script:SqlLog | Where-Object { $_ -match 'DROP' }).Count 0 'Nothing dropped'

    New-TestEnvironment 'Resume'
    Save-State (New-StateAt 'migration_in_progress' @('copy_migrated','nama_schema','conversion_preflight','legacy_payments_planned','pre_conversion_backup','conversion_applied'))
    $script:SnapshotExists=$true
    $failed=$false;try { [void](Remove-SourceSnapshot) } catch { $failed=($_.Exception.Message -match 'not verified yet') }
    Assert-True $failed 'Not removed while the applied conversion still needs it'

    New-TestEnvironment 'Resume'
    Save-State (New-StateAt 'migration_in_progress' @('copy_migrated','nama_schema'))
    Assert-Equal (Remove-SourceSnapshot) 0 'An absent snapshot is a no-op'
    Assert-Equal @($script:SqlLog | Where-Object { $_ -match 'DROP' }).Count 0 'Nothing dropped when absent'
}
Invoke-TestCase 'A new Refresh refuses while the previous run''s snapshot exists' {
    New-TestEnvironment
    $script:SnapshotExists=$true
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Refresh must stop'
    foreach ($e in @('pm2-stop','source-backup','restore')) { Assert-True ($script:Events -notcontains $e) "Must not reach $e" }
}
Invoke-TestCase 'Resume after a failed conversion verification continues the same generation without re-applying' {
    New-TestEnvironment
    $script:Failure='verify-failed'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Failed verification must fail'
    $saved=Get-Content $script:StateFile -Raw | ConvertFrom-Json
    Assert-True (@($saved.checkpoints) -contains 'conversion_applied') 'Apply was checkpointed'
    Assert-True (@($saved.checkpoints) -notcontains 'conversion_verified') 'Verification was not checkpointed'
    $script:Failure='';$script:Events.Clear();$script:Mode='Resume'
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Resume should finish'
    foreach ($e in @('restore','source-backup','rollback-backup','migration','conversion-preflight','pre-conversion-backup','conversion-apply')) { Assert-True ($script:Events -notcontains $e) "Resume must not repeat $e" }
    Assert-Order @('conversion-verify','reports','completion-gates')
    Assert-Equal (Get-Content $script:StateFile -Raw | ConvertFrom-Json).stage 'complete' 'Resume completes the same run'
}
Invoke-TestCase 'A failed legacy payment step never completes and Resume continues without repeating finished work' {
    foreach ($case in @(@('legacy-plan','conversion_preflight',@('restore','migration','conversion-preflight'),@('legacy-plan','pre-conversion-backup','conversion-apply','legacy-apply','legacy-verify','reports')),
                        @('legacy-apply','conversion_verified',@('restore','migration','legacy-plan','pre-conversion-backup','conversion-apply'),@('conversion-verify','legacy-apply','legacy-verify','reports')),
                        @('legacy-verify','conversion_verified',@('restore','migration','legacy-plan','pre-conversion-backup','conversion-apply'),@('conversion-verify','legacy-apply','legacy-verify','reports')))) {
        New-TestEnvironment
        $script:Failure=$case[0]
        Assert-Equal (Invoke-RefreshWorkflow) 1 "$($case[0]) failure must fail the workflow"
        $saved=Get-Content $script:StateFile -Raw | ConvertFrom-Json
        Assert-Equal @($saved.checkpoints)[-1] $case[1] "$($case[0]) is not checkpointed"
        Assert-Equal $saved.stage 'migration_in_progress' 'Never marked complete'
        foreach ($e in @('reports','completion-gates','pm2-start-fresh')) { Assert-True ($script:Events -notcontains $e) "Must not reach $e" }
        Assert-True ($script:Events -contains 'cleanup-stop') 'APIs stay stopped'
        $script:Failure='';$script:Events.Clear();$script:Mode='Resume'
        Assert-Equal (Invoke-RefreshWorkflow) 0 "Resume finishes after $($case[0])"
        foreach ($e in $case[2]) { Assert-True ($script:Events -notcontains $e) "Resume must not repeat $e" }
        Assert-Order $case[3]
        Assert-Equal (Get-Content $script:StateFile -Raw | ConvertFrom-Json).stage 'complete' 'Resume completes the same run'
    }
}
Invoke-TestCase 'Resume after a finished cleanup only verifies it' {
    New-TestEnvironment 'Resume'
    $env:AG_DB_SERVER='server-alias';$env:AG_DB_DATABASE='AGB2B_COPY';$env:AG_MELLAT_ENABLED='false'
    Save-State (New-StateAt 'migration_in_progress' @('copy_migrated','nama_schema','conversion_preflight','legacy_payments_planned','pre_conversion_backup','conversion_applied','conversion_verified','legacy_payments_cleared'))
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Resume should finish'
    Assert-Order @('legacy-verify','reports','legacy-gate')
    foreach ($e in @('legacy-plan','legacy-apply')) { Assert-True ($script:Events -notcontains $e) "Must not repeat $e" }
}
Invoke-TestCase 'The cleanup needs the recorded pre-conversion backup' {
    New-TestEnvironment 'Resume'
    $env:AG_DB_SERVER='server-alias';$env:AG_DB_DATABASE='AGB2B_COPY';$env:AG_MELLAT_ENABLED='false'
    $state=New-StateAt 'migration_in_progress' @('copy_migrated','nama_schema','conversion_preflight','legacy_payments_planned','pre_conversion_backup','conversion_applied','conversion_verified')
    Save-State $state;Remove-Item $state.pre_conversion_backup_path
    Assert-Equal (Invoke-RefreshWorkflow) 1 'A missing backup must stop the cleanup'
    Assert-True ($script:Events -notcontains 'legacy-apply') 'Nothing is deleted without the backup'
}
Invoke-TestCase 'Runs recorded before the cleanup existed: complete ones stay usable, unfinished ones need a Refresh' {
    $old=@('copy_migrated','nama_schema','conversion_preflight') + @('pre_conversion_backup','conversion_applied','conversion_verified') + @('reports_verified','completion_gates')
    New-TestEnvironment 'Resume'
    $env:AG_DB_SERVER='server-alias';$env:AG_DB_DATABASE='AGB2B_COPY';$env:AG_MELLAT_ENABLED='false'
    Save-State (New-StateAt 'complete' $old)
    Assert-Equal (Invoke-RefreshWorkflow) 0 'An old completed run can still be verified'
    foreach ($e in @('legacy-plan','legacy-apply','legacy-verify','legacy-gate')) { Assert-True ($script:Events -notcontains $e) "An old run must not run $e" }
    $script:SnapshotExists=$true
    Assert-Equal (Remove-SourceSnapshot) 0 'Its snapshot can still be removed before the next Refresh'

    New-TestEnvironment 'Resume'
    $env:AG_DB_SERVER='server-alias';$env:AG_DB_DATABASE='AGB2B_COPY';$env:AG_MELLAT_ENABLED='false'
    Save-State (New-StateAt 'migration_in_progress' @($old | Select-Object -First 5))
    Assert-Equal (Invoke-RefreshWorkflow) 1 'An old unfinished run is refused'
    Assert-True ($script:Events -notcontains 'pm2-stop') 'It is refused before anything stops'

    $partial=New-StateAt 'migration_in_progress' @('copy_migrated','nama_schema','conversion_preflight','legacy_payments_planned','pre_conversion_backup','conversion_applied','conversion_verified')
    Set-RefreshStage $partial 'migration_verified'
    $failed=$false;try { Save-State $partial } catch { $failed=($_.Exception.Message -match 'without every migration checkpoint') }
    Assert-True $failed 'A run cannot be marked verified while the cleanup is missing'
}
Invoke-TestCase 'A Reports conflict stops the workflow before completion' {
    New-TestEnvironment
    $script:Failure='reports-conflict'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Reports conflict must fail'
    Assert-True ($script:Events -notcontains 'completion-gates') 'Gates are not reached'
    Assert-True ((Get-Content $script:StateFile -Raw | ConvertFrom-Json).stage -ne 'complete') 'Never marked complete'
}
Invoke-TestCase 'Failed completion gates never report success' {
    New-TestEnvironment
    $script:Failure='gates'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Gate failure must fail'
    Assert-True ((Get-Content $script:StateFile -Raw | ConvertFrom-Json).stage -ne 'complete') 'Never marked complete'
}
Invoke-TestCase 'Migration failure stops APIs and never reports success' {
    New-TestEnvironment
    $script:Failure='migration'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Migration failure must return failure'
    Assert-True ($script:Events -contains 'cleanup-stop') 'Failure cleanup must stop both target APIs'
    Assert-True ($script:Events -notcontains 'pm2-start-fresh') 'Failed migration must not start APIs'
    Assert-True ($script:Events -notcontains 'nama-schema') 'NAMA steps never run on a failed final-copy migration'
}
Invoke-TestCase 'Partial API startup is stopped during failure cleanup' {
    New-TestEnvironment
    $script:StartApplications=$true;$script:StartFailure=$true
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Partial API start must fail workflow'
    Assert-True ($script:Events -contains 'pm2-partial-start') 'Test must reach partial startup'
    Assert-True ($script:Events -contains 'cleanup-stop') 'Partial startup cleanup must stop target APIs'
}
Invoke-TestCase 'Generation drift stops the workflow and the target APIs' {
    New-TestEnvironment
    $script:Failure='generation-drift'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Generation drift must fail workflow'
    Assert-True ($script:Events -contains 'cleanup-stop') 'Generation drift must stop APIs'
}
Invoke-TestCase 'Final state persistence failure stops already restarted APIs' {
    New-TestEnvironment
    $script:StartApplications=$true;$script:FailCompleteSave=$true
    Assert-Equal (Invoke-RefreshWorkflow) 1 'State persistence failure must fail workflow'
    Assert-True ($script:Events -contains 'cleanup-stop') 'State persistence failure must stop APIs'
}
Invoke-TestCase 'Resume after RESTORE but before generation capture binds the exact backup restore' {
    New-TestEnvironment 'Resume'
    $script:Mode='Resume'
    $env:AG_DB_SERVER='server-alias';$env:AG_DB_DATABASE='AGB2B_COPY';$env:AG_MELLAT_ENABLED='false'
    Save-State (New-StateAt 'backup_verified')
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Resume should finish committed checkpoint'
    Assert-True ($script:Events -notcontains 'restore') 'Resume must not restore again'
    Assert-Equal (Get-Content $script:StateFile -Raw | ConvertFrom-Json).generation ('a' * 64) 'Resume must capture the generation after verified restore'
    Assert-Order @('migration','conversion-apply','reports','completion-gates')
}
Invoke-TestCase 'Resume rejects a second restore of the same backup before generation capture' {
    New-TestEnvironment 'Resume'
    $env:AG_DB_SERVER='server-alias';$env:AG_DB_DATABASE='AGB2B_COPY';$env:AG_MELLAT_ENABLED='false'
    $script:RestoreCount=2
    Save-State (New-StateAt 'backup_verified')
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Repeated restore of the same backup must stop Resume'
    Assert-True ($script:Events -notcontains 'migration') 'Unexpected restore must block migration'
    Assert-True ($script:Events -contains 'cleanup-stop') 'Unexpected restore cleanup must leave APIs stopped'
}
Invoke-TestCase 'Completed-state Resume re-verifies the conversion, Reports and gates without migrating again' {
    New-TestEnvironment 'Resume'
    $env:AG_DB_SERVER='server-alias';$env:AG_DB_DATABASE='AGB2B_COPY';$env:AG_MELLAT_ENABLED='false'
    Save-State (New-StateAt 'complete' @('copy_migrated','nama_schema','conversion_preflight','legacy_payments_planned','pre_conversion_backup','conversion_applied','conversion_verified','legacy_payments_cleared','reports_verified','completion_gates'))
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Completed-state Resume should independently verify'
    foreach ($e in @('restore','migration','conversion-apply','pre-conversion-backup')) { Assert-True ($script:Events -notcontains $e) "Completed-state Resume must not repeat $e" }
    Assert-Order @('nama-schema','conversion-verify','reports','completion-gates')
    Assert-Equal (Get-Content $script:StateFile -Raw | ConvertFrom-Json).stage 'complete' 'Completed checkpoint must remain complete'
}
Invoke-TestCase 'State with incomplete rollback backup evidence is not resumable' {
    New-TestEnvironment 'Resume'
    $state=New-StateAt 'backup_verified'
    $state.rollback_backup_path=$null
    $ok=New-StateAt 'backup_verified';$ok.rollback_backup_path=$null;$ok.rollback_backup_set_guid=$null;Save-State $ok
    $failed=$false; try { Save-State $state } catch { $failed=$true }
    Assert-True $failed 'A state that lost its rollback backup must be rejected'
}
Invoke-TestCase 'Checkpoints must follow the NAMA-09.0 order' {
    New-TestEnvironment
    $state=New-StateAt 'migration_in_progress' @('copy_migrated')
    $failed=$false; try { Add-Checkpoint $state 'conversion_applied' } catch { $failed=$true }
    Assert-True $failed 'Apply cannot be recorded before preflight and the pre-conversion backup'
    Add-Checkpoint $state 'nama_schema'
    Assert-Equal (@($state.checkpoints) -join ',') 'copy_migrated,nama_schema' 'In-order checkpoints are recorded'
}
Invoke-TestCase 'LockAfterCutover needs a completed refresh and then blocks every later refresh' {
    New-TestEnvironment
    $failed=$false; try { Set-CutoverLock } catch { $failed=$true }
    Assert-True $failed 'No lock without a completed refresh'
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Refresh completes'
    Set-CutoverLock
    Assert-True (Test-Path $script:CutoverLockFile) 'Lock file written'
    $script:Events.Clear()
    Assert-Equal (Invoke-RefreshWorkflow) 1 'A locked COPY is never refreshed again'
    Assert-True ($script:Events -notcontains 'restore') 'No restore after cutover'
}
Invoke-TestCase 'PM2 helpers route native output to host and recover a delete/start interruption' {
    New-TestEnvironment
    $python=Join-Path $script:RepositoryRoot 'venv\Scripts\python.exe'
    $tools=Join-Path $script:Root 'fake-pm2-bin';New-Item -ItemType Directory -Path $tools -Force|Out-Null
    $interruptFile=Join-Path $script:Root 'interrupt-once.txt'
    $deleteLog=Join-Path $script:Root 'pm2-delete.log'
    $env:PM2_TEST_STATE=$script:Pm2StatePath;$env:PM2_TEST_ROOT=$script:RepositoryRoot;$env:PM2_TEST_INTERRUPT_FILE=$interruptFile;$env:PM2_TEST_DELETE_LOG=$deleteLog
    [IO.File]::WriteAllText($script:Pm2StatePath,'A B')
    $cmdSource=@'
@echo off
setlocal EnableDelayedExpansion
if /I "%~1"=="jlist" (
  echo [{"name":"ag-test-api-primary-1","pm2_env":{"env":{"USERNAME":"safe-a","username":"safe-b"}}},{"name":"ags-test-student-api-primary-1","pm2_env":{"env":{"USERNAME":"safe-a","username":"safe-b"}}}]
  exit /b 0
)
set /p STATE=<"%PM2_TEST_STATE%"
if /I "%~1"=="delete" (
  >>"%PM2_TEST_DELETE_LOG%" echo %~2
  if /I "%~2"=="ag-test-api-primary-1" set "STATE=B"
  if /I "%~2"=="ags-test-student-api-primary-1" set "STATE=A"
  >"%PM2_TEST_STATE%" echo !STATE!
  echo SIMULATED_PM2_DELETE_OUTPUT
  exit /b 0
)
if /I "%~1"=="stop" (
  echo SIMULATED_PM2_STOP_OUTPUT
  exit /b 0
)
if /I "%~1"=="start" (
  if exist "%PM2_TEST_INTERRUPT_FILE%" goto interrupted_start
  if /I "%~4"=="ag-test-api-primary-1" set "STATE=A B"
  if /I "%~4"=="ags-test-student-api-primary-1" set "STATE=A B"
  >"%PM2_TEST_STATE%" echo !STATE!
  echo SIMULATED_PM2_START_OUTPUT
  exit /b 0
)
exit /b 1
:interrupted_start
del "%PM2_TEST_INTERRUPT_FILE%" >nul
echo SIMULATED_PM2_START_INTERRUPTED
exit /b 19
'@
    [IO.File]::WriteAllText((Join-Path $tools 'pm2.cmd'),$cmdSource)
    $oldPath=$env:PATH;$env:PATH=$tools+';'+$oldPath
    [IO.File]::WriteAllText($interruptFile,'once')
    try {
    Assert-TargetedPm2Processes $python $script:RepositoryRoot
    $interrupted=$false
    try { [void](& $script:InvokeTargetedPm2Original 'start-fresh' $python $script:RepositoryRoot) }
    catch { $interrupted=$true }
    Assert-True $interrupted 'Test must interrupt after delete and before start'
    $afterInterruption=(Get-Content $script:Pm2StatePath -Raw).Trim()
    Assert-True ($afterInterruption -notmatch '(^|\s)A(\s|$)') 'Interrupted API should be absent'
    Assert-TargetedPm2Processes $python $script:RepositoryRoot
    $returned=@(& $script:InvokeTargetedPm2Original 'start-fresh' $python $script:RepositoryRoot)
    Assert-Equal $returned.Count 0 'PM2 operational output must not leak into the workflow success pipeline'
    $afterFinal=@([regex]::Split((Get-Content $script:Pm2StatePath -Raw).Trim(),'\s+')|Where-Object{$_})
    Assert-True ($afterFinal -contains 'A') 'Approved API ag-test-api-primary-1 must be recreated'
    Assert-True ($afterFinal -contains 'B') 'Approved API ags-test-student-api-primary-1 must be recreated'
    Assert-Equal $afterFinal.Count 2 'Only the two approved APIs may be started'
    $deletedNames=@(Get-Content -LiteralPath $deleteLog)
    Assert-Equal ($deletedNames -join ',') 'ag-test-api-primary-1,ags-test-student-api-primary-1' 'Only the expected named COPY APIs may be deleted during interruption recovery'
    } finally { $env:PATH=$oldPath }
}

function New-HeaderTable([hashtable]$Values) {
    $table=New-Object System.Data.DataTable
    foreach ($c in @(@('DatabaseName',[string]),@('BackupType',[int]),@('ServerName',[string]),@('BackupSetGUID',[string]),@('IsCopyOnly',[bool]),@('HasBackupChecksums',[bool]),@('DatabaseCreationDate',[datetime]),@('BindingID',[guid]))) { [void]$table.Columns.Add($c[0],$c[1]) }
    $row=$table.NewRow()
    $row['DatabaseName']='AGB2B';$row['BackupType']=1;$row['ServerName']='AFRANET-1HD5S7I';$row['BackupSetGUID']='backup-guid'
    $row['IsCopyOnly']=$true;$row['HasBackupChecksums']=$true;$row['DatabaseCreationDate']=[datetime]'2026-12-09 10:22:31';$row['BindingID']=$script:SourceGuid
    foreach ($k in $Values.Keys) { $row[$k]=$Values[$k] }
    $table.Rows.Add($row);return ,$table
}
function Get-FailedHeaderChecks([hashtable]$Values, [string]$AtServerName = 'AFRANET-1HD5S7I') {
    $script:AtServerName=$AtServerName
    $names=Get-BackupServerNames $null 'AFRANET-1HD5S7I'
    $identity=@{database_guid=$script:SourceGuid;create_date=[datetime]'2026-12-09 10:22:31.570'}
    return @(Get-BackupHeaderChecks (New-HeaderTable $Values) 'AGB2B' $names $identity $null | Where-Object { -not $_.ok } | ForEach-Object { $_.check })
}
Invoke-TestCase 'Backup header: millisecond create_date precision passes, every identity field is still enforced' {
    New-TestEnvironment
    Assert-Equal @(Get-FailedHeaderChecks @{}).Count 0 'Header create date at whole seconds matches sys.databases create_date with milliseconds'
    Assert-Equal ((Get-FailedHeaderChecks @{DatabaseCreationDate=[datetime]'2026-12-09 10:22:32'}) -join ',') 'database_creation_date_to_second' 'A different second still fails'
    Assert-Equal ((Get-FailedHeaderChecks @{BindingID=$script:CopyGuid}) -join ',') 'binding_id_is_database_guid' 'Another database GUID fails'
    Assert-Equal ((Get-FailedHeaderChecks @{DatabaseName='AGB2B_COPY'}) -join ',') 'database_name' 'Another database fails'
    Assert-Equal ((Get-FailedHeaderChecks @{BackupType=5}) -join ',') 'backup_type_full_database' 'Differential backup fails'
    Assert-Equal ((Get-FailedHeaderChecks @{IsCopyOnly=$false}) -join ',') 'is_copy_only' 'Non COPY_ONLY fails'
    Assert-Equal ((Get-FailedHeaderChecks @{HasBackupChecksums=$false}) -join ',') 'has_backup_checksums' 'Missing checksums fail'
    Assert-Equal ((Get-FailedHeaderChecks @{BackupSetGUID=''}) -join ',') 'backup_set_guid_present' 'Empty backup set GUID fails'
    Assert-Equal ((Get-FailedHeaderChecks @{ServerName='OTHER-SERVER'}) -join ',') 'server_name' 'Another server fails'
    Assert-Equal @(Get-FailedHeaderChecks @{ServerName='WIN-OLDNAME'} 'WIN-OLDNAME').Count 0 'Stale @@SERVERNAME of this verified instance is accepted'
    Assert-Equal ((Get-FailedHeaderChecks @{ServerName='OTHER-SERVER'} 'WIN-OLDNAME') -join ',') 'server_name' 'Only the live @@SERVERNAME is added'
    $message=''
    try { Assert-BackupHeader (New-HeaderTable @{IsCopyOnly=$false;BindingID=$script:CopyGuid}) 'AGB2B' (Get-BackupServerNames $null 'AFRANET-1HD5S7I') @{database_guid=$script:SourceGuid;create_date=[datetime]'2026-12-09 10:22:31'} $null 'Header rejected.' } catch { $message=$_.Exception.Message }
    Assert-True ($message -match 'Failed checks: is_copy_only, binding_id_is_database_guid') "Failure names the exact checks ($message)"
}
Invoke-TestCase 'Refresh accepts the real header precision and stale @@SERVERNAME' {
    New-TestEnvironment
    $script:AtServerName='WIN-OLDNAME'
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Refresh completes'
}
Invoke-TestCase 'A source backup header mismatch stops before restore and leaves the APIs stopped' {
    New-TestEnvironment
    $script:HeaderCreationDate=[datetime]'2026-12-08'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Header mismatch must fail'
    Assert-True ($script:Events -contains 'source-backup') 'Backup was taken'
    foreach ($e in @('restore','migration','pm2-start-fresh')) { Assert-True ($script:Events -notcontains $e) "Must not reach $e" }
    Assert-True ($script:Events -contains 'cleanup-stop') 'APIs left stopped'
}
Invoke-TestCase 'Successful PM2 commands print one ASCII line; failures print ASCII diagnostics' {
    New-TestEnvironment
    $tools=Join-Path $script:Root 'noisy-pm2';New-Item -ItemType Directory -Path $tools -Force|Out-Null
    $table=[string][char]0x250C + [string][char]0x2500 + ' id ' + [string][char]0x2502 + ' name ' + [string][char]0x2502 + ' status ' + [string][char]0x2510
    $cmd="@echo off`r`necho $table`r`necho  0  ag-test-api-primary-1  online`r`nif /I `"%~1`"==`"stop`" exit /b 0`r`necho [PM2][ERROR] Process or Namespace bad-name not found`r`nexit /b 1`r`n"
    [IO.File]::WriteAllText((Join-Path $tools 'pm2.cmd'),$cmd,[Text.UTF8Encoding]::new($false))
    $oldPath=$env:PATH;$env:PATH=$tools+';'+$oldPath
    try {
        $okLines=@(& { [void](Invoke-Pm2Native @('stop','ag-test-api-primary-1')) } 6>&1 | ForEach-Object { [string]$_ })
        Assert-Equal ($okLines -join '|') 'PM2 stop ag-test-api-primary-1: ok' 'Success prints only one concise line'
        $failLines=@(& { [void](Invoke-Pm2Native @('restart','bad-name')) } 6>&1 | ForEach-Object { [string]$_ })
        Assert-True ($failLines[0] -eq 'PM2 restart bad-name: FAILED (exit 1)') "Failure is labelled ($($failLines -join '|'))"
        Assert-True (($failLines -join '|') -match 'Process or Namespace bad-name not found') 'PM2 diagnostics are kept on failure'
        foreach ($line in $failLines + $okLines) { Assert-True ($line -match '^[\x20-\x7E]*$') "Logs are ASCII only ($line)" }
    } finally { $env:PATH=$oldPath }
}
Invoke-TestCase 'Entry point resolves its paths when started normally from CMD' {
    $ps1=Join-Path $script:Repository 'deployment\refresh-and-migrate.ps1'
    $wrapper=Join-Path $script:Repository 'deployment\refresh-and-migrate.cmd'
    $expected=[IO.Path]::GetFullPath($script:Repository).TrimEnd('\')
    $ErrorActionPreference='Continue'
    # Exactly the reported failure: powershell.exe -File from CMD, no -RepositoryRoot.
    $direct=@(& powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File $ps1 -PrintResolvedPaths 2>&1 | ForEach-Object { [string]$_ })
    Assert-Equal $LASTEXITCODE 0 "Direct powershell.exe -File run must start ($($direct -join '|'))"
    Assert-True (($direct -join "`n") -match ('REPOSITORY_ROOT ' + [regex]::Escape($expected) + '(\r?\n|$)')) "Repository root resolved ($($direct -join '|'))"
    Assert-True (($direct -join "`n") -match ('ENVIRONMENT_FILE ' + [regex]::Escape((Join-Path $expected '.env')))) 'Environment file resolved'
    $viaWrapper=@(& $wrapper -PrintResolvedPaths 2>&1 | ForEach-Object { [string]$_ })
    Assert-Equal $LASTEXITCODE 0 "CMD wrapper must start ($($viaWrapper -join '|'))"
    Assert-True (($viaWrapper -join "`n") -match ('REPOSITORY_ROOT ' + [regex]::Escape($expected))) 'Wrapper resolves the same root'
    $noMode=@(& $wrapper 2>&1 | ForEach-Object { [string]$_ })
    Assert-Equal $LASTEXITCODE 1 'No mode fails safely'
    $text=$noMode -join "`n"
    Assert-True ($text -match 'Specify -Mode Refresh') "No-mode run reaches argument validation ($text)"
    Assert-True ($text -notmatch 'empty string|Cannot bind|ParameterBinding') "Parameter defaults never fail ($text)"
}

Remove-Item $script:Root -Recurse -Force -ErrorAction SilentlyContinue
Write-Output 'POWERSHELL_REFRESH_WORKFLOW_TESTS_PASS'
