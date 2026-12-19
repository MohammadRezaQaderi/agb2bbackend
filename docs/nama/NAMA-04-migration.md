# NAMA-04 — Commercial cutover and legacy capacity migration

Builds on NAMA-02 (`docs/nama/NAMA-02-api.md`) and NAMA-03
(`docs/nama/NAMA-03-attempts.md`). Owner decisions in force:

- `AGB2B` is the authoritative legacy production database and is only ever read.
- `AGB2B_COPY` is the destination (`AGB2B_REHEARSAL_COPY` is also accepted for a rehearsal).
- Legacy production has AG and SCL only; PSY never reached production.
- Every earlier payment was a test. Dev/test PSY grants are not commercial rights.
- NAMA is the only future product; no price is set yet.
- Migrated accounts get no signup grant; activated students become `legacy_migrated` assignments limited to their historical AG/SCL access.
- Unused legacy capacity becomes ordinary NAMA (NAMA-05B revision): `max(remaining AG, remaining SCL)` units per account.
- Historical reports are never regenerated or moved.

Nothing in this phase was run against a real database.

## 1. NAMA as the only product

| | `AG_NAMA_ENABLED` off (today) | `AG_NAMA_ENABLED` on (after cutover) |
|---|---|---|
| Buy AG / SCL / PSY | unchanged | refused (`ProductUnavailableError`) |
| Buy NAMA | refused | only when a price is configured |
| Pay / finalize an old AG/SCL/PSY order | unchanged | refused (`OrderConflictError`), so no balance is created |
| Replay of an already **paid** order | idempotent, no new capacity | idempotent, no new capacity |
| Admin NAMA charge / signup grant | `disabled` | works without a price |

### Pricing contract

```
AG_NAMA_UNIT_PRICE_TOMAN=<positive integer, at most 2,000,000,000>
```

- Unset, empty, zero, negative, a decimal or anything else means **no price**. Checkout then stays closed and the cart answers `ProductUnavailableError`. A zero or placeholder price can't open it.
- The cart accepts exactly one line `{"category": "NAMA", "product_id": "NAMA", "quantity": n}`, `1 ≤ n ≤ 1000` (`config.NAMA_MAX_PURCHASE_QUANTITY`).
- The order's price schedule version is `nama-unit-<price>`, so orders made under different prices stay distinguishable.
- A paid NAMA order credits the account's ordinary `NAMA` capacity row exactly once and writes one ledger row. Mellat verification, idempotency keys and replay handling are unchanged.
- Only INS, OCON and SCH can buy; the existing purchaser role check applies.
- Schema: migration `2027_02_01_allow_nama_purchase_items` adds `'NAMA'` to `ck_purchase_order_item_category`. The purchase audit triggers are left alone.

## 2. Test payments

The purchase tables have audit triggers: items are immutable and orders can't be deleted. Deleting test payments would mean disabling audit triggers, so **nothing is deleted**. The destination's test-derived state is neutralised instead, and the real state is rebuilt from `AGB2B`:

1. **Balances are rebuilt, not subtracted.** Every non-NAMA balance on the destination (`AG`, `SCL`, any `PSY_*`) is set to 0, with one negative ledger row recording the old value. The real unused AG/SCL rights become restricted credits read from `AGB2B`. Whether a destination balance came from a test payment, a synthetic PSY grant or a real legacy purchase doesn't matter, because none of it is kept as a product balance.
2. **Open orders are closed.** `draft`/`pending` orders become `cancelled` and `created`/`initialized` payment attempts become `cancelled`, through the normal status columns. Paid orders and verifications stay as audit history.
3. **Callbacks can't recreate capacity.**
   - A callback for a cancelled order or attempt is refused by the existing state checks.
   - After cutover, finalizing any order with a non-NAMA line is refused.
   - A replay of an already paid order returns the original result and allocates nothing.
4. **Blocked if not separable.** If `AGB2B` itself has purchase rows (`source_has_payments`), the plan stops. The owner said production never had real payments, so any row there means the assumption is wrong.

## 3. Where this fits in the rebuild

The existing workflow stays the only way to build the destination:

```
AGB2B backup ──restore──▶ helper.db.rebuild_database --final-copy ──▶ AGB2B_COPY
                                          │
                     helper/db/nama_migration.py (NAMA-02/03/04 schema)
                                          │
                     helper.db.nama_conversion  --preflight / --apply / --verify
```

- `AGB2B_COPY` was built on 2026-12-09 from a production backup. Preflight compares it with the live `AGB2B`.
  - Students or owners that differ, students added since the copy, and quiz states that moved all stop the plan.
  - If that happens, the destination needs refreshing with `--final-copy` from a fresh backup. **That refresh replaces `AGB2B_COPY` and needs the owner's explicit authorization**; the conversion never does it.
- The conversion reuses the rebuild's reviewed duplicate capacity groups (`EXPECTED_PACKAGE_GROUPS`) and its account reconciliation archive. An `AGB2B` account merged into another keeps its rights on the keeper.

## 4. Conversion rules

**Unused account capacity.** For each INS, SCH and OCON account, with `ag` and `scl` being the **remaining** (`allowed`) AG and SCL balances in `AGB2B`:

