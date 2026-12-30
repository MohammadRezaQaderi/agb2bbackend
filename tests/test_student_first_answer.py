"""The first stored answer of a questionnaire: examples, timed sections, order and attempts.

The student client shows example questions but does not submit them, and it submits nothing for
a timed section that runs out unanswered. Real package definitions on a synthetic SQLite database.
"""

from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

import config
from helper import nama, nama_attempts
from helper.db.sqlalchemy.models import NamaPackageAttempt, QuizAttempt, QuizQuestionAnswer, Token
from helper.db.sqlalchemy.session import create_session
from helper.quiz.quiz_data_extractor import (
    get_quiz_info,
    opening_question_ids,
    real_question_ids,
    timeout_question_ids,
)
from routers import actions
from services.student import student_service
from tests.test_nama_attempts import (
    PKG,
    QUIZZES,
    env,  # noqa: F401  (fixture)
    permissions,
    run_attempt,
    start,
    start_next,
    student,
    submit,
)
from tests.test_nama_core import INS, STU_INS, allocate, data, db, q  # noqa: F401  (db is a fixture)

CATTELL = 1
CATTELL_EXAMPLES = [1, 2, 3, 17, 18, 33, 34, 35, 49, 50, 51]
ALL_QUIZZES = [(name, quiz) for name in nama.registry_packages() for quiz in nama_attempts.package_quiz_ids(name)]
USER_TOKEN = "synthetic-student-session"


@pytest.fixture()
def ag(env):  # noqa: F811
    """A NAMA student with an AG attempt just started."""
    permissions(STU_INS, "AG", start=1, report=1)
    return data(start(package="AG"))["attempt_id"]


def answer(question_id, attempt_id, quiz_id=CATTELL, package="AG", value=4):
    return submit(quiz_id, question_id, value, attempt_id, package=package)


def expire(quiz_id, attempt_id, question_id=61, package="AG", selected=()):
    request = {
        "quiz_kind": package,
        "quiz_id": quiz_id,
        "question_Number": question_id,
        "question_Answer": list(selected),
        "state": "time_expired",
        "attempt_id": attempt_id,
    }
    return student_service.submit_quiz_answer(request, student())


def quiz_state(engine, quiz_id=CATTELL, kind="AG"):
    rows = q(
        engine,
        select(QuizAttempt.state).where(
            QuizAttempt.user_id == STU_INS, QuizAttempt.quiz_kind == kind, QuizAttempt.quiz_id == quiz_id
        ),
    )
    return rows[0][0] if rows else None


def stored(engine):
    return [
        row[0] for row in q(engine, select(QuizQuestionAnswer.question_id).order_by(QuizQuestionAnswer.question_id))
    ]


# ----------------------------------------------------------------------------- definitions


def test_only_cattell_has_examples_and_timed_sections():
    """A new questionnaire with examples or timers must be reviewed against the opening rule."""
    examples, timed = {}, set()
    for name, quiz in ALL_QUIZZES:
        info = get_quiz_info(quiz, name)
        ids = [x["question_id"] for s in info["sections"] for x in s["questions"] if x.get("is_example")]
        if ids:
            examples[(name, quiz)] = ids
        if any(section["time"] for section in info["sections"]):
            timed.add((name, quiz))
    assert examples == {("AG", CATTELL): CATTELL_EXAMPLES}
    assert timed == {("AG", CATTELL)}


@pytest.mark.parametrize(("package", "quiz"), ALL_QUIZZES)
def test_every_questionnaire_can_be_opened_at_its_first_real_question(package, quiz):
    info = get_quiz_info(quiz, package)
    questions = nama_attempts.quiz_question_ids(package, quiz)
    opening = opening_question_ids(info)
    assert {questions[0], real_question_ids(info)[0]} <= opening
    if (package, quiz) == ("AG", CATTELL):
        assert opening == {1, 4, 19, 36, 52}
    else:
        assert opening == {questions[0]}
    assert real_question_ids(info)[-1] == questions[-1]


def _quiz(*sections):
    number, built = 0, []
    for time, kinds in sections:
        questions = []
        for kind in kinds:
            number += 1
            questions.append({"question_id": number, **({"is_example": True} if kind == "e" else {})})
        built.append({"time": time, "questions": questions})
    return {"sections": built}


