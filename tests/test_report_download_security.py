"""Report downloads: authentication, object-level authorization, traversal and caching."""

from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import helper.auth_context as auth_context
import routers.reports as reports
import services.other.other_gateway as other_gateway
from helper.psy_reports import REPORT_FILES

# Fabricated identities and students only.
TOKENS = {
    "stu-a": {"user_id": 10, "phone": "00912000010", "role": "stu"},
    "stu-b": {"user_id": 11, "phone": "00912000011", "role": "stu"},
    "con-a": {"user_id": 20, "phone": "0", "role": "con"},
    "ocon-b": {"user_id": 21, "phone": "0", "role": "ocon"},
    "ins-a": {"user_id": 30, "phone": "0", "role": "ins"},
    "sch-b": {"user_id": 31, "phone": "0", "role": "sch"},
    "admin": {"user_id": 99, "phone": "0", "role": "admin"},
}
STUDENTS = {  # phone -> user_id, owner (institute / school), consultant
    "00912000010": {"user_id": 10, "owner_user_id": 30, "consultant_user_id": 20},
    "00912000011": {"user_id": 11, "owner_user_id": 31, "consultant_user_id": 21},
}
A, B = "00912000010", "00912000011"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr("config.REPORTS_DIR", str(tmp_path))
    for phone in STUDENTS:
        for kind, names in {
            "ag": ("Report1.pdf", "Report2.pdf", "Report2Other.pdf"),
            "scl": ("Report3.pdf", "Report4.pdf", "Report5.pdf", "Report6.pdf"),
            "psy/PSY_ANX": tuple(REPORT_FILES["PSY_ANX"].values()),
        }.items():
            folder = tmp_path / phone / kind
            folder.mkdir(parents=True)
            for name in names:
                (folder / name).write_bytes(f"%PDF-{phone}-{name}".encode())

    def identity(session, token):
        return dict(TOKENS[token]) if token in TOKENS else None

    monkeypatch.setattr(auth_context, "session_scope", lambda: nullcontext(Mock()))
    monkeypatch.setattr(auth_context, "get_user_identity_by_token", identity)
    monkeypatch.setattr(reports, "session_scope", lambda: nullcontext(Mock()))
    monkeypatch.setattr(
        reports,
        "get_student_user_id_by_phone",
        lambda session, phone: STUDENTS[phone]["user_id"] if phone in STUDENTS else None,
    )
    monkeypatch.setattr(other_gateway, "session_scope", lambda: nullcontext(Mock()))
    monkeypatch.setattr(
        other_gateway,
        "get_student_access_for_relation",
        lambda session, stu_user_id: next((s for s in STUDENTS.values() if s["user_id"] == stu_user_id), None),
    )
    status = Mock(return_value={"status": "ready"})
    monkeypatch.setattr(reports, "get_report_download_status", status)
    monkeypatch.setattr(reports, "get_package_quiz_counts", lambda kinds: {kinds[0]: 1})
    app = FastAPI()
    app.include_router(reports.router)
    test_client = TestClient(app)
    test_client.status = status
    return test_client


def _post(client, path, token=None, user_id=None):
    body = {} if token is None else {"request_data": {"token": token, "user_id": user_id or TOKENS[token]["user_id"]}}
    return client.post(path, json=body)


def _assert_private(response):
    assert response.headers["cache-control"] == "no-store, private, max-age=0"
    assert response.headers["pragma"] == "no-cache"


@pytest.mark.parametrize(
    "body",
    [
        None,
        {},
        {"request_data": {"user_id": 10}},
        {"request_data": {"token": "nope", "user_id": 10}},
        {"request_data": {"token": "stu-a", "user_id": 11}},
    ],  # missing, invalid / ended session, borrowed token
)
def test_missing_invalid_or_ended_sessions_get_401_before_anything_is_looked_up(client, body):
    response = client.post(f"/ags_api/get_ag_first_pdf/{A}/AG", **({} if body is None else {"json": body}))
    assert response.status_code == 401 and response.json()["status"] == 401
    _assert_private(response)
    client.status.assert_not_called()


def test_get_requests_are_no_longer_served(client):
    assert client.get(f"/ags_api/get_ag_first_pdf/{A}/AG").status_code == 405


def test_token_is_never_read_from_the_url(client):
    response = client.post(f"/ags_api/get_ag_first_pdf/{A}/AG?token=stu-a&user_id=10")
    assert response.status_code == 401


def test_student_downloads_own_report_privately(client):
    response = _post(client, f"/ags_api/get_ag_first_pdf/{A}/AG", "stu-a")
    assert response.status_code == 200 and response.content == f"%PDF-{A}-Report1.pdf".encode()
    assert response.headers["content-type"] == "application/pdf"
    assert 'filename="Report1.pdf"' in response.headers["content-disposition"]
    _assert_private(response)


@pytest.mark.parametrize("prefix", ["ags_api", "ag_api"])
def test_student_cannot_download_another_students_report(client, prefix):
    response = _post(client, f"/{prefix}/get_ag_first_pdf/{B}/AG", "stu-a")
    assert response.status_code == 403
    _assert_private(response)
    client.status.assert_not_called()  # availability of B's reports is never checked


