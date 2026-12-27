import json
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

import scheduler.scheduler as scheduler_module
from helper.db.sqlalchemy.base import Base
from helper.db.sqlalchemy.models import QuizLabel, User
from helper.db.sqlalchemy.queries.quiz_labels import (
    get_quiz_labels,
    list_quiz_labels_for_user,
    upsert_quiz_labels,
)


def _create_session():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    session = Session(engine)
    session.add(User(user_id=10, phone="09120000000", password="x", role="stu"))
    session.commit()
    return session


def test_quiz_labels_are_stored_as_unicode_json_and_read_back():
    with _create_session() as session:
        stored = upsert_quiz_labels(
            session=session,
            user_id=10,
            quiz_kind="scl",
            labels={"اضطراب": 2.5, "OCD": {"ocd1": 4}},
            metadata={"missing_questions": [4, 8]},
            definition_version="legacy-v1",
            scoring_version="legacy-v1",
        )
        raw_json = session.get(QuizLabel, stored["id"]).labels_json
        loaded = get_quiz_labels(session=session, user_id=10, quiz_kind="SCL")

    assert "اضطراب" in raw_json
    assert json.loads(raw_json)["OCD"]["ocd1"] == 4
    assert loaded["labels"]["اضطراب"] == 2.5
    assert loaded["metadata"] == {"missing_questions": [4, 8]}


def test_quiz_label_upsert_keeps_one_current_row_per_user_and_kind():
    with _create_session() as session:
        created = upsert_quiz_labels(
            session=session,
            user_id=10,
            quiz_kind="AG",
            labels={"Realistic": 1},
            metadata={"correct": 1},
            definition_version="legacy-v1",
            scoring_version="legacy-v1",
        )
        updated = upsert_quiz_labels(
            session=session,
            user_id=10,
            quiz_kind="ag",
            labels={"Realistic": 7},
            metadata={"correct": 7},
            definition_version="v2",
            scoring_version="v2",
        )
        upsert_quiz_labels(
            session=session,
            user_id=10,
            quiz_kind="SCL",
            labels={"anxiety": 3},
            definition_version="legacy-v1",
            scoring_version="legacy-v1",
        )

        row_count = session.scalar(select(func.count()).select_from(QuizLabel))
        records = list_quiz_labels_for_user(session=session, user_id=10)

    assert created["id"] == updated["id"]
    assert row_count == 2
    assert [record["quiz_kind"] for record in records] == ["AG", "SCL"]
    assert records[0]["labels"] == {"Realistic": 7}
    assert records[0]["metadata"] == {"correct": 7}
    assert records[0]["definition_version"] == "v2"


def test_quiz_labels_require_json_objects():
    with _create_session() as session:
        with pytest.raises(TypeError, match="labels must be a mapping"):
            upsert_quiz_labels(
                session=session,
                user_id=10,
                quiz_kind="AG",
                labels=[1, 2, 3],
                definition_version="legacy-v1",
                scoring_version="legacy-v1",
            )

        with pytest.raises(ValueError, match="Out of range float values"):
            upsert_quiz_labels(
                session=session,
                user_id=10,
                quiz_kind="AG",
                labels={"invalid": float("nan")},
                definition_version="legacy-v1",
                scoring_version="legacy-v1",
            )


