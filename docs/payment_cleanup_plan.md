# Cleaning up old payment records without changing capacity

**Status: prepared for `AFRANET-1HD5S7I` / `AGB2B_COPY`. Nothing has been deleted.** The rehearsal rolls
back. Committing needs the owner's separate approval. The production database `AGB2B` is out of scope.

## 0. Assessment result

Reported by the owner from the assessment at commit `1ecd6e8`:

| Table | Rows | Last id | By result |
|---|---|---|---|
| `payment` | 15 | 15 | 5 MellatNotPay/FAILED, 1 MellatSettle/SUCCESS, 9 SendPaymentGateway/PEND |
| `payment_log` | 6 | 6 | 5 MellatNotPay/FAILED, 1 MellatSettle/SUCCESS |
| the five purchase tables | 0 | - | - |

- No foreign key or trigger involves `payment` or `payment_log`. The visible triggers are on the purchase tables.
- Because the purchase tables are empty, option A in section 3 already gives a completely fresh payment history.
- **One payment is recorded as settled successfully, with a bank reference.** That is what a real payment looks
  like. The owner says the records are test or legacy data; confirm this row specifically, for example in
  the merchant panel, before committing. The backup is the only copy afterwards.

## 1. What the payment data is

| Table | What it holds | Linked to capacity? |
|---|---|---|
| `payment` | old gateway requests: phone, amount, gateway token, product JSON | No. No foreign key in either direction |
| `payment_log` | failed old gateway requests, same columns | No. No foreign key in either direction |
| `purchase_order` | orders of the new flow | Yes, `capacity_allocation` refers to it |
| `purchase_order_item` | order lines and price snapshot | Yes, `capacity_allocation` refers to it |
| `payment_attempt` | attempts sent to the bank | Indirectly, through the verification |
| `payment_verification` | the bank's confirmation | Yes, `capacity_allocation` refers to it |
| `capacity_allocation` | which order added which capacity | It **is** the capacity audit |

The owner's "payment and payment_logs" are `payment` and `payment_log` (singular).

- Current code never writes to `payment` or `payment_log`. The only screen that reads them is the old
  transaction list (`ag_get_transactions`), which would become empty.
- The first version of this repository sent these payments to a **real** gateway through an external
  service, and stored only the start of each request. Any later result was written by something outside this repository.
  Query 2 must therefore confirm "test data only" before anything is deleted: look for successful
  states or bank references.
- `discounts` and `using_discount` are discount rules and usage counters, not payment records. They are out of scope.

## 2. Conflict with preserving capacity

`capacity_logs` (the ledger) has no order number. The only proof that a ledger line came from a
purchase is the `capacity_allocation` row with the same time and quantity, and that row needs its
order, line and verification through foreign keys. Deleting an order that added capacity would either
fail or require deleting its allocation. Balances would stay the same, but the ledger line would turn
into `unrecorded` in the admin panel and its origin would be lost.

Database triggers also forbid deleting `purchase_order` rows and changing or deleting
`purchase_order_item` rows. Disabling them would remove a deliberate audit protection.

## 3. Options

| Option | Scope | Result |
|---|---|---|
| **A (recommended)** | delete the reviewed rows of `payment` and `payment_log` only | Old history is gone; capacity and its audit are untouched |
| B | A, and hide new-flow orders created before a chosen date from the purchaser's list | Purchasers see a fresh history, records stay. Needs a small code change |
| C | A, and delete new-flow orders that never added capacity | Not recommended: requires disabling the audit triggers |
| Excluded | deleting orders, verifications or allocations behind existing capacity | Breaks the capacity audit |

Mellat has been disabled by default since the new flow was added, so those tables may be empty or hold only tests.
Query 1 and 3 show this. If they are empty, option A already gives a completely fresh start.

## 4. Read-only assessment

[payment_cleanup_assessment.sql](payment_cleanup_assessment.sql) returns only counts and totals. It stops
before reading anything when the database is not `AGB2B_COPY`. From the backend checkout on the server,
without changing the deployed version:

