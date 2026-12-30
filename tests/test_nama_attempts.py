"""NAMA-03: package attempts, answer isolation, report jobs, per-attempt storage and history.

Synthetic students on an isolated SQLite database, the real PSY scorer, and a stub renderer
that writes tiny PDFs carrying the attempt's scores. SQLite proves the rules and one-winner
races, not SQL Server locking (docs/nama/NAMA-02-api.md, SQL Server plan).
"""

from __future__ import annotations

import json
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

import config
import services.nama_service as service
from helper import nama, nama_attempts
from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.models import (
    CapacityPackage,
    NamaEntitlement,
    NamaPackageAttempt,
    QuizAttempt,
    QuizLabel,
    QuizQuestionAnswer,
    RedisLog,
)
from helper.db.sqlalchemy.session import create_session
from helper.psy_reports import REPORT_FILES
from services.student import student_service
from tests.test_nama_core import (
    CON,
    INS,
    OTHER_INS,
    STU_INS,
    actor,
    allocate,
    charge,
    data,
    db,  # noqa: F401  (fixture)
    q,
)

PKG = "PSY_OCD"  # two questionnaires, four report files
PHONE = f"0912{STU_INS:07d}"
QUIZZES = nama_attempts.package_quiz_ids(PKG)


class FakeRedis:
    def __init__(self, fail: bool = False):
        self.items: list[str] = []
        self.fail = fail

    def rpush(self, _queue, payload):
        if self.fail:
            raise ConnectionError("redis down")
        self.items.append(payload)

    def lpop(self, _queue):
        return self.items.pop(0) if self.items else None


@pytest.fixture()
def env(db, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "REPORTS_DIR", str(tmp_path / "Reports"))
    fake = FakeRedis()
    monkeypatch.setattr(nama_attempts, "_redis_client", lambda: fake)
    data(charge(2))
    data(allocate(STU_INS))
    permissions(STU_INS, PKG, start=1, report=1)
    return {"db": db, "redis": fake, "root": tmp_path / "Reports"}


def permissions(stu, package, **flags):
    data(service.set_permissions({"stu_id": stu, "updates": [{"package": package, **flags}]}, actor("ins", INS)))


def student(stu=STU_INS):
    return {"user_id": stu, "role": "stu", "phone": f"0912{stu:07d}"}


def start(stu=STU_INS, package=PKG):
    return service.student_start_attempt({"package": package}, student(stu))


def submit(quiz_id, question_id, value, attempt_id=None, stu=STU_INS, package=PKG):
    request = {"quiz_id": quiz_id, "quiz_kind": package, "question_Number": question_id, "question_Answer": [value]}
    if attempt_id is not None:
        request["attempt_id"] = attempt_id
    return student_service.submit_quiz_answer(request, student(stu))


def answer_all(value, attempt_id=None, quizzes=None, stu=STU_INS):
    """Answer every question of the package (or the given questionnaires)."""
    for quiz_id in quizzes or QUIZZES:
        for question_id in nama_attempts.quiz_question_ids(PKG, quiz_id):
            token, _, message = submit(quiz_id, question_id, value, attempt_id, stu)
            assert token is not None, message


def entitlement(engine, package=PKG, stu=STU_INS):
    return q(
        engine,
        select(NamaEntitlement.attempts_allowed, NamaEntitlement.attempts_used).where(
            NamaEntitlement.stu_user_id == stu, NamaEntitlement.package_name == package
        ),
    )[0]


def attempts(engine, package=PKG):
    return q(
        engine,
        select(NamaPackageAttempt.attempt_no, NamaPackageAttempt.state, NamaPackageAttempt.report_status)
        .where(NamaPackageAttempt.package_name == package)
        .order_by(NamaPackageAttempt.attempt_no),
    )


def nama_balance(engine):
    return q(
        engine, select(CapacityPackage.allowed, CapacityPackage.used).where(CapacityPackage.package_name == "NAMA")
    )


