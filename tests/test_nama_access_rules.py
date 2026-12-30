"""Attempt rules, package filters, education before NAMA, report states and the ZIP download.

Synthetic data on isolated SQLite. SQL Server locking is not proven here; the statements that differ
there run in tests/sqlserver/nama_access_localdb.py on LocalDB.
"""

from __future__ import annotations

import io
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update

import config
import services.nama_service as service
from helper import nama, nama_attempts
from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.models import (
    ApiLog,
    NamaEntitlement,
    NamaPackageAttempt,
    StudentPackageAccess,
)
from helper.psy_reports import REPORT_FILES
from services import management_gateway
from tests.test_nama_attempts import (
    PHONE,
    PKG,
    attempts,
    enable_next,
    entitlement,
    env,  # noqa: F401  (fixture)
    permissions,
    run_attempt,
    start,
    student,
)
from tests.test_nama_core import (
    CON,
    INS,
    OCON,
    OTHER_INS,
    STU_INS,
    STU_OCON,
    STU_OTHER,
    _race,
    actor,
    allocate,
    charge,
    data,
    db,  # noqa: F401  (fixture)
    q,
)

SINGLE = ("PSY_MBTI", "PSY_NEO", "PSY_EQ_IQ", "PSY_NEEDS", "PSY_GARDNER")


def set_attempts(package, *states, stu=STU_INS, report_status="none"):
    """Rows as a finished or unfinished pass leaves them; quota follows."""
    with session_scope() as session:
        row = session.execute(
            select(NamaEntitlement).where(NamaEntitlement.stu_user_id == stu, NamaEntitlement.package_name == package)
        ).scalar_one()
        row.attempts_used = len(states)
        for number, state in enumerate(states, 1):
            session.add(
                NamaPackageAttempt(
                    stu_user_id=stu,
                    package_name=package,
                    attempt_no=number,
                    storage_kind=nama_attempts.make_storage_kind(package, number),
                    entitlement_id=row.id,
                    state=state,
                    report_status=report_status if state == "completed" else "none",
                )
            )


def finish_open(package):
    with session_scope() as session:
        session.execute(
            update(NamaPackageAttempt).where(NamaPackageAttempt.package_name == package).values(state="completed")
        )


def restart(package, who, value=1, stu=STU_INS):
    return service.set_permissions({"stu_id": stu, "updates": [{"package": package, "restart": value}]}, actor(*who))


def managed(package, stu=STU_INS):
    view = data(service.get_student_history({"stu_id": stu, "package": package}, actor("con", CON)))
    return view["packages"][0]


# ------------------------------------------------------------------------------- single completion


def test_the_five_single_packages_are_real_packages():
    assert nama_attempts.SINGLE_COMPLETION == set(SINGLE) <= set(nama.psy_packages())


@pytest.mark.parametrize("package", SINGLE)
def test_a_single_package_is_completed_once_and_nobody_can_reopen_it(env, package):  # noqa: F811
    permissions(STU_INS, package, start=1)
    assert managed(package)["attempts_remaining"] == 1
    first = data(start(package=package))
    assert data(start(package=package))["attempt_id"] == first["attempt_id"]  # unfinished: continue
    finish_open(package)
    assert start(package=package)["error_code"] == "single_completion"
    assert restart(package, ("con", CON))["error_code"] == "single_completion"
    permissions(STU_INS, package, start=0)
    permissions(STU_INS, package, start=1)  # the start switch is no way around it either
    assert start(package=package)["error_code"] == "single_completion"
    assert entitlement(env["db"], package) == (4, 1)  # the stored quota is not rewritten
    assert managed(package)["attempts_remaining"] == 0


def test_existing_repeated_single_attempts_are_kept_and_an_open_one_can_be_finished(env):  # noqa: F811
    package = "PSY_NEO"
    permissions(STU_INS, package, start=1)
    set_attempts(package, "completed", "completed", "in_progress")
    assert data(start(package=package))["attempt_no"] == 3
    finish_open(package)
    assert start(package=package)["error_code"] == "single_completion"
    view = managed(package)
    assert [row["attempt_no"] for row in view["attempts"]] == [1, 2, 3] and view["attempts_completed"] == 3


