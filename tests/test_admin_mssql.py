"""Admin queries compiled with the real SQL Server dialect, and the endpoint error log.

SQLite accepts ``is_archived IS 1``; SQL Server rejects it (error 102). These tests run every
admin action on the synthetic SQLite database, capture the statement objects it executes and
compile them with the ``mssql+pyodbc`` dialect. Branches that depend on the dialect name are
driven through a session that reports SQL Server. No SQL Server is contacted.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event, select, text, update
from sqlalchemy.dialects.mssql.pyodbc import MSDialect_pyodbc
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

import config
from helper import nama_pricing
from helper.db.sqlalchemy.models import ApiLog, NamaPriceState, Student
from helper.db.sqlalchemy.session import create_session
from routers import actions
from services.admin import admin_panel
from tests.test_admin_panel import (
    ADMIN_TOKEN,
    INS_PHONE,
    _order,
    api,  # noqa: F401  (fixture)
    call,
    session_token,
)
from tests.test_nama_core import (
    INS,
    SCH,
    STU_INS,
    STU_SCH,
    data,
    db,  # noqa: F401  (fixture)
    q,
)

INVALID_ON_SQL_SERVER = re.compile(
    r"\bIS\s+(?!NULL\b|NOT\s+NULL\b)"  # IS 1, IS 0, IS ?: only IS [NOT] NULL is valid
    r"|\b(WHEN|AND|OR|NOT|WHERE)\s+\(?\w+\.is_archived\s*(THEN|AND|OR|GROUP|\)|$)"  # bare BIT as a condition
    r"|\b(true|false)\b|\bLIMIT\b|\|\||\bNULLS\s+(FIRST|LAST)\b|\bILIKE\b"
    r"|\b(strftime|json_extract|ifnull|group_concat|date|datetime|length|substr)\(",
    re.IGNORECASE,
)


def mssql_sql(statement) -> str:
    dialect = MSDialect_pyodbc(paramstyle="qmark")
    dialect.server_version_info = (15, 0)
    dialect._setup_version_attributes()  # as on connect: DATE type and OFFSET/FETCH
    compiled = statement.compile(dialect=dialect, compile_kwargs={"render_postcompile": True})
    return re.sub(r"\s+", " ", str(compiled))


@pytest.fixture()
def statements():
    captured = []

    def capture(_connection, clause, *_args):
        captured.append(clause)

    event.listen(Engine, "before_execute", capture)
    yield captured
    event.remove(Engine, "before_execute", capture)


def archive(*student_ids):
    session = create_session()
    session.execute(update(Student).where(Student.user_id.in_(student_ids)).values(is_archived=True))
    session.commit()
    session.close()


def only(statements, *fragments) -> str:
    found = {sql for sql in map(mssql_sql, statements) if all(fragment in sql for fragment in fragments)}
    assert len(found) == 1, found
    return found.pop()


def global_count(statements) -> str:
    found = [sql for sql in map(mssql_sql, statements) if sql.endswith("AS sum_1 FROM stu")]
    assert len(found) == 1, found
    return found[0]


def test_the_rule_catches_the_reported_sql():
    broken = select(Student.user_id).where(Student.is_archived.is_(True))
    assert mssql_sql(broken).endswith("WHERE stu.is_archived IS 1")
    assert INVALID_ON_SQL_SERVER.search(mssql_sql(broken))
    assert INVALID_ON_SQL_SERVER.search("CASE WHEN stu.is_archived THEN ? ELSE ? END")
    assert not INVALID_ON_SQL_SERVER.search("WHERE a.revoked_at IS NULL AND a.token IS NOT NULL")


def test_dashboard_student_counts(api, statements):  # noqa: F811
    token = session_token(api)
    archive(STU_INS, STU_INS + 1, STU_SCH)
    statements.clear()
    dashboard = data(call(api, token, "ag_admin_dashboard"))

    assert dashboard["students"] == {"registered": 18, "active": 15}
    roles = {row["role"]: row["students"] for row in dashboard["students_by_owner_role"]}
    assert roles == {"ins": 14, "ocon": 1}  # the only SCH student is archived
    assert global_count(statements) == (
        "SELECT count(*) AS count_1, sum(CASE WHEN (stu.is_archived = 1) THEN ? ELSE ? END) AS sum_1 FROM stu"
    )
    by_role = only(statements, "JOIN users ON users.user_id = stu.owner_user_id", "is_archived")
    assert "WHERE stu.is_archived = 0 GROUP BY users.role" in by_role


def test_per_owner_student_counts(api, statements):  # noqa: F811
    token = session_token(api)
    archive(STU_INS, STU_INS + 1, STU_SCH)
    statements.clear()
    accounts = data(call(api, token, "ag_admin_list_accounts"))

    counts = {item["user_id"]: item["students"] for item in accounts["items"]}
    assert counts[INS] == {"total": 15, "active": 13}
    assert counts[SCH] == {"total": 1, "active": 0}
    assert only(statements, "GROUP BY stu.owner_user_id") == (
        "SELECT stu.owner_user_id, count(*) AS count_1, "
        "sum(CASE WHEN (stu.is_archived = 1) THEN ? ELSE ? END) AS sum_1 "
        "FROM stu WHERE stu.owner_user_id IN (?, ?, ?, ?) GROUP BY stu.owner_user_id"
    )


def test_null_archive_flag_still_counts_as_active():
    """The column is NOT NULL, but the counts keep their old NULL meaning: not archived."""
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE stu (user_id INT, owner_user_id INT, is_archived BIT NULL)"))
        connection.execute(text("INSERT INTO stu VALUES (1, 1, 0), (2, 1, 1), (3, 1, NULL), (4, 2, 1)"))
    with Session(engine) as session:
        assert admin_panel._student_counts(session, [1, 2, 3]) == {
            1: {"total": 3, "active": 2},
            2: {"total": 1, "active": 0},
        }


def test_every_admin_action_compiles_for_sql_server(api, statements, monkeypatch):  # noqa: F811
    # The month grouping has a SQLite branch; its SQL Server branch is covered below.
    monkeypatch.setattr(admin_panel, "_capacity_by_month", lambda _session: [])
    monkeypatch.setattr(admin_panel, "_nama_activity", lambda _session: {})
    nama_pricing.reset_cache()
    session = create_session()
    session.add(NamaPriceState(id=1, active_schedule_id=None, revision=0))
    session.commit()
    session.close()
    _order("mssql-order", "paid")
    token = session_token(api)
    phone = {"phone": INS_PHONE}
    dates = {"date_from": "2026-01-01", "date_to": "2099-12-31"}
    tiers = {"tiers": [{"min_quantity": 1, "unit_price_toman": 1000}]}
    requests = {
        "ag_admin_me": {},
        "ag_nama_charge": {**phone, "count": 1, "request_key": "mssql-charge-01"},
        "ag_nama_set_policy": {**phone, "ag": False},
        "ag_nama_get_balance": phone,
        "ag_nama_get_policy": phone,
        "ag_nama_get_capacity_history": phone,
        "ag_change_capacity": {**phone, "kind": "AG", "count": 1},
        "ag_get_user_info": phone,
        "ag_check_student_quiz_answer": {"phone": f"0912{STU_INS:07d}"},
        "ag_admin_dashboard": {},
        "ag_admin_list_accounts": {"q": "Synthetic", "page": 2},
        "ag_admin_get_account": {"user_id": INS},
        "ag_admin_list_transactions": {"q": "mssql", "state": "paid", **dates},
        "ag_admin_list_audit": {"q": "panel", "page": 2, **dates},
        "ag_admin_validate_pricing": tiers,
        "ag_admin_save_pricing_draft": tiers,
        "ag_admin_get_pricing": {},
        "ag_admin_activate_pricing": {"schedule_id": 1, "expected_revision": 0, "request_key": "mssql-publish-1"},
        "ag_admin_signout": {},
    }
    assert set(requests) == set(actions.ADMIN_ACTIONS)  # a new action must be added here
    for action, request in requests.items():
        # The legacy capacity change only reaches the database before the NAMA cutover.
        monkeypatch.setattr(config, "NAMA_ENABLED", action != "ag_change_capacity")
        response = call(api, token, action, request)
        assert response["status"] == 200 and "error" not in response, (action, response)
    call(api, ADMIN_TOKEN, "ag_nama_get_balance", phone)  # static-token lookup
    nama_pricing.reset_cache()

    compiled = {mssql_sql(statement) for statement in statements}
    assert len(compiled) > 60
    assert [sql for sql in compiled if INVALID_ON_SQL_SERVER.search(sql)] == []
    assert any("admin_session.revoked_at IS NULL" in sql for sql in compiled)  # real NULL checks stay


def test_sql_server_only_branches_compile(db):  # noqa: F811
    from datetime import date

    from helper import nama_overview

    captured = []

    class SqlServerSession:
        def get_bind(self):
            return SimpleNamespace(dialect=SimpleNamespace(name="mssql"))

        def execute(self, statement):
            captured.append(mssql_sql(statement))
            return SimpleNamespace(all=lambda: [])

    session = SqlServerSession()
    assert len(admin_panel._capacity_by_month(session)) == 12
    admin_panel._nama_activity(session)
    nama_overview._trend(session, Student.is_archived == 0, 7)
    assert [sql for sql in captured if INVALID_ON_SQL_SERVER.search(sql)] == []
    joined = "\n".join(captured)
    assert "GROUP BY year(capacity_logs.created_time), month(capacity_logs.created_time)" in joined
    assert "GROUP BY CAST(nama_assignment.created_time AS DATE)" in joined
    assert date.today().strftime("%Y-%m") == admin_panel._months()[-1]


# ----------------------------------------------------------------------------- error logging


def _break_dashboard(monkeypatch):
    def fail(session):
        session.execute(text("SELECT broken_column FROM stu WHERE first_name = :name"), {"name": "private-name"})

    monkeypatch.setattr(admin_panel, "_capacity_by_month", fail)


def test_each_sql_failure_is_stored_with_its_endpoint(api, db, monkeypatch):  # noqa: F811
    token = session_token(api)
    _break_dashboard(monkeypatch)
    responses = [call(api, token, "ag_admin_dashboard") for _ in range(2)]
    for response in responses:
        assert response["status"] == 500 and "broken_column" not in str(response)
    rows = q(db, select(ApiLog.end_point, ApiLog.func_name, ApiLog.error_p))
    assert len(rows) == 2  # one row per failure
    for end_point, func_name, error in rows:
        assert (end_point, func_name) == ("ag_api/admin_request", "admin_api")
        assert "broken_column" in error and "[SQL: SELECT" in error
        assert token not in error


def test_a_failed_database_log_keeps_the_original_error(api, monkeypatch, caplog):  # noqa: F811
    token = session_token(api)
    _break_dashboard(monkeypatch)

    def unavailable(**_kwargs):
        raise RuntimeError("log table unavailable")

    monkeypatch.setattr("helper.service_errors.create_api_log", unavailable)
    assert call(api, token, "ag_admin_dashboard")["status"] == 500
    assert "log table unavailable" in caplog.text
    assert "ag_api/admin_request (admin_api)" in caplog.text and "no such column: broken_column" in caplog.text
    assert token not in caplog.text


def test_application_engine_keeps_bound_values_out_of_errors():
    from helper.db.sqlalchemy.engine import get_engine

    assert get_engine.__wrapped__().hide_parameters is True  # built, never connected
    engine = create_engine("sqlite://", hide_parameters=True)
    with engine.connect() as connection, pytest.raises(SQLAlchemyError) as error:
        connection.execute(text("SELECT missing WHERE 1 = :phone"), {"phone": "09120000000"})
    assert "SELECT missing" in str(error.value) and "09120000000" not in str(error.value)
