"""AG report sets by registered education, and the second-cycle track templates."""

import hashlib
import shutil
import zipfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock

import pytest
from lxml import etree

import scheduler.scheduler as scheduler_module
from helper.ag_report_plan import (
    HIGH_SCHOOL_TRACKS,
    REPORT2_OTHER_SHA256,
    TRACK_REPORT2_ABSENT_MEDIA,
    AgReportPlanError,
    plan_ag_reports,
)
from helper.office import word_helper

TRACKS = {
    "experimental": ("tajrobi", (1,)),
    "mathematics": ("riazi", (2,)),
    "humanities": ("ensani", (3,)),
    "technical_vocational_work_knowledge": ("fani", (4, 5, 6, 7)),
}


@pytest.mark.parametrize("level", [None, "first"])
def test_first_cycle_and_legacy_students_get_two_reports(level):
    plan = plan_ag_reports(level, None)
    assert plan.track is None and plan.outputs == ("Report1.pdf", "Report2.pdf")
    ((report,),) = [plan.second_reports]
    assert (report.template, report.branch_ids, report.output_pdf_name) == (None, None, "Report2.pdf")  # main


@pytest.mark.parametrize("field, expected", TRACKS.items())
def test_second_cycle_students_get_both_templates_of_their_own_track(field, expected, tmp_path, monkeypatch):
    monkeypatch.setattr("config.AG_HIGH_SCHOOL_TEMPLATE_DIR", tmp_path)
    plan = plan_ag_reports("second", field)
    assert (plan.track.folder, plan.track.branch_ids) == expected
    assert plan.outputs == ("Report1.pdf", "Report2.pdf", "Report2Other.pdf")
    track, other = plan.second_reports
    assert track.template == tmp_path / expected[0] / "Report2.docx"
    assert (track.branch_ids, track.absent_media, track.output_pdf_name) == (
        expected[1],
        TRACK_REPORT2_ABSENT_MEDIA,
        "Report2.pdf",
    )
    # Template name Report2other.docx (exact case), published as Report2Other.pdf; full report contract.
    assert other.template == tmp_path / expected[0] / "Report2other.docx"
    assert (other.branch_ids, other.absent_media, other.output_pdf_name) == (None, frozenset(), "Report2Other.pdf")
    assert all(report.template is not None for report in plan.second_reports)  # never the main Report2


@pytest.mark.parametrize("legacy", ["technical_vocational", "work_knowledge"])
def test_legacy_technical_field_values_use_the_technical_track(legacy):
    assert plan_ag_reports("second", legacy).track.folder == "fani"


@pytest.mark.parametrize("level, field", [("second", None), ("second", ""), ("second", "art"), ("third", None)])
def test_unknown_education_is_never_defaulted(level, field):
    with pytest.raises(AgReportPlanError):
        plan_ag_reports(level, field)


def _track_templates(root, skip=()):
    for folder in ("tajrobi", "riazi", "ensani", "fani"):
        (root / folder).mkdir(parents=True, exist_ok=True)
        for name in ("Report2.docx", "Report2other.docx"):
            if name not in skip:
                (root / folder / name).write_bytes(b"docx")
    return root


def _run_ag_job(tmp_path, monkeypatch, education, templates=None):
    """The real AG handler with scoring, charts, database and rendering replaced by fakes."""
    monkeypatch.setattr("config.REPORTS_DIR", str(tmp_path))
    monkeypatch.setattr("config.AG_HIGH_SCHOOL_TEMPLATE_DIR", templates or _track_templates(tmp_path / "templates"))
    session = Mock()
    statuses = []
    monkeypatch.setattr(scheduler_module, "session_scope", lambda: nullcontext(session))
    monkeypatch.setattr(scheduler_module, "update_redis_log_status", lambda **kwargs: statuses.append(kwargs["status"]))
    monkeypatch.setattr(
        scheduler_module, "compute_brain_info", lambda *args, **kwargs: ({"IQ_Number": 1}, [], [], [], 1, 0, 0)
    )
    monkeypatch.setattr(scheduler_module, "upsert_quiz_labels", lambda **kwargs: {"labels": {}})
    monkeypatch.setattr(scheduler_module, "upsert_score", Mock())
    monkeypatch.setattr(scheduler_module, "build_chart_data", Mock())
    monkeypatch.setattr(scheduler_module, "render_report_media", lambda data, folder: {})

    def first_report(*args):
        directory = Path(args[4])
        (directory / f"Report1{args[8]}.docx").write_bytes(b"docx")
        (directory / "Report1.pdf").write_bytes(b"%PDF-1.4 r1")

    second_calls = []

    def second_report(directory, *args, output_pdf_name="Report2.pdf", **kwargs):
        second_calls.append((output_pdf_name, kwargs))
        (Path(directory) / output_pdf_name).write_bytes(b"%PDF-1.4 " + output_pdf_name.encode())

    monkeypatch.setattr(scheduler_module, "generate_first_report_documents", first_report)
    monkeypatch.setattr(scheduler_module, "generate_second_report_documents", second_report)
    worker = object.__new__(scheduler_module.AGReportScheduler)
    worker._log_error = Mock()
    worker._get_student_info = Mock(return_value=(education, "نام", "0912000", "", "", None))
    worker._process_hedayat_fields = Mock(return_value=("", ""))
    worker._update_hedayat_fields = Mock()
    worker._build_first_report_text = Mock(return_value={})
    worker._get_sorted_suggested_fields = Mock(return_value={})
    worker._generate_second_report_charts = Mock(return_value=({}, {}, {}, [], []))
    runtime = Mock(package_name="AG", definition_versions=("v",), scoring_version="v")
    worker._handle_ag_report("1", runtime)
    return statuses, second_calls, worker


