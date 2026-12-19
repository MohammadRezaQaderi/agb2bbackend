"""NAMA-07 admin panel: sessions, authorization, read-only overviews and pricing validation.

Synthetic SQLite database (see tests/test_nama_core.py); drives the real ``/ag_api`` routes.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, update

import config
from helper.db.sqlalchemy.models import (
    Admin,
    AdminLog,
    AdminSession,
    NamaEntitlement,
    PaymentAttempt,
    PurchaseOrder,
    PurchaseOrderItem,
    Token,
)
from helper.db.sqlalchemy.session import create_session
from routers import actions
from tests.test_nama_core import (
    INS,
    STU_INS,
    allocate,
    data,
    db,  # noqa: F401  (fixture)
    q,
)

ADMIN_TOKEN = "synthetic-personal-admin-token-0001"
INS_PHONE = "09110000001"


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@pytest.fixture()
def api(db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "NAMA_PRICE_TIERS", None)
    monkeypatch.setattr(config, "NAMA_PRICE_TIERS_INVALID", False)
    monkeypatch.setattr(config, "NAMA_UNIT_PRICE_TOMAN", None)
    session = create_session()
    session.add(Admin(id=7, admin_name="panel_admin", token_hash=_hash(ADMIN_TOKEN), status="active"))
    session.add(Admin(id=8, admin_name="retired_admin", token_hash=_hash("retired-token"), status="disabled"))
    session.commit()
    session.close()
    app = FastAPI()
    app.include_router(actions.router)
    return TestClient(app)


def signin(api, name="panel_admin", token=ADMIN_TOKEN):
    return api.post("/ag_api/admin_signin", json={"request_data": {"admin_name": name, "token": token}}).json()


def session_token(api):
    response = signin(api)
    return response["response"]["data"]["session_token"]


def call(api, token, action, request_data=None):
    return api.post(
        "/ag_api/admin_request", json={"token": token, "action_type": action, "request_data": request_data or {}}
    ).json()


# ----------------------------------------------------------------------------- authentication


def test_signin_issues_expiring_session_and_signout_revokes_it(api, db):  # noqa: F811
    assert signin(api, token="wrong")["status"] == 404
    assert signin(api, name="nobody")["status"] == 404
    assert signin(api, name="retired_admin", token="retired-token")["status"] == 404

    response = signin(api)
    token = response["response"]["data"]["session_token"]
    assert token.startswith("adm_") and ADMIN_TOKEN not in json.dumps(response)
    stored = q(db, select(AdminSession.token_hash, AdminSession.expires_at))
    assert stored[0][0] == _hash(token)  # only the hash is stored
    assert timedelta(hours=7) < stored[0][1] - datetime.now() <= timedelta(hours=config.ADMIN_SESSION_HOURS)

    me = data(call(api, token, "ag_admin_me"))
    assert me["admin_name"] == "panel_admin" and me["session"] is True

    data(call(api, token, "ag_admin_signout"))
    assert call(api, token, "ag_admin_me")["status"] == 404


def test_expired_session_and_disabled_admin_are_rejected(api, db):  # noqa: F811
    token = session_token(api)
    with db.begin() as connection:
        connection.execute(update(AdminSession).values(expires_at=datetime.now() - timedelta(minutes=1)))
    assert call(api, token, "ag_admin_dashboard")["status"] == 404

    token = session_token(api)
    with db.begin() as connection:
        connection.execute(update(Admin).where(Admin.id == 7).values(status="disabled"))
    assert call(api, token, "ag_admin_dashboard")["status"] == 404


def test_non_admin_credentials_cannot_reach_admin_actions(api):
    for token in (None, "", "user-session-token", "adm_forged", INS_PHONE):
        for action in ("ag_admin_dashboard", "ag_nama_charge", "ag_admin_list_accounts"):
            assert call(api, token, action, {"phone": INS_PHONE, "count": 5})["status"] == 404


def test_real_user_tokens_never_reach_admin_actions(api, db):  # noqa: F811
    session = create_session()
    for user_id, value in ((INS, "ins-user-session-token-000001"), (STU_INS, "stu-user-session-token-000001")):
        session.add(Token(user_id=user_id, token=value))
    session.commit()
    session.close()
    for value in ("ins-user-session-token-000001", "stu-user-session-token-000001"):
        for action in sorted(actions.ADMIN_ACTIONS):
            assert call(api, value, action, {"phone": INS_PHONE, "count": 1})["status"] == 404, action


def test_static_token_reaches_only_legacy_operator_actions(api):
    assert data(call(api, ADMIN_TOKEN, "ag_nama_get_balance", {"phone": INS_PHONE}))
    panel_actions = set(actions.ADMIN_ACTIONS) - actions.ADMIN_STATIC_TOKEN_ACTIONS
    assert {"ag_admin_dashboard", "ag_admin_me", "ag_admin_activate_pricing"} <= panel_actions
    for action in sorted(panel_actions):
        assert call(api, ADMIN_TOKEN, action, {})["status"] == 404, action
    assert actions.ADMIN_STATIC_TOKEN_ACTIONS <= set(actions.ADMIN_ACTIONS)


def test_static_tokens_can_be_switched_off(api, monkeypatch):
    monkeypatch.setattr(config, "ADMIN_LEGACY_TOKENS", False)
    assert call(api, ADMIN_TOKEN, "ag_nama_get_balance", {"phone": INS_PHONE})["status"] == 404
    token = session_token(api)  # the panel session keeps working
    assert data(call(api, token, "ag_nama_get_balance", {"phone": INS_PHONE}))


def test_signin_is_throttled_per_admin_name(api, monkeypatch, db):  # noqa: F811
    for _ in range(config.ADMIN_SIGNIN_MAX_FAILURES):
        assert signin(api, token="wrong-key")["status"] == 404
    throttled = signin(api)  # even the right key waits for the window
    assert throttled["status"] == 429 and "session_token" not in json.dumps(throttled)
    assert signin(api, name="nobody-else", token="wrong")["status"] == 404  # other names unaffected
    # Once the window has passed, the right key works again and resets the count.
    session = create_session()
    session.execute(
        update(AdminLog).values(created_time=datetime.now() - timedelta(minutes=config.ADMIN_SIGNIN_WINDOW_MINUTES + 1))
    )
    session.commit()
    session.close()
    assert signin(api)["status"] == 200
    assert signin(api, token="wrong-key")["status"] == 404


def test_signin_is_throttled_per_client_and_unknown_names_count_too(api, monkeypatch):
    from services.admin import admin_auth

    monkeypatch.setattr(admin_auth, "_client_failures", {})
    for index in range(config.ADMIN_SIGNIN_CLIENT_MAX_FAILURES):
        assert signin(api, name=f"probe-{index}", token="x")["status"] == 404
    assert signin(api)["status"] == 429  # this client is paused for every name
    # Unknown names are throttled exactly like real ones (no enumeration through the limit).
    monkeypatch.setattr(admin_auth, "_client_failures", {})
    for _ in range(config.ADMIN_SIGNIN_MAX_FAILURES):
        signin(api, name="ghost", token="x")
    assert signin(api, name="ghost", token="x")["status"] == 429


def test_key_rotation_revokes_open_sessions(api, db):  # noqa: F811
    from helper.db import create_admin

    token = session_token(api)
    with pytest.raises(ValueError):
        create_admin.upsert_admin("panel_admin", "short", "active")
    assert data(call(api, token, "ag_admin_me"))
    create_admin.upsert_admin("panel_admin", "rotated-synthetic-admin-key-0002", "active")
    assert call(api, token, "ag_admin_me")["status"] == 404
    assert signin(api)["status"] == 404  # the old key is gone
    assert signin(api, token="rotated-synthetic-admin-key-0002")["status"] == 200


def test_tokens_never_reach_logs_or_audit(api, db, caplog):  # noqa: F811
    from helper.log_sanitizer import sanitize_log_data

    caplog.set_level("DEBUG")
    token = session_token(api)
    call(
        api,
        token,
        "ag_nama_charge",
        {"phone": INS_PHONE, "count": 2, "reason": "audit check", "request_key": "audit-check-0001"},
    )
    call(api, ADMIN_TOKEN, "ag_nama_get_balance", {"phone": INS_PHONE})
    signin(api, token="wrong-secret-key-value")
    call(api, token, "ag_admin_signout")
    stored = json.dumps([list(row) for row in q(db, select(AdminLog.request_data, AdminLog.response_message))])
    for secret in (token, ADMIN_TOKEN, "wrong-secret-key-value", token[4:]):
        assert secret not in stored and secret not in caplog.text
    assert sanitize_log_data({"session_token": token})["session_token"] != token


# ----------------------------------------------------------------------------- capacity and policy


def test_charge_is_idempotent_attributed_and_reasoned(api, db):  # noqa: F811
    token = session_token(api)
    request = {"phone": INS_PHONE, "count": 5, "request_key": "panel-charge-0001", "reason": "قرارداد آزمایشی"}
    first = data(call(api, token, "ag_nama_charge", request))
    again = data(call(api, token, "ag_nama_charge", request))
    assert first["balance"] == again["balance"]
    account = data(call(api, token, "ag_admin_get_account", {"user_id": INS}))
    assert account["capacity"] == {"granted": 5, "allocated": 0, "remaining": 5}
    line = account["capacity_history"][0]
    assert line["source"] == "admin_charge" and line["change"] == 5
    assert line["actor"] == "panel_admin" and line["reason"] == "قرارداد آزمایشی"
    # Over-long reasons are refused without charging.
    refused = call(api, token, "ag_nama_charge", {**request, "request_key": "panel-charge-0002", "reason": "x" * 301})
    assert "error" in refused
    assert data(call(api, token, "ag_admin_get_account", {"user_id": INS}))["capacity"]["granted"] == 5


def test_policy_change_applies_to_future_allocations_only(api, db):  # noqa: F811
    token = session_token(api)
    data(call(api, token, "ag_nama_charge", {"phone": INS_PHONE, "count": 2, "request_key": "panel-charge-0003"}))
    data(allocate(STU_INS))
    data(call(api, token, "ag_nama_set_policy", {"phone": INS_PHONE, "ag": False}))
    data(allocate(STU_INS + 1))

    def packages(stu):
        return {row[0] for row in q(db, select(NamaEntitlement.package_name).where(NamaEntitlement.stu_user_id == stu))}

    assert "AG" in packages(STU_INS) and "AG" not in packages(STU_INS + 1)
    account = data(call(api, token, "ag_admin_get_account", {"user_id": INS}))
    assert account["policy"]["ag"] is False
    assert account["capacity"] == {"granted": 2, "allocated": 2, "remaining": 0}
    # Charging does not depend on the policy.
    data(call(api, token, "ag_nama_charge", {"phone": INS_PHONE, "count": 3, "request_key": "panel-charge-0004"}))
    assert data(call(api, token, "ag_admin_get_account", {"user_id": INS}))["capacity"]["remaining"] == 3


# ----------------------------------------------------------------------------- overviews


def test_dashboard_counts_use_real_records(api):
    token = session_token(api)
    empty = data(call(api, token, "ag_admin_dashboard"))
    assert empty["capacity"] == {"granted": 0, "allocated": 0, "remaining": 0}
    assert empty["accounts"] == {"ins": 2, "sch": 1, "ocon": 1, "con": 1}
    data(call(api, token, "ag_nama_charge", {"phone": INS_PHONE, "count": 4, "request_key": "panel-charge-0005"}))
    data(allocate(STU_INS))
    dashboard = data(call(api, token, "ag_admin_dashboard"))
    assert dashboard["capacity"] == {"granted": 4, "allocated": 1, "remaining": 3}
    assert dashboard["nama"]["students_with_nama"] == {"ordinary": 1, "legacy_migrated": 0}
    assert dashboard["students"]["registered"] == dashboard["students"]["active"] > 0
    month = dashboard["capacity_by_month"][-1]
    assert (month["granted"], month["allocated"]) == (4, 1)
    assert [item["action"] for item in dashboard["recent_operations"]] == ["ag_nama_charge"]  # no sign-ins


def test_account_list_filters_and_excludes_affiliated_consultants(api):
    token = session_token(api)
    everything = data(call(api, token, "ag_admin_list_accounts"))
    assert {item["role"] for item in everything["items"]} == {"ins", "sch", "ocon"}
    assert everything["total"] == 4
    institutes = data(call(api, token, "ag_admin_list_accounts", {"role": "ins"}))
    assert institutes["total"] == 2
    found = data(call(api, token, "ag_admin_list_accounts", {"q": "Synthetic S"}))
    assert [item["role"] for item in found["items"]] == ["sch"]
    assert found["items"][0]["policy"]["is_default"] is True
    paged = data(call(api, token, "ag_admin_list_accounts", {"page": 2, "page_size": 10}))
    assert paged["items"] == [] and paged["total"] == 4
    refused = call(api, token, "ag_admin_get_account", {"user_id": 4})  # CON
    assert "error" in refused


def _order(order_id, state, quantity=3, user=INS):
    session = create_session()
    session.add(
        PurchaseOrder(
            order_id=order_id,
            purchaser_user_id=user,
            purchaser_role="ins",
            purchaser_profile_id=1,
            idempotency_key=f"key-{order_id}",
            request_fingerprint="0" * 64,
            currency="IRT",
            total_amount_toman=1000 * quantity,
            price_schedule_version="nama-unit-1000",
            state=state,
        )
    )
    session.flush()
    session.add(
        PurchaseOrderItem(
            order_id=order_id,
            category="NAMA",
            product_id="NAMA",
            product_name="نما",
            quantity=quantity,
            unit_price_toman=1000,
            line_total_toman=1000 * quantity,
            currency="IRT",
            price_source="nama_price_config",
            price_schedule_version="nama-unit-1000",
        )
    )
    session.add(
        PaymentAttempt(
            attempt_id=f"att-{order_id}",
            order_id=order_id,
            attempt_number=1,
            idempotency_key=f"pay-{order_id}",
            provider="mellat",
            amount_toman=1000 * quantity,
            currency="IRT",
            state="failed" if state == "failed" else "initialized",
        )
    )
    session.commit()
    session.close()


def test_transactions_are_filterable_and_read_only(api):
    token = session_token(api)
    _order("00000000-0000-0000-0000-000000000001", "pending")
    _order("00000000-0000-0000-0000-000000000002", "failed", quantity=2)
    listing = data(call(api, token, "ag_admin_list_transactions"))
    assert listing["total"] == 2 and listing["states"]["pending"] == 1
    failed = data(call(api, token, "ag_admin_list_transactions", {"state": "failed"}))
    assert [item["quantity"] for item in failed["items"]] == [2]
    assert failed["items"][0]["payment_attempts"][0]["state"] == "failed"
    assert failed["items"][0]["capacity_granted"] == 0
    assert "error" in call(api, token, "ag_admin_list_transactions", {"state": "paid'--"})
    # No admin action can change an order or a payment.
    assert not [name for name in actions.ADMIN_ACTIONS if "order" in name or "payment" in name or "paid" in name]


def test_audit_shows_whitelisted_details_only(api):
    token = session_token(api)
    data(
        call(
            api,
            token,
            "ag_nama_charge",
            {"phone": INS_PHONE, "count": 1, "request_key": "panel-charge-0006", "reason": "r"},
        )
    )
    data(call(api, token, "ag_admin_dashboard"))
    audit = data(call(api, token, "ag_admin_list_audit"))
    actions_seen = [item["action"] for item in audit["items"]]
    assert actions_seen == ["ag_nama_charge", "ag_admin_signin"]  # reads are not audit events
    charge = audit["items"][0]
    assert charge["admin_name"] == "panel_admin" and charge["details"] == {
        "count": 1,
        "reason": "r",
        "phone": INS_PHONE,
    }
    assert ADMIN_TOKEN not in json.dumps(audit) and token not in json.dumps(audit)
    by_admin = data(call(api, token, "ag_admin_list_audit", {"q": "nobody"}))
    assert by_admin["total"] == 0


def test_failed_signin_is_audited_without_secrets(api, db):  # noqa: F811
    signin(api, token="guessed-token")
    rows = q(db, select(AdminLog.action_type, AdminLog.admin_id, AdminLog.response_status, AdminLog.request_data))
    assert rows == [("ag_admin_signin", None, "404", None)]


# ----------------------------------------------------------------------------- pricing


def test_pricing_is_unconfigured_and_checkout_closed_by_default(api):
    token = session_token(api)
    pricing = data(call(api, token, "ag_admin_get_pricing"))
    assert pricing["configured"] is False and pricing["checkout_open"] is False and pricing["tiers"] == []
    assert pricing["managed"] is False and pricing["max_tiers"] == 5  # no state row: environment mode


def test_pricing_shows_configured_tier_boundaries(api, monkeypatch):
    monkeypatch.setattr(config, "NAMA_PRICE_TIERS", ((1, 900), (10, 800), (50, 700)))
    token = session_token(api)
    pricing = data(call(api, token, "ag_admin_get_pricing"))
    assert pricing["configured"] is True and pricing["source"] == "environment"
    assert pricing["tiers"] == [
        {"min_quantity": 1, "max_quantity": 9, "unit_price_toman": 900},
        {"min_quantity": 10, "max_quantity": 49, "unit_price_toman": 800},
        {"min_quantity": 50, "max_quantity": None, "unit_price_toman": 700},
    ]


@pytest.mark.parametrize(
    ("tiers", "valid"),
    [
        ([{"min_quantity": 1, "unit_price_toman": 500}, {"min_quantity": 20, "unit_price_toman": 450}], True),
        ([{"min_quantity": 2, "unit_price_toman": 500}], False),  # must start at 1
        ([{"min_quantity": 1, "unit_price_toman": 0}], False),  # positive price
        ([{"min_quantity": 1, "unit_price_toman": 500}, {"min_quantity": 1, "unit_price_toman": 400}], False),
        ([{"min_quantity": 1, "unit_price_toman": 500.5}], False),
        ([{"min_quantity": i + 1, "unit_price_toman": 100} for i in range(6)], False),  # six tiers
    ],
)
def test_validate_pricing(api, tiers, valid):
    token = session_token(api)
    response = call(api, token, "ag_admin_validate_pricing", {"tiers": tiers})
    if len(tiers) > 5:
        assert "error" in response
        return
    result = data(response)
    assert result["valid"] is valid
    if valid:
        assert [tier["max_quantity"] for tier in result["tiers"]] == [19, None]
        assert config.NAMA_PRICE_TIERS is None  # validation never changes the live price
