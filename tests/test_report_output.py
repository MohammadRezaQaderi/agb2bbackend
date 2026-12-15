"""Final report folders, staged publication and readers (fabricated files only)."""

import asyncio
import os
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest

import helper.file_helper as file_helper
import helper.report_output as report_output
from helper.office import scl_reports
from helper.psy_reports import REPORT_FILES
from helper.report_catalog import build_student_report_catalog
from helper.report_output import (
    ReportOutputError,
    publish_report_set,
    report_directory,
    report_job,
    resolve_report_file,
)

PDF = b"%PDF-1.4 fabricated"


@pytest.fixture(autouse=True)
def reports_root(tmp_path, monkeypatch):
    root = tmp_path / "Reports"
    root.mkdir()
    monkeypatch.setattr("config.REPORTS_DIR", str(root))
    return root


def _generate(phone, kind, files, content=PDF):
    with report_job(phone, kind) as job:
        for name in files:
            (job.staging / name).write_bytes(content)
        (job.staging / "Report1099.docx").write_bytes(b"docx")  # intermediates never get published
        (job.staging / "labels.json").write_text("{}")
        return publish_report_set(job, files)


def _listing(folder: Path) -> list[str]:
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


def test_kind_folders_keep_leading_zeros_and_reject_traversal(reports_root):
    assert report_directory("09120000000", "AG") == reports_root / "09120000000" / "ag"
    assert report_directory("0912", "scl") == reports_root / "0912" / "scl"
    assert report_directory("0912", "PSY_EQ_IQ") == reports_root / "0912" / "psy" / "PSY_EQ_IQ"
    for kind in ("PSY_../x", "PSY_", "PSY_A/B", "PSY_A\\B", "OTHER", "", "..", "PSY__X"):
        with pytest.raises(file_helper.FileValidationError):
            report_directory("0912", kind)
    for phone in ("../0912", "0912/x", "", ".."):
        with pytest.raises(file_helper.FileValidationError):
            report_directory(phone, "AG")


def test_windows_style_paths_are_plain_relative_parts():
    assert report_output.report_scope("PSY_SCL90") == ("psy", "PSY_SCL90")
    assert all(":" not in part and "\\" not in part for part in report_output.report_scope("AG"))


@pytest.mark.parametrize(
    "files",
    [
        ("Report1.pdf", "Report2.pdf"),
        ("Report1.pdf", "Report2.pdf", "Report2Other.pdf"),
        ("Report3.pdf", "Report4.pdf", "Report5.pdf", "Report6.pdf"),
    ],
)
def test_published_folder_holds_exactly_the_pdf_set(reports_root, files):
    kind = "SCL" if "Report3.pdf" in files else "AG"
    _generate("0912", kind, files)
    assert _listing(reports_root / "0912" / kind.lower()) == sorted(files)
    assert not (reports_root / "0912" / ".jobs").exists()
    assert not list((reports_root / "0912").glob("*.docx")) and not list((reports_root / "0912").rglob("*.json"))


def test_switching_from_three_to_two_reports_removes_the_obsolete_one(reports_root):
    _generate("0912", "AG", ("Report1.pdf", "Report2.pdf", "Report2Other.pdf"))
    _generate("0912", "AG", ("Report1.pdf", "Report2.pdf"))
    assert _listing(reports_root / "0912" / "ag") == ["Report1.pdf", "Report2.pdf"]


@pytest.mark.parametrize("bad", [b"", b"<html>", None])
def test_invalid_or_missing_pdf_keeps_previous_set(reports_root, bad):
    _generate("0912", "AG", ("Report1.pdf", "Report2.pdf"), content=b"%PDF-old")
    with pytest.raises(ReportOutputError), report_job("0912", "AG") as job:
        (job.staging / "Report1.pdf").write_bytes(b"%PDF-new")
        if bad is not None:
            (job.staging / "Report2.pdf").write_bytes(bad)
        publish_report_set(job, ("Report1.pdf", "Report2.pdf"))
    folder = reports_root / "0912" / "ag"
    assert [(folder / n).read_bytes() for n in ("Report1.pdf", "Report2.pdf")] == [b"%PDF-old", b"%PDF-old"]