def test_first_cycle_job_publishes_two_pdfs_only(tmp_path, monkeypatch):
    statuses, calls, _ = _run_ag_job(tmp_path, monkeypatch, {"education_level": "first", "education_field": None})
    assert sorted(p.name for p in (tmp_path / "0912000" / "ag").iterdir()) == ["Report1.pdf", "Report2.pdf"]
    assert calls == [("Report2.pdf", {"template": None, "branch_ids": None, "absent_media": frozenset()})]
    assert statuses[-1] == 2
    assert not (tmp_path / "0912000" / ".jobs").exists()
    assert not [p for p in (tmp_path / "0912000").rglob("*") if p.suffix in {".docx", ".json"}]


@pytest.mark.parametrize("field, expected", TRACKS.items())
def test_second_cycle_job_publishes_three_pdfs_for_the_registered_track(tmp_path, monkeypatch, field, expected):
    statuses, calls, _ = _run_ag_job(tmp_path, monkeypatch, {"education_level": "second", "education_field": field})
    folder = tmp_path / "0912000" / "ag"
    assert sorted(p.name for p in folder.iterdir()) == ["Report1.pdf", "Report2.pdf", "Report2Other.pdf"]
    (track_name, track), (other_name, other) = calls
    templates = tmp_path / "templates" / expected[0]
    assert (track_name, track["template"], track["branch_ids"], track["absent_media"]) == (
        "Report2.pdf",
        templates / "Report2.docx",
        expected[1],
        TRACK_REPORT2_ABSENT_MEDIA,
    )
    assert (other_name, other["template"], other["branch_ids"], other["absent_media"]) == (
        "Report2Other.pdf",
        templates / "Report2other.docx",
        None,
        frozenset(),
    )
    assert statuses[-1] == 2
    assert not [p for p in (tmp_path / "0912000").rglob("*") if p.suffix in {".docx", ".json"}]


@pytest.mark.parametrize("missing", ["Report2.docx", "Report2other.docx"])
def test_missing_track_template_fails_before_rendering_and_keeps_previous_reports(tmp_path, monkeypatch, missing):
    folder = tmp_path / "0912000" / "ag"
    folder.mkdir(parents=True)
    for name in ("Report1.pdf", "Report2.pdf", "Report2Other.pdf"):
        (folder / name).write_bytes(b"%PDF-old")
    templates = _track_templates(tmp_path / "templates", skip=(missing,))
    with pytest.raises(FileNotFoundError, match=missing):
        _run_ag_job(tmp_path, monkeypatch, {"education_level": "second", "education_field": "humanities"}, templates)
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == dict.fromkeys(
        ("Report1.pdf", "Report2.pdf", "Report2Other.pdf"), b"%PDF-old"
    )
    assert not (tmp_path / "0912000" / ".jobs").exists()


def test_template_names_differ_only_by_case_from_the_published_pdf():
    plan = plan_ag_reports("second", "mathematics")
    other = plan.second_reports[1]
    assert other.template.name == "Report2other.docx" and other.output_pdf_name == "Report2Other.pdf"
    assert other.template.name.lower() != other.output_pdf_name.lower()  # no clash on case-insensitive Windows


def test_second_cycle_without_a_track_fails_and_keeps_previous_reports(tmp_path, monkeypatch):
    folder = tmp_path / "0912000" / "ag"
    folder.mkdir(parents=True)
    (folder / "Report1.pdf").write_bytes(b"%PDF-old")
    with pytest.raises(AgReportPlanError):
        _run_ag_job(tmp_path, monkeypatch, {"education_level": "second", "education_field": None})
    assert [(p.name, p.read_bytes()) for p in folder.iterdir()] == [("Report1.pdf", b"%PDF-old")]


# --- the real track templates (private DOCX files, verified outside CI) ---

TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "report_templates" / "ag" / "high_school"
FULL_TEMPLATE = Path(__file__).resolve().parents[1] / "report_templates" / "ag" / "Report2.docx"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


@pytest.mark.private_docx
@pytest.mark.parametrize("field", TRACKS)
def test_imported_track_templates_match_the_reviewed_files(field):
    track = HIGH_SCHOOL_TRACKS[field]
    for name, digest in (("Report2.docx", track.sha256), ("Report2other.docx", REPORT2_OTHER_SHA256)):
        path = TEMPLATE_DIR / track.folder / name
        if not path.is_file():
            pytest.skip("track templates are deployed separately")
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, name