@pytest.mark.parametrize(
    ("quiz", "opening"),
    [
        (_quiz(("", "qq")), {1}),
        (_quiz(("", "eqq")), {1, 2}),  # examples in the same section as real questions
        (_quiz(("", "e"), ("", "eqq"), ("", "q")), {1, 3}),  # stops at the first untimed real section
        (_quiz((60.0, "qq"), ("", "qq"), ("", "q")), {1, 3}),  # a timed section can run out
        (_quiz(("", "qe")), {1}),
        ({"sections": []}, set()),
        (None, set()),
    ],
)
def test_the_opening_rule_follows_the_structure(quiz, opening):
    assert opening_question_ids(quiz) == opening


# ----------------------------------------------------------------------------- the regression


def test_the_reported_request_is_accepted(ag, env, monkeypatch):  # noqa: F811
    """The exact body from the test server, through the real route and token check."""
    session = create_session()
    session.add(Token(user_id=STU_INS, token=USER_TOKEN))
    session.commit()
    session.close()
    app = FastAPI()
    app.include_router(actions.router)
    body = {
        "action_type": "ags_change_quiz_answer",
        "request_data": {
            "quiz_kind": "ag",
            "quiz_id": 1,
            "question_Answer": [4],
            "question_Number": 4,
            "last_question_id": 61,
            "state": "",
            "attempt_id": ag,
            "user_id": STU_INS,
            "token": USER_TOKEN,
        },
    }
    response = TestClient(app).post("/ags_api/update_request", json=body).json()
    assert response["status"] == 200 and response["tracking_code"], response
    assert stored(env["db"]) == [4] and quiz_state(env["db"]) == 1


def test_cattell_completes_without_its_examples(ag, env):  # noqa: F811
    real = real_question_ids(get_quiz_info(CATTELL, "AG"))
    assert len(real) == 50
    for question in real:
        assert quiz_state(env["db"]) in (None, 1)
        assert answer(question, ag)[0]
    assert stored(env["db"]) == real and quiz_state(env["db"]) == 2
    assert answer(4, ag)[2] == nama.MESSAGES["quiz_completed"]
    assert answer(62, ag, quiz_id=2)[0]  # the next questionnaire opens


def test_an_older_client_that_submits_examples_still_works(ag, env):  # noqa: F811
    for question in (1, 2, 3, 4):
        assert answer(question, ag)[0]
    assert stored(env["db"]) == [1, 2, 3, 4]


@pytest.mark.parametrize("question", [2, 3, 5, 16, 17, 20, 61])
def test_other_questions_cannot_open_cattell(ag, env, question):  # noqa: F811
    token, _, message = answer(question, ag)
    assert token is None and message == nama.MESSAGES["question_order"]
    assert quiz_state(env["db"]) is None and stored(env["db"]) == []


# ----------------------------------------------------------------------------- timeouts


@pytest.mark.parametrize("question", [19, 36, 52])
def test_a_later_section_can_open_after_timed_sections_ran_out(ag, env, question):  # noqa: F811
    assert answer(question, ag)[0]
    assert stored(env["db"]) == [question] and quiz_state(env["db"]) == 1


def test_the_last_section_running_out_finishes_the_questionnaire(ag, env):  # noqa: F811
    assert answer(4, ag)[0]
    token, _, message = expire(CATTELL, ag)
    assert token and "اتمام زمان" in message
    assert quiz_state(env["db"]) == 2 and stored(env["db"]) == [4]


def test_every_timed_section_running_out_still_opens_the_next_questionnaire(ag, env):  # noqa: F811
    assert expire(CATTELL, ag, question_id=52)[0]
    assert quiz_state(env["db"]) == 2 and stored(env["db"]) == []
    assert answer(62, ag, quiz_id=2)[0]


def test_cattell_without_any_answer_is_dated_when_its_last_timer_ends(ag, env, monkeypatch):  # noqa: F811
    """The scorer takes the test year from this row (quiz_packages/ag/legacy_v2/norms.py)."""
    from quiz_packages.ag.legacy_v2 import norms

    before = datetime.now()
    assert expire(CATTELL, ag)[0] and stored(env["db"]) == []
    created = q(env["db"], select(QuizAttempt.created_time).where(QuizAttempt.user_id == STU_INS))[0][0]
    assert before <= created <= datetime.now()
    monkeypatch.setattr(norms, "session_scope", create_session)
    monkeypatch.setattr(norms, "get_student_birth_date", lambda **_kwargs: "1390")
    assert norms.student_norm_age(STU_INS) == norms.norm_age("1390", created)
    assert expire(CATTELL, ag)[0]  # a retry does not move the date
    assert q(env["db"], select(QuizAttempt.created_time).where(QuizAttempt.user_id == STU_INS)) == [(created,)]


