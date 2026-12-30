"""Who sees what, over the real routes with real tokens: two schools, their counselors and students."""

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from games_samples import PERFECT
from sqlalchemy import func, select

from games import actions, service
from games.access import games_switches
from games.models import Approval, Assignment, PrivateNote, Round
from helper.db.sqlalchemy.models import Student
from helper.db.sqlalchemy.session import session_scope
from routers.games import router

SECRET = "نوشته خصوصی من"
SHARED = "این را مشاورم ببیند"
STAFF_ACTIONS = [("select", name) for name in actions.STAFF_SELECT] + [
    ("update", name) for name in actions.STAFF_UPDATE
]
STUDENT_ACTIONS = [
    (kind, name)
    for kind, names in (
        ("select", actions.STUDENT_SELECT),
        ("insert", actions.STUDENT_INSERT),
        ("update", actions.STUDENT_UPDATE),
    )
    for name in names
]


@pytest.fixture(scope="module")
def client(engine):
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


@pytest.fixture
def ask(client):
    def run(user, side, kind, action, **data):
        body = {"action_type": action, "request_data": {**data, "user_id": user, "token": f"t{user}"}}
        return client.post(f"/{side}/games/{kind}_request", json=body).json()

    return run


@pytest.fixture
def staff(ask):
    return lambda user, kind, action, **data: ask(user, "ag_api", kind, action, **data)


@pytest.fixture
def world(make_user, play):
    """Two schools with one counselor and one student each, a second counselor in school one, and an ocon."""
    w = SimpleNamespace(school=make_user("sch"), other_school=make_user("ins"), ocon=make_user("ocon"))
    w.con, w.colleague = make_user("con", owner=w.school), make_user("con", owner=w.school)
    w.other_con = make_user("con", owner=w.other_school)
    healthy = {"depression": 0, "anxiety": 0, "truma": 0}
    w.student = make_user(owner=w.school, consultant=w.con, name="الف", report=healthy)
    w.stranger = make_user(owner=w.other_school, consultant=w.other_con, name="ب", report=healthy)
    w.own = make_user(consultant=w.ocon, name="پ", report=healthy)
    for user in (w.student, w.stranger, w.own):
        play(user, "m1", PERFECT["m1"], 61000)
        service.note_save(user, {"game_id": "e2", "body": SECRET})
        service.note_save(user, {"game_id": "e2", "body": SHARED, "share": True})
        service.approval_request(user, {"game_id": "o1", "chapter": 6})
    return w


def data_of(answer):
    assert answer["status"] == 200 and not answer.get("error"), answer
    return answer["response"]["data"]


def test_every_role_lists_only_its_own_students(world, staff):
    for user, expected in (
        (world.school, {world.student}),
        (world.other_school, {world.stranger}),
        (world.con, {world.student}),
        (world.colleague, set()),
        (world.other_con, {world.stranger}),
        (world.ocon, {world.own}),
    ):
        listed = data_of(staff(user, "select", "game_student_summary"))
        assert {s["id"] for s in listed["students"]} == expected and listed["total"] == len(expected)


@pytest.mark.parametrize(
    "kind, action",
    [item for item in STAFF_ACTIONS if item[1] in {"game_student_detail", "game_approval_set", "game_assign_set"}],
)
def test_nobody_opens_or_changes_a_student_of_someone_else(world, staff, kind, action):
    data = {"games": ["m1"], "game_id": "o1", "chapter": 6, "open": True}
    for user in (world.other_school, world.other_con, world.colleague, world.ocon):
        answer = staff(user, kind, action, student_id=world.student, **data)
        assert answer["error"] and not answer.get("response"), answer
    with session_scope() as session:
        assert not session.scalar(
            select(func.count()).select_from(Assignment).where(Assignment.user_id == world.student)
        )
        assert session.scalar(select(Approval.approved_at).where(Approval.user_id == world.student)) is None


def test_school_and_institute_see_progress_only(world, staff):
    for user, student in ((world.school, world.student), (world.other_school, world.stranger)):
        listed = data_of(staff(user, "select", "game_student_summary"))
        assert listed["can_counsel"] is False and listed["pending_total"] == 0
        assert listed["students"][0]["pending"] == 0
        detail = data_of(staff(user, "select", "game_student_detail", student_id=student))
        assert set(detail) == {"student", "can_counsel", "games", "days", "invalid_rounds"}
        assert detail["games"][0]["id"] == "m1"
        text = json.dumps([listed, detail], ensure_ascii=False)
        assert SECRET not in text and SHARED not in text


