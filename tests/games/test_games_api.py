"""The real FastAPI routes, with the real token check."""

import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from games import actions, settings
from routers.games import router


@pytest.fixture(scope="module")
def client(engine):
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def call(client, user, path, action, data=None, token=None):
    return client.post(
        f"/{path}",
        json={"action_type": action, "request_data": {"user_id": user, "token": token or f"t{user}", **(data or {})}},
    ).json()


def test_hub_and_round_over_http(client, student):
    answer = call(client, student, "ags_api/games/select_request", "game_hub")
    assert answer["status"] == 200 and answer["response"]["data"]["state"] == "ready"
    pack = call(
        client,
        student,
        "ags_api/games/insert_request",
        "game_round_start",
        {"game_id": "m1", "client_round_id": "over-http-1"},
    )["response"]["data"]
    done = call(
        client,
        student,
        "ags_api/games/update_request",
        "game_round_finish",
        {"round_id": pack["round_id"], "counts": {"solved": 0, "wrong": 0, "lost": 3}, "duration_ms": 9500},
    )
    assert done["response"]["data"]["round_id"] == pack["round_id"]


def test_wrong_session(client, student, make_user):
    other = make_user()
    for token in ("nope", f"t{other}"):
        assert call(client, student, "ags_api/games/select_request", "game_hub", token=token)["status"] == 404


def test_roles_do_not_mix(client, student, make_user):
    boss = make_user("ins")
    assert "error" in call(client, student, "ag_api/games/select_request", "game_student_summary")
    assert "error" in call(client, boss, "ags_api/games/select_request", "game_hub")
    assert call(client, boss, "ag_api/games/select_request", "game_student_summary")["response"]["data"]["total"] == 0


def test_errors_are_friendly(client, student):
    answer = call(client, student, "ags_api/games/select_request", "game_home", {"game_id": "zz"})
    assert answer["code"] == "unknown_game" and "پیدا نشد" in answer["error"]


def test_missing_tables_mean_preparing(client, student, monkeypatch):
    from sqlalchemy.exc import ProgrammingError

    def missing(*_):
        raise ProgrammingError("select", {}, Exception("('42S02', \"Invalid object name 'dbo.game_profile'\")"))

    monkeypatch.setattr(actions.service, "hub", missing)
    assert call(client, student, "ags_api/games/select_request", "game_hub")["response"]["data"] == {
        "state": "preparing"
    }


@pytest.fixture
def stored(monkeypatch):
    rows = []
    monkeypatch.setattr("helper.service_errors.create_api_log", lambda session, **row: rows.append(row))
    return rows


@pytest.mark.parametrize("problem", [ZeroDivisionError("division"), KeyError("stage")])
def test_unexpected_errors_are_logged_and_answered_generically(client, student, monkeypatch, stored, problem):
    def broken(*_):
        raise problem

    monkeypatch.setattr(actions.service, "hub", broken)
    answer = call(client, student, "ags_api/games/select_request", "game_hub")
    assert answer["status"] == 500 and "division" not in answer["error"] and "stage" not in answer["error"]
    (row,) = stored
    assert row["end_point"] == "ags_api/games/select_request"
    details = json.loads(row["data"])
    assert details["action_type"] == "game_hub" and details["user_id"] == student


def test_a_note_never_reaches_the_error_log(client, student, monkeypatch, stored):
    from sqlalchemy.exc import DataError

    def broken(*_):
        raise DataError("INSERT ...", {}, Exception("(2628) Truncated value: 'یک راز شخصی'."), hide_parameters=True)

    monkeypatch.setattr(actions.service, "_note_save", broken)
    answer = call(
        client, student, "ags_api/games/insert_request", "game_note_save", {"game_id": "e2", "body": "یک راز شخصی"}
    )
    assert answer["status"] == 500
    assert stored and "راز" not in json.dumps(stored, ensure_ascii=False)


def test_switched_off_means_not_available(client, student, monkeypatch):
    monkeypatch.setattr(settings, "ENABLED", False)
    monkeypatch.setattr("helper.auth_context.session_scope", lambda: pytest.fail("the database must not be used"))
    for path in ("ags_api/games/select_request", "ag_api/games/update_request"):
        assert call(client, student, path, "game_hub")["status"] == 405


def test_the_application_serves_the_games_routes():
    from main import app

    paths = {route.path for route in app.routes}
    assert {f"/ags_api/games/{kind}_request" for kind in ("select", "insert", "update")} <= paths
    assert {f"/ag_api/games/{kind}_request" for kind in ("select", "update")} <= paths
