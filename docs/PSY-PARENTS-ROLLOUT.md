# PSY_PARENTS: rules, open review items and test rollout

For the test server and `AGB2B_COPY` only. The owner runs every command. `AGB2B`, production services and
`report-scheduler-*` (stays stopped) are never touched. There is no schema migration.

## Rules: the same as the other 14 packages

The package is in the PSY registry and has no switch of its own.

| | NAMA on | NAMA off |
|---|---|---|
| New account | No separate package units | 1 free unit of every package |
| New student allocation | Every permitted package, 4 attempts each; start and report access begin closed and staff open them | Existing capacity rules |
| Sale | Only NAMA is sold | Published price, as for every assessment |

A full Refresh creates a zero row and then the one-time unit of all 15 packages for each existing `ins`, `ocon` and
`sch` account; the NAMA conversion replaces old product balances afterwards. A Refresh that began on older code must
be started again, not resumed.

**The private approval file** was made with 14 packages and is not edited. New all-zero rows of a package registered
later are left out of its comparison; a non-zero balance, another reference count or any other difference still stops
the run for review.

## Existing students: `scripts/nama_sync_packages.py`

It lists by default and writes only with `--apply`. A second `--apply` adds nothing, no NAMA unit is charged, and
existing entitlement rows are never changed. Added students get 4 attempts with start and report access closed.

| Student | Included |
|---|---|
| Ordinary NAMA allocation made before this package, with "future packages" allowed at that time | Yes |
| The same, and archived now, or the institute's policy was closed later | Yes: the allocation's own snapshot decides |
| Ordinary allocation made while future packages were not allowed | No |
| Allocated after this release | No: the allocation already decided |
| Already has the package | No: left as it is |
| Carried over from the old system (`legacy_migrated`; AG/SCL only) | No |
| No NAMA allocation | No: gets it with the first allocation |

The script covers every registered package the student's allocation has not seen, not only this one. Read the
`WOULD GRANT` lines before applying.

## For the psychologist

The supplied workbooks are implemented as written. Not approved yet:

1. Every rule marked «پیشنهادی» in the scoring map: level limits, relationship patterns, indices and protocol choice.
2. A score between two bands (33.6) follows the rounded number printed in the report. Equal patterns: the lower number wins.
3. Questions 65–89 and their answers differ between the two files; `exams.xlsx` is used.
   Answers: «تاحدی درستم/کاملاً درستم» there, «تا حدودی درست است/کاملاً درست است» in the map. Question 89 says «کارهایش»
   where the others say «کارهایم».
4. The title «پرسشنامه نقاظ ضعف و قدرت» has a typo («نقاط»). It is unchanged, and also used by `PSY_INTERNET` and `PSY_MOTIVATION`.
5. Signs of violence cannot be recorded in the system, so the safety section never appears in the counselor's summary or protocol.
6. The "further review" step of protocol A can never appear, because that result always selects protocol B.
7. Two sentences of the student report said that the counselor knows the result, or will soon be in touch. Nothing
   notifies the counselor. The generated report now says so and asks the student to share the result
   (`TRUTHFUL_WORDING` in `helper/psy_reports/parents.py`; the templates are unchanged). The new wording needs review.
   The first claim is still in the student reports of eight older packages: `PSY_ANX`, `PSY_COPING_STRATEGIES`, `PSY_DEP`,
   `PSY_INTERNET`, `PSY_MOTIVATION`, `PSY_NEEDS`, `PSY_OCD`, `PSY_SOCIAL`.

## Test rollout

**Stop rule:** when a step does not show the expected result, stop and report the output. Nobody starts a Refresh meanwhile.
Not run on the Windows server yet.

**1. Record the state.** `TARGET` is the backend `develop` commit after the merge.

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

Expected: `report-scheduler-*` is stopped and the last command prints nothing. If the log also lists the games or other
work, that code is deployed too: follow `docs/GAMES-TEST-ROLLOUT.md` for it, or stop.

**2. Copy the templates,** then add the six new Word files. Robocopy results below 8 are fine.

```bat
robocopy report_templates D:\WebSites\TestProjects\report_templates_before_parents /E
mkdir report_templates\psy\parents
```

Copy the delivered files into `report_templates\psy\parents` under these names:

| Delivered file | Name on the server |
|---|---|
| `relationship_final_report.docx` | `final_report.docx` |
| `relationship_summary_report.docx` | `summary_report.docx` |
| `relationship_counselor_protocol.docx` | `protocols.docx` |
| `relationship_family_guide.docx` | `family_guide.docx` |
| `relationship_parent_communication_guide.docx` | `parent_communication_guide.docx` |
| `relationship_student_communication_guide.docx` | `student_communication_guide.docx` |

```bat
dir report_templates\psy\parents
```

Expected: six files.

**3. Stop the two test APIs and back up `AGB2B_COPY`.** `dir` must say that the file does not exist yet.

```bat
pm2 stop ags-test-student-api-primary-1
pm2 stop ag-test-api-primary-1
set "BAK=C:\migration-private\AGB2B_COPY_before_parents_1.bak"
dir "%BAK%"
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -Q "BACKUP DATABASE [AGB2B_COPY] TO DISK = N'%BAK%' WITH COPY_ONLY, CHECKSUM"
sqlcmd -S AFRANET-1HD5S7I -d master -E -b -Q "RESTORE VERIFYONLY FROM DISK = N'%BAK%' WITH CHECKSUM"
```

**4. Update the code and start the APIs.** Git refuses when a modified DOCX would be overwritten.

```bat
git merge --ff-only %TARGET%
git status --short
pm2 start ag-test-api-primary-1
pm2 start ags-test-student-api-primary-1
curl -f http://localhost:5559/ag_api/health
curl -f http://localhost:5560/ags_api/health
```

**5. Existing students.** The database name must print `AGB2B_COPY`; otherwise stop. Keep the list, then apply, then
check that nothing is left.

```bat
set "AG_DB_DATABASE=AGB2B_COPY"
venv\Scripts\python.exe -c "import config; print(config.DB_DATABASE)"
venv\Scripts\python.exe scripts\nama_sync_packages.py > C:\migration-private\parents_sync_before.txt
type C:\migration-private\parents_sync_before.txt
venv\Scripts\python.exe scripts\nama_sync_packages.py --apply
venv\Scripts\python.exe scripts\nama_sync_packages.py
```

Expected: every `WOULD GRANT` line names `PSY_PARENTS`; the last command says `would grant 0 entitlements`.

**6. Management site.** Build and swap as in the "Frontends" section of `docs/GAMES-TEST-ROLLOUT.md`, with the same
settings the site has now. The student site needs no change.

**7. Check** with invented accounts: a new allocation lists 15 PSY packages; staff open start for «رابطه با والدین»; the
student answers all 4 questionnaires (89 questions); another school cannot see the student. Reports are not generated
while `report-scheduler-*` is stopped, so the server cannot show them in this rollout.

## Rollback

Put the previous management build back, then:

```bat
git reset --keep <commit from step 1>
pm2 restart ag-test-api-primary-1
pm2 restart ags-test-student-api-primary-1
```

The added student rows may stay: the previous code still reads those students, and lists the package without being able
to run it. Restoring the whole backup would also undo every later change in `AGB2B_COPY`.
