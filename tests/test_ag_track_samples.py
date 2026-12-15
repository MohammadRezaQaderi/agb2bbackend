"""The operator-only four-track acceptance utility: isolated, read-only, never touching published reports."""

from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

import scheduler.scheduler as scheduler_module
from helper.db.sqlalchemy.models import (
    Base,
    QuizAttempt,
    QuizMissingAnswer,
    QuizQuestionAnswer,
    Student,
    User,
)
from helper.quiz.answer_store import encode_answer_value
from quiz_packages.ag.legacy_v1 import runtime as ag_runtime
from quiz_packages.ag.legacy_v1.scoring import quiz_questions_answer_schema
from scripts import generate_ag_track_samples as samples

PHONE = "00912000777"  # fabricated
REGISTERED = {"education_level": "first", "education_field": None}


STUDENT_ID = 7
SCORED = [q for q in quiz_questions_answer_schema if not q["have_answer"]]
MISSING = {SCORED[3]["question_id"], SCORED[70]["question_id"], SCORED[200]["question_id"]}  # ca, ws, ws


def _answer(question):
    """A deterministic, fabricated answer of the right shape for each question kind."""
    keys = list(question["first_field_values"])
    choice = keys[question["question_id"] % len(keys)]
    if question["kind"] == "sw":
        return keys[: 1 + question["question_id"] % len(keys)]
    return [choice]


def seed_student(engine, missing=frozenset(MISSING)):
    """Seven completed AG attempts with every scored question answered except `missing`."""
    tables = [m.__table__ for m in (User, Student, QuizAttempt, QuizQuestionAnswer, QuizMissingAnswer)]
    Base.metadata.create_all(engine, tables=tables)
    with Session(engine) as session, session.begin():
        session.add(User(user_id=STUDENT_ID, phone=PHONE, password="x", role="stu"))
        session.add(Student(user_id=STUDENT_ID, birth_date="1388", education_level="first"))
        attempts = {}
        for quiz_id in range(1, 8):
            attempt = QuizAttempt(
                user_id=STUDENT_ID,
                quiz_kind="AG",
                quiz_id=quiz_id,
                definition_version="v",
                scoring_version="v",
                state=2,
            )
            session.add(attempt)
            attempts[quiz_id] = attempt
        session.flush()
        for question in SCORED:
            if question["question_id"] in missing:
                continue
            session.add(
                QuizQuestionAnswer(
                    attempt_id=attempts[1].id,
                    user_id=STUDENT_ID,
                    quiz_kind="AG",
                    quiz_id=1,
                    question_id=question["question_id"],
                    answer_value=encode_answer_value(_answer(question)),
                )
            )


def dump(engine):
    with engine.connect() as connection:
        return {
            table: sorted(map(tuple, connection.execute(text(f"SELECT * FROM {table}")).all()))
            for table in ("users", "stu", "quiz_attempt", "quiz_question_answer", "quiz_missing_answers", "t")
        }


@pytest.fixture
def sqlite_engine(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'synthetic.db'}")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE t (x INTEGER)"))
    seed_student(engine)
    # The scorer's own sessions and the guard both use this synthetic database.
    monkeypatch.setattr("helper.db.sqlalchemy.engine.get_engine", lambda: engine)
    monkeypatch.setattr("helper.db.sqlalchemy.session.get_engine", lambda: engine)
    return engine


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO t VALUES (1)",
        "update t set x = 2",
        "DELETE FROM t",
        "  merge into t",
        "DROP TABLE t",
        "WITH a AS (SELECT 1) INSERT INTO t SELECT * FROM a",
    ],
)
def test_guard_refuses_every_write_statement(sqlite_engine, statement):
    with samples.read_only_database(), pytest.raises(Exception) as raised:
        with sqlite_engine.begin() as connection:
            connection.execute(text(statement))
    assert "ReadOnlyViolation" in repr(raised.value) or isinstance(raised.value, samples.ReadOnlyViolation)
    with sqlite_engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM t")).scalar() == 0


def test_guard_allows_reads_and_is_removed_afterwards(sqlite_engine):
    with samples.read_only_database(), sqlite_engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM t")).scalar() == 0
    with sqlite_engine.begin() as connection:
        connection.execute(text("INSERT INTO t VALUES (1)"))