```
NAMA units = max(ag, scl)      # added to the account's one NAMA balance
```

| AGB2B remaining | NAMA units |
|---|---|
| AG 3, SCL 5 | 5 |
| AG 4, SCL 4 | 4 |
| AG 7, SCL 0 | 7 |
| AG 0, SCL 2 | 2 |
| AG 0, SCL 0 (used 9) | 0 |

- **One balance.** The units are credited to the account's ordinary `NAMA` capacity row through one system request per account (action `legacy_conversion`, key `legacy-conversion`) with one ledger row. They carry no policy: every later allocation uses the account policy current at that moment. The owner accepted that unused AG/SCL capacity is upgraded to the full NAMA product this way.
  - No PSY rights are imported and no signup gift is added.
  - The earlier restricted-credit split (AG+SCL / AG-only / SCL-only lots) is withdrawn; `nama_legacy_credit` no longer exists.
- **History preserved.** Used counts and the old ledger stay as history. No grant, debit or signup gift is invented.

**Students.** A student has a package (AG or SCL) when `AGB2B` shows either:

- `access[P].permission == 1` (activated), or
- quiz rows for P (they took it).

If they have quiz rows, the one attempt is counted as used.

| Evidence | Result |
|---|---|
| AG only | `legacy_migrated` assignment with AG only |
| SCL only | `legacy_migrated` assignment with SCL only |
| both | `legacy_migrated` assignment with AG and SCL |
| neither | no assignment |
| report flag on, never activated, no quiz | no assignment; listed as `report_only_without_activation` (not blocking) |

Each assignment is created through the NAMA-02 `legacy_migrated` path, so:

- there's no inventory debit and no future-PSY rule;
- the start/report flags are restored from `AGB2B`;
- PSY flags on the destination are cleared;
- quiz rows are adopted as attempt 1 through the NAMA-03 adoption step. A completed attempt can't be retaken and an unfinished one resumes; quota is never counted twice;
- the education fields must already be `first` / `NULL` (the rebuild sets them), or the plan stops.

**Issues that stop the plan** (shown in preflight as counts only):

- **Source capacity:**
  - `duplicate_source_capacity` (unless reviewed)
  - `negative_source_capacity`
  - `unexpected_source_psy_capacity`
  - `capacity_on_ineligible_role`
- **Source students and payments:**
  - `invalid_source_access_json`
  - `unexpected_source_psy_assessment`
  - `unexpected_source_psy_access`
  - `source_has_payments`
- **Mismatch between source and destination:**
  - `source_account_missing_in_destination`
  - `student_missing_in_destination`
  - `student_owner_not_eligible`
  - `student_owner_differs`
  - `education_policy_differs`
  - `quiz_state_differs`
  - `destination_only_student_with_access`
- **Destination state:**
  - `negative_destination_capacity`
  - `nama_state_present` (any NAMA assignment, attempt, ordinary balance or ledger row already there)

## 5. Safety

- **Source:**
  - opened only through `ReadOnlySource`, which runs one `SELECT`/`WITH` statement at a time and refuses any write keyword;
  - its connection is always rolled back;
  - its fingerprint (SHA-256 of everything read) is taken before and after apply. Any change rolls the apply back.
- **Identity:**
  - the destination must be `AGB2B_COPY` or `AGB2B_REHEARSAL_COPY`;
  - source ≠ destination, and the destination is never `AGB2B`;
  - `AG_DB_DATABASE` must name the destination;
  - `DB_NAME()` and `SERVERPROPERTY('ServerName')` are checked on both connections against `--expected-server`.
- **Schema:** every NAMA table must exist and every NAMA migration must be recorded in `schema_migrations`.
- **Running processes:** the tool refuses to run with `AG_NAMA_ENABLED` on or Mellat enabled.
- **Stale plan:**
  - preflight writes a private plan file (outside the repository, with real IDs) that includes `plan_sha256`;
  - apply rebuilds the plan and refuses if the hash differs;
  - apply also needs `--confirm-verified-backup`.
- **One transaction:** apply runs as one SERIALIZABLE transaction and writes the `nama_conversion_run` singleton row (`run_key` = plan hash). A failure anywhere leaves nothing written.
- **Rerun:**
  - the same plan returns `ALREADY_APPLIED` and writes nothing;
  - a different plan on a converted database is refused.
- **Recovery:** after a committed apply that fails verification, restore the COPY_ONLY backup taken just before apply, fix the cause, and run preflight again. There is no partial undo.

## 6. Verification

`--verify` re-reads `AGB2B` and checks the destination. It marks the run `verified` only when there are no problems:

- **Per account:**
  - the account's NAMA balance holds exactly `max(ag, scl)` units (`granted = remaining`, nothing allocated yet);
  - no NAMA balance on an account without source rights (e.g. a signup gift);
  - every `nama_request` is a `legacy_conversion`.
- **Balances and ledger:**
  - exactly one NAMA ledger row per converted account, summing to the converted total;
  - no old product balance is left above 0, and nothing is negative.