# ------------------------------------------------------------------------------- the next attempt


def test_each_next_attempt_needs_the_counselor_again(env):  # noqa: F811
    run_attempt(1)
    assert start()["error_code"] == "restart_required"
    permissions(STU_INS, PKG, start=0)
    permissions(STU_INS, PKG, start=1)
    assert start()["error_code"] == "restart_required"  # toggling the start switch enables nothing
    assert entitlement(env["db"]) == (4, 1)
    data(enable_next())
    data(enable_next())  # twice is still one attempt
    run_second = data(start())
    assert run_second["attempt_no"] == 2
    finish_open(PKG)
    assert start()["error_code"] == "restart_required"
    assert len(q(env["db"], select(ApiLog.id).where(ApiLog.func_name == "nama_next_attempt"))) == 1


def test_enabling_can_be_taken_back_before_the_student_starts(env):  # noqa: F811
    run_attempt(1)
    data(enable_next())
    data(restart(PKG, ("con", CON), 0))
    assert start()["error_code"] == "restart_required"


def test_enabling_is_refused_when_it_makes_no_sense(env):  # noqa: F811
    assert enable_next()["error_code"] == "restart_not_needed"
    data(start())
    assert enable_next()["error_code"] == "attempt_open"
    finish_open(PKG)
    with session_scope() as session:
        session.execute(update(NamaEntitlement).where(NamaEntitlement.package_name == PKG).values(attempts_used=4))
    assert enable_next()["error_code"] == "quota_exhausted"


def test_every_managing_role_of_the_student_enables(env):  # noqa: F811
    run_attempt(1)
    for number, who in ((2, ("ins", INS)), (3, ("con", CON))):
        assert start()["error_code"] == "restart_required"
        data(restart(PKG, who))
        assert data(start())["attempt_no"] == number
        finish_open(PKG)
    actors = q(env["db"], select(ApiLog.user_id).where(ApiLog.func_name == "nama_next_attempt").order_by(ApiLog.id))
    assert [int(row[0]) for row in actors] == [INS, CON]


def test_a_school_enables_its_own_students_only(env):  # noqa: F811
    from helper.db.sqlalchemy.models import Consultant, Student

    run_attempt(1)
    assert restart(PKG, ("sch", OTHER_INS))["error_code"] == "student_not_found"
    with session_scope() as session:  # the same student, now of another account
        session.get(Student, STU_INS).owner_user_id = OTHER_INS
    assert restart(PKG, ("ins", INS))["error_code"] == "student_not_found"
    # The counselor of the first account is still assigned: that must not reach into the other one.
    assert restart(PKG, ("con", CON))["error_code"] == "student_not_found"
    data(restart(PKG, ("sch", OTHER_INS)))
    with session_scope() as session:
        session.get(Consultant, CON).owner_user_id = OTHER_INS
    data(restart(PKG, ("con", CON), 0))


@pytest.mark.parametrize(
    "who", [("ins", OTHER_INS), ("sch", OTHER_INS), ("con", 999), ("ocon", OCON), ("stu", STU_INS), ("adm", INS)]
)
def test_nobody_else_enables_or_learns_that_the_student_exists(env, who):  # noqa: F811
    run_attempt(1)
    refused = restart(PKG, who)
    assert refused["error_code"] == ("forbidden" if who[0] in ("stu", "adm") else "student_not_found")
    assert refused["error"] == restart(PKG, who, stu=987654)["error"]
    assert start()["error_code"] == "restart_required"


@pytest.mark.parametrize("who", [("ins", INS), ("con", CON)])
def test_no_role_reopens_a_single_package_or_an_archived_student(env, who):  # noqa: F811
    from helper.db.sqlalchemy.models import Student

    set_attempts("PSY_MBTI", "completed")
    assert restart("PSY_MBTI", who)["error_code"] == "single_completion"
    run_attempt(1)
    with session_scope() as session:
        session.get(Student, STU_INS).is_archived = True
    assert restart(PKG, who)["error_code"] == "student_archived"


