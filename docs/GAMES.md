# Student games

36 short games for the student portal and a follow-up section for staff (`ins`, `sch`, `con`, `ocon`). Everything is **off by default**. Code: `games/`, `routers/games.py`; tables: 17 tables named `game_*`, created only by the installer below.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `AG_GAMES_ENABLED` | `0` | `1` opens the five `/games/*_request` endpoints. While off they answer "not available" without using the database. |
| `AG_GAMES_HELP_CONTACTS` | empty | JSON list `[{"name":"…","phone":"…"}]` shown to a student who may need help. |
| `AG_GAMES_PAYWALL` | `0` | Not used today; keep `0`. |
| `AG_GAMES_SEASON` | empty | `mehr`, `dey`, `eid` or `final`. |
| `AG_GAMES_TEST_MODE` | `0` | Shorter waits for tests; ignored in production. |

Both frontends need a build with `REACT_APP_GAMES_ENABLED=1`.

**Help numbers.** The delivery showed 123 and 1480 by default. Nobody has confirmed them, so they were removed. With no configured number the page only advises talking to a trusted adult. Set the variable only with numbers the owner has verified.

## Rules worth knowing

- A student's identity always comes from the session token. Every active student can play; an archived student is refused. No package, payment or counselor is needed.
- Staff cannot play, and see only their own active students (`games/access.py`):

| | `ins`, `sch` | `con`, `ocon` |
|---|---|---|
| Students | those they own | those assigned to them; for `con` only while both belong to the same institute or school |
| Progress and group report | yes | yes |
| Suggest a game, open a chapter, "needs a talk" | no | yes |
| Notes | never | only a note the student shared with this very counselor |

- After a change of counselor, the new one sees an old note only if the student shares it again.
- The emotional games close when the student's ANX, DEP, OCD, SCL-90 or SCL result shows risk. The student sees no reason. Only the counselor sees "needs a talk".
- A note with self-harm wording is not stored; the student gets a help card. **No staff member is alerted.** A design for an alert is in [GAMES-ALERT-PROPOSAL.md](GAMES-ALERT-PROPOSAL.md).
- **The content has not been reviewed by a psychologist.** Rows are marked `ai-review-v1`, which means a check by an AI.
- The group report needs at least 10 players and has no names.
- Unexpected errors go to `api_logs` through the normal sanitizer.

## Installation (test server, `AGB2B_COPY` only)

The installer needs the name of the database. It stops when the environment connects to another one, and it never writes to `AGB2B`. A production installation is a separate, reviewed change.

```bat
python -m games.install --database AGB2B_COPY --dry-run
python -m games.install --database AGB2B_COPY
```

The second command creates the tables in one transaction, loads the content and checks it. It is safe to repeat: existing items are left alone, and an edited text retires the old item. It adds foreign keys only between `game_*` tables, so it changes no existing table. Then set `AG_GAMES_ENABLED=1` and restart only the test APIs.

**Refresh.** A full Refresh replaces `AGB2B_COPY`, so all game tables and progress disappear. Until the installer runs again the games answer with an error, so run it before starting the APIs.

## Test deployment, step by step

Run by the owner, only after the pull requests are approved and merged into `develop`: backend first, then the two frontends. `report-scheduler-*` stays stopped, and production and `AGB2B` are not touched.

1. **Back up `AGB2B_COPY`.** In a new CMD window, note the current backend commit; it is needed for a rollback.

   ```bat
   cd /d D:\WebSites\TestProjects\agb2bbackend
   git status --short
   git rev-parse HEAD
   git pull --ff-only origin develop
   ```

   If Git reports that a local file would be overwritten, stop. Do not discard the modified DOCX files.

2. **Create the tables.** Continue only when the dry run names `AGB2B_COPY` and ends without an error.

   ```bat
   venv\Scripts\python.exe -m games.install --database AGB2B_COPY --dry-run
   venv\Scripts\python.exe -m games.install --database AGB2B_COPY
   ```

3. **Switch on the backend.** Add `AG_GAMES_ENABLED=1` to this folder's `.env`. Leave `AG_GAMES_HELP_CONTACTS` unset. Then:

   ```bat
   pm2 restart ag-test-api-primary-1
   pm2 restart ags-test-student-api-primary-1
   curl http://localhost:5559/ag_api/health
   curl http://localhost:5560/ags_api/health
   ```

4. **Build each frontend** in its own test folder. `pm2 describe <name>` shows which folder the test process really serves. Keep a copy of the current `build` folder first, and use the API address the test site already uses.

   ```bat
   git pull --ff-only origin develop
   call npm ci --legacy-peer-deps
   set "REACT_APP_GAMES_ENABLED=1"
   set "REACT_APP_API_BASE_URL=<current test API address>"
   call npm run build
   ```

5. **Check** with test accounts from two different schools:
   - Student: the "بازی‌ها" entry opens, a round saves, and the progress is still there after signing in again.
   - Counselor: sees only assigned students, and only the note the student shared.
   - School and institute: progress and group report only; no notes, chapter requests or suggestions.
   - An archived student is refused, and a student of the other school is not listed.

To pause the feature at any time, use step 1 of the rollback below. To undo the frontends, put the saved `build` folders back.

## Rollback

1. Set `AG_GAMES_ENABLED=0` and restart the test APIs. This alone hides the feature and keeps all data.
2. Only to remove the data as well: back up the database, then run the command below. It prints the row counts and asks for the sentence `DELETE GAMES`. Progress and notes cannot be recovered without the backup.

```bat
python -m games.install --database AGB2B_COPY --rollback
```

## Maintenance

`--orphans` counts rows whose student no longer exists. `--cleanup` reports old reaction times and events; `--cleanup --apply` deletes them. Neither runs by itself.

## Tests

`python -m pytest tests/games` uses a temporary SQLite file. The CI job `games-sqlserver` runs the same tests, the installer and the rollback on SQL Server LocalDB next to the project's own schema.
