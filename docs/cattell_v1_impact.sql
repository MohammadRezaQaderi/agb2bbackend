-- Read-only: how many completed Cattell questionnaires scored with legacy-v1 are affected by what
-- legacy-v2 corrects. Returns one row of counts and no student data. Run on AGB2B_COPY.
SELECT
    COUNT(*) AS completed_v1,
    SUM(CASE WHEN q36_correct + reversed_pairs > 0 THEN 1 ELSE 0 END) AS raw_score_too_low,
    SUM(CASE WHEN q36_correct + reversed_pairs = 1 THEN 1 ELSE 0 END) AS too_low_by_1,
    SUM(CASE WHEN q36_correct + reversed_pairs BETWEEN 2 AND 4 THEN 1 ELSE 0 END) AS too_low_by_2_to_4,
    SUM(CASE WHEN q36_correct + reversed_pairs > 4 THEN 1 ELSE 0 END) AS too_low_by_5_or_more,
    SUM(q36_correct) AS q36_correct_not_scored,
    SUM(CASE WHEN reversed_pairs > 0 THEN 1 ELSE 0 END) AS with_reversed_pairs,
    SUM(CASE WHEN merged_choices > 0 THEN 1 ELSE 0 END) AS with_merged_choices,
    SUM(CASE WHEN null_choices > 0 THEN 1 ELSE 0 END) AS with_null_choices,
    SUM(CASE WHEN examples_stored = 0 THEN 1 ELSE 0 END) AS unanswered_overstated_by_11,
    SUM(CASE WHEN examples_stored > 0 THEN 1 ELSE 0 END) AS examples_counted_as_wrong
FROM (
    SELECT
        t.id,
        MAX(CASE WHEN a.question_id = 36 AND a.v = '[5]' THEN 1 ELSE 0 END) AS q36_correct,
        SUM(CASE WHEN (a.question_id IN (19, 23, 25, 26) AND a.v = '[5,2]')
                   OR (a.question_id IN (20, 21, 29) AND a.v = '[5,1]')
                   OR (a.question_id IN (22, 24, 27) AND a.v = '[4,1]')
                   OR (a.question_id = 28 AND a.v = '[4,2]')
                   OR (a.question_id = 30 AND a.v = '[4,3]')
                   OR (a.question_id = 31 AND a.v = '[3,2]')
                   OR (a.question_id = 32 AND a.v = '[2,1]') THEN 1 ELSE 0 END) AS reversed_pairs,
        -- More choices than the question allows: the client merged a changed answer with the old one.
        SUM(CASE WHEN ((a.question_id NOT BETWEEN 17 AND 32 AND a.v LIKE '%,%')
                   OR (a.question_id BETWEEN 19 AND 32 AND a.v LIKE '%,%,%')) AND a.v NOT LIKE '%null%' THEN 1 ELSE 0 END) AS merged_choices,
        -- [5,null] from an older client never equals its key, so legacy-v1 counts it as wrong.
        SUM(CASE WHEN a.v LIKE '%null%' THEN 1 ELSE 0 END) AS null_choices,
        SUM(CASE WHEN a.question_id IN (1, 2, 3, 17, 18, 33, 34, 35, 49, 50, 51) AND a.v <> '[]'
                 THEN 1 ELSE 0 END) AS examples_stored
    FROM quiz_attempt t
    LEFT JOIN (
        SELECT attempt_id, question_id, REPLACE(answer_value, ' ', '') AS v FROM quiz_question_answer
    ) a ON a.attempt_id = t.id
    WHERE t.quiz_kind = 'AG' AND t.quiz_id = 1 AND t.state = 2 AND t.scoring_version = 'legacy-v1'
    GROUP BY t.id
) attempts;