def test_failure_while_publishing_rolls_back(reports_root, monkeypatch):
    _generate("0912", "AG", ("Report1.pdf", "Report2.pdf", "Report2Other.pdf"), content=b"%PDF-old")
    real_replace, calls = os.replace, []

    def flaky_replace(source, target):
        calls.append(target)
        if Path(target).name == "Report2.pdf" and ".jobs" in str(source) and ".previous" not in str(source):
            raise OSError("disk full")  # moving the new Report2 in fails; restoring the old one works
        real_replace(source, target)

    monkeypatch.setattr(report_output.os, "replace", flaky_replace)
    with pytest.raises(OSError), report_job("0912", "AG") as job:
        for name in ("Report1.pdf", "Report2.pdf"):
            (job.staging / name).write_bytes(b"%PDF-new")
        publish_report_set(job, ("Report1.pdf", "Report2.pdf"))
    folder = reports_root / "0912" / "ag"
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == dict.fromkeys(
        ("Report1.pdf", "Report2.pdf", "Report2Other.pdf"), b"%PDF-old"
    )
    assert not (reports_root / "0912" / ".jobs").exists()


def test_unrestorable_previous_reports_are_kept_and_never_mixed(reports_root, monkeypatch):
    _generate("0912", "AG", ("Report1.pdf", "Report2.pdf"), content=b"%PDF-old")
    real_replace = os.replace

    def failing_replace(source, target):
        if Path(source).name == "Report2.pdf" and ".previous" not in str(source):
            raise OSError("new Report2 cannot be moved in")
        if ".previous" in str(source):
            raise OSError("old Report1 cannot be moved back")
        real_replace(source, target)

    monkeypatch.setattr(report_output.os, "replace", failing_replace)
    with pytest.raises(ReportOutputError, match="previous reports remain"), report_job("0912", "AG") as job:
        for name in ("Report1.pdf", "Report2.pdf"):
            (job.staging / name).write_bytes(b"%PDF-new")
        publish_report_set(job, ("Report1.pdf", "Report2.pdf"))
    folder = reports_root / "0912" / "ag"
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == {"Report2.pdf": b"%PDF-old"}  # no new file left
    (kept,) = (reports_root / "0912" / ".jobs").glob("ag-*/.previous")
    assert {p.name: p.read_bytes() for p in kept.iterdir()} == dict.fromkeys(
        ("Report1.pdf", "Report2.pdf"), b"%PDF-old"
    )


def test_readers_never_see_an_empty_folder_or_older_flat_reports_while_publishing(reports_root, monkeypatch):
    flat = reports_root / "0912"
    flat.mkdir()
    for name in ("Report1.pdf", "Report2.pdf", "Report2Other.pdf"):
        (flat / name).write_bytes(b"%PDF-flat")  # historical generation
    _generate("0912", "AG", ("Report1.pdf", "Report2.pdf", "Report2Other.pdf"), content=b"%PDF-gen1")
    seen = []

    def observe():
        for name in ("Report1.pdf", "Report2.pdf"):
            path = resolve_report_file("0912", "AG", name)
            seen.append(path.read_bytes() if path else None)

    for function in ("replace", "link"):
        real = getattr(report_output.os, function)
        monkeypatch.setattr(report_output.os, function, lambda *args, _real=real: (_real(*args), observe())[0])
    real_unlink = Path.unlink
    monkeypatch.setattr(
        Path, "unlink", lambda self, *args, **kwargs: (real_unlink(self, *args, **kwargs), observe())[0]
    )

    _generate("0912", "AG", ("Report1.pdf", "Report2.pdf"), content=b"%PDF-gen2")
    assert seen and set(seen) <= {b"%PDF-gen1", b"%PDF-gen2"}