def test_student_token_is_refused_on_the_management_route_even_for_itself(client):
    assert _post(client, f"/ag_api/get_ag_first_pdf/{A}/AG", "stu-a").status_code == 403


@pytest.mark.parametrize("token, allowed", [("con-a", A), ("ins-a", A), ("ocon-b", B), ("sch-b", B)])
def test_management_roles_reach_only_their_own_students(client, token, allowed):
    other = B if allowed == A else A
    assert _post(client, f"/ag_api/get_ag_first_pdf/{allowed}/AG", token).status_code == 200
    denied = _post(client, f"/ag_api/get_ag_first_pdf/{other}/AG", token)
    assert denied.status_code == 403  # cross-consultant, cross-institute and cross-school
    assert _post(client, f"/ags_api/get_ag_first_pdf/{allowed}/AG", token).status_code == 403  # student route


def test_unknown_student_and_foreign_student_look_the_same(client):
    unknown = _post(client, "/ag_api/get_ag_first_pdf/00912999999/AG", "con-a")
    foreign = _post(client, f"/ag_api/get_ag_first_pdf/{B}/AG", "con-a")
    assert (unknown.status_code, unknown.json()["error"]) == (foreign.status_code, foreign.json()["error"])


def test_roles_without_a_student_relation_are_refused(client):
    assert _post(client, f"/ag_api/get_ag_first_pdf/{A}/AG", "admin").status_code == 403


@pytest.mark.parametrize(
    "path, name",
    [
        ("get_ag_third_pdf/{phone}/AG", "Report2Other.pdf"),
        ("get_scl_first_pdf/{phone}/SCL", "Report3.pdf"),
        ("get_scl_fourth_pdf/{phone}/SCL", "Report6.pdf"),
        ("get_psy_pdf/{phone}/PSY_ANX/report", REPORT_FILES["PSY_ANX"]["report"]),
    ],
)
def test_every_report_kind_is_served_only_to_authorized_callers(client, path, name):
    own = _post(client, "/ags_api/" + path.format(phone=A), "stu-a")
    assert own.status_code == 200 and own.content == f"%PDF-{A}-{name}".encode()
    assert _post(client, "/ag_api/" + path.format(phone=A), "ins-a").status_code == 200
    assert _post(client, "/ag_api/" + path.format(phone=A), "sch-b").status_code == 403
    assert _post(client, "/ags_api/" + path.format(phone=B), "stu-a").status_code == 403


def test_historical_flat_reports_follow_the_same_rules(client, tmp_path):
    flat = tmp_path / "00912000012"
    flat.mkdir()
    (flat / "Report1.pdf").write_bytes(b"%PDF-historical")
    STUDENTS["00912000012"] = {"user_id": 12, "owner_user_id": 30, "consultant_user_id": 20}
    TOKENS["stu-c"] = {"user_id": 12, "phone": "00912000012", "role": "stu"}
    try:
        assert _post(client, "/ags_api/get_ag_first_pdf/00912000012/AG", "stu-c").content == b"%PDF-historical"
        assert _post(client, "/ag_api/get_ag_first_pdf/00912000012/AG", "con-a").content == b"%PDF-historical"
        assert _post(client, "/ag_api/get_ag_first_pdf/00912000012/AG", "ocon-b").status_code == 403
    finally:
        del STUDENTS["00912000012"], TOKENS["stu-c"]


@pytest.mark.parametrize("phone", ["..", "..%2F..%2Fetc", "0912.pdf", "0912%5C..", "+98912", "%2E%2E"])
def test_traversal_shaped_phones_never_reach_the_filesystem(client, phone, monkeypatch):
    monkeypatch.setattr(reports, "open_report_file", Mock(side_effect=AssertionError("file opened")))
    response = _post(client, f"/ag_api/get_ag_first_pdf/{phone}/AG", "ins-a")
    assert response.status_code in {403, 404, 405}
    client.status.assert_not_called()


@pytest.mark.parametrize("report", ["summary", "protocols", "family", "teacher", "parent"])
def test_advisor_only_psy_reports_are_refused_on_the_student_route(client, report):
    assert _post(client, f"/ags_api/get_psy_pdf/{A}/PSY_ANX/{report}", "stu-a").status_code == 321
    assert _post(client, f"/ags_api/get_psy_pdf/{A}/PSY_ANX/{report}").status_code == 401


def test_advisor_psy_reports_stay_available_to_managers(client):
    name = REPORT_FILES["PSY_ANX"]["summary"]
    response = _post(client, f"/ag_api/get_psy_pdf/{A}/PSY_ANX/summary", "ins-a")
    assert response.status_code == 200 and response.content == f"%PDF-{A}-{name}".encode()


def test_unknown_psy_package_or_report_is_refused_after_authentication(client):
    assert _post(client, f"/ags_api/get_psy_pdf/{A}/PSY_NOPE/report", "stu-a").status_code == 321
    assert _post(client, f"/ags_api/get_psy_pdf/{A}/PSY_ANX/../x", "stu-a").status_code in {404, 405}
    assert _post(client, f"/ags_api/get_psy_pdf/{A}/PSY_NOPE/report").status_code == 401