@pytest.mark.parametrize(
    "kind, action", [("select", "game_approval_list"), ("update", "game_approval_set"), ("update", "game_assign_set")]
)
def test_counselor_tools_are_closed_for_school_and_institute(world, staff, kind, action):
    for user, student in ((world.school, world.student), (world.other_school, world.stranger)):
        answer = staff(user, kind, action, student_id=student, game_id="o1", chapter=6, open=True, games=["m1"])
        assert answer["error"] == actions.ACCESS_DENIED_MESSAGE


def test_the_counselor_sees_the_shared_note_and_not_the_private_one(world, staff):
    for user, student in ((world.con, world.student), (world.ocon, world.own)):
        detail = data_of(staff(user, "select", "game_student_detail", student_id=student))
        assert detail["can_counsel"] and [n["body"] for n in detail["notes"]] == [SHARED]
        assert [i["student_id"] for i in data_of(staff(user, "select", "game_approval_list"))["items"]] == [student]


def test_a_new_counselor_does_not_inherit_shared_notes(world, staff):
    def give_to(counselor):
        with session_scope() as session:
            session.get(Student, world.student).consultant_user_id = counselor

    give_to(world.colleague)
    assert staff(world.con, "select", "game_student_detail", student_id=world.student)["error"]
    assert data_of(staff(world.colleague, "select", "game_student_detail", student_id=world.student))["notes"] == []
    notes = service.notes(world.student, {})["notes"]
    assert not any(n["shared"] for n in notes)
    service.note_update(world.student, {"id": next(n["id"] for n in notes if n["body"] == SHARED), "share": True})
    detail = data_of(staff(world.colleague, "select", "game_student_detail", student_id=world.student))
    assert [n["body"] for n in detail["notes"]] == [SHARED]


def test_a_counselor_of_another_school_gets_nothing_from_a_wrong_assignment(world, staff):
    """The student edit form accepts any counselor id."""
    with session_scope() as session:
        session.get(Student, world.student).consultant_user_id = world.other_con
    assert {s["id"] for s in data_of(staff(world.other_con, "select", "game_student_summary"))["students"]} == {
        world.stranger
    }
    assert staff(world.other_con, "select", "game_student_detail", student_id=world.student)["error"]
    assert not service.approval_request(world.student, {"game_id": "o1", "chapter": 6})["has_consultant"]


def test_without_a_counselor_a_note_cannot_be_shared(make_user):
    user = make_user(owner=make_user("sch"))
    note = service.note_save(user, {"game_id": "e2", "body": SECRET, "share": True})
    with pytest.raises(service.GameError) as error:
        service.note_update(user, {"id": note["id"], "share": True})
    assert error.value.code == "no_counselor"
    with session_scope() as session:
        assert session.get(PrivateNote, note["id"]).shared_with_user_id is None


@pytest.mark.parametrize("kind, action", STUDENT_ACTIONS)
def test_staff_cannot_play_or_read_as_a_student(world, ask, kind, action):
    for user in (world.school, world.other_school, world.con, world.ocon):
        answer = ask(
            user, "ags_api", kind, action, student_id=world.student, game_id="m1", client_round_id="staff-try-1"
        )
        assert answer["error"] == actions.ACCESS_DENIED_MESSAGE
        with session_scope() as session:
            assert not session.scalar(select(func.count()).select_from(Round).where(Round.user_id == user))


@pytest.mark.parametrize("kind, action", STAFF_ACTIONS)
def test_students_cannot_use_the_staff_side(world, staff, kind, action):
    assert staff(world.student, kind, action, student_id=world.student)["error"] == actions.ACCESS_DENIED_MESSAGE


def test_another_students_id_in_the_body_changes_nothing(world, ask):
    answer = ask(world.student, "ags_api", "select", "game_notes", student_id=world.stranger, stu_id=world.stranger)
    assert {n["body"] for n in data_of(answer)["notes"]} == {SECRET, SHARED}
    with session_scope() as session:
        foreign = session.scalars(select(PrivateNote.id).where(PrivateNote.user_id == world.stranger)).all()
    for note_id in foreign:
        assert (
            ask(world.student, "ags_api", "update", "game_note_update", id=note_id, delete=True)["code"]
            == "unknown_note"
        )
    assert len(service.notes(world.stranger, {})["notes"]) == 2