```bat
git fetch origin fix/mellat-payment-recovery
git show FETCH_HEAD:docs/payment_cleanup_assessment.sql > "%TEMP%\payment_assessment.sql"
sqlcmd -S <server> -d AGB2B_COPY -E -b -W -s "|" -f o:65001 -i "%TEMP%\payment_assessment.sql" -o "%TEMP%\payment_before.txt"
type "%TEMP%\payment_before.txt"
```

`tests/powershell/PaymentCleanup.Tests.ps1` runs it, and the three scripts below, on a disposable SQL Server LocalDB in CI.

| Query | Question | Go on with option A when | Otherwise |
|---|---|---|---|
| 0 | Right database? | `AGB2B_COPY` | stop |
| 1 | How many rows, up to which `id`? | the owner approves the counts of `payment` and `payment_log` | stop |
| 2 | Test data only? | the owner can explain every row with a bank reference or changed after creation | stop: possibly real payments |
| 3, 4 | Is the new purchase flow empty? | any answer; those tables stay | decide on option B if old orders are visible |
| 5 | Did purchases add capacity? | any answer; allocations stay | - |
| 6 | Payment events logged? | any answer; they stay | - |
| 7 to 10, 13 | Capacity before cleanup | saved as the baseline | - |
| 11 | Foreign keys | none on `payment` or `payment_log` | stop: a dependency this plan does not know |
| 12 | Triggers and other code | none on or mentioning `payment` or `payment_log` | stop: same reason |

## 5. The cleanup script

[payment_cleanup_agb2b_copy.sql](payment_cleanup_agb2b_copy.sql) deletes `payment` ids 1-15 and `payment_log`
ids 1-6 on `AGB2B_COPY`, in one transaction, and nothing else. It disables no trigger. It prints only table names,
counts and one fingerprint.

### What stops it

Each of these undoes everything:

