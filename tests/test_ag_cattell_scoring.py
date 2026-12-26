"""Cattell scoring legacy-v2 against legacy-v1, on synthetic answers and a synthetic database."""

from __future__ import annotations

import json
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from helper.db.sqlalchemy.models import QuizAttempt, QuizLabel, QuizQuestionAnswer, Student
from helper.db.sqlalchemy.queries.quiz import save_attempt
from helper.db.sqlalchemy.queries.scheduler_reports import list_completed_attempt_versions
from helper.quiz import check_score
from helper.quiz.quiz_data_extractor import get_private_quiz_info, get_quiz_info, get_scoring_version, real_question_ids
from helper.quiz.runtime_provider import get_runtime_provider, resolve_attempt_runtime
from quiz_packages.ag.legacy_v1 import reports as v1_reports
from quiz_packages.ag.legacy_v1.scoring import quiz_questions_answer_schema as V1
from quiz_packages.ag.legacy_v2 import norms
from quiz_packages.ag.legacy_v2.scoring import CATTELL_QUESTION_IDS, EXAMPLE_IDS
from quiz_packages.ag.legacy_v2.scoring import quiz_questions_answer_schema as V2
from quiz_packages.scl.legacy_v1.scoring import quiz_questions_answer_schema as SCL

SECTIONS = [[q["question_id"] for q in s["questions"]] for s in get_private_quiz_info(1, "AG")["sections"]]
KEYS = {q["question_id"]: [o for o, v in q["first_field_values"].items() if v == 1] for q in V1 if q["quiz_id"] == 1}
PAIRS = [question for question, key in KEYS.items() if len(key) == 2]
OTHER = {str(q["question_id"]): [next(iter(q["first_field_values"]))] for q in V1 if q["quiz_id"] != 1}


@pytest.fixture()
def score(monkeypatch):
    """score(answers, version, born, tested) -> (labels, (correct, wrong, unanswered), noted missing ids)."""

    def run(answers, version="legacy-v2", born="1390", tested=datetime(2026, 12, 26)):
        stored = {**OTHER, **{str(question): list(value) for question, value in answers.items()}}
        monkeypatch.setattr(check_score, "session_scope", lambda: nullcontext(object()))
        monkeypatch.setattr(check_score, "get_student_birth_date", lambda **_kwargs: born)
        monkeypatch.setattr(norms, "session_scope", lambda: nullcontext(object()))
        monkeypatch.setattr(norms, "get_student_birth_date", lambda **_kwargs: born)
        monkeypatch.setattr(norms, "get_attempt_for_user_kind_quiz", lambda *_args: {"created_time": tested})
        monkeypatch.setattr(check_score.answer_store, "get_completed_count", lambda *_args: 7)
        monkeypatch.setattr(check_score.answer_store, "get_answers_for_user_kind", lambda *_args: stored)
        missing = []
        scorer = get_runtime_provider("AG", version).scorer
        labels, *counts = scorer(1, record_missing_answer=lambda _user, question: missing.append(question))
        return labels, tuple(counts), missing

    return run


def right(*questions):
    return {question: KEYS[question] for question in questions}


ALL_RIGHT = right(*CATTELL_QUESTION_IDS)


# ----------------------------------------------------------------------------- definition


def test_scored_questions_are_exactly_the_real_ones():
    assert list(CATTELL_QUESTION_IDS) == real_question_ids(get_quiz_info(1, "AG"))
    assert list(CATTELL_QUESTION_IDS) == [*range(4, 17), *range(19, 33), *range(36, 49), *range(52, 62)]
    assert all(KEYS[question] for question in CATTELL_QUESTION_IDS)
    assert not any(KEYS[question] for question in EXAMPLE_IDS)


def test_the_only_schema_change_is_the_flag_of_33_and_36():
    changed = [(new["question_id"], new["have_answer"]) for old, new in zip(V1, V2, strict=True) if old != new]
    assert changed == [(33, True), (36, False)]