- **Students:**
  - each entitled student has exactly one `legacy_migrated` assignment with the right AG/SCL entitlements;
  - attempts and flags match the source;
  - no PSY entitlements and no PSY access are left;
  - no unexpected assignments.
- **Other:**
  - no open test orders;
  - the stored summary matches;
  - the source fingerprint is unchanged since apply.

## 7. Readiness gate and cutover

With `AG_NAMA_ENABLED=1`, the API (startup) and the scheduler (init) both refuse to start unless every NAMA table exists **and** `nama_conversion_run.state = 'verified'`. Every NAMA action also returns `not_converted` until then. Schema alone is not enough.

Cutover order:

1. Stop the API and the scheduler.
2. Wait for the report queue to drain.
   - Jobs still queued without an attempt identity are treated as attempt 1 (NAMA-03), so they stay valid.
3. Take a COPY_ONLY backup of `AGB2B_COPY`.
4. Run preflight, apply and verify (section 8) until the result is `NAMA_CONVERSION_VERIFIED`.
5. Deploy this backend and the NAMA-05 frontends together, then set `AG_NAMA_ENABLED=1` for **every** API and scheduler process at once.
   - With the flag on, old product purchases, legacy order finalization and the legacy per-package consumption paths are closed, so the old and new consumption paths never both run.
6. Leave `AG_NAMA_UNIT_PRICE_TOMAN` unset until a price is decided. Admin charges and signup grants work without it.
7. Start the scheduler, then the API. Spot-check historical AG/SCL downloads, which keep their paths.

## 8. Windows operator commands (not run)

> **NAMA-09.0:** the whole chain below (fresh `AGB2B` backup → restore → final-copy migrations → `nama_migration` → conversion preflight/apply/verify → Reports → completion gates) now runs from one entrypoint, `deployment\refresh-and-migrate.ps1 -Mode Refresh`. See `deployment/DATABASE_REFRESH.md`. The individual commands remain for diagnosis only.

Run from `D:\WebSites\TestProjects\agb2bbackend` with the scheduler and API stopped. The plan file holds real IDs, so keep it in a private folder outside the repository and the web roots.

```bat
set AG_NAMA_ENABLED=0
set AG_MELLAT_ENABLED=false
set AG_DB_DATABASE=AGB2B_COPY
python helper\db\nama_migration.py
python -m helper.db.nama_conversion --preflight --source-database AGB2B --target-database AGB2B_COPY --expected-server "%AG_DB_SERVER%" --plan-file C:\migration-private\nama-conversion-plan.json
```

Preflight exits 0 when the plan is clean and 3 when something blocks; the printed report has counts only. After a COPY_ONLY backup:

```bat
sqlcmd -S "%AG_DB_SERVER%" -Q "BACKUP DATABASE [AGB2B_COPY] TO DISK = N'C:\migration-private\AGB2B_COPY_before_nama.bak' WITH COPY_ONLY, CHECKSUM"
python -m helper.db.nama_conversion --apply --confirm-verified-backup --source-database AGB2B --target-database AGB2B_COPY --expected-server "%AG_DB_SERVER%" --plan-file C:\migration-private\nama-conversion-plan.json
python -m helper.db.nama_conversion --verify --source-database AGB2B --target-database AGB2B_COPY --expected-server "%AG_DB_SERVER%" --plan-file C:\migration-private\nama-conversion-plan.json
```

Expected results: `APPLIED` (or `ALREADY_APPLIED`), then `NAMA_CONVERSION_VERIFIED`. `VERIFY_FAILED` (exit 2) lists problem codes with counts. In that case, restore the backup and investigate.

## 9. SQL Server physical acceptance (still required)

SQLite tests show the rules, not SQL Server behaviour. On an isolated SQL Server rehearsal copy (`AGB2B_REHEARSAL_COPY`, restored from a backup):

1. Run the NAMA-02 and NAMA-03 plans (`NAMA-02-api.md`, `NAMA-03-attempts.md`).
2. Apply `nama_migration.py` and confirm the new check constraint accepts `NAMA` and the purchase triggers still fire.
3. Run preflight twice and confirm the same `plan_sha256` and no writes (row counts unchanged).
4. Apply, kill the process mid-transaction, and confirm no `nama_conversion_run` row and no partial balances.
5. Apply and verify, then apply again and confirm `ALREADY_APPLIED`.
6. Change one source row in a scratch source copy and confirm apply refuses the stale plan.
7. Point `--target-database` at the source and confirm refusal.
8. Start the API with the flag on before verification (it refuses), then after (it starts).
9. Replay a recorded Mellat callback for a cancelled test order and confirm no capacity change.

## 10. Known limits

- **Dashboards and attempt lists:** the management dashboard and report lists show attempt 1 rows only. Later attempts appear through the NAMA-03 history API.
- **Rebuild check:** after `2027_02_01_allow_nama_purchase_items`, the rebuild's purchase-constraint comparison will report the extra `'NAMA'` value; that difference is expected.
- **Report-only students:** students with only a report flag and no activation or quiz get no assignment. They are listed for the owner, and their historical PDFs remain downloadable through the existing authorization.
- **Not run on real data:** none of this was run against `AGB2B` or `AGB2B_COPY`.