@pytest.mark.parametrize(
    "level, field, grade",
    [
        ("first", None, "دوره اول"),
        ("second", "mathematics", "دوره دوم - ریاضی"),
        (None, None, ""),
        ("دهم", "ریاضی", "دهم - ریاضی"),
    ],
)
def test_psy_scheduler_handler_persists_computed_labels(monkeypatch, tmp_path, level, field, grade):
    from helper.psy_reports import REPORT_FILES

    monkeypatch.setattr("config.REPORTS_DIR", str(tmp_path))
    session = Mock()
    stored_labels = Mock()
    update_status = Mock()
    monkeypatch.setattr(
        scheduler_module,
        "session_scope",
        lambda: nullcontext(session),
    )
    monkeypatch.setattr(scheduler_module, "upsert_quiz_labels", stored_labels)
    monkeypatch.setattr(scheduler_module, "update_redis_log_status", update_status)
    monkeypatch.setattr(scheduler_module, "get_quiz_labels", Mock(return_value=None))
    monkeypatch.setattr(scheduler_module, "list_attempts_for_user_kind", Mock(return_value=[]))

    def write_pdfs(_context, directory):
        for name in REPORT_FILES["PSY_ANX"].values():
            (directory / name).write_bytes(b"%PDF-1.4 sample")

    render = Mock(side_effect=write_pdfs)
    monkeypatch.setattr("helper.psy_reports.render_psy_reports", render)
    monkeypatch.setattr("helper.quiz.answer_store.get_answers_for_user_kind", Mock(return_value={"1": 2}))

    runtime = Mock(
        package_name="PSY_ANX",
        definition_versions=("v1",),
        scoring_version="v1",
        attempt=None,
    )
    runtime.score_user.return_value = ({"pen.worry": 10}, [3, 4])
    report_scheduler = scheduler_module.AGReportScheduler.__new__(scheduler_module.AGReportScheduler)
    report_scheduler._log_error = Mock()
    report_scheduler._get_student_info = Mock(
        return_value=(
            {"education_level": level, "education_field": field},
            "دانش‌آموز",
            "0912",
            "",
            "",
            None,
        )
    )

    report_scheduler._handle_psy_labels("10", runtime)

    stored_labels.assert_called_once_with(
        session=session,
        user_id="10",
        quiz_kind="PSY_ANX",
        labels={"pen.worry": 10},
        metadata={"missing_questions": [3, 4], "attempt_marker": None, "history": [], "answers": {"1": 2}},
        definition_version="v1",
        scoring_version="v1",
    )
    context, directory = render.call_args.args
    assert directory.parent == tmp_path / "0912" / ".jobs"  # rendered in a job staging folder
    published = sorted(path.name for path in (tmp_path / "0912" / "psy" / "PSY_ANX").iterdir())
    assert published == sorted(REPORT_FILES["PSY_ANX"].values())
    assert not (tmp_path / "0912" / ".jobs").exists()
    assert context.student.grade == grade
    assert context.current.raw == {"pen.worry": 10}
    assert context.current.answers == {"1": 2}
    assert [call.kwargs["status"] for call in update_status.call_args_list] == [1, 1, 2]


def test_psy_package_without_reports_only_stores_labels(monkeypatch):
    session = Mock()
    update_status = Mock()
    monkeypatch.setattr(scheduler_module, "session_scope", lambda: nullcontext(session))
    monkeypatch.setattr(scheduler_module, "upsert_quiz_labels", Mock())
    monkeypatch.setattr(scheduler_module, "update_redis_log_status", update_status)
    monkeypatch.setattr(scheduler_module, "get_quiz_labels", Mock(return_value=None))
    monkeypatch.setattr(scheduler_module, "list_attempts_for_user_kind", Mock(return_value=[]))
    render = Mock()
    monkeypatch.setattr("helper.psy_reports.render_psy_reports", render)
    monkeypatch.setattr("helper.psy_reports.has_reports", lambda package_name: False)
    monkeypatch.setattr("helper.quiz.answer_store.get_answers_for_user_kind", Mock(return_value={}))
    monkeypatch.setattr("helper.quiz.answer_store.get_answers_for_user_kind", Mock(return_value={"1": 2}))

    runtime = Mock(package_name="PSY_MBTI", definition_versions=("v1",), scoring_version="v1", attempt=None)
    runtime.score_user.return_value = ({"I": 3}, [])
    report_scheduler = scheduler_module.AGReportScheduler.__new__(scheduler_module.AGReportScheduler)
    report_scheduler._log_error = Mock()

    report_scheduler._handle_psy_labels("10", runtime)

    render.assert_not_called()
    assert [call.kwargs["status"] for call in update_status.call_args_list] == [1, 2]
