# AGB2B_COPY — Capacity reconciliation decision record (source-only)

**Status: BLOCKED FOR DATA CORRECTION AND PAYMENT MIGRATION. No database changes authorized.**

Scope: `AGB2B_COPY` only. This record was prepared from three read-only SSMS outputs dated **2026-12-04** and inspection of backend source on `codex/sqlserver-readonly-preflight` at `11ccb7a2be737e63a2dfa642fe028655c39ddfbf`.

Neither this document nor its companion SELECT-only preview grants permission to execute repairs, migrations, deployment, or bank payments. Do not copy a repair from COPY to production; production needs its **own** approved preflight.

## 1. Verified evidence (aggregate only)

| Condition | Observed |
|---|---|
| Target database | `AGB2B_COPY` |
| `capacity_package` | 30,888 rows |
| `capacity_logs` | 126 rows |
| Duplicate natural keys `(user_id, package_name)` | 4 groups, containing 12 rows and 8 excess rows |
| Duplicate AG groups | 2 groups: 2 and 4 rows; all six rows have zero `allowed`, `used`, and `total_allowed` |
| Duplicate SCL groups | 2 groups: 2 and 4 rows; each row has positive `allowed`; group totals `(allowed,used,total_allowed)` = (2,0,2) and (4,0,4) |
| Distinct non-null `capacity_id` within duplicate groups | Every duplicate package row has a different parent `capacity_id` |
| `capacity_logs` directly linked to duplicate `capacity_package_id` rows | 0 |
| Counter mismatches | 16 rows, none in a duplicate group |
| PSY mismatches | 14 rows, all with `total_allowed = 0` and positive remaining capacity; one also has positive consumption |
| AG mismatch | 1 row: `total_allowed > allowed + used` |
| SCL mismatch | 1 row: `total_allowed < allowed + used` |
| Null legacy capacity keys / checked orphans | 0 |
| Purchase/payment foundation tables | Absent |
| Required filtered unique capacity index | Absent |

**Interpretation:** the first purchase-order migration will throw on the four duplicate groups *before* creating the unique index. Counter mismatches are a separate correctness gate; they are not automatically repaired by the migration. Lack of a declared FK or capacity log is **not** proof that a package row or its parent may be deleted.

## 2. Source-code implications

- `helper/db/sqlalchemy/queries/students.py`: `get_capacity_package` and `consume_capacity_package` select by purchaser user and package name with `.limit(1)` and **no ordering**. With duplicates, which entitlement row is consumed is not deterministic.
- `helper/db/sqlalchemy/queries/dashboard.py`: `list_capacity_packages_for_user` returns separate rows for the same package name. Role-specific `get_capacity` responses build a dictionary by package name, allowing later rows to overwrite earlier values.
- `helper/db/sqlalchemy/queries/students.py`: `create_capacity_with_packages` constructs a parent `capacity` row and multiple child package rows at account creation. Different `capacity_id` values inside each duplicate group may indicate repeated provisioning; that hypothesis is **not yet proven**.
- `services/purchase_orders.py`: successful payment increments both `allowed` and `total_allowed`; the normal student-access consumption path decrements `allowed` and increments `used`. They preserve the difference `total_allowed - (allowed + used)` and therefore do **not** repair historical mismatches.
- The proposed foundation migration creates a filtered unique index on `(user_id, package_name)`; future allocation assumes exactly one row. Do not weaken the index or change its natural key merely to make the migration pass without reviewing the entitlement model.

## 3. Decision gates — duplicates

**Do not pick a keeper ID or total entitlement from aggregate counts alone.** A DBA/owner must inspect, in a restricted environment, the complete records for each of the four groups: package row IDs, parent `capacity_id`, parent ownership, timestamps, `allowed/used/total_allowed`, sibling packages under each parent, payment/provisioning evidence, and references not enforced by an FK. Do **not** send identifying row-level data or payment records to chat.

| Group type | Provisional action | Approval required |
|---|---|---|
| AG groups (2 + 4 rows, all counters zero) | Candidate for retaining one canonical package row per natural key, but only after verifying parent/sibling dependencies and provisioning history | Explicit owner/DBA approval before any consolidation |
| SCL group (2 rows; 2 allowed) | Determine if two grants are legitimate or repeated bootstrap grants. A sum of 2 must **not** automatically become the entitlement | Source-of-entitlement decision |
| SCL group (4 rows; 4 allowed) | Same decision; never assume four independent purchased rights or four errors | Source-of-entitlement decision |

