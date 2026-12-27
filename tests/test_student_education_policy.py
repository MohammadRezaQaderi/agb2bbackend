"""Legacy classification, registration rules and immutability of student education."""

from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

import services.accounts_gateway as accounts_gateway
import services.management_gateway as management_gateway
from helper.db import live_migration
from helper.db.sqlalchemy.models import Base, Consultant, Student, User
from helper.db.sqlalchemy.queries import consultants as consultant_queries
from helper.db.sqlalchemy.queries.students import (
    create_student_profile,
    get_student_education,
    update_student_profile_for_owner,
)
from helper.student_education import (
    EDUCATION_FIELD_IDS,
    EDUCATION_LEVEL_IDS,
    EducationValidationError,
    education_title,
    reject_education_change,
    validate_registration_education,
)

TRACKS = ("experimental", "mathematics", "humanities", "technical_vocational_work_knowledge")


class _Cursor:
    def __init__(self):
        self.statements = []
        self.rowcount = 7

    def execute(self, sql, *params):
        self.statements.append(sql)

    def executemany(self, sql, rows):  # the old birth-year rule used this
        raise AssertionError("legacy rows must not be classified row by row")

    def fetchone(self):
        return (1,)

    def fetchall(self):
        raise AssertionError("legacy rows must not be read for classification")


def test_legacy_students_are_all_first_cycle_without_inferring_anything(monkeypatch):
    monkeypatch.setenv("AG_STUDENT_SECOND_PERIOD_MAX_BIRTH_YEAR", "1400")
    monkeypatch.setattr(live_migration, "get_table_schema", lambda cursor, table: "dbo")
    monkeypatch.setattr(live_migration, "column_exists", lambda *args: True)
    cursor, conn = _Cursor(), Mock()

    live_migration.migration_student_education(conn, cursor, dry_run=False)

    (update,) = cursor.statements
    assert "SET [education_level] = N'first', [education_field] = NULL" in update
    assert update.rstrip().endswith("WHERE [education_level] IS NULL")
    assert "birth" not in update
    conn.commit.assert_called_once()
    source = Path(live_migration.__file__).read_text(encoding="utf-8")
    assert "birth_date" not in source and "SECOND_PERIOD_MAX_BIRTH_YEAR" not in source


def test_migration_dry_run_changes_nothing(monkeypatch):
    monkeypatch.setattr(live_migration, "get_table_schema", lambda cursor, table: "dbo")
    monkeypatch.setattr(live_migration, "column_exists", lambda *args: True)
    cursor, conn = _Cursor(), Mock()
    live_migration.migration_student_education(conn, cursor, dry_run=True)
    assert cursor.statements == [] and not conn.commit.called


def test_correction_script_only_targets_rows_without_a_registered_track():
    sql = (Path(live_migration.__file__).parent / "correct_legacy_student_education.sql").read_text(encoding="utf-8")
    condition = "[education_level] IS NULL\n   OR ([education_level] = N'second' AND [education_field] IS NULL)"
    assert sql.count(condition) == 2  # the preview and the update use the same rows
    assert "SET [education_level] = N'first', [education_field] = NULL" in sql
    assert "ROLLBACK TRANSACTION;" in sql and "\nCOMMIT" not in sql  # never commits on its own
    assert "Report" not in sql  # no report regeneration


@pytest.mark.parametrize("field", TRACKS)
def test_second_cycle_registration_needs_a_track(field):
    assert validate_registration_education("second", field) == ("second", field)


@pytest.mark.parametrize(
    "level, field", [("second", None), ("second", ""), ("second", "art"), (None, None), ("", None), ("third", None)]
)
def test_invalid_registration_education_is_rejected(level, field):
    with pytest.raises(EducationValidationError):
        validate_registration_education(level, field)


def test_first_cycle_registration_never_keeps_a_field():
    assert validate_registration_education("first", "mathematics") == ("first", None)


def _database():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = Session(engine)
    session.add_all(
        [
            User(user_id=10, phone="owner", password="x", role="ins"),
            User(user_id=20, phone="consultant", password="x", role="con"),
            User(user_id=30, phone="09120000001", password="x", role="stu"),
            Consultant(user_id=20, owner_user_id=10, first_name="م", last_name="ن", sex=0),
        ]
    )
    session.flush()
    return session


def _register(session, level, field, user_id=30):
    create_student_profile(
        session, user_id, 10, 20, 10, "ن", "خ", 0, "تهران", "1388/01/01", education_level=level, education_field=field
    )


@pytest.mark.parametrize("field", TRACKS)
def test_registration_stores_second_cycle_track(field):
    session = _database()
    _register(session, "second", field)
    assert get_student_education(session, 30) == ("second", field)


def test_registration_rejects_second_cycle_without_track():
    session = _database()
    with pytest.raises(EducationValidationError):
        _register(session, "second", None)
    _register(session, "first", None)
    assert get_student_education(session, 30) == ("first", None)


def test_owner_update_cannot_change_education_but_updates_details():
    session = _database()
    _register(session, "second", "humanities")
    assert update_student_profile_for_owner(session, 30, 10, "نام", "تازه", 1, "شیراز", 20, "1387/02/02") == 1
    student = session.get(Student, 30)
    assert (student.first_name, student.city, student.education_level, student.education_field) == (
        "نام",
        "شیراز",
        "second",
        "humanities",
    )


