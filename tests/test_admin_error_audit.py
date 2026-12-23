"""Admin error logs and audit rows: identity, redaction, column limits, atomicity and fallbacks.

Drives the real ``/ag_api/admin_request`` route on the synthetic SQLite database. SQLite does not
enforce column lengths, so the limits are asserted on the stored values.
"""

from __future__ import annotations

import json
import re

import pytest
from sqlalchemy import func, select

import config
from helper import nama_pricing
from helper.db.sqlalchemy.models import (
    AdminLog,
    ApiLog,
    CapacityLog,
    CapacityPackage,
    NamaAccountPolicy,
    NamaPriceActivation,
    NamaPriceSchedule,
    NamaPriceState,
    NamaRequest,
)
from helper.db.sqlalchemy.queries.admin import create_admin_log
from helper.db.sqlalchemy.session import create_session
from helper.log_sanitizer import clip, describe_exception, sanitize_log_text
from helper.service_errors import service_exception_error_logging
from services.admin import admin_panel, admin_service
from tests.test_admin_panel import (
    ADMIN_TOKEN,
    INS_PHONE,
    api,  # noqa: F401  (fixture)
    call,
    session_token,
)
from tests.test_nama_core import INS, data, db, q  # noqa: F401  (db is a fixture)

TIERS = [{"min_quantity": 1, "unit_price_toman": 1000}]
DRIVER_ERROR = (
    "(pyodbc.IntegrityError) ('23000', \"[23000] Violation of UNIQUE KEY constraint 'uq_x'. Cannot insert "
    "duplicate key in object 'dbo.users'. The duplicate key value is (09123456789, Private Name). (2627)\")"
)


@pytest.fixture()
def admin(api):  # noqa: F811
    nama_pricing.reset_cache()
    session = create_session()
    session.add(NamaPriceState(id=1, active_schedule_id=None, revision=0))
    session.commit()
    session.close()
    yield session_token(api)
    nama_pricing.reset_cache()


MUTATIONS = {
    "ag_nama_charge": {"phone": INS_PHONE, "count": 3, "request_key": "audit-charge-01"},
    "ag_nama_set_policy": {"phone": INS_PHONE, "ag": 0},
    "ag_change_capacity": {"phone": INS_PHONE, "kind": "AG", "count": 2},
    "ag_admin_save_pricing_draft": {"tiers": TIERS},
    "ag_admin_activate_pricing": {"schedule_id": 1, "expected_revision": 0, "request_key": "audit-publish-1"},
}


def prepare(monkeypatch, action):
    # The legacy capacity change is only accepted before the NAMA cutover.
    monkeypatch.setattr(config, "NAMA_ENABLED", action != "ag_change_capacity")
    if action == "ag_admin_activate_pricing":
        session = create_session()
        nama_pricing.save_draft(session, 7, TIERS)
        session.commit()
        session.close()


def state(db):  # noqa: F811
    """Everything the mutations may change."""
    return {
        "packages": q(db, select(CapacityPackage.capacity_package_id, CapacityPackage.allowed)),
        "logs": q(db, select(func.count()).select_from(CapacityLog)),
        "requests": q(db, select(func.count()).select_from(NamaRequest)),
        "policy": q(db, select(NamaAccountPolicy.owner_user_id, NamaAccountPolicy.ag_allowed)),
        "schedules": q(db, select(func.count()).select_from(NamaPriceSchedule)),
        "activations": q(db, select(func.count()).select_from(NamaPriceActivation)),
        "revision": q(db, select(NamaPriceState.revision)),
    }


def audits(db, action):  # noqa: F811
    return q(
        db,
        select(
            AdminLog.admin_id,
            AdminLog.admin_name,
            AdminLog.response_status,
            AdminLog.response_message,
            AdminLog.tracking_code,
        ).where(AdminLog.action_type == action),
    )


def assert_generic(response):
    assert response["status"] == 500 and response["tracking_code"] is None
    text = json.dumps(response, ensure_ascii=False)
    assert "مشکلی در ارتباط با سرویس‌ها" in text
    for leaked in ("pyodbc", "SELECT", "constraint", "09123456789", "Private Name", "RuntimeError"):
        assert leaked not in text