def test_an_independent_counselor_enables_their_own_student(db):  # noqa: F811
    data(charge(1, phone="09110000003"))
    data(allocate(STU_OCON, (OCON, "ocon")))
    set_attempts(PKG, "completed", stu=STU_OCON)
    data(restart(PKG, ("ocon", OCON), stu=STU_OCON))
    assert data(start(STU_OCON))["attempt_no"] == 2


def test_concurrent_starts_after_enabling_open_one_attempt(env):  # noqa: F811
    run_attempt(1)
    data(enable_next())
    results = _race([start for _ in range(6)])
    assert len({r["response"]["data"]["attempt_id"] for r in results if "error" not in r}) == 1
    assert entitlement(env["db"]) == (4, 2) and len(attempts(env["db"])) == 2


def test_the_student_sees_waiting_and_keeps_the_history(env):  # noqa: F811
    run_attempt(1)
    package = data(service.student_get_history({"package": PKG}, student()))["packages"][0]
    assert (package["start"], package["start_state"], package["attempts_remaining"]) == (0, "restart_required", 3)
    assert package["attempts_completed"] == 1
    assert "report_files" not in package["attempts"][0]
    data(enable_next())
    assert data(service.student_get_history({"package": PKG}, student()))["packages"][0]["start"] == 1


def test_a_database_without_the_new_migrations_is_not_ready(env, monkeypatch):  # noqa: F811
    from sqlalchemy import text

    with env["db"].begin() as connection:
        connection.execute(text("DROP TABLE student_games_access"))
    monkeypatch.setattr(nama_attempts, "_schema_ok", False)
    assert not nama_attempts.schema_ready(env["db"])


# ------------------------------------------------------------------------------- filters


def listing(who=("ins", INS), **request):
    result = management_gateway.get_students({"page_index": 0, "page_size": 50, **request}, actor(*who))
    assert "error" not in result, result
    return result


def ids(result):
    return {row["user_id"] for row in result["response"]["data"]}


def test_package_filters_match_rows_counts_and_pages(env):  # noqa: F811
    data(allocate(STU_INS + 1))
    permissions(STU_INS + 1, PKG, start=0)
    everyone = ids(listing())
    assert ids(listing(package_name=PKG, package_access="granted")) == {STU_INS}
    assert ids(listing(package_name=PKG, package_access="none")) == everyone - {STU_INS}
    assert ids(listing(package_name=PKG, package_progress="not_started")) == {STU_INS, STU_INS + 1}
    set_attempts(PKG, "completed", "in_progress")
    assert ids(listing(package_name=PKG, package_progress="in_progress")) == {STU_INS}
    assert ids(listing(package_name=PKG, package_progress="completed")) == set()
    finish_open(PKG)
    assert ids(listing(package_name=PKG, package_progress="completed")) == {STU_INS}
    assert ids(listing(package_name="AG", package_progress="completed")) == set()  # that package only
    both = listing(package_name=PKG, package_access="none", package_progress="not_started")
    assert ids(both) == {STU_INS + 1}

    seen = set()
    for number in (1, 2, 3, 4, 5, 6):
        answer = listing(package_name=PKG, package_access="none", paginated=True, page=number, page_size=3)
        page = answer["response"]["data"]
        assert page["total"] == len(everyone) - 1
        if number > page["pages"]:
            break
        rows = {row["user_id"] for row in page["items"]}
        assert rows and not rows & seen
        seen |= rows
    assert seen == everyone - {STU_INS}


def test_package_filters_are_scoped_and_validated(env):  # noqa: F811
    assert STU_INS not in ids(listing(("ins", OTHER_INS), package_name=PKG, package_access="none"))
    assert STU_OTHER in ids(listing(("ins", OTHER_INS), package_name=PKG, package_access="none"))
    for bad in (
        {"package_access": "granted"},
        {"package_name": "NOPE", "package_progress": "completed"},
        {"package_name": PKG, "package_progress": "done"},
        {"package_name": PKG, "package_access": "1; DROP"},
    ):
        assert "error" in management_gateway.get_students(bad, actor("ins", INS)), bad


