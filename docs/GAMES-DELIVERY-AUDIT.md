# Delivery audit: student games

What was in the supplier's folder `Hedayat_with_Games`, and what happened to it in our three repositories. Compared file by file (SHA-256) on 27 December 2026.

**Result:** nothing the product needs is missing. All 36 games, 838 pictures, 37 sounds, 23 content banks, 17 tables and 23 actions are here. 29 delivered source files were adapted; section 2 gives the reasons.

## 1. Files

| Part | Delivered | Identical | Adapted | Not taken over |
|---|---|---|---|---|
| Student pictures, sounds, `manifest.json` | 876 | 876 | – | – |
| Student code (`src/games`) | 111 | 101 | 10 | – |
| Management pictures | 36 | 36 | – | – |
| Management code (`src/games`) | 8 | 2 | 6 | – |
| Backend `games/`, without tests | 44 | 31 | 13 (one moved to `routers/games.py`) | – |
| Backend tests | 6 | – | 5 (moved to `tests/games`) | 1 empty `__init__.py` |
| `tools/`, `games-build/`, reports, `content-review.csv` | 270 | – | – | all |

**The "seven files" claim is true.** Of the 727 delivered files outside the games, only `main.py` and the student lockfile do not match a version in our own Git history. We made the same edits to existing files. In `main.py` only the import path differs. We also changed four more backend files: `config.py`, `.env.example`, `helper/db/rebuild_database.py` and `.github/workflows/checks.yml`.

The delivery contains an older copy of the backend. It was not used: 134 files of our `develop` are not in it.

## 2. Changed on purpose

| Delivered behaviour | Now | Why | Effect |
|---|---|---|---|
| On unless switched off | Off unless switched on, in all three parts | Controlled rollout | Needs `AG_GAMES_ENABLED=1` and two builds |
| Endpoints missing while off | They answer 405 while off | The switch works with a restart and is testable | None for users |
| Pictures in `public/games` | `public/game-assets` | `/games` is also a page. PM2's static server answers **500** when a folder has the address of a page | Opening or refreshing `/games` works |
| Help numbers 123 and 1480 | None until the owner sets verified ones | Nobody verified them | The help card shows no number |
| The help card lost its text | The text is shown | The page read a wrong field name | The student sees the advice |
| Schools and institutes read shared notes, approved chapters, suggested games and saw "needs a talk" | Only the assigned counselor | Product rule; the student is told "your counselor" | A student **without a counselor** cannot get the special chapters opened (section 4) |
| A shared note is open to every authorized role | It belongs to one counselor | Privacy after a change of counselor | A new counselor needs a new share |
| A counselor of another school could see a wrongly assigned student | Refused | The student forms do not check the school | None for correct data |
| Archived students could play | Refused with a reason | Only active students play | – |
| Field names in Persian text | Stored codes, shown with our labels | «کلید درست» was never matched to a field | Suggestions and labels are right |
| Errors hidden in a friendly message | Stored, without notes, in `api_logs`; generic answer | Support could not see them | – |
| A finished round was dropped when the server failed | The phone keeps it up to 14 days | A result could be lost | – |
| No limit on saving notes | 10 per minute; a worrying note always gets its card | Abuse | – |
| Status `approved` | `active` | No psychologist approved the content | None for players |
| Installer used whatever database was configured | Needs `--database`, refuses to write to `AGB2B`, checks permissions first | Protect production | One more argument |
| Time zone data required | Falls back to UTC+3:30 | Windows has none | – |

## 3. Left out on purpose

| Item | Why | Effect |
|---|---|---|
| `tools/games-art` (Blender and sound sources) | Not needed to run; large | Keep the delivery folder: new pictures need it |
| `tools/content` (text sources and build scripts) | The built JSON files are in the backend | Edit the JSON, then run the installer again |
| `tools/e2e` | Tied to the supplier's machine | Browser tests are not part of our CI |
| `content-review.csv` | A working document with an empty column for the expert | **Give it to the psychologist**: 1,917 rows |
| Screenshots, progress notes, patch | Documentation only | None |

## 4. Can every game be opened?

All 36 are listed and playable for an active student. No payment, package or counselor is needed to start.

| Games | No test result yet | Healthy result | Result with risk |
|---|---|---|---|
| 22 games: r1–r4, m1–m5, y1–y3, f1–f4, s1–s3, l1–l3 | all 10 chapters | all 10 | all 10 |
| 9 games: a1, a3, d1, d3, o2, o3, o4, e1, e2 | chapters 1–2 | all 10 | closed |
| a2 (breathing) | chapters 1–2 | all 10 | chapters 1–2 |
| a4, o1, e3 | chapters 1–2 | chapters 1–5 | closed |
| d2 (seven lights) | chapters 1–2 | chapters 1–4 | closed |

- "Result" means ANX, DEP, OCD or SCL-90, or the self-report profile. The assigned counselor can open the remaining chapters, but never after a result with risk.
- These limits came with the delivery and were not changed. **For a test student without results, 14 games stop at chapter 2.** This is not a fault.
- A student with no assigned counselor gets the message that no counselor is set. Nobody else can open the chapter.

## 5. Games that take days

| Game | Rule | How it was tested |
|---|---|---|
| a4, e3 | Guess, do a real step, report after 10 minutes and within 7 days | Browser, with a moved clock |
| d2 | One light a day, one missed day can be made up, at least 4 of 7 | Browser, seven days |
| m5, r1, y3, l1, l3 | A half-finished round waits (60, 1, 2, 7, 7 days) | Browser, continued 20 hours later |
| l1 | The same section returns after 1, 3 and 7 days | Browser for the first review; automated test for the rest |

A round of `r1` or `y3` is kept only after its first saved point. Before that the student is told that the half round does not count.

## 6. Endpoints, tables, dependencies

- **Endpoints:** the same five addresses and 23 actions (17 student, 6 staff). Three staff actions are now for counselors only.
- **Tables:** the same 17. Two differences: the note's sharing column holds the counselor, and `approved` became `active`.
- **Content:** the same 1,917 items in 23 banks; the files are identical.
- **Dependencies:** `pixi.js` 8.24.0 in the student site, the delivered version. Nothing new in the backend or the management site.
- **Installer and rollback:** kept, with the safety checks of section 2. CI runs both on SQL Server LocalDB.

## 7. Tests on the final code

Local copies with invented data, built with the settings of the live test sites (NAMA on).

| Check | Result |
|---|---|
| Every game from start to result, first stage, real rules | 33 of 33; a4, d2 and e3 in section 5 |
| Every game, last chapter | 36 of 36 |
| Missing files or page errors in those runs | none |
| Every picture and sound decodes in Chrome | 838 and 37 |
| Sign-in to progress, and four staff roles on phone and desktop | 68 of 68 checks |
| Chapter request → counselor opens it → student sees it → closed again | passed |
| Counselor's suggestion appears on the student's home | passed |
| Shop, printing | passed |
| `/games` on PM2's static server (5.4.3 and 7.1.4) | 500 before, 200 now |

**Not tested**

- The Windows server itself: installer, backup, APIs and PM2 there.
- Real phones, Safari and Samsung Internet. The supplier also had no real phone.
- How the sounds are to hear, and vibration.
- Many students at once.
- The paid plan (`AG_GAMES_PAYWALL`) and the season themes in a browser. Both are off.
- The content, by a psychologist.
