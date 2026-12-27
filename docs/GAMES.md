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

- A student's identity always comes from the session token. Staff reach only their own, non-archived students: `ins`/`sch` by owner, `con`/`ocon` by consultant.
- The emotional games close when the student's ANX, DEP, OCD, SCL-90 or SCL result shows risk. The student sees no reason. Staff see "needs a talk".
- A note is private unless the student shares it. Shared notes are visible to `con` and `ocon` only, because the page promises "your counselor".
- A note with self-harm wording is not stored; the student gets a help card. No staff member is alerted.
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