@pytest.mark.parametrize(("package", "schema"), [("AG", V2), ("SCL", SCL)])
def test_every_scoring_key_matches_its_question(package, schema):
    from helper.nama_attempts import package_quiz_ids

    questions = {
        q["question_id"]: q
        for quiz in package_quiz_ids(package)
        for section in get_private_quiz_info(quiz, package)["sections"]
        for q in section["questions"]
    }
    assert [q["question_id"] for q in schema] == sorted(questions)
    for rule in schema:
        question = questions[rule["question_id"]]
        assert rule["have_answer"] == bool(question.get("question_answer"))
        if not rule["have_answer"] and rule["kind"] != "sw":
            assert set(rule["first_field_values"]) == {option["answer_id"] for option in question["answers"]}
        if rule["kind"] == "ca" and not rule["have_answer"]:
            assert len(KEYS[rule["question_id"]]) == question["max_answer_select"]


# ----------------------------------------------------------------------------- scores and counts


@pytest.mark.parametrize("question", sorted({ids[i] for ids in SECTIONS for i in (0, -1)} | {33, 34, 35, 36, 37}))
def test_only_real_questions_score_at_the_section_boundaries(score, question):
    if question in EXAMPLE_IDS:
        for option in range(1, 7):
            labels, counts, _ = score({question: [option]})
            assert labels["CATEL"] == 0 and counts == (0, 0, 50)
    else:
        labels, counts, missing = score(right(question))
        assert labels["CATEL"] == 1 and counts == (1, 0, 49) and question not in missing
        wrong = next([o] for o in range(1, 6) if [o] != KEYS[question])
        assert score({question: wrong})[1] == (0, 1, 49)


def test_question_36_scores_and_example_33_does_not(score):
    answers = right(36) | {33: [2], 34: [3], 35: [6]}
    assert score(answers, "legacy-v1")[0]["CATEL"] == 0
    assert score(answers, "legacy-v1")[1] == (1, 3, 57)
    assert score(answers)[0]["CATEL"] == 1
    assert score(answers)[1] == (1, 0, 49)
    assert 33 in score({}, "legacy-v1")[2] and 36 not in score({}, "legacy-v1")[2]
    assert 33 not in score({})[2] and 36 in score({})[2]


def test_example_answers_never_change_the_result(score):
    for answers in ({}, right(4, 36), ALL_RIGHT):
        for option in range(1, 7):
            assert score(answers | {example: [option] for example in EXAMPLE_IDS}) == score(answers)


def test_counts_of_complete_partial_and_empty_attempts(score):
    assert score(ALL_RIGHT)[1] == (50, 0, 0)
    assert score(ALL_RIGHT, "legacy-v1")[1] == (50, 0, 11)  # what a new client's full marks look like in v1
    assert score(right(*range(4, 17)) | {19: [1, 3], 20: []})[1] == (13, 1, 36)
    assert score({})[1] == (0, 0, 50)
    labels, (correct, _, _), missing = score(ALL_RIGHT)
    assert labels["CATEL"] == correct == 50 and missing == []


@pytest.mark.parametrize("question", PAIRS)
def test_two_choices_count_in_either_order(score, question):
    clicked_backwards = {question: KEYS[question][::-1]}
    assert score(clicked_backwards, "legacy-v1")[0]["CATEL"] == 0
    assert score(clicked_backwards)[0]["CATEL"] == 1
    assert score({question: KEYS[question][:1]})[1] == (0, 1, 49)
    assert score({question: [*KEYS[question], 3 if 3 not in KEYS[question] else 4]})[1] == (0, 1, 49)


def test_iq_follows_the_norm_table_and_never_falls_when_the_raw_score_rises(score):
    for born, age in (("1391", 13), ("1390", 14), ("1389", 15), ("1388", 16)):
        scores = []
        for count in range(51):
            if (age, count) == (15, 43):
                continue
            labels = score(right(*CATTELL_QUESTION_IDS[:count]), born=born)[0]
            assert labels["Cattell_Norm_Age"]["norm_age"] == age
            if 3 <= count <= 43:
                assert [labels["IQ_Number"], labels["CATEL_Brain"]] == check_score.iq_scores_ages[age][count]
            scores.append(labels["IQ_Number"])
        assert scores == sorted(scores) and scores[0] == 50 and scores[-1] == 200


def test_the_unconfirmed_norm_is_held_and_never_guessed(score):
    answers = right(*[q for q in CATTELL_QUESTION_IDS if q != 36][:43])
    with pytest.raises(ValueError, match="not confirmed"):
        score(answers, born="1389")
    assert score(answers, born="1388")[0]["IQ_Number"] == 200  # norm age 16 is not affected
    assert score(answers, "legacy-v1", "1384")[0]["IQ_Number"] == 20  # the published entry
    assert norms.UNCONFIRMED == {(15, 43)}


