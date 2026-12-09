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
function Open-Sql([string]$Catalog='master') { Add-Event 'sql-open'; return [pscustomobject]@{catalog=$Catalog} }
function Get-ServerIdentity($Connection) { return 'AFRANET-1HD5S7I' }
function Get-DatabaseIdentity($Connection, [string]$Database, [switch]$AllowMissing) {
    return @{database_name=$Database;database_guid=if ($Database -eq 'AGB2B') {'source-guid'} else {'copy-guid'};create_date='2026-12-09';state_desc='ONLINE'}
}
function Assert-SqlPermissions($Connection) { Add-Event 'sql-permissions' }
function Assert-TargetedPm2Processes([string]$Python, [string]$Root) { Add-Event 'pm2-identity' }
function Test-MigrationRedis([string]$Python) { Add-Event 'redis-ping' }
function Invoke-TargetedPm2([string]$Action, [string]$Python, [string]$Root) {
    Add-Event "pm2-$Action"
    if ($Action -eq 'start-fresh' -and $script:StartFailure) { Add-Event 'pm2-partial-start'; throw 'synthetic partial startup failure' }
}
function Stop-TargetedApisBestEffort([string]$Python, [string]$Root) { Add-Event 'cleanup-stop' }
function Invoke-NonQuery($Connection, [string]$Sql) {
    Add-Event 'sql-write-mock'
    if ($Sql -match '^BACKUP DATABASE .* TO DISK=N''([^'']+)''') { [IO.File]::WriteAllText($Matches[1], 'synthetic verified backup') }
    if ($Sql -match '^RESTORE DATABASE') { Add-Event 'restore' }
}
function Invoke-Reader($Connection, [string]$Sql) {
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
        [void]$table.Columns.Add('IsCopyOnly',[bool]);[void]$table.Columns.Add('HasBackupChecksums',[bool]);[void]$table.Columns.Add('DatabaseCreationDate',[datetime])
        $row=$table.NewRow();$row['DatabaseName']='AGB2B';$row['BackupType']=1;$row['BackupSetGUID']='backup-guid'
        $row['ServerName']='AFRANET-1HD5S7I';$row['IsCopyOnly']=$true;$row['HasBackupChecksums']=$true;$row['DatabaseCreationDate']=[datetime]'2026-12-09';$table.Rows.Add($row)
        return ,$table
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
        $processes=@(Get-Content -LiteralPath $script:Pm2StatePath -Raw | ConvertFrom-Json)
        $states=[ordered]@{}
        foreach ($name in @('ag-test-api-primary-1','ags-test-student-api-primary-1')) {
            $process=@($processes | Where-Object { $_.name -eq $name })
            if ($process.Count -eq 1) { $states[$name]=$process[0].status }
        }
        return @(($states | ConvertTo-Json -Compress))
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

function Invoke-TestCase([string]$Name, [scriptblock]$Body) {
    try { & $Body; Write-Output "PASS $Name" }
    catch { Write-Error "FAIL $Name :: $($_.Exception.Message)"; throw }
}

Invoke-TestCase 'Refresh orders preflight, stopped APIs, restore, migration, and fresh ecosystem start' {
    New-TestEnvironment
    $script:TestMode=$true
    $result=Invoke-RefreshWorkflow
    Assert-True ($result -is [int]) 'Workflow must return exactly an integer exit code'
    Assert-Equal $result 0 'Refresh should complete'
    $names=@($script:Events)
    Assert-True ([Array]::IndexOf($names, 'sql-permissions') -lt [Array]::IndexOf($names, 'pm2-stop')) 'SQL permission preflight must precede stop'
    Assert-True ([Array]::IndexOf($names, 'redis-ping') -lt [Array]::IndexOf($names, 'restore')) 'Redis preflight must precede restore'
    Assert-True ([Array]::IndexOf($names, 'pm2-stop') -lt [Array]::IndexOf($names, 'restore')) 'APIs must stop before restore'
    Assert-True ([Array]::IndexOf($names, 'restore') -lt [Array]::IndexOf($names, 'migration')) 'Restore must precede migration'
    Assert-True ([Array]::IndexOf($names, 'migration') -lt [Array]::IndexOf($names, 'pm2-start-fresh')) 'Migration must precede API start'
    Assert-Equal (Get-Content $script:StateFile -Raw | ConvertFrom-Json).stage 'complete' 'Complete state must persist'
}
Invoke-TestCase 'Migration failure stops APIs and never reports success' {
    New-TestEnvironment
    $script:Failure='migration'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Migration failure must return failure'
    Assert-True ($script:Events -contains 'cleanup-stop') 'Failure cleanup must stop both target APIs'
    Assert-True ($script:Events -notcontains 'pm2-start-fresh') 'Failed migration must not start APIs'
}
Invoke-TestCase 'Partial API startup is stopped during failure cleanup' {
    New-TestEnvironment
    $script:StartFailure=$true
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Partial API start must fail workflow'
    Assert-True ($script:Events -contains 'pm2-partial-start') 'Test must reach partial startup'
    Assert-True ($script:Events -contains 'cleanup-stop') 'Partial startup cleanup must stop target APIs'
}
Invoke-TestCase 'Generation drift during health checks stops the target APIs' {
    New-TestEnvironment
    $script:Failure='generation-drift'
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Generation drift must fail workflow'
    Assert-True ($script:Events -contains 'cleanup-stop') 'Generation drift must stop APIs'
}
Invoke-TestCase 'Final state persistence failure stops already restarted APIs' {
    New-TestEnvironment
    $script:FailCompleteSave=$true
    Assert-Equal (Invoke-RefreshWorkflow) 1 'State persistence failure must fail workflow'
    Assert-True ($script:Events -contains 'cleanup-stop') 'State persistence failure must stop APIs'
}
Invoke-TestCase 'Resume after RESTORE but before generation capture binds the exact backup restore' {
    New-TestEnvironment 'Resume'
    $script:Mode='Resume'
    $env:AG_DB_SERVER='server-alias';$env:AG_DB_DATABASE='AGB2B_COPY';$env:AG_MELLAT_ENABLED='false'
    $state=New-RefreshState 'Refresh' $script:Policy $script:Policy.account_policy_path
    $state.backup_path=Join-Path $script:Root 'verified-source.bak';[IO.File]::WriteAllText($state.backup_path,'synthetic')
    $state.backup_set_guid='backup-guid';$state.source_database_guid='source-guid';$state.restore_history_baseline_id=[long]4
    Set-RefreshStage $state 'backup_verified';Save-State $state
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Resume should finish committed checkpoint'
    Assert-True ($script:Events -notcontains 'restore') 'Resume must not restore again'
    Assert-Equal (Get-Content $script:StateFile -Raw | ConvertFrom-Json).generation ('a' * 64) 'Resume must capture the generation after verified restore'
    Assert-True ($script:Events -contains 'migration') 'Resume must call the idempotent central migration runner'
}
Invoke-TestCase 'Resume rejects a second restore of the same backup before generation capture' {
    New-TestEnvironment 'Resume'
    $env:AG_DB_SERVER='server-alias';$env:AG_DB_DATABASE='AGB2B_COPY';$env:AG_MELLAT_ENABLED='false'
    $script:RestoreCount=2
    $state=New-RefreshState 'Refresh' $script:Policy $script:Policy.account_policy_path
    $state.backup_path=Join-Path $script:Root 'verified-source.bak';[IO.File]::WriteAllText($state.backup_path,'synthetic')
    $state.backup_set_guid='backup-guid';$state.source_database_guid='source-guid';$state.restore_history_baseline_id=[long]4
    Set-RefreshStage $state 'backup_verified';Save-State $state
    Assert-Equal (Invoke-RefreshWorkflow) 1 'Repeated restore of the same backup must stop Resume'
    Assert-True ($script:Events -notcontains 'migration') 'Unexpected restore must block migration'
    Assert-True ($script:Events -contains 'cleanup-stop') 'Unexpected restore cleanup must leave APIs stopped'
}
Invoke-TestCase 'Completed-state Resume verifies idempotently without restoring' {
    New-TestEnvironment 'Resume'
    $env:AG_DB_SERVER='server-alias';$env:AG_DB_DATABASE='AGB2B_COPY';$env:AG_MELLAT_ENABLED='false'
    $state=New-RefreshState 'Refresh' $script:Policy $script:Policy.account_policy_path
    $state.backup_path=Join-Path $script:Root 'verified-source.bak';[IO.File]::WriteAllText($state.backup_path,'synthetic')
    $state.backup_set_guid='backup-guid';$state.source_database_guid='source-guid';$state.restore_history_baseline_id=[long]4
    $state.restore_history_id=[long]5;$state.restore_date_utc='2026-12-09T00:00:00.0000000Z';$state.destination_database_guid='copy-guid'
    $state.generation=('a' * 64);$state.generation_captured_utc=[DateTime]::UtcNow.ToString('o')
    Set-RefreshStage $state 'backup_verified';Set-RefreshStage $state 'restore_verified';Set-RefreshStage $state 'restored'
    Set-RefreshStage $state 'migration_in_progress';Set-RefreshStage $state 'migration_verified'
    Set-RefreshStage $state 'complete';$state.completed_utc=[DateTime]::UtcNow.ToString('o');Save-State $state
    Assert-Equal (Invoke-RefreshWorkflow) 0 'Completed-state Resume should independently verify'
    Assert-True ($script:Events -notcontains 'restore') 'Completed-state Resume must not restore'
    Assert-True ($script:Events -contains 'migration') 'Completed-state Resume must run idempotent final verification'
    Assert-Equal (Get-Content $script:StateFile -Raw | ConvertFrom-Json).stage 'complete' 'Completed checkpoint must remain complete'
}
Invoke-TestCase 'PM2 helpers route native output to host and recover a delete/start interruption' {
    New-TestEnvironment
    $python=Join-Path $script:RepositoryRoot 'venv\Scripts\python.exe'
    $tools=Join-Path $script:Root 'fake-pm2-bin';New-Item -ItemType Directory -Path $tools -Force|Out-Null
    $interruptFile=Join-Path $script:Root 'interrupt-once.txt'
    $deleteLog=Join-Path $script:Root 'pm2-delete.log'
    $env:PM2_TEST_STATE=$script:Pm2StatePath;$env:PM2_TEST_ROOT=$script:RepositoryRoot;$env:PM2_TEST_INTERRUPT_FILE=$interruptFile;$env:PM2_TEST_DELETE_LOG=$deleteLog
    $seedProcesses=@()
    foreach($name in @('ag-test-api-primary-1','ags-test-student-api-primary-1')) { $p=$script:Pm2State[$name];$seedProcesses += [pscustomobject]@{name=$name;status=$p.status;cwd=$p.cwd;python=$p.python;database=$p.database} }
    [IO.File]::WriteAllText($script:Pm2StatePath,(ConvertTo-Json -InputObject $seedProcesses -Depth 10 -Compress))
    $mockSource=@'
param(
    [Parameter(Position=0)][string]$Operation,
    [Parameter(Position=1)][string]$Argument1,
    [Parameter(Position=2)][string]$Argument2,
    [Parameter(Position=3)][string]$Argument3,
    [Parameter(Position=4)][string]$Argument4
)
$statePath=$env:PM2_TEST_STATE
$items=@(Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json)
function Write-SimulatedPm2State([object[]]$Values){
    $objects=@()
    foreach($value in $Values){
        $record=[ordered]@{
            name=[string]$value.name;status=[string]$value.status;cwd=[string]$value.cwd
            python=[string]$value.python;database=[string]$value.database
        }
        $objects+=ConvertTo-Json -InputObject $record -Depth 10 -Compress
    }
    [IO.File]::WriteAllText($statePath,'['+($objects -join ',')+']')
}
switch ($Operation) {
    'jlist' {
        $parts=@()
        foreach($p in $items) {
            $cwd=([string]$p.cwd).Replace('\','\\');$python=([string]$p.python).Replace('\','\\')
            $parts += '{"name":"'+$p.name+'","pm2_env":{"pm_cwd":"'+$cwd+'","pm_exec_path":"'+$python+'","status":"'+$p.status+'","env":{"AG_DB_DATABASE":"'+$p.database+'","USERNAME":"safe-a","username":"safe-b"}}}'
        }
        [Console]::Out.WriteLine('['+($parts -join ',')+']');exit 0
    }
    'delete' {
        $name=[string]$Argument1
        [IO.File]::AppendAllText($env:PM2_TEST_DELETE_LOG,$name+[Environment]::NewLine)
        if($items.Count -eq 0){[Console]::Out.WriteLine('SIMULATED_PM2_DELETE_MISSING name='+$name);exit 1}
        if($name -eq 'ag-test-api-primary-1'){$remainingName='ags-test-student-api-primary-1'}
        elseif($name -eq 'ags-test-student-api-primary-1'){$remainingName='ag-test-api-primary-1'}
        else{[Console]::Out.WriteLine('SIMULATED_PM2_DELETE_UNAPPROVED name='+$name);exit 1}
        $remaining=[ordered]@{name=$remainingName;status='online';cwd=$env:PM2_TEST_ROOT;python=(Join-Path $env:PM2_TEST_ROOT 'venv\Scripts\python.exe');database='AGB2B_COPY'}
        $json=ConvertTo-Json -InputObject $remaining -Depth 10 -Compress
        [IO.File]::WriteAllText($statePath,'['+$json+']');[Console]::Out.WriteLine('SIMULATED_PM2_DELETE_OUTPUT');exit 0
    }
    'stop' {
        $name=$Argument1;$item=@($items|Where-Object{[string]$_.name -ieq $name})
        if($item.Count -ne 1){exit 1};$item[0].status='stopped'
        Write-SimulatedPm2State -Values $items;[Console]::Out.WriteLine('SIMULATED_PM2_STOP_OUTPUT');exit 0
    }
    'start' {
        $name=$Argument3
        if(Test-Path -LiteralPath ([string]$env:PM2_TEST_INTERRUPT_FILE)){Remove-Item -LiteralPath $env:PM2_TEST_INTERRUPT_FILE -Force;[Console]::Out.WriteLine('SIMULATED_PM2_START_INTERRUPTED');exit 19}
        $api=[ordered]@{name='ag-test-api-primary-1';status='online';cwd=$env:PM2_TEST_ROOT;python=(Join-Path $env:PM2_TEST_ROOT 'venv\Scripts\python.exe');database='AGB2B_COPY'}
        $student=[ordered]@{name='ags-test-student-api-primary-1';status='online';cwd=$env:PM2_TEST_ROOT;python=(Join-Path $env:PM2_TEST_ROOT 'venv\Scripts\python.exe');database='AGB2B_COPY'}
        Write-SimulatedPm2State -Values @($api,$student);[Console]::Out.WriteLine('SIMULATED_PM2_START_OUTPUT name='+$name);exit 0
    }
    default { exit 1 }
}
'@
    [IO.File]::WriteAllText((Join-Path $tools 'pm2-mock.ps1'),$mockSource)
    $cmdSource='@echo off'+"`r`n"+'powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0pm2-mock.ps1" %*'+"`r`n"+'exit /b %errorlevel%'+"`r`n"
    [IO.File]::WriteAllText((Join-Path $tools 'pm2.cmd'),$cmdSource)
    $oldPath=$env:PATH;$env:PATH=$tools+';'+$oldPath
    [IO.File]::WriteAllText($interruptFile,'once')
    try {
    Assert-TargetedPm2Processes $python $script:RepositoryRoot
    $interrupted=$false
    try { [void](& $script:InvokeTargetedPm2Original 'start-fresh' $python $script:RepositoryRoot) }
    catch { $interrupted=$true }
    Assert-True $interrupted 'Test must interrupt after delete and before start'
    $afterInterruption=@(Get-Content $script:Pm2StatePath -Raw|ConvertFrom-Json)
    Assert-True (@($afterInterruption|Where-Object{$_.name -eq 'ag-test-api-primary-1'}).Count -eq 0) 'Interrupted API should be absent'
    Assert-TargetedPm2Processes $python $script:RepositoryRoot
    $returned=@(& $script:InvokeTargetedPm2Original 'start-fresh' $python $script:RepositoryRoot)
    Assert-Equal $returned.Count 0 'PM2 operational output must not leak into the workflow success pipeline'
    $afterFinal=@(Get-Content $script:Pm2StatePath -Raw|ConvertFrom-Json)
    foreach ($name in @('ag-test-api-primary-1','ags-test-student-api-primary-1')) {
        $entry=@($afterFinal|Where-Object{$_.name -eq $name})
        Assert-True ($entry.Count -eq 1) "Approved API $name must be recreated"
        Assert-Equal $entry[0].status 'online' "Approved API $name must be online"
    }
    Assert-Equal $afterFinal.Count 2 'Only the two approved APIs may be started'
    $deletedNames=@(Get-Content -LiteralPath $deleteLog)
    Assert-Equal ($deletedNames -join ',') 'ag-test-api-primary-1,ags-test-student-api-primary-1' 'Only the expected named COPY APIs may be deleted during interruption recovery'
    } finally { $env:PATH=$oldPath }
}

Remove-Item $script:Root -Recurse -Force -ErrorAction SilentlyContinue
Write-Output 'POWERSHELL_REFRESH_WORKFLOW_TESTS_PASS'
