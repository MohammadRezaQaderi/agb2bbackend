# AG scoring legacy-v2 (Cattell)

Applies to AG attempts started after it is deployed. Attempts started earlier keep `legacy-v1`, for
the questionnaires they still have to finish and for any report generated again later. The questions
themselves are unchanged. Nothing is recalculated.

| Section | Example ids | Scored, legacy-v1 | Scored, legacy-v2 |
| --- | --- | --- | --- |
| Series (2) | 1-3 | 4-16 | 4-16 |
| Classification (4) | 17-18 | 19-32 | 19-32 |
| Matrices (6) | 33-35 | 33, 37-48 | 36-48 |
| Conditions (8) | 49-51 | 52-61 | 52-61 |

| | legacy-v1 | legacy-v2 |
| --- | --- | --- |
| Highest raw score | 49 (33 has no correct option) | 50 |
| Two choices (19-32) | correct only when clicked in ascending order | correct in either order |
| Correct + wrong + unanswered | 61, examples included | 50 |
| Example answers of older clients | counted as wrong | ignored |
| Norm age | 1400 - birth year - 1 | Jalali year Cattell was taken - birth year - 1 |
| Birth year missing | norm age 14 | norm age 14, recorded as a default |
| Birth year not a Jalali year before the test year | norm age 13 or 16, or an error | norm age 14, recorded as a default |
| Norm age 15, raw score 43 | IQ 20 | report held, value unconfirmed |
| Explanation for IQ 85-119 in Report 1 | the text for the lowest results | the text of its own range |

The raw score gives `IQ_Number` and `CATEL_Brain`, which feed the reports and the field
recommendations. One raw point changes the IQ by 0 to 20 points.

## Norm age

`stu.birth_date` is `NVARCHAR(4)`: a Jalali birth year without month or day. The table has norms for
ages 13 to 16; younger and older students use 13 and 16. The rule was chosen by the product owner:
the age is the years certainly completed in the year Cattell was taken, so a student whose birthday
has passed counts as one year younger. An exact age needs a full birth date.

The year Cattell was taken is that of `quiz_attempt.created_time` of questionnaire 1. The row is
created with the first saved answer. A student who submits nothing gets it when the last timer runs
out, with raw score 0 and so IQ 50 at every age. The date never changes afterwards. An attempt that
crosses Nowruz counts in the year of that row.

Without a usable birth year the norm age is 14 and the report is generated normally.
`quiz_labels.labels_json` records the norm age under `Cattell_Norm_Age`: `source` is `calculated`
(with birth year, test year and age) or `default` (with the reason). The report itself doesn't say so.
`birth_date` stays editable, and scoring again uses the corrected year. To freeze it instead, a
migration would add the birth year to the attempt when Cattell starts; a wrong year would then need
its own correction flow. Not implemented.

Only one case still holds a report: norm age 15 with raw score 43. It ends as
`failed` (`redis_logs.status` 3) with the reason in `redis_logs.result`, and the answers are kept.
**There is no action yet that queues it again once the value is confirmed**, with NAMA on or off; add
one before this version is used for real students.

The held norm value: the published IQ 20 has level 4 (IQ 132 and above) in the same cell, so it is
wrong, but no source for the right one was found. Once a psychologist confirms it from the test
manual, set it in `quiz_packages/ag/legacy_v2/norms.py`.

The ranges of the explanations are the ones legacy-v1 already wrote, with the bounds of three
swapped. The levels stored in the norm table follow the same ranges in every other cell.

## Earlier results

`cattell_v1_impact.sql` only reads, and returns one row of counts:

- `raw_score_too_low` and `too_low_by_*`: question 36 and pairs clicked in descending order.
- `with_merged_choices`, `with_null_choices`: stored answers the client had damaged. A merged answer
  does not say which choice was the last one, so legacy-v2 can't repair it either.
- `unanswered_overstated_by_11`, `examples_counted_as_wrong`: only the printed counts are affected.

`cattell_v1_age_impact.sql` does the same for the norm age and the explanation text. How many IQs
change needs the dry run below, since it depends on each raw score.

Both cover finished Cattell questionnaires, whether or not a report was generated.

## Correcting earlier results (proposal, not implemented)

1. Run the query on a restored copy and decide whether a correction is wanted, and for whom.
2. Write a dry run that scores the affected attempts with both versions and reports how many change
   IQ, IQ class and recommended fields. It writes nothing.
3. Have a psychologist approve it, including the norm table.
4. After a verified backup, set `scoring_version` to `legacy-v2` on the approved attempts, keep the
   old `quiz_labels`, `scores` and PDFs, and queue their reports in small batches.
5. Undo by restoring the version, rows and files kept in step 4.
