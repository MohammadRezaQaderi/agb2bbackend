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
| Norm age 15, raw score 43 | IQ 20 | IQ 200, like 42 and above 43 |

The raw score gives `IQ_Number` and `CATEL_Brain`, which feed the reports and the field
recommendations. One raw point changes the IQ by 0 to 20 points.

## Earlier results

`cattell_v1_impact.sql` only reads, and returns one row of counts:

- `raw_score_too_low` and `too_low_by_*`: question 36 and pairs clicked in descending order.
- `with_merged_choices`, `with_null_choices`: stored answers the client had damaged. A merged answer
  does not say which choice was the last one, so legacy-v2 can't repair it either.
- `unanswered_overstated_by_11`, `examples_counted_as_wrong`: only the printed counts are affected.

It covers finished AG questionnaires, whether or not a report was generated.

## Correcting earlier results (proposal, not implemented)

1. Run the query on a restored copy and decide whether a correction is wanted, and for whom.
2. Write a dry run that scores the affected attempts with both versions and reports how many change
   IQ, IQ class and recommended fields. It writes nothing.
3. Have a psychologist approve it, including the norm table.
4. After a verified backup, set `scoring_version` to `legacy-v2` on the approved attempts, keep the
   old `quiz_labels`, `scores` and PDFs, and queue their reports in small batches.
5. Undo by restoring the version, rows and files kept in step 4.