def test_failed_generation_before_publishing_changes_nothing(reports_root):
    _generate("0912", "SCL", ("Report3.pdf",), content=b"%PDF-old")
    with pytest.raises(RuntimeError), report_job("0912", "SCL") as job:
        (job.staging / "Report3.pdf").write_bytes(b"%PDF-new")
        raise RuntimeError("renderer crashed")
    assert (reports_root / "0912" / "scl" / "Report3.pdf").read_bytes() == b"%PDF-old"
    assert not (reports_root / "0912" / ".jobs").exists()


def test_jobs_for_the_same_kind_are_serialised_and_other_kinds_are_not(reports_root):
    events = []

    def job(kind, label, pause):
        with report_job("0912", kind):
            events.append(f"{label}-start")
            time.sleep(pause)
            events.append(f"{label}-end")

    first = threading.Thread(target=job, args=("AG", "a", 0.3))
    first.start()
    time.sleep(0.05)
    second = threading.Thread(target=job, args=("AG", "b", 0))
    other = threading.Thread(target=job, args=("SCL", "c", 0))
    second.start()
    other.start()
    for thread in (first, second, other):
        thread.join()
    assert events.index("a-end") < events.index("b-start")
    assert events.index("c-start") < events.index("a-end")


@pytest.mark.parametrize("package", sorted(REPORT_FILES))
def test_every_registered_psy_package_gets_its_own_folder(reports_root, package):
    _generate("0912", package, tuple(REPORT_FILES[package].values()))
    assert _listing(reports_root / "0912" / "psy" / package) == sorted(REPORT_FILES[package].values())


def test_a_future_psy_package_needs_no_new_code(reports_root):
    _generate("0912", "PSY_FUTURE_SAMPLE", ("PSY_FUTURE_SAMPLE_Report.pdf",))
    assert resolve_report_file("0912", "PSY_FUTURE_SAMPLE", "PSY_FUTURE_SAMPLE_Report.pdf") == (
        reports_root / "0912" / "psy" / "PSY_FUTURE_SAMPLE" / "PSY_FUTURE_SAMPLE_Report.pdf"
    )


def test_psy_packages_of_one_student_are_independent(reports_root):
    anx, dep = tuple(REPORT_FILES["PSY_ANX"].values()), tuple(REPORT_FILES["PSY_DEP"].values())
    _generate("0912", "PSY_ANX", anx, content=b"%PDF-anx-1")
    _generate("0912", "PSY_DEP", dep, content=b"%PDF-dep-1")
    _generate("0912", "PSY_ANX", anx, content=b"%PDF-anx-2")
    with pytest.raises(ReportOutputError), report_job("0912", "PSY_DEP") as job:
        publish_report_set(job, dep)  # failed regeneration of DEP
    psy = reports_root / "0912" / "psy"
    assert {p.read_bytes() for p in (psy / "PSY_ANX").iterdir()} == {b"%PDF-anx-2"}
    assert {p.read_bytes() for p in (psy / "PSY_DEP").iterdir()} == {b"%PDF-dep-1"}
    assert _listing(psy) == sorted(
        ["PSY_ANX", "PSY_DEP", *(f"PSY_ANX/{n}" for n in anx), *(f"PSY_DEP/{n}" for n in dep)]
    )


def test_historical_flat_reports_stay_downloadable_and_are_never_mixed(reports_root):
    flat = reports_root / "0912"
    flat.mkdir()
    for name in ("Report1.pdf", "Report2.pdf", "Report3.pdf", "PSY_ANX_Report.pdf"):
        (flat / name).write_bytes(b"%PDF-historical")
    assert resolve_report_file("0912", "AG", "Report2.pdf") == flat / "Report2.pdf"
    assert resolve_report_file("0912", "PSY_ANX", "PSY_ANX_Report.pdf") == flat / "PSY_ANX_Report.pdf"
    assert resolve_report_file("0912", "AG", "Report2Other.pdf") is None

    _generate("0912", "AG", ("Report1.pdf", "Report2.pdf", "Report2Other.pdf"))
    assert resolve_report_file("0912", "AG", "Report2.pdf") == flat / "ag" / "Report2.pdf"
    assert resolve_report_file("0912", "SCL", "Report3.pdf") == flat / "Report3.pdf"  # SCL not regenerated
    assert (flat / "Report1.pdf").read_bytes() == b"%PDF-historical"  # historical files untouched

    _generate("0912", "SCL", ("Report4.pdf",))
    assert resolve_report_file("0912", "SCL", "Report3.pdf") is None  # never mix a new set with an old file
    for bad in ("../Report1.pdf", "x/Report1.pdf", ""):
        assert resolve_report_file("0912", "AG", bad) is None