# ----------------------------------------------------------------------------- audit rows


@pytest.mark.parametrize("action", MUTATIONS)
def test_a_successful_mutation_has_one_audit_row(api, db, admin, monkeypatch, action):  # noqa: F811
    prepare(monkeypatch, action)
    before = state(db)
    response = call(api, admin, action, MUTATIONS[action])
    assert response["status"] == 200 and "error" not in response, response
    assert state(db) != before
    rows = audits(db, action)
    assert [tuple(row[:3]) for row in rows] == [(7, "panel_admin", "200")]
    assert rows[0][4] and rows[0][4] == response["tracking_code"]


@pytest.mark.parametrize("action", MUTATIONS)
def test_a_mutation_is_rolled_back_when_its_audit_cannot_be_written(
    api,  # noqa: F811
    db,  # noqa: F811
    admin,
    monkeypatch,
    caplog,
    action,
):
    prepare(monkeypatch, action)
    before = state(db)

    def unavailable(**_kwargs):
        raise RuntimeError(DRIVER_ERROR)

    monkeypatch.setattr(admin_service, "create_admin_log", unavailable)
    assert_generic(call(api, admin, action, MUTATIONS[action]))
    assert state(db) == before
    assert audits(db, action) == []
    lost = [record.getMessage() for record in caplog.records if "Admin audit write failed" in record.getMessage()]
    assert len(lost) == 1 and f"action={action} admin_id=7 status=500" in lost[0]
    assert "09123456789" not in caplog.text and "Private Name" not in caplog.text


@pytest.mark.parametrize("action", MUTATIONS)
def test_a_crashed_mutation_is_recorded_with_its_admin(api, db, admin, monkeypatch, action):  # noqa: F811
    prepare(monkeypatch, action)
    before = state(db)
    real = admin_service.AdminAudit.record

    def crash(self, session, **kwargs):  # the last step before the commit
        real(self, session, **kwargs)
        raise RuntimeError(DRIVER_ERROR)

    monkeypatch.setattr(admin_service.AdminAudit, "record", crash)
    assert_generic(call(api, admin, action, MUTATIONS[action]))
    assert state(db) == before
    rows = audits(db, action)
    assert [tuple(row[:3]) for row in rows] == [(7, "panel_admin", "500")]  # no leftover success row
    assert "RuntimeError" in rows[0][3] and "09123456789" not in rows[0][3]

    ((error, details),) = q(db, select(ApiLog.error_p, ApiLog.data))
    details = json.loads(details)
    assert (details["action_type"], details["admin_id"], details["admin_name"]) == (action, 7, "panel_admin")
    assert "uq_x" in error and "09123456789" not in error


def test_replays_and_refusals_are_audited_without_a_change(api, db, admin):  # noqa: F811
    request = MUTATIONS["ag_nama_charge"]
    data(call(api, admin, "ag_nama_charge", request))
    before = state(db)
    assert data(call(api, admin, "ag_nama_charge", request))["replayed"] is True
    refused = call(api, admin, "ag_nama_charge", {**request, "count": 0, "request_key": "audit-charge-02"})
    assert refused["error_code"] == "invalid"
    assert state(db) == before
    assert len(audits(db, "ag_nama_charge")) == 3


def test_an_audit_constraint_error_is_not_reported_as_success(api, db, admin, monkeypatch, caplog):  # noqa: F811
    from sqlalchemy.exc import IntegrityError

    before = state(db)

    def refused(self, _session, **_kwargs):
        raise IntegrityError("INSERT INTO admin_logs", {}, Exception(DRIVER_ERROR))

    monkeypatch.setattr(admin_service.AdminAudit, "record", refused)
    response = call(api, admin, "ag_nama_charge", MUTATIONS["ag_nama_charge"])
    assert response["error_code"] == "busy"
    assert state(db) == before
    assert "rolled back by a constraint" in caplog.text and "uq_x" in caplog.text
    assert "09123456789" not in caplog.text