def test_other_scales_are_the_same_in_both_versions(score):
    old, new = score(ALL_RIGHT, "legacy-v1")[0], score(ALL_RIGHT)[0]
    cattell = {"CATEL", "IQ_Number", "CATEL_Brain", "Cattell_Norm_Age"}
    assert {k: v for k, v in old.items() if k not in cattell} == {k: v for k, v in new.items() if k not in cattell}


# ----------------------------------------------------------------------------- norm age

NOWRUZ_1406 = datetime(2027, 3, 21)


@pytest.mark.parametrize(
    ("born", "tested", "age", "used"),
    [
        ("1392", datetime(2026, 12, 26), 12, 13),  # below the youngest norm
        ("1391", datetime(2026, 12, 26), 13, 13),
        ("1390", datetime(2026, 12, 26), 14, 14),
        ("1389", datetime(2026, 12, 26), 15, 15),
        ("1388", datetime(2026, 12, 26), 16, 16),
        ("1387", datetime(2026, 12, 26), 17, 16),  # above the oldest norm
        ("1340", datetime(2026, 12, 26), 64, 16),
        ("1404", datetime(2026, 12, 26), 0, 13),
        # Only the year is known, so the age changes at Nowruz and not on a birthday.
        ("1390", NOWRUZ_1406 - timedelta(seconds=1), 14, 14),
        ("1390", NOWRUZ_1406, 15, 15),
        ("1390", datetime(2025, 3, 20, 23, 59), 12, 13),  # 30 Esfand of leap year 1403
        ("1390", datetime(2025, 3, 21), 13, 13),
        ("۱۳۹۰", datetime(2026, 12, 26), 14, 14),
        (" 1390", datetime(2026, 12, 26), 14, 14),
    ],
)
def test_norm_age_is_the_completed_years_at_the_test_clamped_to_the_table(born, tested, age, used):
    result = norms.norm_age(born, tested)
    assert (result["age"], result["norm_age"]) == (age, used)
    assert result["test_year"] - result["birth_year"] - 1 == age


@pytest.mark.parametrize(
    ("born", "reason"),
    [
        *[(born, "birth_year_missing") for born in (None, "", "  ")],
        *[
            (born, "birth_year_invalid")
            for born in ("0", "90", "139", "abcd", "13.9", "-139", "²²²²", "1390/01/01", "0000", "1299")
        ],
        *[(born, "birth_year_not_before_test_year") for born in ("1405", "1406", "1500", "2010")],
    ],
)
def test_without_a_usable_birth_year_the_norm_age_is_14_and_says_so(score, born, reason):
    answers = right(*CATTELL_QUESTION_IDS[:24])
    labels, counts, _ = score(answers, born=born)
    assert labels["Cattell_Norm_Age"] == {"source": "default", "reason": reason, "norm_age": 14}
    assert labels["IQ_Number"] == check_score.iq_scores_ages[14][24][0] and counts == (24, 0, 26)


def test_a_missing_test_date_uses_the_default_age(score):
    labels = score(ALL_RIGHT, tested=None)[0]
    assert labels["Cattell_Norm_Age"] == {"source": "default", "reason": "test_date_missing", "norm_age": 14}


def test_the_default_age_can_never_meet_the_unconfirmed_norm(score):
    assert all(norms.NORMS[norms.DEFAULT_NORM_AGE].values())
    for count in range(51):
        score(right(*CATTELL_QUESTION_IDS[:count]), born=None)


def test_the_supported_ages_come_from_the_table():
    assert (min(norms.NORMS), max(norms.NORMS)) == (13, 16)
    assert all(list(column) == list(range(3, 44)) for column in norms.NORMS.values())


def test_legacy_v1_keeps_its_fixed_year_and_default_age(score):
    answers = right(*[q for q in CATTELL_QUESTION_IDS if q != 36][:24])
    table = check_score.iq_scores_ages
    for born, age in ((None, 14), ("1390", 13), ("1385", 14), ("1384", 15), ("1383", 16), ("2010", 13)):
        labels = score(answers, "legacy-v1", born)[0]
        assert labels["IQ_Number"] == table[age][24][0] and "Cattell_Norm_Age" not in labels
    assert score(answers, born="1389")[0]["IQ_Number"] == table[15][24][0]