def answer_values(engine):
    rows = q(engine, select(QuizQuestionAnswer.question_id, QuizQuestionAnswer.answer_value))
    return {question: json.loads(value) for question, value in rows}


def test_the_selection_pending_when_the_last_timer_ends_is_kept(ag, env):  # noqa: F811
    assert answer(52, ag, value=2)[0]
    assert expire(CATTELL, ag, 53, selected=[1])[0]
    assert answer_values(env["db"]) == {52: [2], 53: [1]} and quiz_state(env["db"]) == 2


@pytest.mark.parametrize("selected", [[], [None], [9], [1, 2], [1, 1], ["1"], [True]])
def test_a_timeout_never_replaces_a_stored_answer_with_a_bad_one(ag, env, selected):  # noqa: F811
    assert answer(52, ag, value=2)[0]
    assert expire(CATTELL, ag, 52, selected=selected)[0]
    assert answer_values(env["db"]) == {52: [2]} and quiz_state(env["db"]) == 2


def test_a_retried_timeout_succeeds_and_changes_nothing(ag, env):  # noqa: F811
    assert expire(CATTELL, ag, 53, selected=[1])[0]
    assert expire(CATTELL, ag, 53, selected=[2])[0]  # the first reply was lost
    assert answer_values(env["db"]) == {53: [1]}
    assert answer(53, ag)[2] == nama.MESSAGES["quiz_completed"]  # an ordinary answer stays refused
    assert answer(62, ag, quiz_id=2)[0]


@pytest.mark.parametrize("question", [1, 4, 16, 19, 36, 48, 51])
def test_a_timeout_before_the_last_section_cannot_finish_cattell(ag, env, question):  # noqa: F811
    assert answer(4, ag)[0]
    assert expire(CATTELL, ag, question)[2] == nama.MESSAGES["timeout_not_allowed"]
    assert quiz_state(env["db"]) == 1 and stored(env["db"]) == [4]


def test_an_untimed_questionnaire_cannot_time_out(ag, env):  # noqa: F811
    assert expire(CATTELL, ag)[0]
    assert expire(2, ag, 62)[2] == nama.MESSAGES["timeout_not_allowed"]
    assert quiz_state(env["db"], 2) is None
    assert answer(62, ag, quiz_id=2)[0]
    assert expire(2, ag, 141)[2] == nama.MESSAGES["timeout_not_allowed"]
    assert quiz_state(env["db"], 2) == 1
    assert expire(2, ag, 61)[2] == nama.MESSAGES["invalid_question"]


def test_only_the_last_section_of_cattell_can_time_out():
    allowed = {(name, quiz): timeout_question_ids(get_quiz_info(quiz, name)) for name, quiz in ALL_QUIZZES}
    assert {key: ids for key, ids in allowed.items() if ids} == {("AG", CATTELL): set(range(52, 62))}


def test_a_timeout_needs_the_students_own_active_attempt(ag, env):  # noqa: F811
    other = {"user_id": STU_INS + 1, "phone": "x", "role": "stu"}
    request = {"quiz_kind": "AG", "quiz_id": 1, "question_Number": 61, "state": "time_expired", "attempt_id": ag}
    data(allocate(STU_INS + 1))
    permissions(STU_INS + 1, "AG", start=1)
    assert student_service.submit_quiz_answer(request, other)[2] == nama.MESSAGES["attempt_not_found"]
    assert quiz_state(env["db"]) is None


# ----------------------------------------------------------------------------- order and validation


def test_invalid_requests_say_what_is_wrong(ag, env):  # noqa: F811
    assert answer(62, ag)[2] == nama.MESSAGES["invalid_question"]  # belongs to questionnaire 2
    assert answer(1, ag, quiz_id=99)[2] == nama.MESSAGES["invalid_quiz"]
    assert answer(62, ag, quiz_id=2)[2] == nama.MESSAGES["quiz_order"]
    assert answer(4, ag)[0]
    assert answer(62, ag, quiz_id=2)[2] == nama.MESSAGES["quiz_order"]  # Cattell is unfinished
    assert expire(CATTELL, ag)[0]
    assert answer(63, ag, quiz_id=2)[2] == nama.MESSAGES["question_order"]  # no examples: starts at 62
    messages = [nama.MESSAGES[code] for code in ("invalid_quiz", "invalid_question", "quiz_order", "question_order")]
    assert len(set(messages)) == 4
    assert stored(env["db"]) == [4]


