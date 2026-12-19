# NAMA-08: Coordinated release manifest

Status: **merged on 2026-12-20, not deployed.** Feature development is frozen. The four pull
requests were merged together, as one release, with merge commits after their heads, mergeability
and CI were verified (section 1a). No migration has been run and nothing has been deployed.

Commercial NAMA pricing remains **unconfigured**. Checkout stays closed until an administrator
publishes approved prices in the admin panel.

## 1. Repositories and pull requests

| Repository | Branch → base | Code HEAD | Integration base | Pull request |
|---|---|---|---|---|
| agb2bbackend | `feat/nama-core` → `develop` | `1ae1f7a59d56c4f4c45579d2f1fb840542e2dc43` (the manifest commit sits on top of it) | `develop` @ `5d614dbaea9d` (15 commits ahead, 0 behind) | https://github.com/MohammadRezaQaderi/agb2bbackend/pull/28 |
| AGUB2BFrontend (management) | `feat/nama-integration` → `develop` | `40273065a50d664a1deee95feb29c47403279db7` | `develop` @ `10ff484cdc06` (5 ahead, 0 behind) | https://github.com/mohadesehesmaeilzadeh/AGUB2BFrontend/pull/16 |
| AGSB2BFrontend (student) | `feat/nama-integration` → `develop` | `0f9246f811d531d9d38a69cbcf1375a799d81c6d` | `develop` @ `033bfc58d992` (3 ahead, 0 behind) | https://github.com/mohadesehesmaeilzadeh/AGSB2BFrontend/pull/9 |
| AGAdminFrontend (new) | `feat/nama-admin` → `main` (default branch) | `3028d52a51b02a51a20b151c06eb7939691a9319` | `main` @ `1c49925484` (3 ahead, 0 behind) | https://github.com/MohammadRezaQaderi/AGAdminFrontend/pull/1 |

Every branch is ahead of its base and none is behind, so all four merge without conflicts.
`develop` and `main` diverge in the three older repositories. Promoting `develop` to `main` is a
separate, later step.

## 1a. Merge result

Each merge was pinned to the accepted head (`--match-head-commit`). No base branch had moved, so
every merged tree is identical to its accepted feature tree. Feature branches are kept.

| Repository | Target | Merge commit | Merged head | Post-merge CI |
|---|---|---|---|---|
| agb2bbackend | `develop` | `922191ea4966b1bc3c8cba0cf6ff0c257036bd5b` | `afc5be10a9e4` | Run 50537318691: pytest, python and refresh-workflow-powershell pass |
| AGUB2BFrontend | `develop` | `d1867d586b2aec913c203a3fcb79b77449236976` | `40273065a50d` | No workflow in the repository |
| AGSB2BFrontend | `develop` | `1159a9b899f373148dbae63cbfa2d12f96391d5d` | `0f9246f811d5` | No workflow in the repository |
| AGAdminFrontend | `main` | `a98770461620d7e8ce77ccd8dcc8d7115381b5c9` | `3028d52a51b0` | Run 50537349677: lint, typecheck, test and build pass |

This record itself is a docs-only commit on backend `develop`, on top of `922191e`.

## 2. CI and local verification

| Repository | GitHub Actions | Local |
|---|---|---|
| agb2bbackend | `pytest`, `python` (`scripts/checks.py`) and `refresh-workflow-powershell`: all pass on the PR head (see section 2a) | 1082 passed, 5 skipped; `scripts/checks.py` passes from a clean checkout |
| AGUB2BFrontend | No workflow in the repository, so nothing runs | 50/50 tests, ESLint clean, production build compiles |
| AGSB2BFrontend | No workflow in the repository, so nothing runs | 32/32 tests, ESLint clean, production build compiles |
| AGAdminFrontend | `Lint, typecheck, test and build`: pass (on push and on the PR) | 24/24 tests, ESLint with no warnings, typecheck, build |

### 2a. Backend CI fix

The `python` job had been failing on `develop` since before NAMA: its test lint and
`ruff format --check tests` steps reported 3 errors and 2 unformatted files. NAMA added 33 more
errors and 7 more unformatted files. Commit `5510c88` fixes all of them. It sorts imports,
removes unused imports, marks shared fixtures `# noqa: F811` (the existing convention) and formats
the tests. No test logic changed.