@pytest.fixture
def environment(tmp_path, monkeypatch, sqlite_engine):
    reports = tmp_path / "Reports"
    published = reports / PHONE / "ag"
    published.mkdir(parents=True)
    (published / "Report1.pdf").write_bytes(b"%PDF-production")
    templates = tmp_path / "templates"
    for folder in samples.TRACKS.values():
        (templates / folder).mkdir(parents=True)
        for name in ("Report2.docx", "Report2other.docx"):
            (templates / folder / name).write_bytes(b"docx")
    monkeypatch.setattr("config.REPORTS_DIR", str(reports))
    monkeypatch.setattr("config.AG_HIGH_SCHOOL_TEMPLATE_DIR", templates)
    monkeypatch.setattr("helper.db.sqlalchemy.session_scope", lambda: nullcontext(Mock()))
    monkeypatch.setattr(
        "helper.db.sqlalchemy.queries.report_downloads.get_student_user_id_by_phone",
        lambda session, phone: STUDENT_ID if phone == PHONE else None,
    )

    # Writes the real handler would make: they must never be reached.
    writes = Mock(side_effect=AssertionError("database write"))
    for name in (
        "update_redis_log_status",
        "upsert_quiz_labels",
        "upsert_score",
        "upsert_result_state",
        "upsert_hedayat_fields",
    ):
        monkeypatch.setattr(scheduler_module, name, writes)
    monkeypatch.setattr(scheduler_module, "session_scope", lambda: nullcontext(Mock()))
    cls = scheduler_module.AGReportScheduler
    registered = dict(REGISTERED)
    monkeypatch.setattr(cls, "_get_student_info", lambda self, uid: (registered, "نام", PHONE, "", "", None))
    monkeypatch.setattr(cls, "_validate_quiz_data", lambda self, uid, kind: ag_runtime.create_runtime_provider())
    # compute_brain_info and the AG scorer are real and read the synthetic database under the guard.
    scored = []
    real_compute = scheduler_module.compute_brain_info
    monkeypatch.setattr(
        scheduler_module, "compute_brain_info", lambda *a, **k: scored.append(real_compute(*a, **k)) or scored[-1]
    )
    monkeypatch.setattr(scheduler_module, "build_chart_data", Mock())
    monkeypatch.setattr(scheduler_module, "render_report_media", lambda data, folder: {})
    monkeypatch.setattr(cls, "_process_hedayat_fields", lambda self, fields: ("", ""))
    monkeypatch.setattr(cls, "_build_first_report_text", lambda self, *a: {})
    monkeypatch.setattr(cls, "_get_sorted_suggested_fields", lambda self, fields: {})
    monkeypatch.setattr(cls, "_generate_second_report_charts", lambda self, *a: ({}, {}, {}, [], []))
    # _update_hedayat_fields is the real method: it reaches upsert_hedayat_fields, which is replaced.

    def first_report(*args):
        (Path(args[4]) / f"Report1{args[8]}.docx").write_bytes(b"docx")
        (Path(args[4]) / "Report1.pdf").write_bytes(b"%PDF-r1")

    templates_used = []

    def second_report(directory, *args, output_pdf_name, template, **kwargs):
        templates_used.append((template.parent.name, template.name, output_pdf_name))
        (Path(directory) / output_pdf_name).write_bytes(b"%PDF-" + output_pdf_name.encode())

    monkeypatch.setattr(scheduler_module, "generate_first_report_documents", first_report)
    monkeypatch.setattr(scheduler_module, "generate_second_report_documents", second_report)
    return {
        "scored": scored,
        "reports": reports,
        "out": tmp_path / "ReportAcceptance",
        "writes": writes,
        "registered": registered,
        "templates": templates_used,
    }


def test_four_tracks_three_pdfs_each_without_writes(environment):
    before = sorted(
        (p.relative_to(environment["reports"]), p.read_bytes())
        for p in environment["reports"].rglob("*")
        if p.is_file()
    )
    results = samples.generate(PHONE, environment["out"])

    assert results == {folder: sorted(samples.EXPECTED_PDFS) for folder in ("riazi", "tajrobi", "ensani", "fani")}
    student = environment["out"] / PHONE
    assert sorted(p.name for p in student.iterdir()) == ["ensani", "fani", "riazi", "tajrobi"]  # no staging left
    assert not [p for p in student.rglob("*") if p.is_file() and p.suffix != ".pdf"]
    # Both track templates of each track, from that track's folder.
    assert sorted(environment["templates"]) == sorted(
        (folder, name, pdf)
        for folder in samples.TRACKS.values()
        for name, pdf in (("Report2.docx", "Report2.pdf"), ("Report2other.docx", "Report2Other.pdf"))
    )
    environment["writes"].assert_not_called()
    assert environment["registered"] == REGISTERED  # the registered education is untouched
    after = sorted(
        (p.relative_to(environment["reports"]), p.read_bytes())
        for p in environment["reports"].rglob("*")
        if p.is_file()
    )
    assert after == before  # published reports untouched, nothing added under the report root


def test_acceptance_run_scores_with_missing_answers_and_leaves_the_database_unchanged(environment, sqlite_engine):
    before = dump(sqlite_engine)
    samples.generate(PHONE, environment["out"])
    assert dump(sqlite_engine) == before  # no missing-answer rows, nothing else either
    assert len(environment["scored"]) == 4  # the real AG scorer ran once per track
    assert all(run == environment["scored"][0] for run in environment["scored"])
    labels, fields, categories, branches, correct, wrong, unanswered = environment["scored"][0]
    assert unanswered >= 1 and correct + wrong + unanswered == 61  # the CATEL items