def test_scl_render_publishes_pdfs_only(reports_root, tmp_path, monkeypatch):
    for name in ("SCL_REPORT3_TEMPLATE_PATH", "SCL_PSSHI_TEMPLATE_PATH"):
        template = tmp_path / f"{name}.docx"
        template.write_bytes(b"x")
        monkeypatch.setattr(f"config.{name}", template)
    monkeypatch.setattr("config.SCL_ASSET_DIR", tmp_path)

    def renderer(number):
        def render(context, report_dir, assets_dir):
            (report_dir / f"Report{number}0912.docx").write_bytes(b"docx")  # Report4's DOCX used to be published
            (report_dir / "chart.png").write_bytes(b"png")
            (report_dir / f"Report{number}.pdf").write_bytes(PDF)
            return report_dir / f"Report{number}.pdf"

        return render

    monkeypatch.setattr(
        scl_reports,
        "SCL_REPORT_REGISTRY",
        {
            f"report{n}": scl_reports.SCLReportSpec(f"report{n}", f"Report{n}.pdf", True, renderer(n))
            for n in (3, 4, 5, 6)
        },
    )
    context = Mock(report5_categories=["a"], report5_values=[1])
    from scheduler.scheduler import SCL_REPORT_OUTPUTS

    with report_job("0912", "SCL") as job:
        assert scl_reports.render_scl_report_set(context, job.staging) == SCL_REPORT_OUTPUTS
        publish_report_set(job, SCL_REPORT_OUTPUTS)
    assert _listing(reports_root / "0912") == [
        ".locks",
        ".locks/scl.lock",
        ".locks/scl.publish.lock",
        "scl",
        *(f"scl/{name}" for name in SCL_REPORT_OUTPUTS),
    ]


def _catalog(education_level, file_available=lambda package, name: True):
    access = {"AG": {"permission": 1, "limit": 1}}
    attempts = {"AG": [{"state": 2}]}
    catalog = build_student_report_catalog(
        access, {"AG": 1}, attempts, {"AG": 2}, file_available, product_filter="AG", education_level=education_level
    )
    return catalog["products"][0]["reports"]


@pytest.mark.parametrize("level", [None, "first"])
def test_catalog_offers_two_ag_reports_to_first_cycle_and_legacy_students(level):
    assert [r["file_name"] for r in _catalog(level)] == ["Report1.pdf", "Report2.pdf"]


def test_catalog_offers_the_third_ag_report_to_second_cycle_students():
    reports = _catalog("second")
    assert [(r["file_name"], r["download_action"], r["title"]) for r in reports] == [
        ("Report1.pdf", "get_ag_first_pdf", "شخصیت‌شناسی و استعدادسنجی"),
        ("Report2.pdf", "get_ag_second_pdf", "هدایت تحصیلی رشته فعلی"),
        ("Report2Other.pdf", "get_ag_third_pdf", "هدایت تحصیلی جامع"),
    ]
    assert [r["can_download"] for r in _catalog("second", lambda p, n: n != "Report2Other.pdf")] == [True, True, False]