For a **validated legitimate entitlement** consolidation, the future transaction should conserve the authorized totals of `allowed`, `used`, and `total_allowed` at the user/package level, and must preserve audit evidence. If repeated grants were *not* legitimate, document the authorized correction instead of treating the sum as spendable. Preserve parent `capacity` rows when sibling packages still reference them.

Canonical-row selection, mapping of old-to-canonical IDs, audit retention, rollback/restore strategy, and the behavior of historical reads must be approved before drafting executable DML. Do not use blanket DELETE, MERGE, or `ROW_NUMBER() > 1` deletion.

## 4. Decision gates — 16 counter mismatches

Inspect each anomaly privately alongside relevant `capacity_logs`, purchase/payment/provisioning evidence, account access grants, and any application/admin changes. Classify each as `confirmed-accounting-backfill`, `confirmed-entitlement-correction`, or `unresolved`. Aggregates are insufficient for row-level decisions.

- **14 PSY**: `total_allowed=0` despite remaining entitlement. Do not blindly set `total_allowed=allowed+used` unless the entitlement source and conservation invariant are confirmed.
- **1 AG**: total is above `allowed+used`. Determine whether history is missing, a grant was canceled, or a counter is stale.
- **1 SCL**: total is below `allowed+used`. Determine whether a manual grant, bootstrap, or historical adjustment occurred.

No automatic edits to `used` or `allowed` are permitted by this plan. A counter fix must not create spendable entitlement or remove consumed entitlement without a documented business decision.

## 5. Safe execution plan — future, not authorized

1. **Freeze:** Agree a maintenance boundary that prevents writes to entitlement rows in `AGB2B_COPY`, and record which application/API processes can write them.
2. **Evidence:** Preserve database backup/snapshot and a restricted row-level reconciliation manifest (old ID, proposed keeper ID, parent, authorized balances, reason, reviewer) outside Git/chat.
3. **Provenance:** Review the four duplicate groups and sixteen anomalies; mark unresolved ones as blockers.
4. **Approve:** Owner and DBA sign off the exact affected rows, expected totals, source of rights, historical audit policy, rollback strategy, and a transactionally safe correction script.
5. **Rehearse:** On a separately approved disposable copy, test the correction, rollback, and full restore process. Verify that corrected entitlements and existing student-access semantics are preserved.
6. **Apply to COPY only if separately approved:** transactional, narrowly scoped correction with before-image evidence, expected-row-count assertions, and abort-on-drift. No broad updates.
7. **Re-run both read-only preflights:** require 0 duplicate natural keys; investigate all counter mismatches (target 0 unless a documented, formally accepted exception). Verify index/filter and table-name gates.
8. **Separate migration approval:** review and execute `2026_12_02_purchase_orders.sql` *then* `2026_12_03_mellat_payment_references.sql` only after a distinct approval, pre-migration backup, SQL Server rehearsal, and new no-drift assertions.
9. **Integration validation:** run SQL Server concurrency / exactly-once allocation tests using approved synthetic orders; reconcile uncertain Mellat outcomes and define retry/chargeback policies before enabling any payment flags.
10. **Production remains separate:** do not migrate or enable payment in the live database based on COPY results.

## 6. Additional blockers to carry forward

- Foundation migration treats an unfiltered capacity index as acceptable and does not reject disabled/hypothetical indexes. Require the exact enabled unique filtered index or approve a source-only correction to the migration.
- Foundation migration creates target tables unconditionally. Any pre-existing target object is a blocking conflict.
- Mellat reference migration throws on a pre-existing named verification index even if its definition matches. Check column type compatibility.
- Neither migration nor production settings has been executed or altered. Maintain `AG_MELLAT_ENABLED=false` and `REACT_APP_MELLAT_CHECKOUT_ENABLED=false`.
- TEST bank amount binding, late/negative callbacks, pending-attempt reconciliation, SQL Server locks, and refund/reversal policies still require independent acceptance.

## 7. Immediate deliverables

- This source-only decision record.
- `AGB2B_COPY_capacity_reconciliation_preview.sql`: executed READ-ONLY; results are recorded in section 8.
- `AGB2B_COPY_capacity_rowlevel_review.sql`: DBA-only READ-ONLY follow-up. It displays internal numeric IDs and timestamps for local traceability, so its raw output must stay inside the DBA environment. It checks full sibling package sets, row-level anomaly/log associations, declared FKs, database modules, and triggers.
- **No executable correction SQL yet**. A row-specific corrective script cannot be justified from the aggregate-only outputs and must await approved restricted evidence and decisions.

## 8. Follow-up preview results received from AGB2B_COPY (2026-12-04 16:08 +03:30)