def test_rows_carry_the_selected_package(env):  # noqa: F811
    set_attempts(PKG, "completed", report_status="failed")
    rows = listing(summary_package=PKG)["response"]["data"]
    selected = {row["user_id"]: row["nama"] for row in rows}
    chosen = selected[STU_INS]["selected"]
    assert (chosen["package"], chosen["start_state"], chosen["report_status"]) == (PKG, "restart_required", "failed")
    assert "selected" not in listing()["response"]["data"][0]["nama"]


# ------------------------------------------------------------------------------- report state of a row


def report_state(package=PKG, who=("ins", INS)):
    rows = listing(who, summary_package=PKG, report_states=True)["response"]["data"]
    summary = next(row["nama"] for row in rows if row["user_id"] == STU_INS)
    entry = summary["selected"] if package == PKG else summary["packages"][package]
    return entry["report_state"], summary["psy"]["reports"]


@pytest.mark.parametrize(
    "job, expected",
    [
        ("failed", "failed"),
        ("generating", "generating"),
        ("pending", "queued"),
        ("ready", "file_missing"),
        ("none", "not_requested"),
    ],
)
def test_a_row_tells_why_a_package_has_no_report(env, job, expected):  # noqa: F811
    state, packages = report_state()
    assert (state["status"], state["ready"], packages["ready"]) == ("quiz_incomplete", 0, 0)
    set_attempts(PKG, "completed", report_status=job)
    state, packages = report_state()
    assert (state["status"], state["ready"], state["total"]) == (expected, 0, len(REPORT_FILES[PKG]))
    assert state["message"] and packages["states"][expected] == 1
    assert state["status"] == managed(PKG)["attempts"][0]["report_files"][0]["status"]  # the dialog says the same


def test_a_row_is_ready_only_with_files_and_keeps_the_older_attempts_files(env):  # noqa: F811
    set_attempts(PKG, "completed", report_status="ready")
    write_reports(env, PKG, REPORT_FILES[PKG].values())
    state, packages = report_state(who=("con", CON))
    assert state["status"] == "ready" and state["ready"] == state["total"] and packages["ready"] == 1
    with session_scope() as session:
        first = nama_attempts.attempts_of(session, STU_INS, PKG)[0]
        session.add(
            NamaPackageAttempt(
                stu_user_id=STU_INS,
                package_name=PKG,
                attempt_no=2,
                storage_kind=nama_attempts.make_storage_kind(PKG, 2),
                entitlement_id=first.entitlement_id,
                state="completed",
                report_status="failed",
            )
        )
    state, packages = report_state()
    assert (state["status"], state["ready"]) == ("failed", len(REPORT_FILES[PKG])) and packages["ready"] == 1


@pytest.mark.parametrize("code", ["AG", "SCL"])
def test_a_core_row_says_what_its_dialog_says(env, code):  # noqa: F811
    from helper.db.sqlalchemy.models import QuizAttempt, RedisLog
    from helper.quiz.quiz_data_extractor import get_package_quiz_counts
    from services.other.other_gateway import get_student_report_catalog

    def both():
        state, _ = report_state(code)
        request = {"student_id": STU_INS, "package_name": code}
        catalog = get_student_report_catalog(request, actor("ins", INS))["response"]["data"]["products"][0]
        assert (state["status"], state["total"]) == (catalog["status"], len(catalog["reports"]))
        return state

    assert both()["status"] == "quiz_incomplete"
    with session_scope() as session:
        for quiz in range(1, get_package_quiz_counts([code])[code] + 1):
            session.add(
                QuizAttempt(
                    user_id=STU_INS,
                    quiz_kind=code,
                    quiz_id=quiz,
                    definition_version="v1",
                    scoring_version="v1",
                    state=2,
                )
            )
    assert both()["status"] == "not_requested"
    for status, expected in ((0, "queued"), (1, "generating"), (3, "failed"), (2, "preparing")):
        with session_scope() as session:
            session.add(RedisLog(user_id=STU_INS, kind=code, status=status, phone=PHONE))
        assert both()["status"] == expected
    for number in range(1, 7):
        (env["root"] / PHONE).mkdir(parents=True, exist_ok=True)
        (env["root"] / PHONE / f"Report{number}.pdf").write_bytes(b"%PDF")
    assert both()["ready"] > 0


