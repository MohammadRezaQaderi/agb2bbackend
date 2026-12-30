# ruff: noqa: F811  (pytest fixtures imported from the NAMA test modules)
"""NAMA-10: response-quality indicators per package attempt.

Synthetic students on the isolated SQLite database of the NAMA tests; questionnaire
definitions come from the real registry. No real answers, names or phone numbers.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

from sqlalchemy import func, select, text, update

import services.nama_service as service
from helper import nama_attempts, nama_quality
from helper.db import nama_migration
from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.models import (
    NamaAssignment,
    NamaAttemptQuality,
    NamaEntitlement,
    NamaPackageAttempt,
    QuizAttempt,
    QuizQuestionAnswer,
)
from helper.nama_quality import AnswerRow, QuestionRule, evaluate_questionnaire
from helper.quiz.answer_store import encode_answer_value
from helper.quiz.quiz_data_extractor import get_private_quiz_info
from helper.quiz_engine import quiz_package_registry
from services.other import other_gateway
from tests.test_nama_attempts import (  # noqa: F401  (fixtures)
    PHONE,
    PKG,
    client,
    download,
    drain,
    env,
    permissions,
    run_attempt,
    scheduler,
    start,
    start_next,
    student,
    submit,
)
from tests.test_nama_conversion import convert, world  # noqa: F401  (fixture)
from tests.test_nama_core import CON, INS, OTHER_INS, STU_INS, actor, data, db, q  # noqa: F401

T0 = datetime(2026, 1, 10, 9, 0, 0)
SCALE = ("text", tuple((i, f"o{i}") for i in range(1, 6)))


# ----------------------------------------------------------------------------- pure criteria


def scale_rules(count, scale=SCALE, start_id=1):
    ids = frozenset(answer_id for answer_id, _ in scale[1])
    return {qid: QuestionRule(qid, ids, True, scale) for qid in range(start_id, start_id + count)}


def rows(values, seconds_apart, start=T0, start_id=1):
    """One stored answer per question, ``seconds_apart`` between consecutive answers."""
    return [
        AnswerRow(
            start_id + index,
            encode_answer_value([value]),
            start + timedelta(seconds=index * seconds_apart),
            start + timedelta(seconds=index * seconds_apart),
            index + 1,
        )
        for index, value in enumerate(values)
    ]


VARIED = [1, 2, 3, 4, 5, 1, 2, 3, 4, 5]


def test_fast_responses_threshold_is_strictly_below_fifteen_seconds():
    rules = scale_rules(10)
    # (last - first) / answered: 9 gaps over 10 answers.
    for gap, flagged in ((16.0, True), (15.0 * 10 / 9, False), (17.0, False)):
        result = evaluate_questionnaire(1, rules, rows(VARIED, gap))
        expected = round(gap * 9 / 10, 3)
        assert result.average_response_seconds == expected
        assert result.fast_responses is flagged, gap
    assert evaluate_questionnaire(1, rules, rows(VARIED, 15.0 * 10 / 9)).average_response_seconds == 15.0


def test_repeated_answers_threshold_is_three_quarters_or_more():
    rules = scale_rules(8)
    for values, ratio, flagged in (
        ([1, 1, 1, 1, 1, 2, 3, 4], 0.625, False),
        ([1, 1, 1, 1, 1, 1, 2, 3], 0.75, True),
        ([1, 1, 1, 1, 1, 1, 1, 2], 0.875, True),
    ):
        result = evaluate_questionnaire(1, rules, rows(values, 30))
        assert result.repeated_answer_ratio == ratio
        assert result.repeated_answers is flagged
        assert result.status == ("flagged" if flagged else "confirmed_clear")


def test_both_neither_and_one_criterion():
    rules = scale_rules(10)
    both = evaluate_questionnaire(1, rules, rows([3] * 10, 2))
    assert (both.fast_responses, both.repeated_answers, both.status) == (True, True, "flagged")
    neither = evaluate_questionnaire(1, rules, rows(VARIED, 30))
    assert (neither.fast_responses, neither.repeated_answers, neither.status) == (False, False, "confirmed_clear")
    only_fast = evaluate_questionnaire(1, rules, rows(VARIED, 2))
    assert (only_fast.fast_responses, only_fast.repeated_answers) == (True, False)


def test_missing_invalid_or_zero_timestamps_never_produce_a_duration():
    rules = scale_rules(10)
    missing = rows(VARIED, 30)
    missing[4].created_time = None
    missing[4].edited_time = None
    result = evaluate_questionnaire(1, rules, missing)
    assert result.average_response_seconds is None and result.fast_responses is None
    assert "missing_timestamps" in result.notes and result.status == "not_evaluated"

    same_instant = rows(VARIED, 0)
    result = evaluate_questionnaire(1, rules, same_instant)
    assert result.fast_responses is None and "unreliable_timestamps" in result.notes

    inverted = rows(VARIED, 30)
    inverted[0].edited_time = inverted[0].created_time - timedelta(days=1)
    result = evaluate_questionnaire(1, rules, inverted)
    assert result.fast_responses is None and result.status == "not_evaluated"

    single = evaluate_questionnaire(1, rules, rows([1], 30))
    assert single.fast_responses is None and "too_few_answers" in single.notes


def test_revisions_and_duplicate_rows_count_once_with_the_last_value():
    rules = scale_rules(8)
    answers = rows([1, 2, 3, 4, 5, 1, 2, 3], 2)  # fast and varied
    # A revision of question 1 one hour later: still one answer, the span covers the edit.
    answers[0].value = encode_answer_value([5])
    answers[0].edited_time = T0 + timedelta(hours=1)
    # A duplicate legacy row for question 2: the later write is the stored answer.
    answers.append(AnswerRow(2, encode_answer_value([5]), T0, T0 + timedelta(seconds=5), 99))
    result = evaluate_questionnaire(1, rules, answers)
    assert result.answered == 8 and "duplicate_answer_rows" in result.notes
    assert result.average_response_seconds == round(3600 / 8, 3) and result.fast_responses is False
    assert result.repeated_answer_ratio == 3 / 8  # option 5 three times (q1, q2, q5)


def test_scales_are_never_mixed_and_non_comparable_answers_are_ignored():
    binary = ("text", ((1, "yes"), (2, "no")))
    rules = {**scale_rules(5), **scale_rules(5, binary, start_id=6)}
    # Each scale on its own is varied (3 of 5): positions are not compared across scales.
    values = [1, 1, 1, 2, 3, 2, 2, 2, 1, 1]
    result = evaluate_questionnaire(1, rules, rows(values, 30))
    assert result.repeated_answer_ratio == 0.6 and result.repeated_answers is False
    # Multi-select, free text and unknown option ids are not comparable answers.
    rules[20] = QuestionRule(20, frozenset({1, 2, 3}), False, None)
    extra = [
        AnswerRow(20, encode_answer_value([1, 2]), T0, T0, 50),
        AnswerRow(1, json.dumps("free text"), T0, T0 + timedelta(hours=1), 51),  # later write wins
        AnswerRow(2, encode_answer_value([9]), T0, T0 + timedelta(hours=1), 52),
    ]
    result = evaluate_questionnaire(1, rules, rows(values, 30) + extra)
    assert {"non_option_answer", "unknown_option"} <= set(result.notes)
    assert result.comparable == 8  # questions 1 and 2 dropped, the multi-select ignored


def test_registry_definitions_define_the_comparable_scales():
    rules = nama_quality.questionnaire_rules(get_private_quiz_info(1, "PSY_MBTI"))
    assert rules and all(rule.scale is None for rule in rules.values())  # forced-choice pairs
    ag5 = nama_quality.questionnaire_rules(get_private_quiz_info(5, "AG"))
    multi = [rule for rule in ag5.values() if not rule.single_choice]
    assert multi and all(rule.scale is None for rule in multi)
    neo = nama_quality.questionnaire_rules(get_private_quiz_info(1, "PSY_NEO"))
    assert len({rule.scale for rule in neo.values()}) == 1 and None not in {rule.scale for rule in neo.values()}
    # Without a comparable scale only criterion A decides.
    result = evaluate_questionnaire(1, rules, rows([1] * 5, 30, start_id=min(rules)))
    assert result.repeated_applicable is False and result.status == "confirmed_clear"


def test_attempt_is_flagged_by_one_questionnaire_and_clear_only_when_all_are():
    rules = scale_rules(10)
    clear = [evaluate_questionnaire(quiz_id, rules, rows(VARIED, 30)) for quiz_id in range(1, 8)]
    assert nama_quality.combine(clear, list(range(1, 8))).status == "confirmed_clear"
    mixed = clear[:6] + [evaluate_questionnaire(7, rules, rows([2] * 10, 30))]
    combined = nama_quality.combine(mixed, list(range(1, 8)))
    assert (combined.status, combined.fast_responses, combined.repeated_answers) == ("flagged", False, True)
    assert nama_quality.combine(clear[:6], list(range(1, 8))).status == "not_evaluated"  # one missing
    unknown = nama_quality.combine([], [])
    assert unknown.status == "not_evaluated" and unknown.details["reason"] == "package_not_registered"


# ----------------------------------------------------------------------------- stored attempts


def _entitlement(session, package):
    row = session.execute(
        select(NamaEntitlement).where(NamaEntitlement.stu_user_id == STU_INS, NamaEntitlement.package_name == package)
    ).scalar_one_or_none()
    if row is None:
        assignment = session.execute(select(NamaAssignment).where(NamaAssignment.stu_user_id == STU_INS)).scalar_one()
        row = NamaEntitlement(
            assignment_id=assignment.id, stu_user_id=STU_INS, package_name=package, attempts_allowed=4
        )
        session.add(row)
        session.flush()
    return row


def make_attempt(package, attempt_no=1, *, fast_quizzes=(), same_quizzes=(), skip_quizzes=(), report="pending"):
    """A completed attempt with stored answers; chosen questionnaires answered fast or same."""
    kind = package if attempt_no == 1 else f"{package}@{attempt_no}"
    with session_scope() as session:
        attempt = NamaPackageAttempt(
            stu_user_id=STU_INS,
            package_name=package,
            attempt_no=attempt_no,
            storage_kind=kind,
            entitlement_id=_entitlement(session, package).id,
            state="completed",
            completed_at=T0,
            report_status=report,
        )
        session.add(attempt)
        session.flush()
        for quiz_id in nama_attempts.package_quiz_ids(package):
            if quiz_id in skip_quizzes:
                continue
            row = QuizAttempt(
                user_id=STU_INS,
                quiz_kind=kind,
                quiz_id=quiz_id,
                definition_version="legacy-v1",
                scoring_version="legacy-v1",
                state=2,
            )
            session.add(row)
            session.flush()
            rules = nama_quality.questionnaire_rules(get_private_quiz_info(quiz_id, package))
            gap = 2 if quiz_id in fast_quizzes else 40
            for index, (question_id, rule) in enumerate(sorted(rules.items())):
                options = sorted(rule.option_ids)
                value = options[0] if quiz_id in same_quizzes else options[index % len(options)]
                stamp = T0 + timedelta(seconds=index * gap)
                session.add(
                    QuizQuestionAnswer(
                        attempt_id=row.id,
                        user_id=STU_INS,
                        quiz_kind=kind,
                        quiz_id=quiz_id,
                        question_id=question_id,
                        answer_value=encode_answer_value([value]),
                        created_time=stamp,
                        edited_time=stamp,
                    )
                )
        return attempt.id


def stored(attempt_id):
    with session_scope() as session:
        row = session.execute(
            select(NamaAttemptQuality).where(NamaAttemptQuality.attempt_id == attempt_id)
        ).scalar_one_or_none()
        return None if row is None else (row.status, row.fast_responses, row.repeated_answers)


def evaluate(attempt_id):
    return nama_quality.ensure_evaluated(session_scope, attempt_id)


def test_one_flagged_questionnaire_flags_an_ag_or_scl_attempt(env):
    ag = nama_attempts.package_quiz_ids("AG")
    scl = nama_attempts.package_quiz_ids("SCL")
    assert len(ag) == 7 and len(scl) == 4
    clear_ag = make_attempt("AG")
    assert evaluate(clear_ag) == "confirmed_clear"
    fast_scl = make_attempt("SCL", fast_quizzes={scl[2]})
    assert evaluate(fast_scl) == "flagged" and stored(fast_scl) == ("flagged", True, False)
    with session_scope() as session:
        details = json.loads(
            session.execute(
                select(NamaAttemptQuality.details_json).where(NamaAttemptQuality.attempt_id == fast_scl)
            ).scalar_one()
        )
    statuses = {item["quiz_id"]: item["status"] for item in details["questionnaires"]}
    assert statuses == {quiz_id: "flagged" if quiz_id == scl[2] else "confirmed_clear" for quiz_id in scl}
    assert "answer_value" not in json.dumps(details)  # aggregates only, no answers
    assert stored(clear_ag) == ("confirmed_clear", False, False)


def test_ag_attempt_with_one_repeated_questionnaire_among_seven(env):
    ag = nama_attempts.package_quiz_ids("AG")
    attempt = make_attempt("AG", same_quizzes={ag[3]})
    assert evaluate(attempt) == "flagged" and stored(attempt) == ("flagged", False, True)


def test_every_registered_psy_package_and_attempt_is_independent(env):
    psy = [name for name in quiz_package_registry.package_names() if name.startswith("PSY_")]
    assert len(psy) >= 14  # every registered package, whatever the registry holds
    target = psy[len(psy) // 2]
    ids = {}
    for package in psy:
        ids[(package, 1)] = make_attempt(package, 1)
        ids[(package, 2)] = make_attempt(
            package, 2, fast_quizzes=set(nama_attempts.package_quiz_ids(package)) if package == target else ()
        )
    for key, attempt_id in ids.items():
        evaluate(attempt_id)
    results = {key: stored(attempt_id)[0] for key, attempt_id in ids.items()}
    assert results == {key: "flagged" if key == (target, 2) else "confirmed_clear" for key in ids}
    with session_scope() as session:
        assert session.execute(select(func.count()).select_from(NamaAttemptQuality)).scalar_one() == len(ids)


def test_future_registry_package_is_evaluated_from_its_own_definition(env, monkeypatch):
    definition = {
        "quiz_id": 1,
        "sections": [
            {
                "questions": [
                    {
                        "question_id": n,
                        "max_answer_select": 1,
                        "answers_type": "text",
                        "answers": [{"answer_id": i, "answer_text": f"f{i}"} for i in (1, 2, 3)],
                    }
                    for n in range(1, 9)
                ]
            }
        ],
    }

    class FutureProvider:
        package_name = "PSY_FUTURE_TEST"
        definition_version = scoring_version = "v1"

        def list_quiz_summaries(self):
            return [{"id": 1, "quizName": "future"}]

        def get_quiz(self, quiz_id):
            return definition if quiz_id == 1 else None

    monkeypatch.setitem(quiz_package_registry._providers, "PSY_FUTURE_TEST", FutureProvider())
    attempt = make_attempt("PSY_FUTURE_TEST", same_quizzes={1})
    assert evaluate(attempt) == "flagged" and stored(attempt) == ("flagged", False, True)


def test_missing_questionnaire_is_not_evaluated_and_never_clear(env):
    attempt = make_attempt("PSY_OCD", skip_quizzes={nama_attempts.package_quiz_ids("PSY_OCD")[0]})
    assert evaluate(attempt) == "not_evaluated"


def test_concurrent_evaluations_store_exactly_one_row(env):
    from tests.test_nama_core import _race

    attempt = make_attempt("PSY_OCD", fast_quizzes=set(nama_attempts.package_quiz_ids("PSY_OCD")))
    results = _race([lambda: evaluate(attempt) for _ in range(6)])
    assert {result for result in results} == {"flagged"}
    with session_scope() as session:
        count = session.execute(
            select(func.count()).select_from(NamaAttemptQuality).where(NamaAttemptQuality.attempt_id == attempt)
        ).scalar_one()
    assert count == 1


def test_retries_keep_a_completed_outcome_and_retry_an_unevaluated_one(env, monkeypatch):
    attempt = make_attempt("PSY_OCD", fast_quizzes=set(nama_attempts.package_quiz_ids("PSY_OCD")))
    assert evaluate(attempt) == "flagged"
    # Even if the stored answers changed, an ordinary regeneration keeps the outcome.
    with session_scope() as session:
        session.execute(update(QuizQuestionAnswer).values(edited_time=T0 + timedelta(days=1)))
    assert evaluate(attempt) == "flagged" and stored(attempt)[0] == "flagged"

    other = make_attempt("PSY_DEP")
    with monkeypatch.context() as patched:
        patched.setattr(nama_quality, "evaluate_attempt", lambda *_: (_ for _ in ()).throw(RuntimeError("boom")))
        assert evaluate(other) == "not_evaluated"
    with session_scope() as session:
        details = session.execute(
            select(NamaAttemptQuality.details_json).where(NamaAttemptQuality.attempt_id == other)
        ).scalar_one()
    assert json.loads(details)["reason"] == "evaluation_error"
    assert evaluate(other) == "confirmed_clear"  # the retry replaces the unevaluated row


def test_reads_degrade_to_not_evaluated_without_the_table(env, monkeypatch):
    attempt = make_attempt("PSY_OCD")
    monkeypatch.setattr(nama_quality, "_table_ok", False)
    monkeypatch.setattr(nama_quality, "inspect", lambda _bind: type("I", (), {"has_table": lambda *_: False})())
    assert evaluate(attempt) is None
    with session_scope() as session:
        assert nama_quality.views_for(session, [attempt]) == {attempt: {"status": "not_evaluated", "reasons": []}}


# ----------------------------------------------------------------------------- report workflow and API


def _space_answers(storage_kind, seconds):
    """Spread the answers of an attempt as if answered ``seconds`` apart."""
    with session_scope() as session:
        answers = session.execute(
            select(QuizQuestionAnswer)
            .where(QuizQuestionAnswer.quiz_kind == storage_kind)
            .order_by(QuizQuestionAnswer.quiz_id, QuizQuestionAnswer.question_id)
        ).scalars()
        for index, answer in enumerate(answers):
            answer.created_time = answer.edited_time = T0 + timedelta(seconds=index * seconds)


def _answer_varied(attempt_id):
    for quiz_id in nama_attempts.package_quiz_ids(PKG):
        rules = nama_quality.questionnaire_rules(get_private_quiz_info(quiz_id, PKG))
        for index, question_id in enumerate(nama_attempts.quiz_question_ids(PKG, quiz_id)):
            options = sorted(rules[question_id].option_ids)
            token, _, message = submit(quiz_id, question_id, options[index % len(options)], attempt_id)
            assert token is not None, message


def _manager_catalog(stu=STU_INS, who=("con", CON), package=PKG):
    return other_gateway.get_student_report_catalog({"student_id": stu, "package_name": package}, actor(*who))


def test_report_workflow_evaluates_each_attempt_and_only_managers_see_it(env, scheduler):
    run_attempt(1)  # one option everywhere, answered instantly
    drain(scheduler)
    second = start_next()
    _answer_varied(second["attempt_id"])
    _space_answers(f"{PKG}@2", 40)
    drain(scheduler)

    managed = {
        item["attempt_no"]: item
        for item in data(service.get_student_history({"stu_id": STU_INS, "package": PKG}, actor("con", CON)))[
            "packages"
        ][0]["attempts"]
    }
    assert managed[1]["quality"] == {"status": "flagged", "reasons": ["fast_responses", "repeated_answers"]}
    assert managed[2]["quality"] == {"status": "confirmed_clear", "reasons": []}
    assert all(item["report_status"] == "ready" for item in managed.values())  # never blocked

    own = data(service.student_get_history({"package": PKG}, student()))["packages"][0]["attempts"]
    assert all("quality" not in item for item in own)

    catalog = data(_manager_catalog())
    reports = [report for product in catalog["products"] for report in product["reports"]]
    assert reports and all(
        report["quality"] == {"attempt_no": 2, "status": "confirmed_clear", "reasons": []} for report in reports
    )


def test_students_and_other_tenants_never_receive_quality(env, scheduler):
    from services.student import student_service

    run_attempt(1)
    drain(scheduler)
    assert _manager_catalog(who=("stu", STU_INS))["error"]  # the role is refused outright
    foreign = _manager_catalog(who=("ins", OTHER_INS))
    assert foreign["error"] and "quality" not in json.dumps(foreign, ensure_ascii=False, default=str)
    assert service.get_student_history({"stu_id": STU_INS}, actor("ins", OTHER_INS))["error_code"] == (
        "student_not_found"
    )
    _, own_catalog, _ = student_service.select_student_report_catalog({}, student())
    assert own_catalog["products"]  # the student's own catalog is served, without quality
    assert "quality" not in json.dumps(own_catalog, ensure_ascii=False, default=str)
    assert "quality" not in json.dumps(service.student_get_history({}, student()), ensure_ascii=False, default=str)


def test_a_flag_never_blocks_downloads(env, client):
    with session_scope() as session:
        assert set(session.execute(select(NamaAttemptQuality.status)).scalars()) == {"flagged"}
    assert download(client, "con", attempt_no=1, prefix="ag_api").status_code == 200
    assert download(client, "stu", attempt_no=2).status_code == 200


def test_quality_failure_keeps_the_report_and_its_scores(env, scheduler, monkeypatch):
    monkeypatch.setattr(nama_quality, "evaluate_attempt", lambda *_: (_ for _ in ()).throw(RuntimeError("boom")))
    run_attempt(1)
    drain(scheduler)
    assert [row[0] for row in q(env["db"], select(NamaPackageAttempt.report_status))] == ["ready"]
    assert [row[0] for row in q(env["db"], select(NamaAttemptQuality.status))] == ["not_evaluated"]
    assert scheduler.rendered  # the report was rendered as usual


# ----------------------------------------------------------------------------- historical initialisation


def test_historical_seed_is_additive_idempotent_and_skips_in_flight_jobs(env):
    done = make_attempt("PSY_OCD", 1, report="none")
    ready = make_attempt("PSY_OCD", 2, report="ready")
    queued = make_attempt("PSY_OCD", 3, report="queued", fast_quizzes=set(nama_attempts.package_quiz_ids("PSY_OCD")))
    flagged = make_attempt("PSY_DEP", 1, fast_quizzes=set(nama_attempts.package_quiz_ids("PSY_DEP")))
    assert evaluate(flagged) == "flagged"
    with session_scope() as session:
        open_attempt = NamaPackageAttempt(
            stu_user_id=STU_INS,
            package_name="PSY_ANX",
            attempt_no=1,
            storage_kind="PSY_ANX",
            entitlement_id=_entitlement(session, "PSY_ANX").id,
            state="in_progress",
        )
        session.add(open_attempt)
        session.flush()
        open_id = open_attempt.id
        assert nama_quality.seed_historical(session) == 2
    with session_scope() as session:
        assert nama_quality.seed_historical(session) == 0  # rerun
    assert stored(done) == stored(ready) == ("confirmed_clear", False, False)
    assert stored(flagged) == ("flagged", True, False)  # never overwritten
    assert stored(queued) is None and stored(open_id) is None
    # In-flight and later attempts of the same student are evaluated normally.
    assert evaluate(queued) == "flagged"
    later = make_attempt("PSY_OCD", 4, same_quizzes=set(nama_attempts.package_quiz_ids("PSY_OCD")))
    assert evaluate(later) == "flagged"


def test_migration_seed_sql_matches_the_session_seed(env):
    done = make_attempt("PSY_OCD", 1, report="none")
    pending = make_attempt("PSY_OCD", 2, report="pending")
    sql = nama_migration.ATTEMPT_QUALITY_SEED_SQL.format(schema="[main]")
    with session_scope() as session:
        assert session.execute(text(sql)).rowcount == 1
        assert session.execute(text(sql)).rowcount == 0
    assert stored(done) == ("confirmed_clear", False, False) and stored(pending) is None


def test_quality_schema_is_a_staged_additive_step():
    names = [migration.name for migration in nama_migration.NAMA_MIGRATIONS]
    assert "2027_04_01_create_nama_attempt_quality" in names
    ddl = nama_migration.ATTEMPT_QUALITY_SQL
    for constraint in (
        "uq_nama_attempt_quality_attempt",
        "uq_nama_attempt_quality_identity",
        "fk_nama_attempt_quality_attempt",
        "ck_nama_attempt_quality_status",
    ):
        assert constraint in ddl
    assert "ALTER TABLE" not in ddl and "nama_attempt_quality" not in nama_migration.REQUIRED_TABLES


def test_conversion_initialises_adopted_completed_attempts(world):  # noqa: F811
    _, problems = convert(world)
    assert problems == []
    rows = q(
        world.engine,
        select(NamaPackageAttempt.state, NamaAttemptQuality.status).outerjoin(
            NamaAttemptQuality, NamaAttemptQuality.attempt_id == NamaPackageAttempt.id
        ),
    )
    assert sorted(rows) == [("completed", "confirmed_clear")] * 3 + [("in_progress", None)]
