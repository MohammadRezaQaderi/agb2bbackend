"""The operator-only four-track acceptance utility: isolated, read-only, never touching published reports."""

from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, text

import scheduler.scheduler as scheduler_module
from scripts import generate_ag_track_samples as samples

PHONE = "00912000777"  # fabricated
REGISTERED = {"education_level": "first", "education_field": None}


@pytest.fixture
def sqlite_engine(monkeypatch):
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE t (x INTEGER)"))
    monkeypatch.setattr("helper.db.sqlalchemy.engine.get_engine", lambda: engine)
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
        lambda session, phone: 7 if phone == PHONE else None,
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
    monkeypatch.setattr(
        cls,
        "_validate_quiz_data",
        lambda self, uid, kind: Mock(package_name="AG", definition_versions=("v",), scoring_version="v"),
    )
    monkeypatch.setattr(scheduler_module, "compute_brain_info", lambda *a, **k: ({"IQ": 1}, [], [], [], 1, 0, 0))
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