def _fabricated_fields():
    from scheduler.scheduler import FIELDS_BENCHMARK_NAME

    matched = {
        branch: (
            [[f"رشته {branch}-{row}", "70", "65", "80", "75"] for row in range(3)],
            [[f"دیگر {branch}-{row}", "FFCC66"] for row in range(2)],
        )
        for branch in FIELDS_BENCHMARK_NAME
    }
    return matched, FIELDS_BENCHMARK_NAME


@pytest.mark.private_docx
@pytest.mark.parametrize("field", TRACKS)
def test_track_report2_fills_only_its_branches_and_keeps_charts_and_logo(field, tmp_path, monkeypatch):
    track = HIGH_SCHOOL_TRACKS[field]
    template = TEMPLATE_DIR / track.folder / "Report2.docx"
    if not template.is_file() or not FULL_TEMPLATE.is_file():
        pytest.skip("track templates are deployed separately")
    from PIL import Image

    from helper.diagram.ag_report2.report import MEDIA_TARGETS

    output = tmp_path / "Report2.docx"
    monkeypatch.setattr(
        word_helper,
        "convert_docx_to_pdf",
        lambda docx, pdf: (shutil.copyfile(docx, output), Path(pdf).write_bytes(b"%PDF-1.4")),
    )
    chart, logo = tmp_path / "chart.png", tmp_path / "logo.png"
    Image.new("RGB", (40, 30), (10, 200, 10)).save(chart)
    Image.new("RGBA", (60, 60), (200, 0, 0, 255)).save(logo)
    images = [*MEDIA_TARGETS, "image15.jpeg"]
    matched, benchmark = _fabricated_fields()
    word_helper.generate_second_report_documents(
        tmp_path,
        matched,
        benchmark,
        images,
        [chart] * len(MEDIA_TARGETS) + [logo],
        ["#name", "#inst_name", "#con_name"],
        ["نام", "موسسه", "مشاور"],
        [],
        [],
        "0912",
        template=template,
        branch_ids=track.branch_ids,
        absent_media=TRACK_REPORT2_ABSENT_MEDIA,
    )

    assert not (tmp_path / "Report20912.docx").exists() and (tmp_path / "Report2.pdf").is_file()
    with zipfile.ZipFile(output) as archive:
        text = "".join(etree.fromstring(archive.read("word/document.xml")).itertext())
        assert any(
            "organization_logo" in archive.read(n).decode()
            for n in archive.namelist()
            if n.startswith("word/_rels/header")
        )
    for branch in benchmark:
        filled = f"رشته {branch}-0".translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")) in text
        assert filled == (branch in track.branch_ids), branch
    assert "رشته_پیشنهادی_" not in text and "سایر_" not in text.replace("سایر_رنگ", "")
    assert "#name" not in text


@pytest.mark.private_docx
@pytest.mark.parametrize("field", TRACKS)
def test_track_report2other_fills_every_branch_and_every_chart(field, tmp_path, monkeypatch):
    template = TEMPLATE_DIR / HIGH_SCHOOL_TRACKS[field].folder / "Report2other.docx"
    if not template.is_file():
        pytest.skip("track templates are deployed separately")
    from PIL import Image

    from helper.diagram.ag_report2.report import MEDIA_TARGETS

    output = tmp_path / "Report2Other.docx"
    monkeypatch.setattr(
        word_helper,
        "convert_docx_to_pdf",
        lambda docx, pdf: (shutil.copyfile(docx, output), Path(pdf).write_bytes(b"%PDF-1.4")),
    )
    chart = tmp_path / "chart.png"
    Image.new("RGB", (40, 30), (10, 200, 10)).save(chart)
    matched, benchmark = _fabricated_fields()
    word_helper.generate_second_report_documents(
        tmp_path,
        matched,
        benchmark,
        list(MEDIA_TARGETS),
        [chart] * len(MEDIA_TARGETS),
        ["#name", "#inst_name", "#con_name"],
        ["نام", "موسسه", "مشاور"],
        [],
        [],
        "0912",
        template=template,
        output_pdf_name="Report2Other.pdf",
    )
    assert (tmp_path / "Report2Other.pdf").is_file() and not (tmp_path / "Report2Other0912.docx").exists()
    with zipfile.ZipFile(output) as archive:
        text = "".join(etree.fromstring(archive.read("word/document.xml")).itertext())
        chart_hash = hashlib.md5(chart.read_bytes()).hexdigest()
        replaced = sum(
            hashlib.md5(archive.read(n)).hexdigest() == chart_hash
            for n in archive.namelist()
            if n.startswith("word/media/")
        )
    digits = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
    assert all(f"رشته {branch}-0".translate(digits) in text for branch in benchmark)  # all 7, own track too
    assert replaced >= len(MEDIA_TARGETS)  # every chart slot, branch-fit and scatter included
    assert "رشته_پیشنهادی_" not in text and "#name" not in text