The optional preview was run and its output was attached. It corroborates and sharpens the initial preflight:

- Parent lineage across all 30,888 package rows: **0** rows without a parent ID, **0** missing parent rows, and **0** parent-owner mismatches.
- For all four duplicate groups, every duplicate package row has its **own distinct parent capacity ID**. Every such parent has other child package rows (`child_rows_whose_parent_has_other_packages` equals the duplicate row count). Therefore, deleting a parent capacity row would damage sibling package records. **Do not delete parent rows.**
- The duplicate package rows have **zero direct capacity-log references**. This reduces one known dependency risk but does not prove that the grants are invalid or that no other application-level history exists.
- The two AG groups have 2 and 4 rows respectively; all six package rows have zero counters. Each is a candidate for canonical-row consolidation only after confirming the corresponding parent/sibling package sets and provisioning provenance.
- The SCL groups have aggregate balances (2,0,2) and (4,0,4). The preview confirms these are real positive remaining entitlements, not empty duplicates. Do not delete rows or arbitrarily choose one of the balances.
- The 16 counter anomalies are confirmed as: AG 1 (has capacity-log evidence; total above allowed + used), PSY 14 (no capacity-log evidence; all total=0 while allowed/used is positive), SCL 1 (no capacity-log evidence; total below allowed + used). The log count is evidence to inspect, not proof of a correct or incorrect entitlement.
- These new results do not establish which SCL grants are legitimate, explain the PSY totals, or authorize any row-level correction.

**Updated immediate next step:** DBA-only row-level review inside SSMS, not a data change. Inspect the exact duplicate package rows together with all sibling package rows under their parent capacity IDs, then privately inspect the affected AG/PSY/SCL counter rows and associated logs. Keep identifiers inside the DBA environment. Send back only a redacted decision summary (for each duplicate group: whether sibling package sets indicate repeated provisioning; for each anomaly family: provenance classification and approved target invariant). No customer IDs, phone numbers, package row IDs, payment references, or raw logs need to be shared in chat.



## 9. Row-level DBA review results received (2026-12-04 16:21 +03:30)

The follow-up SELECT-only script was run in `AGB2B_COPY`. Raw row identifiers are intentionally omitted from this repository record.

### Duplicate-group lineage

- The four duplicate natural-key groups resolve to **two accounts**: one has two AG rows and two SCL rows; the other has four AG rows and four SCL rows.
- Every duplicate row has its own parent capacity record. For each account, one parent has 16 package children (AG + SCL + 14 zero-capacity PSY package rows); the remaining parent(s) have two children each (AG + SCL).
- All AG duplicate rows have zero `allowed`, `used`, and `total_allowed`.
- Every SCL duplicate row has `allowed=1`, `used=0`, `total_allowed=1`. Thus the SCL aggregate is 2 for the first account and 4 for the second; these are actual positive entitlements in the current data, not zero-value duplicates.
- The duplicate package rows have no direct capacity-log rows. The only declared FK among the inspected legacy capacity objects is `capacity_package.capacity_id -> capacity.capacity_id`; no declared FK points to `capacity_package`. No triggers were found on the three capacity tables, and the metadata search found no database module definitions mentioning the capacity table names. These are database-level findings only; application code and external jobs remain relevant.
- **Preserve every parent capacity row.** The 16-child parents carry the PSY/SCL siblings, and the 2-child parents carry SCL siblings. Removing a parent would violate the declared child FK or destroy sibling capacity data.

### Application-code review

- `create_capacity_with_packages` always inserts a new `capacity` parent and one child row per requested package. `create_signup_account` calls it with `initial_allowed_packages={"AG", "SCL"}`, so each such initialization grants one AG and one SCL unit; PSY package rows start at zero.
- This makes the observed repeated AG/SCL parent bundles **consistent with repeated capacity initialization**, but it does not prove whether the extra SCL grants were authorized or accidental. No purchase/provisioning evidence was present in the inspected database output to establish provenance.
- Legacy reads and consumption select a row by `(user_id, package_name)` with `.limit(1)` and no deterministic ordering. The admin add-capacity path uses the same natural-key lookup; dashboards enumerate duplicate rows and some responses collapse them into a package-name dictionary. Consequently, duplicate selection and displayed values are not deterministic.
- The admin add-capacity path separately selects a parent `capacity` row and a package row. With multiple parents, a capacity log can therefore carry a parent ID that is not the selected package row's actual parent. This should be corrected in source independently of data cleanup.
- The new purchase allocation ledger will FK to a specific `capacity_package_id`. Therefore the eventual canonical row must be chosen before payment allocation is enabled, and the cleanup must retain a stable canonical row ID.

