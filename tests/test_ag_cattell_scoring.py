"""Cattell scoring legacy-v2 against legacy-v1, on synthetic answers and a synthetic database."""

from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from helper.db.sqlalchemy.models import QuizAttempt, QuizQuestionAnswer
from helper.db.sqlalchemy.queries.quiz import save_attempt
from helper.db.sqlalchemy.queries.scheduler_reports import list_completed_attempt_versions
from helper.quiz import check_score
from helper.quiz.quiz_data_extractor import get_private_quiz_info, get_quiz_info, get_scoring_version, real_question_ids
from helper.quiz.runtime_provider import get_runtime_provider, resolve_attempt_runtime
from quiz_packages.ag.legacy_v1.scoring import quiz_questions_answer_schema as V1
from quiz_packages.ag.legacy_v2.scoring import CATTELL_QUESTION_IDS, EXAMPLE_IDS
from quiz_packages.ag.legacy_v2.scoring import quiz_questions_answer_schema as V2
from quiz_packages.scl.legacy_v1.scoring import quiz_questions_answer_schema as SCL

SECTIONS = [[q["question_id"] for q in s["questions"]] for s in get_private_quiz_info(1, "AG")["sections"]]
KEYS = {q["question_id"]: [o for o, v in q["first_field_values"].items() if v == 1] for q in V1 if q["quiz_id"] == 1}
PAIRS = [question for question, key in KEYS.items() if len(key) == 2]
OTHER = {str(q["question_id"]): [next(iter(q["first_field_values"]))] for q in V1 if q["quiz_id"] != 1}


@pytest.fixture()
def score(monkeypatch):
    """score(answers, version, born) -> (labels, (correct, wrong, unanswered), noted missing ids)."""

    def run(answers, version="legacy-v2", born=None):
        stored = {**OTHER, **{str(question): list(value) for question, value in answers.items()}}
        monkeypatch.setattr(check_score, "session_scope", lambda: nullcontext(object()))
        monkeypatch.setattr(check_score, "get_student_birth_date", lambda **_kwargs: born)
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


def test_iq_never_falls_when_the_raw_score_rises(score):
    for born in ("1386", "1385", "1384", "1383"):  # norm ages 13 to 16
        questions = list(CATTELL_QUESTION_IDS)
        scores = [score(right(*questions[:count]), born=born)[0]["IQ_Number"] for count in range(51)]
        assert scores == sorted(scores) and scores[43] == 200
    assert (
        score(right(*CATTELL_QUESTION_IDS[:12], *range(19, 33), *range(37, 49), *range(52, 57)), "legacy-v1", "1384")[
            0
        ]["IQ_Number"]
        == 20
    )  # the published table's entry, kept for legacy-v1


def test_other_scales_are_the_same_in_both_versions(score):
    old, new = score(ALL_RIGHT, "legacy-v1")[0], score(ALL_RIGHT)[0]
    cattell = {"CATEL", "IQ_Number", "CATEL_Brain"}
    assert {k: v for k, v in old.items() if k not in cattell} == {k: v for k, v in new.items() if k not in cattell}


# ----------------------------------------------------------------------------- versions of attempts


@pytest.fixture()
def session():
    engine = create_engine("sqlite://")
    QuizAttempt.__table__.create(engine)
    QuizQuestionAnswer.__table__.create(engine)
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
