"""Student sign-out: the server-side token is deleted and refused afterwards."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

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


def test_the_alias_is_the_same_handler_and_only_for_students():
    assert actions.STUDENT_DELETE_ACTIONS["ags_remove_token"] is actions.STUDENT_DELETE_ACTIONS["ags_sign_out"]
    assert set(actions.MANAGEMENT_DELETE_ACTIONS) == {"ag_sign_out"}