### Counter-anomaly detail

The 16 mismatches are separate from the duplicate groups:

- 14 PSY rows have positive `allowed` (50 except one with 49 and one `used`) while `total_allowed=0`; no matching capacity-log rows were returned.
- One AG row has `allowed=50`, `used=1`, `total_allowed=1012`; one related log exists and records a historical grant change. That log does not explain the full current difference.
- One SCL row has `allowed=50`, `used=1`, `total_allowed=11`; no matching capacity-log row was returned.

Do not derive new totals automatically. The 14 PSY rows may have been populated by a legacy/manual path that did not maintain `total_allowed`; the evidence does not establish that. The AG and SCL anomalies also require provenance review.

### Updated repair decision

1. **AG duplicate rows:** candidate to retain one zero-balance AG row per account and remove only the extra AG child rows, while preserving all parent rows and all sibling package rows. This has no observed capacity-log reference or declared FK dependency, but still requires explicit approval and a final row-count/before-image guarded script.
2. **SCL duplicate rows (historical hold):** at the time of this initial analysis, the owner decision was pending. This hold is superseded by the explicit owner confirmation in section 10: one SCL entitlement is granted per account at signup, so only one initial SCL row is to remain.
3. **16 counter mismatches:** keep all unchanged until entitlement/provisioning evidence determines the authorized balance invariant for each affected account/package.
4. **Source hardening:** before migration, change legacy reads/consumption/admin updates to require a single canonical row (or explicitly aggregate by a documented rule), and make admin capacity logs use the selected package row's actual `capacity_id`. The unique index is not merely a migration convenience; the current code already assumes uniqueness.

**Current status:** lineage review complete; no DML or migration authorized. The only proposed low-risk data action is AG zero-row deduplication, pending owner approval. SCL entitlement semantics and all 16 counter anomalies remain unresolved.


**Status after row-level review:** parent lineage is understood and no broken FK was found, but duplicate natural keys remain. AG zero-balance deduplication is a candidate only; SCL and counter anomalies require owner decisions. Migration remains BLOCKED. No data correction is approved.


## 10. Owner-confirmed signup entitlement rule (2026-12-04)

The owner confirmed the business rule:

- Each account receives exactly **one AG** and **one SCL** entitlement at registration.
- PSY packages start at zero.
- Later purchased quantities are separate grants and must be evidenced by the purchase/allocation ledger.

Therefore the repeated SCL rows for the two reviewed accounts are not four/two intended signup grants. The expected post-reconciliation state is exactly one AG row and one SCL row per account, each with `total_allowed=1, allowed=1, used=0`. **The supplied database snapshot conflicts with this rule for AG:** every AG duplicate row has `total_allowed=0, allowed=0, used=0`, while SCL rows have the expected one unused unit.

### Approved reconciliation rule; execution not approved

For the two reviewed accounts only, the intended canonical rows are the AG and SCL rows attached to the sole parent containing all 14 PSY package rows (16 children total). Preserve every `capacity` parent row and every PSY sibling row. However, the current AG balances do not satisfy the owner-confirmed one-unit rule. **Do not delete or update any AG/SCL row until the owner decides whether to backfill one AG unit for these existing accounts.** Do not modify the separate 16 counter anomalies for user 50.

A guarded SQL Server script has been added at `helper/db/preflight/AGB2B_COPY_CAPACITY_DEDUP_DRY_RUN.sql`. It:
- refuses to run unless the current database is exactly `AGB2B_COPY`;
- defaults to preview-only mode (`@Apply = 0`) and rolls the transaction back;
- validates the exact two reviewed user IDs, expected parent/child counts, canonical parent shape, AG/SCL balances, PSY zero balances, absence of log/allocation references, and absence of external foreign keys or table triggers;
- when explicitly switched to `@Apply = 1` with `@ExpectedServerName` set to the DBA-verified COPY SQL Server instance, is designed to delete only the eight identified extra AG/SCL child rows, capture their before-image, and validate one unused AG and one unused SCL row remain per account. Its entitlement guard now expects AG=1 and SCL=1; because the current snapshot has AG=0, it will stop before any deletion. It intentionally leaves a successful apply transaction open for the DBA to inspect and manually COMMIT or ROLLBACK in the same session.

**Current status:** business rule confirmed; data does not yet satisfy it for AG. The guarded script has not been run and will intentionally stop at the AG entitlement check against the supplied snapshot. No DML, migration, or deployment is authorized or performed. Resolve the existing-account AG entitlement discrepancy before preparing a final apply script.