def test_interrupted_run_leftovers_are_cleared_on_rerun(environment):
    out = environment["out"]
    (out / ".acceptance-dead").mkdir(parents=True)
    (out / ".acceptance-dead" / "x.docx").write_bytes(b"x")
    (out / PHONE / ".partial-riazi-dead").mkdir(parents=True)
    samples.generate(PHONE, out)
    assert sorted(p.name for p in out.iterdir()) == [PHONE]
    assert sorted(p.name for p in (out / PHONE).iterdir()) == ["ensani", "fani", "riazi", "tajrobi"]


def test_unsupported_scoring_version_is_refused():
    provider = ag_runtime.create_runtime_provider()
    other = samples.dataclasses.replace(provider, scorer=lambda user_id: None)
    with pytest.raises(RuntimeError, match="scoring version"):
        samples.read_only_runtime(other, [])


# --- the real legacy AG scorer: normal versus read-only, on identical synthetic databases ---


def _score(engine, monkeypatch, **kwargs):
    monkeypatch.setattr("helper.db.sqlalchemy.session.get_engine", lambda: engine)
    monkeypatch.setattr("helper.db.sqlalchemy.engine.get_engine", lambda: engine)
    labels, correct, wrong, unanswered = ag_runtime.score_user(STUDENT_ID, **kwargs)
    report = ag_runtime.calculate_report_data(dict(labels))
    return labels, (correct, wrong, unanswered), report


@pytest.mark.parametrize(
    "missing",
    [frozenset(), frozenset(MISSING), frozenset(q["question_id"] for q in SCORED[::9])],
    ids=["complete", "three-missing", "many-missing"],
)
def test_read_only_scoring_equals_normal_scoring(tmp_path, monkeypatch, missing):
    normal_db = create_engine(f"sqlite:///{tmp_path / 'normal.db'}")
    read_only_db = create_engine(f"sqlite:///{tmp_path / 'read_only.db'}")
    for engine in (normal_db, read_only_db):
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE t (x INTEGER)"))
        seed_student(engine, missing)

    normal = _score(normal_db, monkeypatch)  # production path: writes quiz_missing_answers rows
    before = dump(read_only_db)
    noted = []
    provider = samples.read_only_runtime(ag_runtime.create_runtime_provider(), noted)
    with samples.read_only_database():
        monkeypatch.setattr("helper.db.sqlalchemy.engine.get_engine", lambda: read_only_db)
        monkeypatch.setattr("helper.db.sqlalchemy.session.get_engine", lambda: read_only_db)
        read_only_labels, *counts = provider.score_user(STUDENT_ID)
    read_only = (read_only_labels, tuple(counts), ag_runtime.calculate_report_data(dict(read_only_labels)))

    assert read_only[0] == normal[0]  # every label, IQ and CATEL brain value
    assert read_only[1] == normal[1]  # correct, wrong, unanswered
    for key in ("fields", "categories", "branches"):  # field rankings and scores
        assert read_only[2][key] == normal[2][key], key
    assert dump(read_only_db) == before  # nothing written
    assert sorted(noted) == sorted(missing)  # the same questions noted, in memory
    with normal_db.connect() as connection:  # production scoring still records them
        recorded = sorted(r[0] for r in connection.execute(text("SELECT question_id FROM quiz_missing_answers")))
    assert recorded == sorted(missing)


def test_guard_stops_the_unpatched_scorer_before_anything_is_stored(sqlite_engine):
    before = dump(sqlite_engine)
    with samples.read_only_database(), pytest.raises(Exception) as raised:
        ag_runtime.score_user(STUDENT_ID)  # default recorder inserts a row
    assert "ReadOnlyViolation" in repr(raised.value) or "refused" in str(raised.value)
    assert dump(sqlite_engine) == before


def test_existing_acceptance_folders_need_replace(environment):
    samples.generate(PHONE, environment["out"])
    with pytest.raises(SystemExit):
        samples.generate(PHONE, environment["out"])
    assert len(samples.generate(PHONE, environment["out"], replace=True)) == 4


def test_output_inside_the_report_root_is_refused(environment):
    with pytest.raises(SystemExit, match="outside"):
        samples.generate(PHONE, environment["reports"] / "acceptance")
    with pytest.raises(SystemExit, match="outside"):
        samples.generate(PHONE, environment["reports"].parent)


def test_unknown_student_is_refused(environment):
    with pytest.raises(SystemExit, match="No student"):
        samples.generate("00900000000", environment["out"])


def test_cli_rejects_non_digit_phone(capsys):
    with pytest.raises(SystemExit):
        samples.main(["--phone", "../x", "--output-root", "out"])
