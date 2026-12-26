"""Student and management sign-out: the server-side token is deleted and refused afterwards."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from helper import auth_context, service_errors
from helper.db.sqlalchemy.models import Token
from helper.db.sqlalchemy.session import create_session
from routers import actions
from services.auth import auth_service
from tests.test_nama_core import INS, STU_INS, db, q  # noqa: F401  (db is a fixture)

STUDENT, OTHER, MANAGER = "synthetic-token-a", "synthetic-token-b", "synthetic-token-c"
SIGN_OUT = ["ags_sign_out", "ags_remove_token"]


@pytest.fixture()
def client(db):  # noqa: F811
    session = create_session()
    session.add_all(
        [
            Token(user_id=STU_INS, token=STUDENT),
            Token(user_id=STU_INS + 1, token=OTHER),
            Token(user_id=INS, token=MANAGER),
        ]
    )
    session.commit()
    session.close()
    app = FastAPI()
    app.include_router(actions.router)
    return TestClient(app)


def call(client, endpoint, action, token=STUDENT, user_id=STU_INS):
    body = {"action_type": action, "request_data": {"user_id": user_id, "token": token}}
    return client.post(f"/ags_api/{endpoint}", json=body).json()


def protected(client, token=STUDENT, user_id=STU_INS):
    return call(client, "select_request", "ags_get_access_product", token, user_id)["status"]


def tokens(engine):
    return {row[0] for row in q(engine, select(Token.token))}


@pytest.mark.parametrize("action", SIGN_OUT)
def test_sign_out_revokes_the_token_on_the_server(client, db, action):  # noqa: F811
    assert protected(client) == 200
    response = call(client, "delete_request", action)
    assert response["status"] == 200 and response["tracking_code"], response
    assert tokens(db) == {OTHER, MANAGER}  # nobody else is signed out
    assert protected(client) == 404
    assert protected(client, OTHER, STU_INS + 1) == 200
    assert call(client, "delete_request", action)["status"] == 404  # a repeat has no session left


@pytest.mark.parametrize("action", SIGN_OUT)
def test_sign_out_needs_the_callers_own_token(client, db, action):  # noqa: F811
    for token, user_id in ((STUDENT, STU_INS + 1), ("unknown", STU_INS), ("", STU_INS)):
        response = call(client, "delete_request", action, token, user_id)
        assert response["status"] == 404 and response["tracking_code"] is None
    assert tokens(db) == {STUDENT, OTHER, MANAGER}


@pytest.mark.parametrize("action", SIGN_OUT)
def test_a_failed_sign_out_is_not_reported_as_success(client, db, monkeypatch, action):  # noqa: F811
    def unavailable(**_kwargs):
        raise OperationalError("DELETE FROM tokens", {}, Exception("database unavailable"))

    monkeypatch.setattr(auth_service, "delete_token_for_user", unavailable)
    response = call(client, "delete_request", action)
    assert response["tracking_code"] is None and response["error"]
    assert "FROM tokens" not in str(response)
    assert STUDENT in tokens(db) and protected(client) == 200


def test_devices_share_one_token_so_sign_out_ends_all_of_them(client, db):  # noqa: F811
    """Existing policy, kept: ``tokens`` holds one row per user and sign-in reuses it."""
    assert auth_service._create_token([STU_INS, "synthetic", "stu"]) == STUDENT  # a second device
    call(client, "delete_request", "ags_sign_out")
    assert protected(client) == 404
    assert auth_service._create_token([STU_INS, "synthetic", "stu"]) != STUDENT  # a new sign-in


def test_an_unreadable_session_is_an_error_and_not_an_ended_session(client, db, monkeypatch):  # noqa: F811
    """Clients read 404 as "the session is over", so a database failure must not look like one."""

    def unavailable(**_kwargs):
        raise OperationalError("SELECT token FROM tokens", {"token": STUDENT}, Exception("database unavailable"))

    logged = []
    monkeypatch.setattr(service_errors, "create_api_log", lambda **row: logged.append(row))
    with monkeypatch.context() as broken:
        broken.setattr(auth_context, "get_user_identity_by_token", unavailable)
        for endpoint, action in (("delete_request", "ags_sign_out"), ("select_request", "ags_get_access_product")):
            response = call(client, endpoint, action)
            assert response["status"] == 500 and response["tracking_code"] is None
            assert "FROM tokens" not in str(response)
        assert management(client, "delete_request", "ag_sign_out")["status"] == 500
    assert len(logged) == 3 and STUDENT not in str(logged) and MANAGER not in str(logged)
    assert tokens(db) == {STUDENT, OTHER, MANAGER} and protected(client) == 200


# ----------------------------------------------------------------------------- management accounts


def management(client, endpoint, action, token=MANAGER, user_id=INS):
    body = {"action_type": action, "request_data": {"user_id": user_id, "token": token}}
    return client.post(f"/ag_api/{endpoint}", json=body).json()


@pytest.mark.parametrize("action", ["ag_sign_out", "ag_remove_token"])
def test_management_sign_out_revokes_the_shared_token(client, db, action):  # noqa: F811
    assert management(client, "select_request", "ag_get_psy_catalog")["status"] == 200
    assert auth_service._create_token([INS, "synthetic", "ins"]) == MANAGER  # a second device or person
    response = management(client, "delete_request", action)
    assert response["status"] == 200 and response["tracking_code"], response
    assert tokens(db) == {STUDENT, OTHER}  # the institute's students stay signed in
    assert management(client, "select_request", "ag_get_psy_catalog")["status"] == 404
    assert management(client, "delete_request", action)["status"] == 404


@pytest.mark.parametrize("action", ["ag_sign_out", "ag_remove_token"])
def test_management_sign_out_needs_its_own_token(client, db, action):  # noqa: F811
    assert management(client, "delete_request", action, STUDENT, INS)["status"] == 404
    assert management(client, "delete_request", action, "unknown")["status"] == 404
    assert tokens(db) == {STUDENT, OTHER, MANAGER}


def test_the_aliases_are_the_same_handler():
    for names in (actions.STUDENT_DELETE_ACTIONS, actions.MANAGEMENT_DELETE_ACTIONS):
        assert len(names) == 2 and len(set(names.values())) == 1