def test_another_package_cannot_use_the_attempt(ag):
    assert answer(1, ag, package="SCL")[2] in (nama.MESSAGES["start_disabled"], nama.MESSAGES["attempt_not_found"])
    permissions(STU_INS, "SCL", start=1)
    assert answer(1, ag, package="SCL")[2] == nama.MESSAGES["attempt_not_found"]


# ----------------------------------------------------------------------------- attempts


@pytest.mark.parametrize("quiz_one_done", [False, True])
def test_a_migrated_attempt_continues_where_it_stopped(env, quiz_one_done):  # noqa: F811
    permissions(STU_INS, "AG", start=1)
    session = create_session()
    session.add(
        QuizAttempt(
            user_id=STU_INS,
            quiz_kind="AG",
            quiz_id=CATTELL,
            definition_version="v",
            scoring_version="v",
            state=2 if quiz_one_done else 1,
        )
    )
    session.commit()
    session.close()
    attempt_id = data(start(package="AG"))["attempt_id"]
    assert q(env["db"], select(NamaPackageAttempt.origin)) == [("legacy_adopted",)]
    if quiz_one_done:
        assert answer(4, attempt_id)[2] == nama.MESSAGES["quiz_completed"]
        assert answer(62, attempt_id, quiz_id=2)[0]
    else:
        assert answer(20, attempt_id)[0]  # already open: any of its questions
        assert answer(62, attempt_id, quiz_id=2)[2] == nama.MESSAGES["quiz_order"]


def test_a_repeated_psy_attempt_keeps_the_same_rules(env):  # noqa: F811
    first = run_attempt(1)
    second = start_next()["attempt_id"]
    opening = nama_attempts.quiz_question_ids(PKG, QUIZZES[0])
    count = q(env["db"], select(func.count()).select_from(QuizQuestionAnswer))
    later = nama_attempts.quiz_question_ids(PKG, QUIZZES[1])[0]
    assert submit(QUIZZES[0], opening[1], 1, second)[2] == nama.MESSAGES["question_order"]
    assert submit(QUIZZES[1], later, 1, second)[2] == nama.MESSAGES["quiz_order"]
    assert submit(QUIZZES[0], opening[0], 1, first["attempt_id"])[2] == nama.MESSAGES["attempt_not_active"]
    assert q(env["db"], select(func.count()).select_from(QuizQuestionAnswer)) == count
    assert submit(QUIZZES[0], opening[0], 1, second)[0]
    assert quiz_state(env["db"], QUIZZES[0], f"{PKG}@2") == 1


# ----------------------------------------------------------------------------- NAMA off


@pytest.fixture()
def legacy(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "NAMA_ENABLED", False)
    monkeypatch.setattr(student_service, "_load_student_access", lambda _user: {"AG": {"permission": 1, "limit": 0}})
    monkeypatch.setattr(student_service, "_enqueue_result_generation", Mock())
    return db


@pytest.mark.parametrize("opened", [True, False])
def test_the_legacy_path_finishes_a_timeout_once(legacy, opened):
    if opened:
        assert submit(CATTELL, 4, 2, package="AG")[0]
    assert expire(CATTELL, None, 53, selected=[1])[0]
    assert expire(CATTELL, None, 53, selected=[2])[0]
    assert quiz_state(legacy) == 2  # also when nothing had been stored before
    assert answer_values(legacy) == ({4: [2]} if opened else {}) | {53: [1]}


@pytest.mark.parametrize(("quiz", "question"), [(CATTELL, 4), (CATTELL, 48), (2, 62), (2, 141)])
def test_the_legacy_path_refuses_other_timeouts(legacy, quiz, question):
    assert expire(quiz, None, question)[2] == nama.MESSAGES["timeout_not_allowed"]
    assert quiz_state(legacy, quiz) is None


@pytest.mark.parametrize(("question", "accepted"), [(4, True), (1, True), (19, True), (5, False), (61, False)])
def test_the_legacy_path_uses_the_same_rule(legacy, question, accepted):
    token, _, message = submit(CATTELL, question, 4, package="AG")
    assert bool(token) is accepted
    assert stored(legacy) == ([question] if accepted else [])
    if not accepted:
        assert message == nama.MESSAGES["question_order"]