def test_report_states_are_sent_only_on_request(env):  # noqa: F811
    row = next(row for row in listing()["response"]["data"] if row["user_id"] == STU_INS)
    assert "report_state" not in row["nama"]["packages"]["AG"] and "reports" not in row["nama"]["psy"]


# ------------------------------------------------------------------------------- dashboard


def test_dashboard_counts_access_by_start_permission_and_trend_is_optional(env):  # noqa: F811
    permissions(STU_INS, "SCL", start=1)
    full = data(service.get_dashboard({}, actor("ins", INS)))
    assert [full["components"][key]["access"] for key in ("AG", "SCL", "PSY")] == [0, 1, 1]
    assert full["students"]["defined"] == full["students"]["active"] + full["students"]["archived"]
    assert "trend" in full and "trend" not in data(service.get_dashboard({"include_trend": False}, actor("ins", INS)))
    other = data(service.get_dashboard({}, actor("ins", OTHER_INS)))
    assert [other["components"][key]["access"] for key in ("AG", "SCL", "PSY")] == [0, 0, 0]


# ------------------------------------------------------------------------------- education


def edit(stu, who=("ins", INS), **education):
    request = {
        "first_name": "الف",
        "last_name": "ب",
        "sex": 0,
        "city": "یزد",
        "birth_date": "1388",
        "student_id": str(stu),
        "con_id": CON,
        **education,
    }
    return management_gateway.change_student(request, actor(*who))


def education_of(engine, stu):
    from helper.db.sqlalchemy.models import Student

    return q(engine, select(Student.education_level, Student.education_field).where(Student.user_id == stu))[0]


def test_education_is_editable_only_before_access(env):  # noqa: F811
    free = STU_INS + 1
    assert "error" not in edit(free, education_level="second", education_field="mathematics")
    assert education_of(env["db"], free) == ("second", "mathematics")
    assert "error" not in edit(free)  # omitted: unchanged
    assert education_of(env["db"], free) == ("second", "mathematics")
    assert "error" not in edit(free, education_level="first")
    assert education_of(env["db"], free) == ("first", None)
    for bad in ({"education_level": "second"}, {"education_level": "third"}, {"education_level": ["first"]}):
        assert "error" in edit(free, **bad), bad
    assert education_of(env["db"], free) == ("first", None)

    data(allocate(free))
    assert "error" in edit(free, education_level="second", education_field="mathematics")
    assert education_of(env["db"], free) == ("first", None)


def test_education_of_a_student_with_older_access_or_of_another_account_stays(env):  # noqa: F811
    old = STU_INS + 3
    before = education_of(env["db"], old)
    with session_scope() as session:
        session.add(StudentPackageAccess(stu_user_id=old, owner_user_id=INS, package_name="AG", permission=1, limit=0))
    assert "error" in edit(old, education_level="second", education_field="mathematics")
    assert "error" in edit(old, ("ins", OTHER_INS), education_level="second", education_field="mathematics")
    assert education_of(env["db"], old) == before


# ------------------------------------------------------------------------------- reports


@pytest.fixture
def web(env, monkeypatch):  # noqa: F811
    """The real routes; only the token lookup is replaced."""
    from contextlib import nullcontext
    from unittest.mock import Mock

    import helper.auth_context as auth_context
    from routers import reports

    people = {
        "stu": {"user_id": STU_INS, "role": "stu", "phone": PHONE},
        "con": {"user_id": CON, "role": "con", "phone": "0"},
        "ins": {"user_id": INS, "role": "ins", "phone": "0"},
        "other": {"user_id": OTHER_INS, "role": "ins", "phone": "0"},
    }
    monkeypatch.setattr(auth_context, "session_scope", lambda: nullcontext(Mock()))
    monkeypatch.setattr(auth_context, "get_user_identity_by_token", lambda session, token: dict(people[token]))
    app = FastAPI()
    app.include_router(reports.router)
    client = TestClient(app)

    def post(token, path, **extra):
        body = {"token": token, "user_id": people[token]["user_id"], **extra}
        return client.post(path, json={"request_data": body})

    return post


