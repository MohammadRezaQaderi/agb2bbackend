# Runs the payment cleanup scripts on a disposable SQL Server LocalDB instance created and removed here.
# It never connects to another server. All rows are synthetic.
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$Repository = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$Docs = Join-Path $Repository 'docs'
$Instance = 'AGB2BPaymentCleanupTest'
$Server = "(localdb)\$Instance"
$Root = Join-Path ([IO.Path]::GetTempPath()) ('agb2b-payment-cleanup-' + [guid]::NewGuid().ToString('N'))
$CommitMode = 'CleanupMode=COMMIT_21_PAYMENT_ROWS_ON_AGB2B_COPY'
$Rehearsal = @('CleanupMode=REHEARSAL', 'ApprovedFingerprint=NONE')
$CommitRestore = 'RestoreMode=COMMIT_21_PAYMENT_ROWS_BACK_TO_AGB2B_COPY'
$Secrets = @('09120000001', 'synthetic-token', 'SYNTH-BANK-REF')
$script:Passed = 0
$script:AllOutput = New-Object 'System.Collections.Generic.List[string]'

function Find-Tool([string]$Name) {
    $command = Get-Command $Name -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $found = Get-ChildItem 'C:\Program Files\Microsoft SQL Server' -Recurse -Filter $Name -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $found) { throw "$Name was not found." }
    return $found.FullName
}
function Invoke-Native([string]$Tool, [string[]]$Arguments) {
    $ErrorActionPreference = 'Continue'
    $output = (& $Tool @Arguments 2>&1 | ForEach-Object { "$_" }) -join "`n"
    return [pscustomobject]@{ Code = $LASTEXITCODE; Output = $output }
}
function Invoke-File([string]$Path, [string]$Database, [string[]]$Variable) {
    $arguments = @('-S', $Server, '-E', '-d', $Database, '-I', '-b', '-W', '-s', '|', '-i', $Path)
    if ($Variable) { $arguments += @('-v') + $Variable }
    $result = Invoke-Native $Sqlcmd $arguments
    $script:AllOutput.Add($result.Output)
    return $result
}
function Invoke-Sql([string]$Sql, [string]$Database = 'AGB2B_COPY') {
    $result = Invoke-Native $Sqlcmd @('-S', $Server, '-E', '-d', $Database, '-I', '-b', '-W', '-h', '-1', '-Q', "SET NOCOUNT ON; $Sql")
    if ($result.Code -ne 0) { throw "Test setup failed: $($result.Output)" }
    return $result.Output.Trim()
}
function Assert([bool]$Condition, [string]$Message) { if (-not $Condition) { throw $Message } }
function Test([string]$Name, [scriptblock]$Body) {
    & $Body
    $script:Passed++
    Write-Host "PASS $Name"
}
# The reviewed script with only the server name (or an extra fault) replaced; the text must occur.
function New-Copy([string]$Name, [string[]]$Replacements) {
    $text = [IO.File]::ReadAllText((Join-Path $Docs $Name)).Replace("`r`n", "`n")
    $pairs = @("N'AFRANET-1HD5S7I'", "N'$ServerName'") + $Replacements
    for ($i = 0; $i -lt $pairs.Count; $i += 2) {
        if (-not $text.Contains($pairs[$i])) { throw "Not found in ${Name}: $($pairs[$i])" }
        $text = $text.Replace($pairs[$i], $pairs[$i + 1])
    }
    $path = Join-Path $Root ([guid]::NewGuid().ToString('N') + '.sql')
    [IO.File]::WriteAllText($path, $text)
    return $path
}
# One hash per table over every column of every row: sqlcmd would cut the rows themselves short.
function Get-HashQuery([string[]]$Tables) {
    $parts = $Tables | ForEach-Object { "ISNULL(CONVERT(VARCHAR(64), HASHBYTES('SHA2_256', (SELECT * FROM dbo.$_ ORDER BY 1 FOR JSON PATH, INCLUDE_NULL_VALUES)), 2), 'empty')" }
    return "SELECT CONCAT($($parts -join ", '-', "))"
}
$StateQuery = Get-HashQuery @('payment', 'payment_log')
$CapacityQuery = Get-HashQuery @('capacity', 'capacity_package', 'capacity_logs', 'student_package_access', 'stu', 'nama_account_policy',
    'nama_request', 'nama_assignment', 'nama_entitlement', 'nama_package_attempt', 'purchase_order', 'capacity_allocation')
