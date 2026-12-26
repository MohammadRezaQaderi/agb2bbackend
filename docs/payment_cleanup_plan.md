# Cleaning up old payment records without changing capacity

**Status: proposal. Nothing has been run and no delete script exists.** The owner still has to name the
target database and approve the exact scope. All findings below come from the source code; no
database was inspected.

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

Run [payment_cleanup_assessment.sql](payment_cleanup_assessment.sql) on the chosen database and keep the
output. It returns only counts and totals. Check the database name in query 0 first.

```bat
sqlcmd -S <server> -d <confirmed database> -E -b -i docs\payment_cleanup_assessment.sql -o payment_before.txt
```

Queries 0, 11 and 12 use SQL Server catalogs and have not been run. The others were tested on SQLite.

**Stop** when query 2 shows successful payments or bank references the owner can't explain, when query 11
shows a foreign key on `payment` or `payment_log`, or when query 12 shows a trigger or a view using them.

## 5. What the delete script will do, once approved

It will be written for one named database, from the reviewed output, and will:

1. refuse to run unless `DB_NAME()` is exactly the approved name;
2. require the approved row count and last `id` of each table, and stop if they differ;
3. open one transaction with `XACT_ABORT ON`, and copy `capacity`, `capacity_package`, `capacity_logs`,
   `capacity_allocation`, `student_package_access` and all `nama_*` tables to temporary tables, under a lock that keeps them from changing;
4. delete from `payment` and `payment_log` only the rows up to the approved `id`, with no `TRUNCATE` and no identity reset;
5. compare every copied table **row by row in both directions** (`EXCEPT`), not only the totals, which could hide two opposite changes;
6. check that the deleted counts equal the approved counts;
7. roll back by default. It commits only with an explicit switch, after a rehearsal that rolled back.

Run it with the APIs of that database stopped, so that the capacity comparison is meaningful.
Afterwards run the assessment again: queries 7 to 10 must be identical, and queries 3 to 5 as well.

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

1. The target database.
2. Option A or B.
3. The output of the assessment, and confirmation that query 2 shows no real payments.
4. Whether accounting or legal rules require keeping any of these records.
5. Who may keep the backup, and for how long.