def write_reports(env, kind, names, phone=PHONE):  # noqa: F811
    folder = env["root"] / phone / "psy" / kind
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(f"%PDF-{phone}-{name}".encode())


def zip_of(response):
    assert response.status_code == 200 and response.headers["content-type"] == "application/zip", response.text
    assert response.headers["cache-control"].startswith("no-store")
    return zipfile.ZipFile(io.BytesIO(response.content))


ZIP = f"/ag_api/get_reports_zip/{PHONE}/{PKG}"


def test_zip_holds_every_ready_report_and_names_the_missing_ones(env, web):  # noqa: F811
    set_attempts(PKG, "completed", report_status="ready")
    names = list(REPORT_FILES[PKG].values())
    write_reports(env, PKG, names)
    archive = zip_of(web("con", ZIP))
    assert len(archive.namelist()) == len(names) and all(n.endswith(".pdf") for n in archive.namelist())
    assert {archive.read(n) for n in archive.namelist()} == {f"%PDF-{PHONE}-{n}".encode() for n in names}

    (env["root"] / PHONE / "psy" / PKG / names[0]).unlink()
    archive = zip_of(web("ins", ZIP))
    notes = [n for n in archive.namelist() if n.endswith(".txt")]
    assert len(notes) == 1 and len(archive.namelist()) == len(names)
    assert "پیدا نشد" in archive.read(notes[0]).decode("utf-8-sig")


@pytest.mark.parametrize(
    "report_status, code", [("failed", 325), ("queued", 324), ("generating", 323), ("pending", 324)]
)
def test_unready_reports_say_why_in_single_and_zip_downloads(env, web, report_status, code):  # noqa: F811
    set_attempts(PKG, "completed", report_status=report_status)
    (env["root"] / PHONE).mkdir(parents=True)
    single = web("con", f"/ag_api/get_psy_pdf/{PHONE}/{PKG}/report")
    for response in (single, web("con", ZIP)):
        assert response.headers["content-type"] == "application/json"
        assert response.json()["status"] == code, response.text
    files = managed(PKG)["attempts"][0]["report_files"]
    assert len(files) == len(REPORT_FILES[PKG]) and not any(item["can_download"] for item in files)
    assert (files[0]["status"] == "failed") == (report_status == "failed")


def test_unfinished_package_has_no_zip_and_is_not_called_failed(env, web):  # noqa: F811
    set_attempts(PKG, "in_progress")
    assert web("con", ZIP).json()["status"] == 321
    assert {item["status"] for item in managed(PKG)["attempts"][0]["report_files"]} == {"quiz_incomplete"}


def test_zip_is_for_the_students_own_managers(env, web):  # noqa: F811
    set_attempts(PKG, "completed", report_status="ready")
    write_reports(env, PKG, REPORT_FILES[PKG].values())
    for token in ("stu", "other"):
        assert web(token, ZIP).json()["status"] == 403
    assert web("con", f"/ag_api/get_reports_zip/../{PKG}").status_code == 404
    for product in ("NOPE", "..%2F..", "AG%00"):
        assert web("con", f"/ag_api/get_reports_zip/{PHONE}/{product}").headers["content-type"] == "application/json"
    assert web("con", ZIP, attempt_no=7).json()["status"] == 404


def test_zip_can_target_an_older_attempt(env, web):  # noqa: F811
    set_attempts(PKG, "completed", "completed", report_status="ready")
    write_reports(env, PKG, REPORT_FILES[PKG].values())
    assert zip_of(web("con", ZIP, attempt_no=1))
    assert web("con", ZIP, attempt_no=2).json()["status"] == 404  # its files do not exist; never attempt 1's


def test_zip_needs_nama_to_be_on_only_for_attempts(env, web, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "NAMA_ENABLED", False)
    assert web("con", ZIP).headers["content-type"] == "application/json"
