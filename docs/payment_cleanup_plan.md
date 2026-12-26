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

`tests/powershell/PaymentCleanup.Tests.ps1` runs it, and both scripts below, on a disposable SQL Server LocalDB in CI.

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
ids 1-6 in one transaction. **It rolls back unless the exact commit variable is given.** It stops, and undoes everything, when:

- the server is not `AFRANET-1HD5S7I`, the database is not `AGB2B_COPY`, or the login can't see all dependencies;
- a foreign key, trigger, view or procedure involves the two tables, or they are replicated or versioned;
- row counts, ids or results differ from section 0, or a purchase table is no longer empty;
- any row of a protected table differs after the deletion. Protected: `capacity`, `capacity_package`,
  `capacity_logs`, `student_package_access`, `stu.access`, the purchase and allocation tables, and the NAMA policy, request,
  assignment, entitlement and attempt tables. They are compared row by row, not by totals, and stay locked against changes until the end;
- a lock is not available within 15 seconds;
- on commit: no `COPY_ONLY` backup with `CHECKSUM` was made in the last 24 hours.

It disables no trigger and prints only table names and counts. Table locks last as long as the script runs.

### Steps

Mellat and `report-scheduler-*` stay off throughout. `<folder>` must be readable by the SQL Server service.

1. Get the reviewed files without changing the deployed version:

```bat
git fetch origin fix/mellat-payment-recovery
git show FETCH_HEAD:docs/payment_cleanup_agb2b_copy.sql > "%TEMP%\payment_cleanup.sql"
git show FETCH_HEAD:docs/payment_cleanup_restore.sql > "%TEMP%\payment_restore.sql"
```

2. Stop the APIs that use `AGB2B_COPY` (see `pm2 list` for all of them). Leave production running:

```bat
pm2 stop ag-test-api-primary-1
pm2 stop ags-test-student-api-primary-1
```

3. Rehearse. Expect `REHEARSAL: rolled back`, 15 and 6 rows, and `unchanged` for 15 protected entries:

```bat
sqlcmd -S AFRANET-1HD5S7I -d AGB2B_COPY -E -I -b -W -s "|" -v CleanupMode=REHEARSAL -i "%TEMP%\payment_cleanup.sql"
```

4. Back up and check the backup:

```bat
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -Q "BACKUP DATABASE [AGB2B_COPY] TO DISK = N'<folder>\AGB2B_COPY_before_payment_cleanup.bak' WITH COPY_ONLY, CHECKSUM"
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -Q "RESTORE VERIFYONLY FROM DISK = N'<folder>\AGB2B_COPY_before_payment_cleanup.bak' WITH CHECKSUM"
```

5. Restore it once under a separate name, as in section 6, to prove that it can be used.
6. **Only after the owner approves the commit:** run step 3 again with
   `CleanupMode=COMMIT_21_PAYMENT_ROWS_ON_AGB2B_COPY`. Expect `COMMITTED: 21 rows deleted` and 0 and 0 rows.
7. Run the assessment again. Queries 3 to 5, 7 to 10 and 13 must equal the first output.
8. Start the APIs again and check that balances are right and the old transaction list is empty:

```bat
pm2 start ag-test-api-primary-1
pm2 start ags-test-student-api-primary-1
```

## 6. Backup and rollback

- **Before commit:** any failed check rolls everything back. Nothing needs to be restored.
- **After commit:** never restore over `AGB2B_COPY`; that would undo later capacity changes. Restore the backup as
  `AGB2B_COPY_PAYMENT_RESTORE` and copy the 21 rows back.

Read the logical file names, then restore under the separate name. Don't add `REPLACE`:

```bat
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -W -Q "RESTORE FILELISTONLY FROM DISK = N'<folder>\AGB2B_COPY_before_payment_cleanup.bak'"
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -Q "RESTORE DATABASE [AGB2B_COPY_PAYMENT_RESTORE] FROM DISK = N'<folder>\AGB2B_COPY_before_payment_cleanup.bak' WITH CHECKSUM, MOVE N'<data name>' TO N'<folder>\payment_restore.mdf', MOVE N'<log name>' TO N'<folder>\payment_restore.ldf'"
```

[payment_cleanup_restore.sql](payment_cleanup_restore.sql) then puts the rows back with their original ids. It also rolls back by default:

```bat
sqlcmd -S AFRANET-1HD5S7I -d AGB2B_COPY -E -I -b -W -s "|" -v RestoreMode=REHEARSAL -i "%TEMP%\payment_restore.sql"
```

To keep the result, use `RestoreMode=COMMIT_21_PAYMENT_ROWS_BACK_TO_AGB2B_COPY`.

The backup and the restored database hold phone numbers and old gateway tokens. Restrict access, and agree when both are removed.

## 7. Choosing the database

- `AGB2B_COPY`: every refresh rebuilds it from `AGB2B`, so any old rows in `AGB2B` come back. Clean it after
  the last refresh before go-live.
- `AGB2B`: production. It needs its own approval, and the assessment must come from that database.

## 8. Needed from the owner

1. Confirmation that the one successful, settled payment is a test, and that no accounting or legal rule requires keeping it.
2. The rehearsal output.
3. Approval to commit the deletion of these 21 rows on `AGB2B_COPY`.
4. Who may keep the backup, and for how long.