function Assert-Refused($Result, [string]$Reason) {
    Assert ($Result.Code -ne 0) "Expected a refusal ($Reason): $($Result.Output)"
    Assert ($Result.Output -match $Reason) "Expected '$Reason': $($Result.Output)"
    Assert ((Invoke-Sql $StateQuery) -eq $OriginalPayments) "Payments changed after: $Reason"
    Assert ((Invoke-Sql $CapacityQuery) -eq $OriginalCapacity) "Capacity changed after: $Reason"
}
# Everything the assessment prints from query 3 on that a cleanup must not change.
function Get-Protected([string]$Output) {
    $start = $Output.IndexOf('package_name|balance_rows')
    Assert ($start -ge 0) "The assessment did not finish: $Output"
    return $Output.Substring($start)
}

$Sqlcmd = Find-Tool 'sqlcmd.exe'
$LocalDb = Find-Tool 'SqlLocalDB.exe'
New-Item -ItemType Directory -Path $Root | Out-Null
$created = $false
try {
    $existing = Invoke-Native $LocalDb @('info')
    Assert (-not ($existing.Output -split "`n" | Where-Object { $_.Trim() -eq $Instance })) "$Instance already exists; not touching it."
    $creation = Invoke-Native $LocalDb @('create', $Instance, '-s')
    Assert ($creation.Code -eq 0) $creation.Output
    $created = $true
    $ServerName = Invoke-Sql 'SELECT @@SERVERNAME' 'master'
    Write-Host (Invoke-Sql "SELECT CONCAT('SQL Server ', CAST(SERVERPROPERTY('ProductVersion') AS VARCHAR(40)), ' ', CAST(SERVERPROPERTY('Edition') AS VARCHAR(80)))" 'master')

    $schema = @'
CREATE TABLE users (user_id INT PRIMARY KEY, role NVARCHAR(20));
CREATE TABLE stu (user_id INT PRIMARY KEY REFERENCES users(user_id), access NVARCHAR(MAX));
CREATE TABLE capacity (capacity_id INT IDENTITY PRIMARY KEY, user_id INT REFERENCES users(user_id), created_time DATETIME DEFAULT GETDATE(), edited_time DATETIME DEFAULT GETDATE());
CREATE TABLE capacity_package (capacity_package_id INT IDENTITY PRIMARY KEY, capacity_id INT REFERENCES capacity(capacity_id), package_name NVARCHAR(50), user_id INT REFERENCES users(user_id), total_allowed INT DEFAULT 0, allowed INT DEFAULT 0, used INT DEFAULT 0, created_time DATETIME DEFAULT GETDATE(), edited_time DATETIME DEFAULT GETDATE());
CREATE TABLE capacity_logs (id INT IDENTITY PRIMARY KEY, user_id INT, capacity_id INT, capacity_package_id INT, package_name NVARCHAR(50), allowed INT, used INT, change INT, created_time DATETIME DEFAULT GETDATE(), edited_time DATETIME DEFAULT GETDATE());
CREATE TABLE student_package_access (id INT IDENTITY PRIMARY KEY, stu_user_id INT REFERENCES stu(user_id), owner_user_id INT, consultant_user_id INT, package_name NVARCHAR(50), permission BIT NOT NULL, [limit] BIT NOT NULL, created_time DATETIME DEFAULT GETDATE(), edited_time DATETIME DEFAULT GETDATE());
CREATE TABLE api_logs (id INT IDENTITY PRIMARY KEY, user_id INT, phone NVARCHAR(12), end_point NVARCHAR(100), func_name NVARCHAR(100), data NVARCHAR(MAX), error_p NVARCHAR(MAX), created_time DATETIME DEFAULT GETDATE(), edited_time DATETIME DEFAULT GETDATE());
CREATE TABLE nama_account_policy (owner_user_id INT PRIMARY KEY, psy_rules_json NVARCHAR(MAX));
CREATE TABLE nama_request (id INT IDENTITY PRIMARY KEY, capacity_log_id INT);
CREATE TABLE nama_assignment (id INT IDENTITY PRIMARY KEY, stu_user_id INT);
CREATE TABLE nama_entitlement (id INT IDENTITY PRIMARY KEY, assignment_id INT);
CREATE TABLE nama_package_attempt (id INT IDENTITY PRIMARY KEY, entitlement_id INT);
CREATE TABLE payment (id INT IDENTITY(1,1) PRIMARY KEY, payment_id INT NOT NULL, user_id INT NOT NULL, phone NVARCHAR(12) NOT NULL, state NVARCHAR(100), status NVARCHAR(100), price INT, discount_price INT, track_id NVARCHAR(100), discount_id INT DEFAULT NULL, result NVARCHAR(100) NULL, saleReferenceId NVARCHAR(50) NULL, message TEXT, token NVARCHAR(MAX), product_data NVARCHAR(MAX), created_time DATETIME DEFAULT GETDATE(), edited_time DATETIME DEFAULT GETDATE());
CREATE TABLE payment_log (id INT IDENTITY(1,1) PRIMARY KEY, payment_id INT NOT NULL, user_id INT NOT NULL, phone NVARCHAR(12) NOT NULL, state NVARCHAR(100), status NVARCHAR(100), price INT, discount_price INT, track_id NVARCHAR(100), result NVARCHAR(100) NULL, discount_id INT DEFAULT NULL, saleReferenceId NVARCHAR(50) NULL, message TEXT, token NVARCHAR(MAX), product_data NVARCHAR(MAX), created_time DATETIME DEFAULT GETDATE(), edited_time DATETIME DEFAULT GETDATE());
GO
INSERT users VALUES (1, N'ins'), (2, N'sch'), (100, N'stu');
INSERT stu VALUES (100, N'{"AG":{"permission":1,"limit":0}}');
INSERT capacity (user_id) VALUES (1), (2);
INSERT capacity_package (capacity_id, package_name, user_id, total_allowed, allowed, used) VALUES (1, N'NAMA', 1, 30, 25, 5), (2, N'NAMA', 2, 10, 10, 0);
INSERT capacity_logs (user_id, capacity_id, capacity_package_id, package_name, allowed, used, change) VALUES (1, 1, 1, N'NAMA', 30, 0, 30), (1, 1, 1, N'NAMA', 25, 5, -5), (2, 2, 2, N'NAMA', 10, 0, 10);
INSERT student_package_access (stu_user_id, owner_user_id, package_name, permission, [limit]) VALUES (100, 1, N'AG', 1, 0);
INSERT nama_account_policy VALUES (1, N'{}'); INSERT nama_request VALUES (1); INSERT nama_assignment VALUES (100); INSERT nama_entitlement VALUES (1); INSERT nama_package_attempt VALUES (1);
INSERT payment (payment_id, user_id, phone, state, status, price, saleReferenceId, message, token, product_data)
SELECT n, 1, N'09120000001', CASE WHEN n <= 5 THEN N'MellatNotPay' WHEN n = 6 THEN N'MellatSettle' ELSE N'SendPaymentGateway' END,
       CASE WHEN n <= 5 THEN N'FAILED' WHEN n = 6 THEN N'SUCCESS' ELSE N'PEND' END, 1000 * n,
       CASE WHEN n = 6 THEN N'SYNTH-BANK-REF' END, 'message', N'synthetic-token', N'{"phone":"09120000001"}'
FROM (SELECT TOP (15) ROW_NUMBER() OVER (ORDER BY object_id) AS n FROM sys.all_objects) numbers ORDER BY n;
INSERT payment_log (payment_id, user_id, phone, state, status, price, token)
SELECT n, 1, N'09120000001', CASE WHEN n <= 5 THEN N'MellatNotPay' ELSE N'MellatSettle' END, CASE WHEN n <= 5 THEN N'FAILED' ELSE N'SUCCESS' END, 1000, N'synthetic-token'
FROM (SELECT TOP (6) ROW_NUMBER() OVER (ORDER BY object_id) AS n FROM sys.all_objects) numbers ORDER BY n;
'@
    $schemaFile = Join-Path $Root 'schema.sql'
    [IO.File]::WriteAllText($schemaFile, $schema.Replace("`r`n", "`n"))
    # AGB2B stands for the production database: it holds the same rows and must never change.
    foreach ($database in @('AGB2B_COPY', 'AGB2B')) {
        Invoke-Sql "CREATE DATABASE [$database] ON (NAME = data, FILENAME = '$Root\$database.mdf') LOG ON (NAME = logs, FILENAME = '$Root\$database.ldf')" 'master' | Out-Null
        foreach ($file in @($schemaFile, (Join-Path $Repository 'helper\db\migrations\2026_12_02_purchase_orders.sql'))) {
            $result = Invoke-File $file $database @()
            Assert ($result.Code -eq 0) $result.Output
        }
    }
    $OriginalPayments = Invoke-Sql $StateQuery
    $OriginalCapacity = Invoke-Sql $CapacityQuery
    $ProductionBefore = (Invoke-Sql $StateQuery 'AGB2B') + (Invoke-Sql $CapacityQuery 'AGB2B')
    $Cleanup = New-Copy 'payment_cleanup_agb2b_copy.sql' @()
    $first = Invoke-File $Cleanup 'AGB2B_COPY' $Rehearsal
    Assert ($first.Code -eq 0 -and $first.Output -match 'nothing was deleted\|15\|6\|([0-9A-F]{64})') $first.Output
    $Fingerprint = $Matches[1]
    $CommitCleanup = @($CommitMode, "ApprovedFingerprint=$Fingerprint")
    $Assessment = Join-Path $Docs 'payment_cleanup_assessment.sql'

    Test 'Assessment runs on SQL Server for AGB2B_COPY and reads nothing elsewhere' {
        $result = Invoke-File $Assessment 'AGB2B_COPY' @()
        Assert ($result.Code -eq 0) $result.Output
        foreach ($expected in @('payment|MellatSettle|SUCCESS|1|1|1', 'payment|SendPaymentGateway|PEND|9', 'trg_purchase_order_no_delete', 'nama_entitlement|1')) {
            Assert ($result.Output.Contains($expected)) "Missing '$expected': $($result.Output)"
        }
        $script:ProtectedBefore = Get-Protected $result.Output
        $other = Invoke-File $Assessment 'AGB2B' @()
        Assert ($other.Code -ne 0 -and $other.Output -match 'AGB2B_COPY only' -and $other.Output -notmatch 'row_count') $other.Output
    }
    Test 'The reviewed script refuses any other server' {
        Assert-Refused (Invoke-File (Join-Path $Docs 'payment_cleanup_agb2b_copy.sql') 'AGB2B_COPY' $CommitCleanup) 'not the reviewed server'
    }
    Test 'It refuses the production database, even with the commit variable' {
        Assert-Refused (Invoke-File $Cleanup 'AGB2B' $CommitCleanup) 'not AGB2B_COPY'
    }
    Test 'Without the exact variable nothing is deleted' {
        foreach ($mode in @('CleanupMode=REHEARSAL', 'CleanupMode=COMMIT')) {
            $result = Invoke-File $Cleanup 'AGB2B_COPY' @($mode, 'ApprovedFingerprint=NONE')
            Assert ($result.Code -eq 0) $result.Output
            Assert ($result.Output -match 'REHEARSAL: rolled back, nothing was deleted\|15\|6') $result.Output
            Assert (([regex]::Matches($result.Output, '\|unchanged')).Count -eq 15) $result.Output
            Assert ((Invoke-Sql $StateQuery) -eq $OriginalPayments) 'The rehearsal changed payments.'
        }
        Invoke-File $Cleanup 'AGB2B_COPY' @() | Out-Null
        Assert ((Invoke-Sql $StateQuery) -eq $OriginalPayments) 'A run without a variable changed payments.'
    }
    Test 'A commit needs a recent checksummed COPY_ONLY backup' {
        Assert-Refused (Invoke-File $Cleanup 'AGB2B_COPY' $CommitCleanup) 'no COPY_ONLY backup'
        Invoke-Sql "BACKUP DATABASE AGB2B_COPY TO DISK = N'$Root\plain.bak' WITH COPY_ONLY, NO_CHECKSUM" 'master' | Out-Null
        Assert-Refused (Invoke-File $Cleanup 'AGB2B_COPY' $CommitCleanup) 'no COPY_ONLY backup'
    }
    $Backup = "$Root\before_cleanup.bak"
    Invoke-Sql "BACKUP DATABASE AGB2B_COPY TO DISK = N'$Backup' WITH COPY_ONLY, CHECKSUM; RESTORE VERIFYONLY FROM DISK = N'$Backup' WITH CHECKSUM" 'master' | Out-Null

    Test 'Rows that differ from the assessment stop it' {
        foreach ($drift in @(
                @("INSERT payment_log (payment_id, user_id, phone) VALUES (99, 1, N'0')", "DELETE payment_log WHERE payment_id = 99; DBCC CHECKIDENT ('payment_log', RESEED, 6) WITH NO_INFOMSGS"),
                @("UPDATE payment SET status = N'SUCCESS' WHERE id = 15", "UPDATE payment SET status = N'PEND' WHERE id = 15")
            )) {
            Invoke-Sql $drift[0] | Out-Null
            $drifted = Invoke-Sql $StateQuery
            $result = Invoke-File $Cleanup 'AGB2B_COPY' $CommitCleanup
            Assert ($result.Code -ne 0 -and $result.Output -match 'ids or result counts differ from the assessment') $result.Output
            Assert ((Invoke-Sql $StateQuery) -eq $drifted) 'Payments changed.'
            Invoke-Sql $drift[1] | Out-Null
        }
        Assert ((Invoke-Sql $StateQuery) -eq $OriginalPayments) 'The test did not undo its drift.'
    }
    Test 'A commit refuses any changed column, even when all counts still match' {
        Assert-Refused (Invoke-File $Cleanup 'AGB2B_COPY' @($CommitMode, 'ApprovedFingerprint=NONE')) 'not the ones in the approved rehearsal'
        foreach ($drift in @(
                @('UPDATE payment SET price = price + 1 WHERE id = 3', 'UPDATE payment SET price = price - 1 WHERE id = 3'),
                @("UPDATE payment SET token = N'Synthetic-token' WHERE id = 9", "UPDATE payment SET token = N'synthetic-token' WHERE id = 9"),
                @("UPDATE payment SET message = 'other' WHERE id = 1", "UPDATE payment SET message = 'message' WHERE id = 1"),
                @("UPDATE payment_log SET result = N'' WHERE id = 2", 'UPDATE payment_log SET result = NULL WHERE id = 2')
            )) {
            Invoke-Sql $drift[0] | Out-Null
            $drifted = Invoke-Sql $StateQuery
            Assert ($drifted -ne $OriginalPayments) 'The drift had no effect.'
            $result = Invoke-File $Cleanup 'AGB2B_COPY' $CommitCleanup
            Assert ($result.Code -ne 0 -and $result.Output -match 'not the ones in the approved rehearsal') $result.Output
            Assert ((Invoke-Sql $StateQuery) -eq $drifted) 'Payments changed.'
            Invoke-Sql $drift[1] | Out-Null
        }
        Assert ((Invoke-Sql $StateQuery) -eq $OriginalPayments) 'The test did not undo its drift.'
    }
    Test 'New dependencies stop it' {
        foreach ($dependency in @(
                @('CREATE TABLE extra (id INT REFERENCES payment(id))', 'DROP TABLE extra', 'a foreign key now involves'),
                @("EXEC('CREATE TRIGGER trg_extra ON payment AFTER DELETE AS UPDATE capacity_package SET allowed = 0')", 'DROP TRIGGER trg_extra', 'a trigger now exists'),
                @("EXEC('CREATE VIEW extra_view AS SELECT id FROM dbo.payment_log')", 'DROP VIEW extra_view', 'other database code now uses')
            )) {
            Invoke-Sql $dependency[0] | Out-Null
            Assert-Refused (Invoke-File $Cleanup 'AGB2B_COPY' $CommitCleanup) $dependency[2]
            Invoke-Sql $dependency[1] | Out-Null
        }
    }
    Test 'A capacity change that keeps the totals still rolls everything back' {
        $faulty = New-Copy 'payment_cleanup_agb2b_copy.sql' @('    -- 7. Compare', "    UPDATE dbo.capacity_package SET allowed = allowed + CASE user_id WHEN 1 THEN 1 ELSE -1 END;`n    -- 7. Compare")
        Assert-Refused (Invoke-File $faulty 'AGB2B_COPY' $CommitCleanup) 'a protected table changed'
    }
    Test 'A failure after the deletion rolls it back' {
        $faulty = New-Copy 'payment_cleanup_agb2b_copy.sql' @('    -- 7. Compare', "    SELECT @after = 1 / 0;`n    -- 7. Compare")
        Assert-Refused (Invoke-File $faulty 'AGB2B_COPY' $CommitCleanup) 'Divide by zero'
    }
    Test 'Closing sqlcmd during the deletion rolls it back' {
        $slow = New-Copy 'payment_cleanup_agb2b_copy.sql' @('    -- 7. Compare', "    WAITFOR DELAY '00:00:30';`n    -- 7. Compare")
        $process = Start-Process $Sqlcmd -ArgumentList "-S `"$Server`" -E -d AGB2B_COPY -I -b -v $CommitMode ApprovedFingerprint=$Fingerprint -i `"$slow`"" -PassThru -WindowStyle Hidden
        Start-Sleep -Seconds 4
        $deleted = Invoke-Sql 'SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED; SELECT COUNT(*) FROM payment'
        $process.Kill(); $process.WaitForExit()
        Assert ($deleted -eq '0') "The deletion had not happened yet: $deleted"
        Assert ((Invoke-Sql $StateQuery) -eq $OriginalPayments) 'The deletion was not rolled back.'
        Assert ((Invoke-Sql $CapacityQuery) -eq $OriginalCapacity) 'Capacity changed.'
    }
    Test 'It gives up when another session holds a table' {
        $blocker = Join-Path $Root 'blocker.sql'
        [IO.File]::WriteAllText($blocker, "BEGIN TRANSACTION; UPDATE dbo.capacity_package SET used = used WHERE user_id = 1; WAITFOR DELAY '00:00:12'; ROLLBACK;")
        $process = Start-Process $Sqlcmd -ArgumentList "-S `"$Server`" -E -d AGB2B_COPY -I -i `"$blocker`"" -PassThru -WindowStyle Hidden
        Start-Sleep -Seconds 3
        $impatient = New-Copy 'payment_cleanup_agb2b_copy.sql' @('SET LOCK_TIMEOUT 15000', 'SET LOCK_TIMEOUT 1000')
        $result = Invoke-File $impatient 'AGB2B_COPY' $CommitCleanup
        $process.WaitForExit()
        Assert-Refused $result 'Lock request time out'
    }
    Test 'Nobody can change capacity while it runs' {
        $slow = New-Copy 'payment_cleanup_agb2b_copy.sql' @('    -- 6. Delete', "    WAITFOR DELAY '00:00:10';`n    -- 6. Delete")
        $process = Start-Process $Sqlcmd -ArgumentList "-S `"$Server`" -E -d AGB2B_COPY -I -b -v CleanupMode=REHEARSAL ApprovedFingerprint=NONE -i `"$slow`"" -PassThru -WindowStyle Hidden
        Start-Sleep -Seconds 4
        $writer = Invoke-Native $Sqlcmd @('-S', $Server, '-E', '-d', 'AGB2B_COPY', '-I', '-b', '-Q', 'SET LOCK_TIMEOUT 1000; UPDATE dbo.capacity_package SET allowed = 0')
        $process.WaitForExit()
        Assert-Refused $writer 'Lock request time out'
    }
    Test 'A test restore is compared with the live copy' {
        $verify = New-Copy 'payment_cleanup_verify_backup.sql' @()
        $missing = Invoke-File $verify 'AGB2B_COPY' @()
        Assert ($missing.Code -ne 0 -and $missing.Output -match 'the backup is not restored') $missing.Output
        Invoke-Sql "RESTORE DATABASE AGB2B_COPY_PAYMENT_RESTORE FROM DISK = N'$Backup' WITH CHECKSUM, MOVE 'data' TO N'$Root\restore.mdf', MOVE 'logs' TO N'$Root\restore.ldf'" 'master' | Out-Null
        $good = Invoke-File $verify 'AGB2B_COPY' @()
        Assert ($good.Code -eq 0 -and $good.Output -match "BACKUP MATCHES AGB2B_COPY\|$Fingerprint") $good.Output
        Assert (([regex]::Matches($good.Output, '\|same')).Count -eq 17) $good.Output
        foreach ($drift in @(
                @('UPDATE capacity_package SET allowed = allowed + 1 WHERE user_id = 1', 'UPDATE capacity_package SET allowed = allowed - 1 WHERE user_id = 1'),
                @('UPDATE payment SET price = price + 1 WHERE id = 3', 'UPDATE payment SET price = price - 1 WHERE id = 3')
            )) {
            Invoke-Sql $drift[0] | Out-Null
            $stale = Invoke-File $verify 'AGB2B_COPY' @()
            Assert ($stale.Code -ne 0 -and $stale.Output -match 'the restored backup differs') $stale.Output
            Invoke-Sql $drift[1] | Out-Null
        }
        Invoke-Sql 'DROP DATABASE AGB2B_COPY_PAYMENT_RESTORE' 'master' | Out-Null
    }
    Test 'The explicit commit deletes only the 21 rows' {
        $result = Invoke-File $Cleanup 'AGB2B_COPY' $CommitCleanup
        Assert ($result.Code -eq 0 -and $result.Output -match 'COMMITTED: 21 rows deleted\|0\|0') $result.Output
        Assert ((Invoke-Sql $CapacityQuery) -eq $OriginalCapacity) 'Capacity changed.'
        $after = Invoke-File $Assessment 'AGB2B_COPY' @()
        Assert ($after.Code -eq 0) $after.Output
        Assert ((Get-Protected $after.Output) -eq $ProtectedBefore) 'The protected totals differ.'
        Assert ((Invoke-Sql 'SELECT COUNT(*) FROM sys.triggers WHERE is_disabled = 0') -eq '3') 'The audit triggers changed.'
        $again = Invoke-File $Cleanup 'AGB2B_COPY' $CommitCleanup
        Assert ($again.Code -ne 0 -and $again.Output -match 'ids or result counts differ from the assessment') $again.Output
    }
    Test 'The rows can be restored without losing later capacity changes' {
        Invoke-Sql 'UPDATE capacity_package SET allowed = allowed + 7, total_allowed = total_allowed + 7 WHERE user_id = 2' | Out-Null
        $laterCapacity = Invoke-Sql $CapacityQuery
        $Restore = New-Copy 'payment_cleanup_restore.sql' @()
        $missing = Invoke-File $Restore 'AGB2B_COPY' $CommitRestore
        Assert ($missing.Code -ne 0 -and $missing.Output -match 'the backup is not restored') $missing.Output
        Invoke-Sql "RESTORE DATABASE AGB2B_COPY_PAYMENT_RESTORE FROM DISK = N'$Backup' WITH CHECKSUM, MOVE 'data' TO N'$Root\restore.mdf', MOVE 'logs' TO N'$Root\restore.ldf'" 'master' | Out-Null
        $wrong = Invoke-File $Restore 'AGB2B' $CommitRestore
        Assert ($wrong.Code -ne 0 -and $wrong.Output -match 'not AGB2B_COPY') $wrong.Output
        $rehearsal = Invoke-File $Restore 'AGB2B_COPY' 'RestoreMode=REHEARSAL'
        Assert ($rehearsal.Code -eq 0 -and $rehearsal.Output -match 'nothing was restored\|0\|0') $rehearsal.Output
        $result = Invoke-File $Restore 'AGB2B_COPY' $CommitRestore
        Assert ($result.Code -eq 0 -and $result.Output -match "COMMITTED: 21 rows restored\|15\|6\|$Fingerprint") $result.Output
        Assert ((Invoke-Sql $StateQuery) -eq $OriginalPayments) 'The restored rows differ from the originals.'
        Assert ((Invoke-Sql $CapacityQuery) -eq $laterCapacity) 'A later capacity change was lost.'
        $again = Invoke-File $Restore 'AGB2B_COPY' $CommitRestore
        Assert ($again.Code -ne 0 -and $again.Output -match 'already there') $again.Output
    }
    Test 'The database standing for production never changed' {
        Assert (((Invoke-Sql $StateQuery 'AGB2B') + (Invoke-Sql $CapacityQuery 'AGB2B')) -eq $ProductionBefore) 'AGB2B changed.'
    }
    Test 'No output contains personal or bank data' {
        $all = $script:AllOutput -join "`n"
        foreach ($secret in $Secrets) { Assert (-not $all.Contains($secret)) 'Private data was printed.' }
    }
    Write-Host "$script:Passed payment cleanup tests passed."
}
finally {
    if ($created) {
        Invoke-Native $LocalDb @('stop', $Instance, '-k') | Out-Null
        Invoke-Native $LocalDb @('delete', $Instance) | Out-Null
    }
    Remove-Item -LiteralPath $Root -Recurse -Force -ErrorAction SilentlyContinue
}