- the server is not `AFRANET-1HD5S7I`, the database is not `AGB2B_COPY`, or the login can't see all dependencies;
- a foreign key, trigger, view or procedure involves the two tables, or they are replicated or versioned
  (dynamic SQL and code in other databases can't be detected);
- the ids or the counts per result differ from section 0, or a purchase table is no longer empty;
- on commit: the fingerprint differs from the approved rehearsal;
- on commit: `msdb` has no record of a `COPY_ONLY` backup with `CHECKSUM` from the last 24 hours;
- a protected table differs after the deletion;
- a lock is not available within 15 seconds.

### What the fingerprint proves

It is one SHA-256 over every column of all 21 rows. Changing any value, even letter case, changes it. It does not
reveal the rows. The rehearsal prints it, and the commit requires it.

**Limit:** the assessment recorded only counts and totals. The fingerprint therefore proves that the rows are
unchanged *since the approved rehearsal*, not since the assessment. Between those two, only ids, counts per
result and the other query 2 totals can be compared. What the owner approves is these 21 ids with the
contents seen by the rehearsal.

### What is compared row by row

Every row, in both directions, before and after the deletion. The 15 entries in the output are:

| Tables | Columns |
|---|---|
| `capacity`, `capacity_package`, `capacity_logs`, `student_package_access` | all |
| `purchase_order`, `purchase_order_item`, `payment_attempt`, `payment_verification`, `capacity_allocation` | all (and they must be empty) |
| `nama_account_policy`, `nama_request`, `nama_assignment`, `nama_entitlement`, `nama_package_attempt` | all |
| `stu` | `user_id` and `access` only |

**Not compared:** the other `stu` columns, `nama_conversion_run`, `nama_attempt_quality`, `nama_price_schedule`,
`nama_price_tier`, `nama_price_state`, `nama_price_activation`, `admin_session`, and every other table such as users,
answers, scores and reports. The script contains no statement that writes to them, and it stops if the two payment tables
have a trigger or foreign key that could.

The comparison follows the database collation, so a change only in letter case or trailing spaces of a text column
would not be seen. Numbers and dates are compared exactly.

### What a rehearsal does

A rehearsal is **not read-only**. It runs both `DELETE` statements inside the transaction, compares the tables, and then rolls back.

- `payment` and `payment_log` are locked exclusively. All tables in the list above, including the whole `stu`
  table, are locked against writes until the script ends.
- Requests that need those tables wait or fail meanwhile, which is why the two test APIs are stopped.
- It writes to the transaction log and `tempdb`, but keeps no data change.
- On an error, Ctrl+C, a closed window or a lost connection, SQL Server rolls the transaction back.

### Window 1: rehearsal

Mellat and `report-scheduler-*` stay off throughout. Run the commands in one `cmd` window, in the backend test checkout.

1. Get the files. The printed commit must be the reviewed one. This does not change the deployed version:

```bat
git fetch origin fix/mellat-payment-recovery
git rev-parse FETCH_HEAD
git show FETCH_HEAD:docs/payment_cleanup_agb2b_copy.sql > "%TEMP%\payment_cleanup.sql"
git show FETCH_HEAD:docs/payment_cleanup_verify_backup.sql > "%TEMP%\payment_verify_backup.sql"
git show FETCH_HEAD:docs/payment_cleanup_restore.sql > "%TEMP%\payment_restore.sql"
```

2. Note which processes are online, then stop the two test APIs. If another process uses `AGB2B_COPY`, stop here and review it first:

```bat
pm2 list
pm2 stop ag-test-api-primary-1
pm2 stop ags-test-student-api-primary-1
```

3. Rehearse. Errors also go to the output file:

```bat
sqlcmd -S AFRANET-1HD5S7I -d AGB2B_COPY -E -I -b -W -s "|" -v CleanupMode=REHEARSAL ApprovedFingerprint=NONE -i "%TEMP%\payment_cleanup.sql" -o "%TEMP%\payment_rehearsal.txt"
type "%TEMP%\payment_rehearsal.txt"
```

4. **Restart the APIs whatever step 3 printed**, as below.

Success is `REHEARSAL: rolled back, nothing was deleted`, 15 and 6 rows, 15 entries marked `unchanged`, and a
64-character fingerprint. Any other output means the rehearsal failed; keep the file and don't continue.

### Restarting the test APIs, also after a failure

The rehearsal never stops or starts a process, so nothing restarts by itself. Wait until `sqlcmd` has returned to the prompt.
If it hangs, press Ctrl+C once. If the window was closed, open a new one. Then start only the processes that were online before:

```bat
pm2 start ag-test-api-primary-1
pm2 start ags-test-student-api-primary-1
pm2 list
curl -f http://localhost:5559/ag_api/health
curl -f http://localhost:5560/ags_api/health
```

Both must be `online` and both health checks must succeed. If one fails, read
`pm2 logs <name> --lines 50 --nostream`; a rolled-back rehearsal leaves no data to repair.

### Window 2: backup, test restore and commit

Only after the owner has approved the rehearsal output. The APIs stay stopped from step 1 to step 7, so that the
backup and the live copy can be compared. **If any step fails, don't commit; restart the APIs.**

The `msdb` check in the script reads metadata only. It does **not** prove that the file exists, that it passes
`RESTORE VERIFYONLY`, or that it can be restored. Steps 2 to 5 prove that, and a person must review their output.

1. Stop the two test APIs as in window 1.
2. Choose a new file name. `dir` must report `File Not Found`: SQL Server adds to an existing file, and a later
   restore would then read the older backup in it. `<folder>` is on the database server and readable by the SQL Server service:

```bat
dir "<folder>\<new name>.bak"
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -Q "BACKUP DATABASE [AGB2B_COPY] TO DISK = N'<folder>\<new name>.bak' WITH COPY_ONLY, CHECKSUM"
```

3. Check that the file exists, holds exactly one backup, of `AGB2B_COPY`, and is readable. Keep the file hash:

```bat
dir "<folder>\<new name>.bak"
certutil -hashfile "<folder>\<new name>.bak" SHA256
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -W -s "|" -Q "RESTORE HEADERONLY FROM DISK = N'<folder>\<new name>.bak'"
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -Q "RESTORE VERIFYONLY FROM DISK = N'<folder>\<new name>.bak' WITH CHECKSUM"
```

4. Restore that file under a separate name. First, the query must print `free`; if it prints `exists`, stop. Take the logical names from
   `FILELISTONLY`, use new file names, and never add `REPLACE`:

```bat
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -W -h -1 -Q "SET NOCOUNT ON; SELECT CASE WHEN DB_ID(N'AGB2B_COPY_PAYMENT_RESTORE') IS NULL THEN 'free' ELSE 'exists' END"
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -W -s "|" -Q "RESTORE FILELISTONLY FROM DISK = N'<folder>\<new name>.bak'"
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -Q "RESTORE DATABASE [AGB2B_COPY_PAYMENT_RESTORE] FROM DISK = N'<folder>\<new name>.bak' WITH CHECKSUM, MOVE N'<data name>' TO N'<folder>\payment_restore.mdf', MOVE N'<log name>' TO N'<folder>\payment_restore.ldf'"
```

5. Compare the restored database with `AGB2B_COPY`. [The script](payment_cleanup_verify_backup.sql) is read-only:

```bat
sqlcmd -S AFRANET-1HD5S7I -d AGB2B_COPY -E -I -b -W -s "|" -i "%TEMP%\payment_verify_backup.sql"
```

   Expect 17 entries marked `same`, `BACKUP MATCHES AGB2B_COPY`, the file from step 2, and **the same fingerprint as the
   approved rehearsal**. It covers the same tables, with the same limits, as the cleanup.

6. Commit, only when every row of this checklist is filled in and approved:

| Evidence | Value |
|---|---|
| Reviewed commit | |
| Approved fingerprint | |
| Backup file, size and SHA-256 | |
| `HEADERONLY`: one backup, of `AGB2B_COPY` | |
| `VERIFYONLY`: `The backup set on file 1 is valid.` | |
| Test restore: `BACKUP MATCHES AGB2B_COPY`, same file and fingerprint | |
| Approved by, date | |

   The command is step 3 of window 1 with a new output file and
   `-v CleanupMode=COMMIT_21_PAYMENT_ROWS_ON_AGB2B_COPY ApprovedFingerprint=<approved fingerprint>`.
   Expect `COMMITTED: 21 rows deleted` with 0 and 0 rows. If the connection is lost, run the assessment to see whether it
   committed before doing anything else.

7. Run the assessment again. Queries 3 to 5, 7 to 10 and 13 must equal the output from before. Then restart the APIs as above, and
   check that balances are right and the old transaction list is empty.

## 6. Rollback after a commit

Before the commit, any failed check rolls everything back and nothing needs to be restored.

After it, never restore over `AGB2B_COPY`; that would undo later capacity changes. Use `AGB2B_COPY_PAYMENT_RESTORE`
from window 2, or restore the file again the same way. Stop the APIs, then run
[payment_cleanup_restore.sql](payment_cleanup_restore.sql). It puts back only the 21 rows, with their original ids, and rolls back by default:

```bat
sqlcmd -S AFRANET-1HD5S7I -d AGB2B_COPY -E -I -b -W -s "|" -v RestoreMode=REHEARSAL -i "%TEMP%\payment_restore.sql"
```

The printed fingerprint must be the approved one. To keep the result, use
`RestoreMode=COMMIT_21_PAYMENT_ROWS_BACK_TO_AGB2B_COPY`. Then restart the APIs.

The backup and the restored database are full copies with personal data and old gateway tokens. Restrict access, and
agree when both are removed.

## 7. Choosing the database

- `AGB2B_COPY`: every full refresh rebuilds it from `AGB2B` and then clears the old rows itself
  (`deployment/DATABASE_REFRESH.md`, "Legacy payment history"). These one-time scripts are only for the
  database that was assessed. After a refresh they are not needed, and they stop because the rows differ.
- `AGB2B`: production. It needs its own approval, and the assessment must come from that database.

## 8. Needed from the owner

1. Confirmation that the one successful, settled payment is a test, and that no accounting or legal rule requires keeping it.
2. Approval of the rehearsal output and its fingerprint.
3. After the backup checks, approval to commit the deletion of these 21 rows on `AGB2B_COPY`.
4. Who may keep the backup, and for how long.