def test_consultant_update_works_without_education(monkeypatch):
    # These services used to pass education to a query that does not accept it, so every edit failed.
    session = _database()
    _register(session, "first", None)
    assert consultant_queries.update_student_profile_by_consultant(session, 30, 20, "الف", "ب", 0, "یزد", "1388") == 1
    import services.consultant.consultant_service as consultant_service
    import services.owner_consultant.owner_consultant_service as owner_consultant_service

    for service, role in ((consultant_service, "con"), (owner_consultant_service, "ocon")):
        update = Mock(return_value=1)
        monkeypatch.setattr(service, "session_scope", lambda: nullcontext(session))
        monkeypatch.setattr(service, "update_student_profile_by_consultant", update)
        token, _, message = service.change_student(
            {
                "student_id": "30",
                "first_name": "الف",
                "last_name": "ب",
                "sex": 0,
                "city": "یزد",
                "birth_date": "1388",
                "education_level": "first",
            },
            {"user_id": 20, "role": role},  # edits are scoped to the stored consultant relation
        )
        assert token and "موفقیت" in message
        assert "education_level" not in update.call_args.kwargs


@pytest.mark.parametrize(
    "stored, requested, allowed",
    [
        (("first", None), (None, None), True),
        (("first", None), ("first", ""), True),
        (("second", "mathematics"), ("second", "mathematics"), True),
        (("second", "technical_vocational_work_knowledge"), ("second", "work_knowledge"), True),
        (("first", None), ("second", "mathematics"), False),
        (("second", "mathematics"), ("first", None), False),
        (("second", "mathematics"), ("second", "humanities"), False),
        (("first", None), ("first", "humanities"), False),
    ],
)
def test_education_edits_are_rejected(stored, requested, allowed):
    if allowed:
        reject_education_change(*stored, *requested)
    else:
        with pytest.raises(EducationValidationError):
            reject_education_change(*stored, *requested)


def _change_request(**education):
    return {
        "first_name": "الف",
        "last_name": "ب",
        "sex": 0,
        "city": "یزد",
        "birth_date": "1388",
        "student_id": "30",
        "con_id": 20,
        **education,
    }


def test_change_student_gateway_rejects_education_edits_and_allows_other_edits(monkeypatch):
    monkeypatch.setattr(management_gateway, "session_scope", lambda: nullcontext(Mock()))
    monkeypatch.setattr(management_gateway, "get_student_education", lambda session, user_id: ("first", None))
    handled = Mock(return_value=("token", None, "ok"))
    monkeypatch.setattr(management_gateway.institute_service, "change_student", handled)
    user = {"role": "ins", "user_id": 10}

    rejected = management_gateway.change_student(
        _change_request(education_level="second", education_field="mathematics"), user
    )
    assert "قابل تغییر نیست" in str(rejected) and not handled.called

    management_gateway.change_student(_change_request(education_level="first"), user)
    management_gateway.change_student(_change_request(), user)
    assert handled.call_count == 2


@pytest.mark.parametrize(
    "education, ok",
    [
        ({"education_level": "first"}, True),
        *[({"education_level": "second", "education_field": field}, True) for field in TRACKS],
        ({"education_level": "second"}, False),
        ({"education_level": "second", "education_field": "art"}, False),
        ({}, False),
    ],
)
def test_add_student_gateway_validates_education(education, ok, monkeypatch):
    created = Mock()
    monkeypatch.setattr(accounts_gateway, "session_scope", lambda: nullcontext(Mock()))
    monkeypatch.setattr(accounts_gateway, "_generate_available_student_phone", lambda session: "09000000000")
    monkeypatch.setattr(accounts_gateway, "create_student_account", created)
    monkeypatch.setattr(accounts_gateway, "encrypt_password", lambda password: "encrypted")
    request = {
        "first_name": "الف",
        "last_name": "ب",
        "sex": 0,
        "city": "یزد",
        "birth_date": "1388",
        "con_id": 20,
        **education,
    }
    accounts_gateway.add_student(request, {"role": "ins", "user_id": 10})
    assert created.called == ok
    if ok and education["education_level"] == "first":
        assert created.call_args.kwargs["request_data"]["education_field"] is None


@pytest.mark.parametrize(
    "level, field, title",
    [
        ("first", None, "دوره اول"),
        ("first", "mathematics", "دوره اول"),  # the first cycle has no field
        ("second", "experimental", "دوره دوم - تجربی"),
        ("second", "mathematics", "دوره دوم - ریاضی"),
        ("second", "humanities", "دوره دوم - انسانی"),
        ("second", "technical_vocational_work_knowledge", "دوره دوم - فنی حرفه‌ای - کاردانش"),
        ("second", "technical_vocational", "دوره دوم - فنی حرفه‌ای"),
        ("second", "work_knowledge", "دوره دوم - کاردانش"),
        ("second", None, "دوره دوم"),
        ("second", "art", "دوره دوم"),
        (None, "mathematics", "ریاضی"),
        ("دهم", "ریاضی", "دهم - ریاضی"),
        (None, None, ""),
        ("", " ", ""),
        ("third", "art", ""),
    ],
)
def test_education_title_is_persian(level, field, title):
    assert education_title(level, field) == title


def test_every_accepted_education_value_has_a_persian_title():
    for level in EDUCATION_LEVEL_IDS:
        assert education_title(level, None)
    for field in EDUCATION_FIELD_IDS:
        assert education_title("second", field) != education_title("second", None)