def _download(endpoint, kind="AG", *args, status="ready", monkeypatch=None):
    import routers.reports as reports

    monkeypatch.setattr(reports, "session_scope", lambda: nullcontext(Mock()))
    monkeypatch.setattr(reports, "get_report_download_status", lambda **kwargs: {"status": status})
    monkeypatch.setattr(reports, "get_package_quiz_counts", lambda kinds: {kinds[0]: 1})
    monkeypatch.setattr(reports.auth_context, "authorizer", AsyncMock(return_value=(True, "", {"role": "ins"})))
    monkeypatch.setattr(reports, "_may_download", lambda *args: True)
    request = Mock()
    request.json = AsyncMock(return_value={})
    request.url.path = "/ag_api/x"
    return asyncio.run(getattr(reports, endpoint)(request, "0912", kind, *args))


def _body(response):
    async def read():
        return b"".join([chunk async for chunk in response.body_iterator])

    assert response.media_type == "application/pdf"
    body = asyncio.run(read())
    assert int(response.headers["content-length"]) == len(body)
    return body


def test_download_endpoints_serve_new_and_historical_reports(reports_root, monkeypatch):
    flat = reports_root / "0912"
    flat.mkdir()
    (flat / "Report1.pdf").write_bytes(b"%PDF-historical")
    (flat / "PSY_ANX_Report.pdf").write_bytes(b"%PDF-historical")
    response = _download("get_ag_first_pdf", monkeypatch=monkeypatch)
    assert 'filename="Report1.pdf"' in response.headers["content-disposition"]
    assert _body(response) == b"%PDF-historical"
    assert _body(_download("get_psy_pdf", "PSY_ANX", "report", monkeypatch=monkeypatch)) == b"%PDF-historical"
    assert _download("get_ag_third_pdf", monkeypatch=monkeypatch).status_code == 322  # being prepared

    _generate("0912", "AG", ("Report1.pdf", "Report2.pdf", "Report2Other.pdf"), content=b"%PDF-ag")
    _generate("0912", "PSY_ANX", tuple(REPORT_FILES["PSY_ANX"].values()), content=b"%PDF-anx")
    assert _body(_download("get_ag_third_pdf", monkeypatch=monkeypatch)) == b"%PDF-ag"
    assert _body(_download("get_ag_first_pdf", monkeypatch=monkeypatch)) == b"%PDF-ag"
    assert _body(_download("get_psy_pdf", "PSY_ANX", "report", monkeypatch=monkeypatch)) == b"%PDF-anx"
    assert _download("get_ag_third_pdf", status="generating", monkeypatch=monkeypatch).status_code == 323


def test_a_reader_never_opens_a_file_of_a_half_published_set(reports_root, monkeypatch):
    _generate("0912", "AG", ("Report1.pdf", "Report2.pdf"), content=b"%PDF-gen1")
    real_replace = os.replace
    reads = []

    def read_both():
        for name in ("Report1.pdf", "Report2.pdf"):
            handle, _ = report_output.open_report_file("0912", "AG", name)
            with handle:
                reads.append(handle.read())

    def replace_and_race(source, target):
        real_replace(source, target)
        if Path(target).name == "Report1.pdf" and ".jobs" in str(source):
            # Report1 is new, Report2 still old: a reader now must wait for the whole swap.
            reader = threading.Thread(target=read_both)
            reader.start()
            reader.join(timeout=0.5)
            assert reader.is_alive(), "reader must be blocked while the set is half published"
            replace_and_race.reader = reader

    monkeypatch.setattr(report_output.os, "replace", replace_and_race)
    _generate("0912", "AG", ("Report1.pdf", "Report2.pdf"), content=b"%PDF-gen2")
    replace_and_race.reader.join(timeout=5)
    assert reads == [b"%PDF-gen2", b"%PDF-gen2"]


def test_an_open_download_keeps_its_bytes_while_a_new_set_is_published(reports_root):
    _generate("0912", "AG", ("Report1.pdf", "Report2.pdf"), content=b"%PDF-gen1")
    handle, _ = report_output.open_report_file("0912", "AG", "Report1.pdf")
    if os.name == "nt":
        handle.close()
        pytest.skip("Windows keeps an open file in place until the download finishes")
    _generate("0912", "AG", ("Report1.pdf", "Report2.pdf"), content=b"%PDF-gen2")
    with handle:
        assert handle.read() == b"%PDF-gen1"
