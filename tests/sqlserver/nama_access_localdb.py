"""Next-attempt rule, package filters, dashboard and games switch on a disposable SQL Server LocalDB.

Not collected by a plain pytest run, because it needs Windows and LocalDB. CI runs it as:
    python -m pytest tests/sqlserver/nama_access_localdb.py
It creates its own LocalDB instance and removes it. All rows are synthetic; no server is contacted.
"""

import shutil
import subprocess
import tempfile
import threading
import uuid
from pathlib import Path

import pyodbc
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from games.access import games_switches
from helper import nama, nama_attempts, nama_overview
from helper.db import db_creator, live_migration, nama_migration
from helper.db.sqlalchemy.filters import StudentFilters
from helper.db.sqlalchemy.models import StudentGamesAccess
from helper.db.sqlalchemy.queries.students import student_list_statement
from helper.nama_report_state import attach_report_states

pyodbc.pooling = False
INSTANCE = "AGB2BNamaAccessTest"
PKG, SINGLE, INS, CON = "PSY_OCD", "PSY_NEO", 1, 4
STUDENTS = (101, 102, 103)
SEED = """
SET IDENTITY_INSERT users ON;
INSERT users (user_id, phone, password, role) VALUES (1, '1', 'x', 'ins'), (4, '4', 'x', 'con'),
    (101, '101', 'x', 'stu'), (102, '102', 'x', 'stu'), (103, '103', 'x', 'stu');
SET IDENTITY_INSERT users OFF;
INSERT stu (user_id, first_name, last_name, access, owner_user_id, consultant_user_id)
SELECT user_id, N'Synthetic', N'S', N'{}', 1, 4 FROM users WHERE role = 'stu';
INSERT con (user_id, first_name, last_name, owner_user_id) VALUES (4, N'Synthetic', N'C', 1);
"""


def url():
    return (
        f"DRIVER={{ODBC Driver 17 for SQL Server}};SERVER=(localdb)\\{INSTANCE};"
        "DATABASE=AGB2B_COPY;Trusted_Connection=yes;"
    )


@pytest.fixture(scope="module")
def engine():
    found = shutil.which("SqlLocalDB.exe")
    tool = found or str(sorted(Path(r"C:\Program Files\Microsoft SQL Server").glob("*/Tools/Binn/SqlLocalDB.exe"))[-1])
    existing = subprocess.run([tool, "info"], capture_output=True, text=True, check=True).stdout.split()
    assert INSTANCE not in existing, f"{INSTANCE} already exists; not touching it"
    folder = Path(tempfile.gettempdir()) / f"agb2b-nama-access-{uuid.uuid4().hex}"
    folder.mkdir()
    subprocess.run([tool, "create", INSTANCE, "-s"], check=True, capture_output=True)
    try:
        master = pyodbc.connect(url().replace("AGB2B_COPY", "master"), autocommit=True, timeout=60)
        master.execute(
            f"CREATE DATABASE AGB2B_COPY ON (NAME = data, FILENAME = '{folder}\\copy.mdf') "
            f"LOG ON (NAME = logs, FILENAME = '{folder}\\copy.ldf')"
        )
        master.close()
        connection = pyodbc.connect(url(), timeout=30)
        cursor = connection.cursor()
        db_creator.create_tables(connection, cursor, db_creator.DEFAULT_TABLES)
        db_creator.create_purchase_schema(connection, cursor)
        cursor.execute(SEED)
        connection.commit()
        live_migration.ensure_migration_log_table(connection, cursor, False)
        for _ in range(2):  # the second run must change nothing
            for migration in nama_migration.NAMA_MIGRATIONS:
                migration.apply(connection, cursor, False)
        for student in STUDENTS:
            cursor.execute(
                "INSERT nama_assignment (stu_user_id, owner_user_id, source, snapshot_json, future_psy_attempts) "
                "VALUES (?, 1, 'ordinary', '{}', 4)",
                student,
            )
            for name in ("AG", "SCL", PKG, SINGLE):
                cursor.execute(
                    "INSERT nama_entitlement (assignment_id, stu_user_id, package_name, attempts_allowed, "
                    "attempts_used, origin) SELECT id, stu_user_id, ?, ?, 0, 'allocation' FROM nama_assignment "
                    "WHERE stu_user_id = ?",
                    name,
                    1 if name in ("AG", "SCL") else 4,
                    student,
                )
                cursor.execute(
                    "INSERT student_package_access (stu_user_id, owner_user_id, package_name, permission, [limit]) "
                    "VALUES (?, 1, ?, ?, 0)",
                    student,
                    name,
                    int(student != 103),
                )
        connection.commit()
        connection.close()
        db = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(url(), timeout=30))
        yield db
        db.dispose()
    finally:
        subprocess.run([tool, "stop", INSTANCE, "-k"], check=False, capture_output=True)
        subprocess.run([tool, "delete", INSTANCE], check=False, capture_output=True)
        shutil.rmtree(folder, ignore_errors=True)


