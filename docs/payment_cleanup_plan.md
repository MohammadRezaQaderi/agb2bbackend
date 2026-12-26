# Cleaning up old payment records without changing capacity

**Status: proposal for `AGB2B_COPY`. Nothing has been run or deleted.** The owner chose `AGB2B_COPY`
for the read-only assessment only. Deleting there needs a separate approval of the exact rows, and the
production database `AGB2B` is out of scope. The findings in sections 1 and 2 come from the source
code; section 4 lists what only the database can answer.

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

It has not been run on a SQL Server. The guard and queries 0, 11 and 12 are untested; the others were
tested on SQLite.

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

## 5. Draft of the deletion, for review only

It deliberately cannot run: the `<APPROVED_...>` values are not valid SQL until they are replaced from the
reviewed output, and it rolls back unless `@commit` is changed. It will:

1. refuse to run unless `DB_NAME()` is exactly `AGB2B_COPY`;
2. require the approved row count and last `id` of each table, and stop if they differ;
3. open one transaction with `XACT_ABORT ON`, and copy `capacity`, `capacity_package`, `capacity_logs`,
   `capacity_allocation`, `student_package_access` and all `nama_*` tables to temporary tables, under a lock that keeps them from changing;
4. delete from `payment` and `payment_log` only the rows up to the approved `id`, with no `TRUNCATE` and no identity reset;
5. compare every copied table **row by row in both directions** (`EXCEPT`), not only the totals, which could hide two opposite changes;
6. check that the deleted counts equal the approved counts;
7. roll back by default. It commits only with an explicit switch, after a rehearsal that rolled back.

```sql
-- DRAFT. NOT APPROVED. DO NOT RUN.
SET NOCOUNT ON;
SET XACT_ABORT ON;
DECLARE @commit BIT = 0;  -- rehearsal: always roll back
IF DB_NAME() <> N'AGB2B_COPY' THROW 51100, 'Wrong database.', 1;

BEGIN TRANSACTION;

-- Repeat for every protected table: capacity, capacity_package, capacity_logs, capacity_allocation,
-- student_package_access, nama_account_policy, nama_request, nama_assignment, nama_entitlement.
SELECT * INTO #before_capacity_package FROM dbo.capacity_package WITH (TABLOCK, HOLDLOCK);

IF (SELECT COUNT(*) FROM dbo.payment WITH (TABLOCKX, HOLDLOCK)) <> <APPROVED_PAYMENT_ROWS>
   OR (SELECT MAX(id) FROM dbo.payment) <> <APPROVED_PAYMENT_LAST_ID>
   OR (SELECT COUNT(*) FROM dbo.payment_log WITH (TABLOCKX, HOLDLOCK)) <> <APPROVED_PAYMENT_LOG_ROWS>
   OR (SELECT MAX(id) FROM dbo.payment_log) <> <APPROVED_PAYMENT_LOG_LAST_ID>
    THROW 51101, 'The rows differ from the approved assessment.', 1;

DELETE FROM dbo.payment WHERE id <= <APPROVED_PAYMENT_LAST_ID>;
IF @@ROWCOUNT <> <APPROVED_PAYMENT_ROWS> THROW 51102, 'Unexpected number of payment rows.', 1;
DELETE FROM dbo.payment_log WHERE id <= <APPROVED_PAYMENT_LOG_LAST_ID>;
IF @@ROWCOUNT <> <APPROVED_PAYMENT_LOG_ROWS> THROW 51103, 'Unexpected number of payment_log rows.', 1;

-- Repeat for every protected table.
IF EXISTS (SELECT * FROM #before_capacity_package EXCEPT SELECT * FROM dbo.capacity_package)
   OR EXISTS (SELECT * FROM dbo.capacity_package EXCEPT SELECT * FROM #before_capacity_package)
    THROW 51104, 'capacity_package changed.', 1;

IF @commit = 1 COMMIT TRANSACTION; ELSE ROLLBACK TRANSACTION;
```

If one of the two tables is empty, its statements are left out of the final script. The final script is
rehearsed on a disposable SQL Server database first.

Run it with the APIs of that database stopped, so that the capacity comparison is meaningful.
Afterwards run the assessment again: queries 3 to 5, 7 to 10 and 13 must be identical.

## 6. Backup and rollback

- **Before:** a `COPY_ONLY` backup with `CHECKSUM`, checked with `RESTORE VERIFYONLY` and restored once under another name.
- **Before commit:** any failed check rolls everything back.
- **After commit:** restore the backup **under another name** and insert the deleted rows back with their original
  `id`. Don't restore over the live database: that would also undo later capacity changes.
- The backup still holds phone numbers and old gateway tokens. Restrict access and agree when it is destroyed.

## 7. Choosing the database

- `AGB2B_COPY`: every refresh rebuilds it from `AGB2B`, so any old rows in `AGB2B` come back. Clean it after
  the last refresh before go-live.
- `AGB2B`: production. It needs its own approval, and the assessment must come from that database.

## 8. Needed from the owner

1. The output of the assessment on `AGB2B_COPY`, and confirmation that query 2 shows no real payments.
2. Option A or B, and approval of the exact row counts and last `id`s.
3. Approval to delete on `AGB2B_COPY`, given separately from the assessment.
4. Whether accounting or legal rules require keeping any of these records.
5. Who may keep the backup, and for how long.
