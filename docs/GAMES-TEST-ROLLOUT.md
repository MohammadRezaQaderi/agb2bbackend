# Test rollout: student games and the PSY grade label

For the test server and `AGB2B_COPY` only. The owner runs every command. **Not run on Windows yet**: the installer and rollback were tested on SQL Server LocalDB in CI, the rest is checked by reading and on Linux.

Never touched: `AGB2B`, production services, `report-scheduler-*` (stays stopped), help numbers (stay unset).

**Stop rule:** when a step does not show the expected result, stop there. Before step 7 nothing is switched on; restart the two APIs with step 8 and report the output.

## Before starting

- The pull requests are merged in this order: PSY label, games backend, student frontend, management frontend. The Mellat pull request (management frontend 19) is not needed and is not part of this rollout.
- `TARGET` below is the backend `develop` commit after both backend merges.
- Test accounts exist (see [Tests](#tests)).
- Nobody starts a Refresh during the rollout.

## Backend

Use one new CMD window for steps 1 to 8.

**1. Record the current state.** Keep the output.

```bat
cd /d D:\WebSites\TestProjects\agb2bbackend
set "TARGET=<approved develop commit>"
git rev-parse HEAD
git status --short
pm2 list
git fetch origin develop
git log --oneline HEAD..%TARGET%
git diff --name-only HEAD %TARGET% -- report_templates
```

Expected: `report-scheduler-*` is stopped, the log shows only the approved changes, and the last command prints **nothing**. If the log also shows other work, that work would be deployed too: stop and review it. If a template is listed, stop.

**2. Copy all templates, including the modified DOCX files,** to a new folder. Robocopy results below 8 are fine.

```bat
robocopy report_templates D:\WebSites\TestProjects\report_templates_before_games /E
echo %ERRORLEVEL%
```

**3. Stop the two test APIs,** so the backup holds the final state.

```bat
pm2 stop ags-test-student-api-primary-1
pm2 stop ag-test-api-primary-1
```

**4. Back up `AGB2B_COPY`.** `dir` must report that the file does not exist; otherwise choose another name. The SQL Server service must be able to write to the folder.

```bat
set "BAK=C:\migration-private\AGB2B_COPY_before_games_1.bak"
dir "%BAK%"
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -Q "BACKUP DATABASE [AGB2B_COPY] TO DISK = N'%BAK%' WITH COPY_ONLY, CHECKSUM"
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -Q "RESTORE VERIFYONLY FROM DISK = N'%BAK%' WITH CHECKSUM"
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -W -s "|" -Q "RESTORE HEADERONLY FROM DISK = N'%BAK%'"
```

Expected: the backup set is valid, there is exactly one, and its `DatabaseName` is `AGB2B_COPY`. The file holds personal data; restrict access.

**5. Update the code.** Git refuses, and changes nothing, when a modified DOCX would be overwritten.

```bat
git merge --ff-only %TARGET%
git rev-parse HEAD
git status --short
```

Expected: the approved commit, and the same modified files as in step 1. No Python package is added by these pull requests.

**6. Install the tables.** The first command only reads. Check the ASCII lines; CMD may show the Persian ones badly.

```bat
chcp 65001
set "AG_DB_DATABASE=AGB2B_COPY"
venv\Scripts\python.exe -m games.install --database AGB2B_COPY --dry-run
```

Expected: `GAMES_TABLES present=0 expected=17`, `create_table=1 alter_schema_dbo=1`, `GAMES_RESULT OK mode=dry_run database=AGB2B_COPY`. Only then:

```bat
venv\Scripts\python.exe -m games.install --database AGB2B_COPY
venv\Scripts\python.exe -m games.install --database AGB2B_COPY --dry-run
```

Expected: `GAMES_RESULT OK mode=install database=AGB2B_COPY`, then `present=17`. An error rolls the table creation back. It is safe to run the installer again.

**7. Switch the games on.** Open `.env` with Notepad and add the line `AG_GAMES_ENABLED=1`. Don't add `AG_GAMES_HELP_CONTACTS`. This prints only the games lines:

```bat
findstr /B "AG_GAMES" .env
```

**8. Start the two APIs** and check them.

```bat
pm2 start ag-test-api-primary-1
pm2 start ags-test-student-api-primary-1
pm2 list
curl -f http://localhost:5559/ag_api/health
curl -f http://localhost:5560/ags_api/health
curl -s -X POST http://localhost:5560/ags_api/games/select_request -H "Content-Type: application/json" -d "{\"action_type\":\"game_hub\",\"request_data\":{}}"
```

Expected from the last one: `"status":404`, which means on and asking for a sign-in. `"status":405` means the games are still off.

## PSY grade label

Real PSY reports are made by the report scheduler, which stays stopped. So this rollout cannot show the label in a student's report. This check creates two summaries of an invented student and uses no database, queue or Reports folder:

```bat
venv\Scripts\python.exe -m scripts.psy_grade_preview "%TEMP%\psy_grade_preview"
start "" "%TEMP%\psy_grade_preview"
```

Expected: `PSY_PREVIEW OK`; the PDF in `first` says «دوره اول» and the one in `second` says «دوره دوم - ریاضی». Existing reports are not changed.

## Frontends

These settings were read from the JavaScript that the two sites served on 27 December 2026. Both sites then equalled `develop`, so this rollout adds only the games.

| Site | API address in the build | NAMA | Test API behind it |
|---|---|---|---|
| Management, `testproject1` | `https://testproject1.baazmoon.com` | `1` | `/ag_api` → `ag-test-api-primary-1` (5559) |
| Student, `testproject2` | `https://testproject2.baazmoon.com` | `1` | `/ags_api` → `ags-test-student-api-primary-1` (5560) |

The sites already forward the deeper `/games/...` API addresses, so IIS needs no change.

Do this for the student frontend, then for the management frontend, each in a new CMD window. `<app>` and `<folder>` are not known here: `pm2 list` and `pm2 describe <app>` show the process and the folder that is really served.

**Build beside the live site.** The address below is for the student site; for management use `testproject1`.

```bat
pm2 describe <app>
cd /d <folder>
git status --short
git rev-parse HEAD
git fetch origin develop
git log --oneline HEAD..FETCH_HEAD
git merge --ff-only <approved develop commit of this frontend>
call npm ci --legacy-peer-deps
set "REACT_APP_GAMES_ENABLED=1"
set "REACT_APP_NAMA_ENABLED=1"
set "REACT_APP_API_BASE_URL=https://testproject2.baazmoon.com"
set "BUILD_PATH=build_games"
call npm run build
dir build_games\index.html build_games\game-assets
findstr /M /S /C:"REACT_APP_GAMES_ENABLED:\"1\"" build_games\static\js\*.js
```

Expected: the build succeeds and the last command prints at least one file.

**Swap,** only when the build succeeded, PM2 serves `<folder>\build`, and `build_before_games` does not exist yet:

```bat
pm2 stop <app>
ren build build_before_games
ren build_games build
pm2 start <app>
curl -s -o NUL -w "%{http_code}" https://testproject2.baazmoon.com/games
```

Expected: `200`. Also refresh the page while «بازی‌ها» is open: it must open again, not show an error.

## Tests

Accounts, all invented: **school A** with counselor A and students A1 (assigned to counselor A) and A2 (no counselor); **institute B** with counselor B and student B1; **independent counselor C** with student C1. Without a test result, 14 emotional games stop at chapter 2 by design. A1 needs no test result; a result that shows risk would close the emotional games, including «گنج‌یاب توانایی».

| # | Sign in as | Do | Expected |
|---|---|---|---|
| 1 | A1 | Open «بازی‌ها», finish the first round, sign out, sign in again | The entry is there; stars and progress are kept |
| 2 | A1 | In «گنج‌یاب توانایی», save an ordinary note at the end of a round, twice; in «من», show one to the counselor | One is marked as visible to the counselor |
| 3 | A1 | Play it once more and try to save: «کاش مرده بودم» | The help card without a number; the note is not in «من» |
| 4 | B1, C1 | Finish one round each | Needed for the isolation checks |
| 5 | School A | Open «بازی‌ها», then A1 | Lists A1 and A2 only; no notes, suggestions, chapter requests or "needs a talk" |
| 6 | Counselor A | Open «بازی‌ها», then A1 | Lists A1 only; sees the one shared note; no sign of test 3 |
| 7 | Institute B, counselor B | Open «بازی‌ها» | Each lists B1 only |
| 8 | Counselor C | Open «بازی‌ها» | Lists C1 only |
| 9 | School A, counselor A | Put B1's number in the address `/games/student/<number>` | «دانش‌آموز پیدا نشد» |
| 10 | Any staff role | Group report | Says there are too few players (10 are needed) |
| 11 | School A | Archive A2; then A2 opens «بازی‌ها» | A2 is refused with the reason, and leaves the staff list |

After test 3, this read-only count must be 2 for A1, and stays 2:

```bat
sqlcmd -S AFRANET-1HD5S7I -d AGB2B_COPY -E -b -Q "SELECT user_id, COUNT(*) AS notes FROM dbo.game_private_note GROUP BY user_id"
```

## What happens with a worrying note

- **The student** sees a card titled «تنها نیستی» with the text «چیزی که نوشتی مهم است. همین حالا با یک بزرگ‌تر مورد اعتماد حرف بزن. شنیده می‌شوی.», and a button to continue. No telephone number is shown.
- **The note** is not saved or logged, and disappears from the screen.
- **Staff get nothing**: no message, no sign, no count. This is true for the counselor too.
- The counselor's "needs a talk" sign is something else: it comes from the results of the psychological tests, never from notes.
- The wording list can miss a worrying note; that note is then saved as an ordinary private note.

## Rollback

**A. Switch the games off; keeps all data.** Enough for almost every problem. Set `AG_GAMES_ENABLED=0` in `.env`, then:

```bat
pm2 restart ag-test-api-primary-1
pm2 restart ags-test-student-api-primary-1
curl -s -X POST http://localhost:5560/ags_api/games/select_request -H "Content-Type: application/json" -d "{\"action_type\":\"game_hub\",\"request_data\":{}}"
```

Expected: `"status":405`.

**B. Put the previous frontend back,** for each site:

```bat
pm2 stop <app>
ren build build_games_removed
ren build_before_games build
pm2 start <app>
```

**C. Previous backend code.** Do A first. `--keep` preserves the modified DOCX files and stops if it cannot. The tables may stay; the old code ignores them. Exception: with the old code, a Resume of an interrupted Refresh could reject unknown tables, so do D before C if one is open.

```bat
git reset --keep <commit from step 1>
pm2 restart ag-test-api-primary-1
pm2 restart ags-test-student-api-primary-1
```

**D. Remove the tables and all game data.** Do A first, and this before C, because the old code has no installer. Make a new backup as in step 4 if the progress matters. It asks for the sentence `DELETE GAMES`.

```bat
set "AG_DB_DATABASE=AGB2B_COPY"
venv\Scripts\python.exe -m games.install --database AGB2B_COPY --rollback
```

Restoring the whole backup over `AGB2B_COPY` is not part of this plan: it would also undo every other change made since, and the installer changes only `game_*` tables.

## After a full Refresh

A full Refresh rebuilds `AGB2B_COPY` from `AGB2B`. **All game tables, progress, notes and approvals are lost.** There is no tool to carry them over. `-BackupExistingCopy` saves a backup of the old copy, but nothing puts its game data into the new one.

`.env` keeps `AG_GAMES_ENABLED=1`. Until the tables are installed again, students see «به‌زودی!» and staff see that the section is not ready. So run the Refresh without `-StartApplications`, then steps 6 and 8.