That exposed one more pre-existing failure: `test_ag_report2_branch_identity.py` reads the
private `report_templates/ag/Report2.docx`, which isn't in Git. Commit `1ae1f7a` adds the
repository's existing `private_docx` marker, which CI already deselects.

## 3. Staged migration steps (destination database only)

Run with `python helper\db\nama_migration.py` against the destination (`AGB2B_COPY`), never
against `AGB2B`. Every step is additive and safe to run again.

1. `2027_01_10_create_nama_tables`
2. `2027_01_10_seed_nama_default_policies`
3. `2027_01_20_create_nama_package_attempts`
4. `2027_01_20_widen_redis_log_kind`
5. `2027_02_01_create_nama_conversion_run`
6. `2027_02_01_allow_nama_purchase_items`
7. `2027_03_01_create_admin_session`
8. `2027_03_10_create_nama_pricing`: leaves pricing unconfigured.

Then run the legacy conversion `--preflight`, `--apply --confirm-verified-backup` and `--verify`
(see `NAMA-04-migration.md` section 8) until the result is `NAMA_CONVERSION_VERIFIED`. No step
has been run against any existing database.

## 4. Environment changes

| Where | Setting | Value |
|---|---|---|
| Backend | `AG_NAMA_ENABLED` | `0` until cutover, then `1` |
| Backend | `AG_ADMIN_SESSION_HOURS` | `8` (default), or shorter |
| Backend | `AG_ADMIN_LEGACY_TOKENS` | `1` until operator scripts sign in with sessions, then `0` |
| Backend | `AG_NAMA_PRICE_TIERS`, `AG_NAMA_UNIT_PRICE_TOMAN` | Remove. They are ignored once the pricing step has run, and the panel warns while they are set. |
| Management and student frontends | `REACT_APP_NAMA_ENABLED` | Build with `1` only for the cutover build. Without it they keep the legacy screens. |
| Admin frontend | `VITE_API_BASE_URL` | Empty (same-origin `/ag_api`), or the public backend URL. Never a secret. |
| IIS | Admin host | HTTPS with HSTS, reverse proxy for `/ag_api` (or a CORS allow-list with only the panel origin), IP/VPN restriction, forward the real client address. See `NAMA-07-admin.md` 1c. |

New accounts: create admins with `helper/db/create_admin.py`. Keys must be at least 24 characters.

## 5. Cross-repository compatibility

- The backend must be deployed first, with `AG_NAMA_ENABLED=0`. Both old and new frontends keep
  working against it in legacy mode.
- At cutover, switch these together:
  - backend `AG_NAMA_ENABLED=1`;
  - management and student builds with `REACT_APP_NAMA_ENABLED=1`.

  A NAMA-mode frontend against a legacy-mode backend (or the reverse) is not supported.
- The admin panel needs the backend's `admin_session` and `nama_pricing` steps. It works whether or
  not NAMA is enabled, but capacity and policy actions only matter once NAMA is on.
- The student frontend relies on the backend's attempt-specific report catalog and download
  actions (NAMA-03, NAMA-06). The management frontend relies on the dashboard and student-lifecycle
  APIs (NAMA-05B). Both are in backend PR #28.

## 6. Remaining physical SQL Server acceptance

On an isolated rehearsal copy, never `AGB2B` or the live `AGB2B_COPY`:

- NAMA allocation:
  - concurrent allocation of the last unit;
  - concurrent allocation to the same student;
  - profile edit against allocation (`NAMA-02-api.md` 6, `NAMA-05B-management.md`).
- Attempts and reports:
  - concurrent package starts;
  - last-attempt reservation;
  - concurrent completion;
  - duplicate report scheduling;
  - attempt identity uniqueness (`NAMA-03-attempts.md` 7).
- Legacy conversion: preflight twice with an identical `plan_sha256`, apply and verify, re-apply
  returning `ALREADY_APPLIED`, and refusal of a stale plan (`NAMA-04-migration.md` 9).
- Admin panel:
  - monthly dashboard grouping queries;
  - two concurrent pricing publications on the same revision, where exactly one should win
    (`NAMA-07-admin.md` 5).

## 7. Not done (by instruction)

No branch deletion, no force push, no deployment, no production database or Redis
access, no migrations, no payments.