def test_oversized_audit_values_are_fitted_to_the_columns(db):  # noqa: F811
    def store(phone, message="ok"):
        session = create_session()
        create_admin_log(session, 7, "n" * 150, "a" * 150, phone, None, None, "s" * 30, message, "t" * 150)
        session.commit()
        session.close()

    store("+98 912 345 6789", "پیام " * 200)
    store("0912-345-6789-0000")
    store({"nested": "value"})
    store("09123456789")
    rows = q(db, select(AdminLog).order_by(AdminLog.id))
    assert [row.target_phone for row in rows] == ["989123456789", None, None, "09123456789"]
    assert len(rows[0].response_message) == 500 and rows[0].response_message.endswith("…")
    assert rows[0].response_message.startswith("پیام پیام")
    assert (len(rows[0].admin_name), len(rows[0].action_type)) == (100, 100)
    assert (len(rows[0].response_status), len(rows[0].tracking_code)) == (20, 100)


def test_an_oversized_phone_keeps_its_audit_row(api, db, admin):  # noqa: F811
    phone = "9" * 40
    call(api, admin, "ag_nama_charge", {**MUTATIONS["ag_nama_charge"], "phone": phone})
    ((target, stored),) = q(
        db, select(AdminLog.target_phone, AdminLog.request_data).where(AdminLog.action_type == "ag_nama_charge")
    )
    assert target is None and json.loads(stored)["phone"] == phone


def test_clip_counts_utf16_units_like_sql_server():
    assert clip(None, 5) is None and clip("abcde", 5) == "abcde" and clip("abcdef", 5) == "abcd…"
    emoji = clip("😀" * 5, 5)  # two units each
    assert emoji == "😀😀…" and len(emoji.encode("utf-16-le")) // 2 <= 5


# ----------------------------------------------------------------------------- error logs


@pytest.mark.parametrize(
    ("action", "helper_name"),
    [
        ("ag_change_capacity", "get_user_role_by_phone"),
        ("ag_get_user_info", "get_admin_user_info_by_phone"),
        ("ag_check_student_quiz_answer", "get_student_quiz_answer_info_by_phone"),
    ],
)
@pytest.mark.parametrize("static_token", [False, True])
def test_legacy_actions_hide_database_errors(
    api,  # noqa: F811
    db,  # noqa: F811
    admin,
    monkeypatch,
    action,
    helper_name,
    static_token,
):
    monkeypatch.setattr(config, "NAMA_ENABLED", False)

    def broken(**_kwargs):
        raise RuntimeError(DRIVER_ERROR)

    monkeypatch.setattr(admin_service, helper_name, broken)
    request = {"phone": INS_PHONE, "kind": "AG", "count": 1, "password": "synthetic-secret"}
    assert_generic(call(api, ADMIN_TOKEN if static_token else admin, action, request))

    ((end_point, error, details, created),) = q(
        db, select(ApiLog.end_point, ApiLog.error_p, ApiLog.data, ApiLog.created_time)
    )
    assert end_point == "ag_api/admin_request" and created is not None
    details = json.loads(details)
    assert details["action_type"] == action and details["admin_id"] == 7
    assert details["admin_auth"] == ("static" if static_token else "session")
    trace = details["exceptions"][0]["trace"]
    assert any(re.match(r"services/admin/admin_service\.py:\d+ in ", line) for line in trace)
    for secret in (admin, ADMIN_TOKEN, "synthetic-secret", INS_PHONE, "09123456789", "Private Name"):
        assert secret not in error + json.dumps(details, ensure_ascii=False)
    assert [row[2] for row in audits(db, action)] == ["500"]


def test_legacy_validation_messages_are_unchanged(api, admin, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "NAMA_ENABLED", False)
    missing = json.dumps(call(api, admin, "ag_get_user_info", {}), ensure_ascii=False)
    unknown = json.dumps(call(api, admin, "ag_get_user_info", {"phone": "09000000000"}), ensure_ascii=False)
    count = json.dumps(
        call(api, admin, "ag_change_capacity", {"phone": INS_PHONE, "kind": "AG", "count": -1}), ensure_ascii=False
    )
    assert "phone" in missing
    assert "کاربری با این شماره تلفن یافت نشد." in unknown
    assert "تعداد باید یک عدد صحیح مثبت باشد." in count