def run(engine, call):
    with Session(engine) as session, session.begin():
        return call(session)


def start(engine, student, package):
    return run(engine, lambda s: nama_attempts.start_attempt(s, student, package))


def restart(engine, package, role="con", actor_id=CON):
    updates = [{"package": package, "restart": 1}]
    return run(engine, lambda s: nama.set_permissions(s, nama.Actor("user", actor_id, role), 101, updates))


def finish(engine):
    def call(session):
        for attempt in nama_attempts.attempts_of(session, 101):
            attempt.state = "completed"

    run(engine, call)


def refused(code, call):
    with pytest.raises(nama.NamaError) as error:
        call()
    assert error.value.code == code


def listed(engine, **filters):
    def call(session):
        statement = student_list_statement("owner", INS, filters=StudentFilters(package_name=PKG, **filters))
        return {row.user_id for row in session.execute(statement).mappings()}

    return run(engine, call)


def test_next_attempt_rule_filters_and_dashboard(engine):
    assert listed(engine, package_access="granted") == {101, 102}
    assert listed(engine, package_access="none") == {103}
    assert listed(engine, package_progress="not_started") == set(STUDENTS)

    start(engine, 101, PKG)
    assert listed(engine, package_progress="in_progress") == {101}
    finish(engine)
    assert listed(engine, package_progress="completed") == {101}
    refused("restart_required", lambda: start(engine, 101, PKG))
    refused("student_not_found", lambda: restart(engine, PKG, "ins", 999999))
    restart(engine, PKG, "ins", INS)  # the owning account and the assigned counselor may both do it
    restart(engine, PKG)

    # Six real connections at once: the entitlement row lock lets exactly one attempt open.
    results, barrier = [], threading.Barrier(6)

    def race():
        barrier.wait()
        try:
            results.append(start(engine, 101, PKG)["attempt_id"])
        except Exception as error:  # a deadlock or lock timeout victim is retried by the service layer
            results.append(error)

    threads = [threading.Thread(target=race) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    opened = {item for item in results if isinstance(item, int)}
    assert len(opened) == 1, results
    rows = run(engine, lambda s: [a.attempt_no for a in nama_attempts.attempts_of(s, 101, PKG)])
    assert sorted(rows) == [1, 2]
    finish(engine)
    refused("restart_required", lambda: start(engine, 101, PKG))

    start(engine, 101, SINGLE)
    finish(engine)
    refused("single_completion", lambda: start(engine, 101, SINGLE))
    refused("single_completion", lambda: restart(engine, SINGLE))

    view = run(engine, lambda s: nama_overview.dashboard(s, role="ins", user_id=INS))
    assert [view["components"][key]["access"] for key in ("AG", "SCL", "PSY")] == [2, 2, 2]
    summary = run(engine, lambda s: nama_overview.list_summaries(s, STUDENTS, PKG))
    assert summary[101]["selected"]["start_state"] == "restart_required"

    def report_rows(session):
        rows = [{"user_id": stu, "phone": f"0912{stu}", "education_level": "first"} for stu in STUDENTS]
        nama_overview.attach_summaries(session, rows, PKG)
        attach_report_states(session, rows, PKG)
        return {row["user_id"]: row["nama"] for row in rows}

    states = run(engine, report_rows)[101]
    assert states["selected"]["report_state"]["status"] == "not_requested"
    assert states["packages"]["AG"]["report_state"]["status"] == "quiz_incomplete"


def test_games_switch_defaults_to_open(engine):
    assert run(engine, lambda s: games_switches(s, list(STUDENTS))) == {}
    run(engine, lambda s: s.add(StudentGamesAccess(stu_user_id=101, enabled=False, changed_by=CON)))
    assert run(engine, lambda s: games_switches(s, list(STUDENTS))) == {101: False}