def test_an_edited_birth_year_changes_a_later_scoring_and_the_basis_is_recorded(score):
    answers = right(*CATTELL_QUESTION_IDS[:26])
    first, corrected = score(answers, born="1391")[0], score(answers, born="1388")[0]
    assert (first["IQ_Number"], corrected["IQ_Number"]) == (136, 114)
    assert first["Cattell_Norm_Age"] == {
        "source": "calculated",
        "birth_year": 1391,
        "test_year": 1405,
        "age": 13,
        "norm_age": 13,
    }
    assert corrected["Cattell_Norm_Age"]["birth_year"] == 1388
    assert score(answers, born="1391")[0] == first


def test_the_recorded_basis_does_not_reach_the_field_calculation(score):
    runtime = get_runtime_provider("AG", "legacy-v2")
    labels = score(ALL_RIGHT)[0]
    plain = {key: value for key, value in labels.items() if key != "Cattell_Norm_Age"}
    assert runtime.calculate_report_data(dict(labels)) == runtime.calculate_report_data(plain)


# ----------------------------------------------------------------------------- IQ explanation


def test_every_norm_gets_the_explanation_of_its_own_level():
    explain = get_runtime_provider("AG", "legacy-v2").iq_text
    for column in norms.NORMS.values():
        for iq, level in filter(None, column.values()):
            assert explain(iq)[1] == level
    levels = {iq: explain(iq)[1] for iq in (84, 85, 99, 100, 109, 110, 119, 120, 131, 132)}
    assert list(levels.values()) == [-1, 0, 0, 1, 1, 2, 2, 3, 3, 4]


def test_only_iq_85_to_119_reads_differently_from_v1():
    explain = get_runtime_provider("AG", "legacy-v2").iq_text
    changed = [iq for iq in range(201) if explain(iq) != v1_reports.catel_info(iq)]
    assert changed == list(range(85, 120))
    assert get_runtime_provider("AG", "legacy-v1").iq_text is None


def test_report_1_uses_the_explanation_of_the_scoring_version(score):
    from helper.diagram.ag_report1 import build_chart_data
    from scheduler.scheduler import AGReportScheduler

    worker = object.__new__(AGReportScheduler)
    labels = score(right(*CATTELL_QUESTION_IDS[:22]))[0]  # IQ 109 at norm age 14
    chart = build_chart_data(labels)
    for version, sentence in (("legacy-v1", "به صورت تصادفی"), ("legacy-v2", "از ۵۰ درصد")):
        iq_text = get_runtime_provider("AG", version).iq_text
        info = worker._build_first_report_text(labels, "", "", chart, iq_text)
        assert sentence in info["#توضیحات_کتل"]


# ----------------------------------------------------------------------------- versions of attempts


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    QuizAttempt.__table__.create(engine)
    QuizQuestionAnswer.__table__.create(engine)
    QuizLabel.__table__.create(engine)
    Student.__table__.create(engine)
    with Session(engine) as opened:
        yield opened


def add(session, quiz_id, scoring, user=1, kind="AG", state=2):
    return save_attempt(session, user, kind, quiz_id, "legacy-v1", scoring, state, None, None)


def test_new_attempts_use_v2_and_started_ones_keep_v1(session):
    assert get_scoring_version("AG") == "legacy-v2" and get_scoring_version("SCL") == "legacy-v1"
    add(session, 1, "legacy-v1")
    for quiz in range(2, 8):  # finished after legacy-v2 was published
        assert add(session, quiz, "legacy-v2")["scoring_version"] == "legacy-v1"
    versions = list_completed_attempt_versions(session, 1, "AG")
    assert resolve_attempt_runtime("AG", versions) is get_runtime_provider("AG", "legacy-v1")

    for quiz in range(1, 8):
        assert add(session, quiz, "legacy-v2", user=2)["scoring_version"] == "legacy-v2"
    versions = list_completed_attempt_versions(session, 2, "AG")
    assert resolve_attempt_runtime("AG", versions) is get_runtime_provider("AG", "legacy-v2")

    # A repeated attempt has its own storage key and starts on the current version.
    add(session, 1, "v1", user=3, kind="PSY_ANX")
    assert add(session, 1, "v2", user=3, kind="PSY_ANX@2")["scoring_version"] == "v2"