def test_rejected_tokens_never_reach_a_handler_or_the_logs(api, db, admin):  # noqa: F811
    for token in ("adm_forged-session-token", "wrong-static-token", None):
        assert call(api, token, "ag_change_capacity", MUTATIONS["ag_change_capacity"])["status"] == 404
    assert q(db, select(ApiLog)) == [] and audits(db, "ag_change_capacity") == []


def test_a_database_log_failure_falls_back_once_without_secrets(api, admin, monkeypatch, caplog):  # noqa: F811
    attempts = []

    def unavailable(**_kwargs):
        attempts.append(1)
        raise RuntimeError(DRIVER_ERROR)

    monkeypatch.setattr("helper.service_errors.create_api_log", unavailable)
    monkeypatch.setattr(admin_panel, "_capacity_by_month", lambda _session: 1 / 0)
    assert_generic(call(api, admin, "ag_admin_dashboard"))
    assert len(attempts) == 1  # no recursive logging
    assert "division by zero" in caplog.text and "ZeroDivisionError" in caplog.text
    assert '"action_type": "ag_admin_dashboard"' in caplog.text and '"admin_id": 7' in caplog.text
    for secret in (admin, "09123456789", "Private Name"):
        assert secret not in caplog.text


def test_service_errors_are_sanitized_and_never_raise(db):  # noqa: F811
    request = {"phone": "09120000000", "token": "synthetic-token", "nested": [{"password": "synthetic-secret"}]}
    service_exception_error_logging("ag_api/x", "f" * 200, DRIVER_ERROR, request, {"user_id": INS, "phone": "9" * 30})
    service_exception_error_logging("ag_api/x", "f", "plain", {"value": object()}, None)
    rows = q(db, select(ApiLog).order_by(ApiLog.id))
    assert len(rows) == 2 and len(rows[0].func_name) == 100 and len(rows[0].phone) == 12
    assert "synthetic-token" not in rows[0].data and "synthetic-secret" not in rows[0].data
    assert "Private Name" not in rows[0].error_p


# ----------------------------------------------------------------------------- redaction


@pytest.mark.parametrize(
    ("text", "secret", "kept"),
    [
        (DRIVER_ERROR, "Private Name", "uq_x"),
        (
            "[SQL: SELECT 1]\n[parameters: ('Private Name', [1])]\n(Background on this error)",
            "Private Name",
            "SELECT 1",
        ),
        (
            "String data would be truncated in table 'x', column 'y'. Truncated value: 'Private'.",
            "Private",
            "column 'y'",
        ),
        (
            "Conversion failed when converting the nvarchar value 'Private' to data type int.",
            "Private",
            "data type int",
        ),
        ("invalid literal for int() with base 10: 'Private'", "Private", "base 10"),
        ("DRIVER={ODBC};UID=app;PWD={s3cret};x", "s3cret", "ODBC"),
        ("header Authorization: Bearer abcdefghijkl.mnop", "abcdefghijkl", "header"),
        ('{"session_token": "opaque-value"}', "opaque-value", "session_token"),
        ("token adm_abcdefghijklmnop rejected", "adm_abc", "rejected"),
        ("hash " + "a1" * 32, "a1a1", "hash"),
        ("phone +989123456789", "9123456789", "phone"),
        ("mail synthetic@example.test", "synthetic@", "mail"),
    ],
)
def test_sensitive_values_are_redacted(text, secret, kept):
    cleaned = sanitize_log_text(text)
    assert secret not in cleaned and kept in cleaned and "REDACTED" in cleaned


def test_useful_diagnostics_survive():
    error = "Incorrect syntax near '1'. (102) [SQL: SELECT stu.token FROM stu WHERE stu.token = ? AND id = 1403091234]"
    assert sanitize_log_text(error) == error
    try:
        try:
            int("private")
        except ValueError as cause:
            raise RuntimeError("outer") from cause
    except RuntimeError as exc:
        chain = describe_exception(exc)
    assert [item["type"] for item in chain] == ["RuntimeError", "ValueError"]
    assert "private" not in json.dumps(chain) and "tests/test_admin_error_audit.py" in chain[0]["trace"][0]