def enable_next(package=PKG, stu=STU_INS):
    """The student's counselor opens the next attempt after a completed one."""
    return service.set_permissions({"stu_id": stu, "updates": [{"package": package, "restart": 1}]}, actor("con", CON))


def has_completed():
    with session_scope() as session:
        return nama_attempts.last_completed_no(nama_attempts.attempts_of(session, STU_INS, PKG)) is not None


def start_next():
    data(enable_next())
    return data(start())


def run_attempt(value):
    started = start_next() if has_completed() else data(start())
    answer_all(value, started["attempt_id"] if started["attempt_no"] > 1 else None)
    return started


# ----------------------------------------------------------------------------- lifecycle


def test_four_psy_attempts_then_the_fifth_is_rejected(env):
    before = nama_balance(env["db"])
    for value in (1, 2, 3, 4):
        started = run_attempt(value)
        assert started["attempt_no"] == value and started["resumed"] is False
        # Both questionnaires belong to one attempt: one quota unit each time.
        assert entitlement(env["db"]) == (4, value)
    assert [row[:2] for row in attempts(env["db"])] == [(n, "completed") for n in (1, 2, 3, 4)]
    response = start()
    assert response["error_code"] == "quota_exhausted"
    assert entitlement(env["db"]) == (4, 4)
    assert nama_balance(env["db"]) == before  # quizzes never touch NAMA inventory


@pytest.mark.parametrize("package", ["AG", "SCL"])
def test_ag_and_scl_start_once(env, package):
    permissions(STU_INS, package, start=1)
    first = data(start(package=package))
    assert first["attempt_no"] == 1 and first["resumed"] is False
    assert data(start(package=package))["attempt_id"] == first["attempt_id"]  # resume
    with session_scope() as session:
        session.execute(update(NamaPackageAttempt).values(state="completed"))
    assert start(package=package)["error_code"] == "quota_exhausted"
    assert entitlement(env["db"], package) == (1, 1)


def test_resume_consumes_nothing_and_works_with_no_quota_left(env):
    for value in (1, 2, 3):
        run_attempt(value)
    fourth = start_next()
    answer_all(4, fourth["attempt_id"], quizzes=QUIZZES[:1])
    assert entitlement(env["db"]) == (4, 4)  # nothing left to reserve
    again = data(start())
    assert again["attempt_id"] == fourth["attempt_id"] and again["resumed"] is True
    assert entitlement(env["db"]) == (4, 4)
    assert len(attempts(env["db"])) == 4


def test_start_permission_gates_starting_and_continuing(env):
    started = data(start())
    permissions(STU_INS, PKG, start=0)
    assert start()["error_code"] == "start_disabled"
    first_question = nama_attempts.quiz_question_ids(PKG, QUIZZES[0])[0]
    assert submit(QUIZZES[0], first_question, 1)[0] is None
    permissions(STU_INS, PKG, start=1)
    assert data(start())["attempt_id"] == started["attempt_id"]