# ----------------------------------------------------------------------------- impact query


def test_the_impact_query_counts_what_v2_corrects(session):
    cases = {
        1: right(4),  # nothing to correct except the unanswered count
        2: right(36),
        3: {question: KEYS[question][::-1] for question in PAIRS},
        4: right(36) | {19: KEYS[19][::-1], 4: [2, 3], 20: [1, 5, 2], 5: [3, None]},
        5: right(36) | {33: [2]},  # an older client that submitted examples
    }
    for user, answers in cases.items():
        attempt = add(session, 1, "legacy-v1", user=user)
        for question, value in answers.items():
            row = dict(user_id=user, quiz_kind="AG", quiz_id=1, question_id=question, answer_value=json.dumps(value))
            session.add(QuizQuestionAnswer(attempt_id=attempt["id"], **row))
    add(session, 1, "legacy-v2", user=6)
    add(session, 1, "legacy-v1", user=7, state=1)
    session.flush()
    query = (Path(__file__).resolve().parents[1] / "docs" / "cattell_v1_impact.sql").read_text()
    assert dict(session.execute(text(query)).mappings().one()) == {
        "completed_v1": 5,
        "raw_score_too_low": 4,
        "too_low_by_1": 2,
        "too_low_by_2_to_4": 1,
        "too_low_by_5_or_more": 1,
        "q36_correct_not_scored": 3,
        "with_reversed_pairs": 2,
        "with_merged_choices": 1,
        "with_null_choices": 1,
        "unanswered_overstated_by_11": 4,
        "examples_counted_as_wrong": 1,
    }


def test_the_age_impact_query_uses_the_same_ages_as_v2(session):
    born = {1: "1392", 2: "1391", 3: "1390", 4: "1389", 5: "1388", 6: "1383", 7: None, 8: "2010", 9: "1405"}
    tested = {user: datetime(2026, 12, 26) for user in born}
    born |= {10: "1390", 11: "1390"}
    tested |= {10: datetime(2026, 3, 20, 23), 11: datetime(2026, 3, 21)}  # either side of Nowruz 1405
    for user, year in born.items():
        session.add(Student(user_id=user, birth_date=year))
        add(session, 1, "legacy-v1", user=user)
        session.query(QuizAttempt).filter_by(user_id=user).one().created_time = tested[user]
        versions = dict(definition_version="legacy-v1", scoring_version="legacy-v1")
        session.add(
            QuizLabel(user_id=user, quiz_kind="AG", labels_json=json.dumps({"IQ_Number": 80 + user}), **versions)
        )
    session.flush()
    expected = {}
    for user, year in born.items():
        new = norms.norm_age(year, tested[user])
        if new["source"] == "default":
            continue
        shift = new["norm_age"] - min(max(1400 - int(year) - 1, 13), 16)
        expected[shift] = expected.get(shift, 0) + 1
    session.connection().connection.driver_connection.create_function(
        "JSON_VALUE", 2, lambda value, path: json.loads(value)[path[2:]] if value else None
    )
    query = (Path(__file__).resolve().parents[1] / "docs" / "cattell_v1_age_impact.sql").read_text()
    assert dict(session.execute(text(query)).mappings().one()) == {
        "completed_v1": 11,
        "birth_year_or_test_date_unusable": 3,
        "birth_year_missing": 1,
        "birth_year_1389": 1,
        "norm_age_unchanged": expected[0],
        "norm_age_1_older": expected[1],
        "norm_age_2_older": expected[2],
        "norm_age_3_older": expected[3],
        "lowest_text_shown_for_iq_85_to_119": 7,
    }


def test_v2_reads_the_birth_year_and_the_first_cattell_answer_from_the_database(session, monkeypatch):
    monkeypatch.setattr(norms, "session_scope", lambda: nullcontext(session))
    session.add(Student(user_id=1, birth_date="1390"))
    add(session, 1, "legacy-v2", state=1)
    row = session.query(QuizAttempt).one()
    row.created_time = datetime(2026, 3, 20, 12)  # started before Nowruz 1405, finished after it
    add(session, 1, "legacy-v2")
    add(session, 2, "legacy-v2")
    result = norms.student_norm_age(1)
    assert (result["source"], result["test_year"], result["norm_age"]) == ("calculated", 1404, 13)
    assert norms.student_norm_age(2)["reason"] == "birth_year_missing"