@pytest.mark.parametrize(
    "level, field", [("first", None), ("second", "mathematics"), ("second", "humanities"), (None, None)]
)
def test_every_active_student_gets_the_games(make_user, ask, level, field):
    """No package, payment, test result or counselor is needed."""
    user = make_user(field=field)
    with session_scope() as session:
        session.get(Student, user).education_level = level
    hub = data_of(ask(user, "ags_api", "select", "game_hub"))
    assert hub["state"] == "ready" and len(hub["games"]) == 36


@pytest.mark.parametrize("kind, action", STUDENT_ACTIONS)
def test_an_archived_student_is_refused(make_user, ask, kind, action):
    answer = ask(make_user(archived=True), "ags_api", kind, action, game_id="m1", client_round_id="archived-try")
    assert answer["code"] == "inactive"


def test_the_help_card_is_never_held_back_by_the_rate_limit(student, ask, monkeypatch):
    monkeypatch.setattr(actions.limiter, "allows", lambda *_: False)
    assert ask(student, "ags_api", "insert", "game_note_save", game_id="e2", body="امروز خوب بود")["code"] == "rate"
    worrying = ask(student, "ags_api", "insert", "game_note_save", game_id="e2", body="کاش مرده بودم")
    assert data_of(worrying)["help"]["message"]


# ------------------------------------------------------------------------------- the counselor's switch


def test_the_switch_closes_every_student_route_and_keeps_progress(world, staff, ask):
    def coins():
        return data_of(ask(world.student, "ags_api", "select", "game_hub"))

    before = coins()
    answer = data_of(staff(world.con, "update", "game_access_set", student_id=world.student, enabled=False))
    assert answer == {"student_id": world.student, "enabled": False}
    for kind, action in STUDENT_ACTIONS:
        refused = ask(world.student, "ags_api", kind, action, game_id="m1")
        assert refused["error"] and refused["code"] == "inactive", (action, refused)
    data_of(ask(world.own, "ags_api", "select", "game_hub"))  # nobody else is affected
    assert data_of(staff(world.con, "select", "game_student_detail", student_id=world.student))
    data_of(staff(world.con, "update", "game_access_set", student_id=world.student, enabled=True))
    after = coins()
    assert after == before


def test_the_students_school_institute_and_counselor_move_the_switch(world, staff, ask):
    for user, student in (
        (world.school, world.student),
        (world.con, world.student),
        (world.other_school, world.stranger),  # an institute
        (world.ocon, world.own),
    ):
        for enabled in (False, True):
            answer = data_of(staff(user, "update", "game_access_set", student_id=student, enabled=enabled))
            assert answer == {"student_id": student, "enabled": enabled}
            assert bool(ask(student, "ags_api", "select", "game_hub").get("error")) is not enabled
    # Only the switch was opened to the owning accounts, not the counselor's own tools.
    assert staff(world.school, "update", "game_assign_set", student_id=world.student, games=["m1"])["error"]


def test_a_wrongly_assigned_counselor_does_not_reach_another_school(world, staff):
    with session_scope() as session:
        session.get(Student, world.stranger).consultant_user_id = world.con
    try:
        assert staff(world.con, "update", "game_access_set", student_id=world.stranger, enabled=False)["error"]
    finally:
        with session_scope() as session:
            session.get(Student, world.stranger).consultant_user_id = world.other_con


def test_nobody_else_moves_the_switch(world, staff):
    for user in (world.other_school, world.colleague, world.other_con, world.ocon, world.student):
        answer = staff(user, "update", "game_access_set", student_id=world.student, enabled=False)
        assert answer["error"], user
    for bad in (None, 0, "false"):
        assert staff(world.con, "update", "game_access_set", student_id=world.student, enabled=bad)["error"]
    with session_scope() as session:
        assert games_switches(session, [world.student]) == {}
    data_of(staff(world.ocon, "update", "game_access_set", student_id=world.own, enabled=False))
    with session_scope() as session:
        assert games_switches(session, [world.own, world.student]) == {world.own: False}