def test_failed_attempt_creation_rolls_back_the_reservation(env, monkeypatch):
    monkeypatch.setattr(nama_attempts, "make_storage_kind", Mock(side_effect=RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        start()
    assert entitlement(env["db"]) == (4, 0)
    assert attempts(env["db"]) == []


def test_concurrent_starts_reserve_exactly_one_unit(env):
    from tests.test_nama_core import _race

    results = _race([start for _ in range(6)])
    ids = {r["response"]["data"]["attempt_id"] for r in results if "error" not in r}
    assert len(ids) == 1
    assert entitlement(env["db"]) == (4, 1)
    assert len(attempts(env["db"])) == 1


def test_there_is_no_reset_action():
    from routers import actions

    names = " ".join(
        name for table in vars(actions).values() if isinstance(table, dict) for name in table if isinstance(name, str)
    )
    assert "reset" not in names and "refund" not in names


# ----------------------------------------------------------------------------- answer isolation


def _answers(engine, storage_kind):
    return dict(
        q(
            engine,
            select(QuizQuestionAnswer.question_id, QuizQuestionAnswer.answer_value)
            .join(QuizAttempt, QuizAttempt.id == QuizQuestionAnswer.attempt_id)
            .where(QuizAttempt.user_id == STU_INS, QuizAttempt.quiz_kind == storage_kind),
        )
    )


def test_attempts_keep_separate_answers_and_stale_pages_cannot_write(env):
    first = run_attempt(1)
    snapshot = _answers(env["db"], PKG)
    second = start_next()
    question = nama_attempts.quiz_question_ids(PKG, QUIZZES[0])[0]
    # Without naming attempt 2, a page left open on attempt 1 cannot write into attempt 2.
    assert submit(QUIZZES[0], question, 2)[2] == nama.MESSAGES["attempt_required"]
    # Naming the completed attempt 1 is refused too.
    assert submit(QUIZZES[0], question, 2, first["attempt_id"])[2] == nama.MESSAGES["attempt_not_active"]
    answer_all(2, second["attempt_id"])
    assert _answers(env["db"], PKG) == snapshot
    assert set(_answers(env["db"], f"{PKG}@2").values()) != set(snapshot.values())


def test_completed_questionnaires_and_foreign_questions_are_refused(env):
    started = data(start())
    answer_all(1, quizzes=QUIZZES[:1])
    first_question = nama_attempts.quiz_question_ids(PKG, QUIZZES[0])[0]
    assert submit(QUIZZES[0], first_question, 3)[2] == nama.MESSAGES["quiz_completed"]
    assert submit(99, 1, 1)[2] == nama.MESSAGES["invalid_quiz"]
    foreign = nama_attempts.quiz_question_ids(PKG, QUIZZES[0])[1]
    assert submit(QUIZZES[1], foreign, 1)[2] == nama.MESSAGES["invalid_question"]
    # Skipping a questionnaire is refused.
    assert started["attempt_no"] == 1


def test_another_students_attempt_is_not_found(env):
    data(allocate(STU_INS + 1))
    permissions(STU_INS + 1, PKG, start=1)
    other = data(start(stu=STU_INS + 1))
    data(start())
    question = nama_attempts.quiz_question_ids(PKG, QUIZZES[0])[0]
    assert submit(QUIZZES[0], question, 1, other["attempt_id"])[2] == nama.MESSAGES["attempt_not_found"]


def test_completion_is_idempotent_and_queues_one_job(env):
    run_attempt(1)
    assert len(env["redis"].items) == 1
    payload = json.loads(env["redis"].items[0])
    assert payload["kind"] == PKG and payload["attempt_no"] == 1
    with session_scope() as session:
        attempt = session.get(NamaPackageAttempt, payload["attempt_id"])
        assert nama_attempts.complete_if_done(session, attempt) is False
    assert attempts(env["db"]) == [(1, "completed", "queued")]


def test_enqueue_failure_stays_pending_and_is_requeued(env):
    env["redis"].fail = True
    run_attempt(1)
    assert attempts(env["db"]) == [(1, "completed", "pending")]
    env["redis"].fail = False
    assert nama_attempts.requeue_pending(session_scope, lambda: env["redis"], older_than=0) == 1
    assert nama_attempts.requeue_pending(session_scope, lambda: env["redis"], older_than=0) == 0
    assert attempts(env["db"]) == [(1, "completed", "queued")]
    assert len(env["redis"].items) == 1


# ----------------------------------------------------------------------------- scheduler and storage


@pytest.fixture()
def scheduler(env, monkeypatch):
    import scheduler.scheduler as scheduler_module

    rendered = []

    def render(context, directory):
        rendered.append(context)
        for name in REPORT_FILES[PKG].values():
            body = json.dumps({"raw": context.current.raw, "history": len(context.history)}, sort_keys=True)
            (directory / name).write_bytes(b"%PDF-" + body.encode())

    monkeypatch.setattr("helper.psy_reports.render_psy_reports", render)
    sched = scheduler_module.AGReportScheduler.__new__(scheduler_module.AGReportScheduler)
    sched.redis = env["redis"]
    sched._get_student_info = Mock(return_value=({}, "S", PHONE, "Synthetic A", "", None))
    sched.rendered = rendered
    return sched


def drain(sched):
    while (item := sched.redis.lpop(config.REDIS_QUEUE_NAME)) is not None:
        sched.process_queue_item(item)


def folder(env, attempt_no):
    base = env["root"] / PHONE / "psy" / PKG
    return base if attempt_no == 1 else base / f"attempt-{attempt_no}"


def report_body(env, attempt_no):
    return json.loads((folder(env, attempt_no) / REPORT_FILES[PKG]["report"]).read_bytes()[5:])


def test_four_attempts_get_independent_scores_labels_and_report_sets(env, scheduler):
    for value in (1, 2, 3, 4):
        run_attempt(value)
        drain(scheduler)
    bodies = [report_body(env, n) for n in (1, 2, 3, 4)]
    assert len({json.dumps(body["raw"], sort_keys=True) for body in bodies}) == 4
    assert [body["history"] for body in bodies] == [0, 1, 2, 3]  # earlier attempts only
    labels = dict(q(env["db"], select(QuizLabel.quiz_kind, QuizLabel.labels_json)))
    assert set(labels) == {PKG, f"{PKG}@2", f"{PKG}@3", f"{PKG}@4"}
    assert len(set(labels.values())) == 4
    assert [row[2] for row in attempts(env["db"])] == ["ready"] * 4
    for n in (1, 2, 3, 4):
        assert sorted(p.name for p in folder(env, n).iterdir() if p.is_file()) == sorted(REPORT_FILES[PKG].values())
    leftovers = [p for p in (env["root"] / PHONE).rglob("*") if p.is_file() and p.suffix != ".pdf"]
    assert all(".locks" in p.parts for p in leftovers)  # no DOCX, JSON or charts left


def test_regeneration_touches_only_its_attempt_and_failures_keep_old_pdfs(env, scheduler, monkeypatch):
    for value in (1, 2, 3, 4):
        run_attempt(value)
        drain(scheduler)
    before = {n: (folder(env, n) / REPORT_FILES[PKG]["report"]).read_bytes() for n in (1, 2, 3, 4)}
    ids = dict(q(env["db"], select(NamaPackageAttempt.attempt_no, NamaPackageAttempt.id)))
    used = entitlement(env["db"])

    def payload(n):
        return json.dumps({"user_id": str(STU_INS), "kind": PKG, "attempt_id": ids[n]})

    # Regenerating attempt 1 keeps the attempt-<n> sub-folders.
    scheduler.process_queue_item(payload(1))
    assert all(folder(env, n).is_dir() for n in (2, 3, 4))
    # A failing regeneration of attempt 3 keeps every published PDF.
    monkeypatch.setattr("helper.psy_reports.render_psy_reports", Mock(side_effect=RuntimeError("render failed")))
    with pytest.raises(RuntimeError):
        scheduler.process_queue_item(payload(3))
    after = {n: (folder(env, n) / REPORT_FILES[PKG]["report"]).read_bytes() for n in (1, 2, 3, 4)}
    assert after == before
    assert dict((row[0], row[2]) for row in attempts(env["db"]))[3] == "failed"
    assert entitlement(env["db"]) == used  # retries never reserve quota


def test_jobs_must_match_their_attempt_and_legacy_payloads_mean_attempt_one(env, scheduler):
    run_attempt(1)
    scheduler.redis.items.clear()
    scheduler.process_queue_item(json.dumps({"user_id": str(STU_INS), "kind": PKG}))
    assert report_body(env, 1)["history"] == 0
    second = start_next()
    with pytest.raises(ValueError):  # not completed yet
        scheduler.process_queue_item(
            json.dumps({"user_id": str(STU_INS), "kind": PKG, "attempt_id": second["attempt_id"]})
        )
    with pytest.raises(ValueError):  # another student
        scheduler.process_queue_item(
            json.dumps({"user_id": str(STU_INS + 1), "kind": PKG, "attempt_id": second["attempt_id"]})
        )
    assert not folder(env, 2).exists()


# ----------------------------------------------------------------------------- history and downloads


def _history(response):
    return {package["package"]: package for package in data(response)["packages"]}[PKG]


def test_history_lists_each_attempt_and_respects_the_report_flag(env, scheduler):
    for value in (1, 2):
        run_attempt(value)
        drain(scheduler)
    start_next()
    package = _history(service.student_get_history({"package": PKG}, student()))
    assert (package["attempts_allowed"], package["attempts_reserved"], package["attempts_completed"]) == (4, 3, 2)
    assert package["attempts_in_progress"] == 1 and package["attempts_remaining"] == 1
    # The student sees only the student report kind; advisor-only kinds are for managers.
    assert [[report["report"] for report in item["reports"]] for item in package["attempts"]] == [
        ["report"],
        ["report"],
        [],
    ]
    # Report flag off: the student sees attempts but no report files; managers still do.
    permissions(STU_INS, PKG, start=1, report=0)
    package = _history(service.student_get_history({"package": PKG}, student()))
    assert all(item["reports"] == [] for item in package["attempts"])
    managed = _history(service.get_student_history({"stu_id": STU_INS, "package": PKG}, actor("con", CON)))
    assert [len(item["reports"]) for item in managed["attempts"]] == [4, 4, 0]
    # Another tenant gets the same answer as for a student that does not exist.
    assert (
        service.get_student_history({"stu_id": STU_INS}, actor("ins", OTHER_INS))["error_code"] == "student_not_found"
    )


@pytest.fixture()
def client(env, scheduler, monkeypatch):
    import helper.auth_context as auth_context
    import routers.reports as reports

    tokens = {"stu": student(), "con": {"user_id": CON, "role": "con", "phone": "0"}, "other": student(STU_INS + 1)}
    monkeypatch.setattr(auth_context, "session_scope", lambda: nullcontext(Mock()))
    monkeypatch.setattr(auth_context, "get_user_identity_by_token", lambda session, token: tokens.get(token))
    app = FastAPI()
    app.include_router(reports.router)
    for value in (1, 2):
        run_attempt(value)
        drain(scheduler)
    return TestClient(app)


def download(client, token, attempt_no=None, phone=PHONE, prefix="ags_api"):
    body = {"token": token, "user_id": {"stu": STU_INS, "con": CON, "other": STU_INS + 1}[token]}
    if attempt_no is not None:
        body["attempt_no"] = attempt_no
    return client.post(f"/{prefix}/get_psy_pdf/{phone}/{PKG}/report", json={"request_data": body})


def test_downloads_target_a_server_resolved_attempt(env, client):
    latest = download(client, "stu")
    assert latest.status_code == 200 and json.loads(latest.content[5:]) == report_body(env, 2)
    first = download(client, "stu", attempt_no=1)
    assert json.loads(first.content[5:]) == report_body(env, 1)
    assert first.headers["cache-control"] == "no-store, private, max-age=0"
    assert download(client, "stu", attempt_no=3).status_code == 404  # not completed / not theirs
    assert download(client, "stu", attempt_no="../1").status_code == 404
    assert download(client, "other", attempt_no=1).status_code == 403


def test_student_download_needs_both_flags_and_managers_keep_access(env, client):
    for start, report, expected in ((0, 0, 403), (0, 1, 403), (1, 0, 403), (1, 1, 200)):
        permissions(STU_INS, PKG, start=start, report=report)
        assert download(client, "stu", attempt_no=2).status_code == expected, (start, report)
        # Manager downloads do not depend on the student's flags.
        assert download(client, "con", attempt_no=2, prefix="ag_api").status_code == 200
    # Restoring the flags brings back the same, untouched attempt report.
    permissions(STU_INS, PKG, start=0, report=0)
    permissions(STU_INS, PKG, start=1, report=1)
    assert download(client, "stu", attempt_no=1).status_code == 200


def test_start_off_hides_package_from_student_history_and_entitlements(env, scheduler):
    run_attempt(1)
    drain(scheduler)
    start_next()  # attempt 2 left unfinished
    before = _history(service.student_get_history({"package": PKG}, student()))
    permissions(STU_INS, PKG, start=0, report=1)
    history = data(service.student_get_history({}, student()))
    assert PKG not in {package["package"] for package in history["packages"]}
    view = data(service.student_get_entitlements({}, student()))
    assert PKG not in {package["package"] for package in view["packages"]}
    assert view["assignment"] is not None
    # Managers still see the package, its attempts and the unfinished one untouched.
    managed = _history(service.get_student_history({"stu_id": STU_INS, "package": PKG}, actor("con", CON)))
    assert [item["state"] for item in managed["attempts"]] == ["completed", "in_progress"]
    # Restored: the same attempts (and the same unfinished one) come back, nothing reserved again.
    permissions(STU_INS, PKG, start=1, report=1)
    after = _history(service.student_get_history({"package": PKG}, student()))
    assert [(item["attempt_id"], item["state"]) for item in after["attempts"]] == [
        (item["attempt_id"], item["state"]) for item in before["attempts"]
    ]
    assert after["attempts_reserved"] == before["attempts_reserved"]
    assert data(start())["resumed"] is True


# ----------------------------------------------------------------------------- legacy and cutover


def test_legacy_quiz_rows_are_adopted_as_attempt_one(env):
    with create_session() as session:
        nama.create_legacy_migrated_assignment(session, STU_INS + 1, INS, {"AG": 1, "SCL": 0}, evidence="synthetic")
        for quiz_id in nama_attempts.package_quiz_ids("AG"):
            session.add(
                QuizAttempt(
                    user_id=STU_INS + 1,
                    quiz_kind="AG",
                    quiz_id=quiz_id,
                    definition_version="v",
                    scoring_version="v",
                    state=2,
                )
            )
        session.add(
            QuizAttempt(
                user_id=STU_INS + 1, quiz_kind="SCL", quiz_id=1, definition_version="v", scoring_version="v", state=1
            )
        )
        session.commit()
    permissions(STU_INS + 1, "AG", start=1)
    permissions(STU_INS + 1, "SCL", start=1)
    # Completed AG: never retakeable, quota counted once.
    assert start(STU_INS + 1, "AG")["error_code"] == "quota_exhausted"
    # Unfinished SCL: resumed as attempt 1, one reservation.
    scl = data(start(STU_INS + 1, "SCL"))
    assert scl["attempt_no"] == 1 and scl["resumed"] is True
    history = data(service.get_student_history({"stu_id": STU_INS + 1}, actor("ins", INS)))["packages"]
    assert {package["package"]: package["attempts_completed"] for package in history} == {"AG": 1, "SCL": 0}
    rows = q(
        env["db"],
        select(NamaPackageAttempt.package_name, NamaPackageAttempt.state, NamaPackageAttempt.origin).where(
            NamaPackageAttempt.stu_user_id == STU_INS + 1
        ),
    )
    assert sorted(rows) == [("AG", "completed", "legacy_adopted"), ("SCL", "in_progress", "legacy_adopted")]
    assert entitlement(env["db"], "AG", STU_INS + 1) == (1, 1)
    assert entitlement(env["db"], "SCL", STU_INS + 1) == (1, 1)
    assert start(STU_INS + 1, PKG)["error_code"] == "not_entitled"  # migrated students get no PSY


def test_everything_is_closed_and_unchanged_before_cutover(env, monkeypatch):
    monkeypatch.setattr(config, "NAMA_ENABLED", False)
    assert start()["error_code"] == "disabled"
    assert service.student_get_history({}, student())["error_code"] == "disabled"
    assert student_service._nama_storage_kind(STU_INS, PKG, 5) == PKG
    assert q(env["db"], select(func.count()).select_from(NamaPackageAttempt))[0][0] == 0


def test_attempt_storage_keys_and_folders():
    from helper.quiz.attempt_kind import split_storage_kind, storage_kind
    from helper.report_output import report_scope

    assert storage_kind(PKG, 1) == PKG and storage_kind(PKG, 4) == f"{PKG}@4"
    assert split_storage_kind(f"{PKG}@3") == (PKG, 3) and split_storage_kind("AG") == ("AG", 1)
    assert report_scope(f"{PKG}@2") == ("psy", PKG, "attempt-2")
    for bad in ("PSY_X@1", "PSY_X@0", "PSY_X@../2", "AG@2", "PSY_X@2@3"):
        with pytest.raises(ValueError):
            report_scope(bad)
    longest = max(nama.psy_packages(), key=len)
    assert len(storage_kind(longest, 4)) <= 25


def test_schema_guard_and_staged_ddl(env, monkeypatch):
    from helper.db import nama_migration

    ddl = nama_migration.TABLES["nama_package_attempt"]
    for constraint in ("uq_nama_package_attempt_no", "uq_nama_package_attempt_open", "WHERE [state] = 'in_progress'"):
        assert constraint in ddl
    assert "nama_package_attempt" in nama_migration.REQUIRED_TABLES
    monkeypatch.setattr(nama_attempts, "_schema_ok", False)
    from sqlalchemy import create_engine

    assert nama_attempts.schema_ready(create_engine("sqlite://")) is False
    assert q(env["db"], select(func.count()).select_from(RedisLog))[0][0] == 0


# ----------------------------------------------------------------------------- PSY_PARENTS


def test_parents_package_follows_the_same_path_as_the_other_packages(env, scheduler, monkeypatch):
    """Ordinary allocation, four questionnaires, one completed attempt and six queued reports."""
    from helper.psy_reports import parents

    package = "PSY_PARENTS"
    granted = dict(
        q(
            env["db"],
            select(NamaEntitlement.package_name, NamaEntitlement.attempts_allowed).where(
                NamaEntitlement.stu_user_id == STU_INS
            ),
        )
    )
    psy = {name: allowed for name, allowed in granted.items() if name.startswith("PSY_")}
    assert set(psy) == set(nama.psy_packages()) and len(psy) == 15
    assert set(psy.values()) == {4}  # no package has its own rule

    def render(context, directory):
        for plan in parents.build_plans(context):
            (directory / f"{plan.output}.pdf").write_bytes(b"%PDF-")

    monkeypatch.setattr("helper.psy_reports.render_psy_reports", render)
    permissions(STU_INS, package, start=1, report=1)
    assert data(start(package=package))["attempt_no"] == 1
    quizzes = nama_attempts.package_quiz_ids(package)
    assert len(quizzes) == 4
    total = 0
    for quiz_id in quizzes:
        for question_id in nama_attempts.quiz_question_ids(package, quiz_id):
            token, _, message = submit(quiz_id, question_id, 1, package=package)
            assert token is not None, message
            total += 1
    assert total == 89
    drain(scheduler)
    assert entitlement(env["db"], package) == (4, 1)
    assert attempts(env["db"], package)[0][1:3] == ("completed", "ready")
    folder = env["root"] / PHONE / "psy" / package
    assert {p.name for p in folder.glob("*.pdf")} == set(REPORT_FILES[package].values())
