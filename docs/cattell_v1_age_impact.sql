-- Read-only: how the norm age and the IQ explanation of completed legacy-v1 Cattell results differ
-- from the legacy-v2 rules. Returns one row of counts and no student data. Run on AGB2B_COPY.
-- It uses today's birth years; an edited one may differ from the year the IQ was calculated with.
SELECT
    COUNT(*) AS completed_v1,
    SUM(CASE WHEN usable = 0 THEN 1 ELSE 0 END) AS birth_year_or_test_date_unusable,
    SUM(CASE WHEN birth_date IS NULL OR birth_date = '' THEN 1 ELSE 0 END) AS birth_year_missing,
    -- An earlier Excel import stored 1389 when the year was missing or invalid.
    SUM(CASE WHEN birth_date = '1389' THEN 1 ELSE 0 END) AS birth_year_1389,
    SUM(CASE WHEN usable = 1 AND new_age = old_age THEN 1 ELSE 0 END) AS norm_age_unchanged,
    SUM(CASE WHEN usable = 1 AND new_age = old_age + 1 THEN 1 ELSE 0 END) AS norm_age_1_older,
    SUM(CASE WHEN usable = 1 AND new_age = old_age + 2 THEN 1 ELSE 0 END) AS norm_age_2_older,
    SUM(CASE WHEN usable = 1 AND new_age = old_age + 3 THEN 1 ELSE 0 END) AS norm_age_3_older,
    SUM(CASE WHEN iq BETWEEN 85 AND 119 THEN 1 ELSE 0 END) AS lowest_text_shown_for_iq_85_to_119
FROM (
    SELECT
        s.birth_date,
        CAST(JSON_VALUE(l.labels_json, '$.IQ_Number') AS INT) AS iq,
        CASE WHEN s.birth_date >= '1300' AND s.birth_date < y.jalali_year THEN 1 ELSE 0 END AS usable,
        CASE WHEN s.birth_date >= '1386' THEN 13 WHEN s.birth_date = '1385' THEN 14
             WHEN s.birth_date = '1384' THEN 15 ELSE 16 END AS old_age,
        CASE WHEN s.birth_date >= y.age_13 THEN 13 WHEN s.birth_date >= y.age_14 THEN 14
             WHEN s.birth_date >= y.age_15 THEN 15 ELSE 16 END AS new_age
    FROM quiz_attempt t
    JOIN stu s ON s.user_id = t.user_id
    LEFT JOIN quiz_labels l ON l.user_id = t.user_id AND l.quiz_kind = 'AG' AND l.scoring_version = 'legacy-v1'
    LEFT JOIN (
        -- Jalali year, its first and last moment, and the first birth year of norm ages 13, 14 and 15
        SELECT '1402' AS jalali_year, '2023-03-21' AS starts, '2024-03-20' AS ends, '1388' AS age_13, '1387' AS age_14, '1386' AS age_15
        UNION ALL SELECT '1403', '2024-03-20', '2025-03-21', '1389', '1388', '1387'
        UNION ALL SELECT '1404', '2025-03-21', '2026-03-21', '1390', '1389', '1388'
        UNION ALL SELECT '1405', '2026-03-21', '2027-03-21', '1391', '1390', '1389'
    ) y ON t.created_time >= y.starts AND t.created_time < y.ends
    WHERE t.quiz_kind = 'AG' AND t.quiz_id = 1 AND t.state = 2 AND t.scoring_version = 'legacy-v1'
) results;
