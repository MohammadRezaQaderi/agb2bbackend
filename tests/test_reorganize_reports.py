"""Historical report reorganization on synthetic Reports folders."""

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

from helper.psy_reports import REPORT_FILES
from helper.report_output import open_report_file, publish_report_set, report_job, resolve_report_file

_spec = importlib.util.spec_from_file_location(
    "reorganize_reports", Path(__file__).resolve().parents[1] / "scripts" / "reorganize_reports.py"
)
reorganize = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = reorganize
_spec.loader.exec_module(reorganize)

PHONE = "09120000001"


@pytest.fixture
def root(tmp_path, monkeypatch):
    reports = tmp_path / "Reports"
    reports.mkdir()
    monkeypatch.setattr("config.REPORTS_DIR", str(reports))
    return reports


def _state(root):
    return root.parent / "state"


def run(root, *args):
    return reorganize.main(["--root", str(root), "--state-dir", str(_state(root)), *args])


def student(root, phone=PHONE, **files):
    folder = root / phone
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (folder / name.replace("__", ".")).write_bytes(content if isinstance(content, bytes) else content.encode())
    return folder


def snapshot(root):
    return {
        path.relative_to(root).as_posix(): (path.read_bytes(), path.stat().st_mtime_ns)
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def tree(folder):
    return sorted(
        p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file() and ".locks" not in p.parts
    )


def test_ag_only_student(root):
    folder = student(root, Report1__pdf="%PDF-1", Report2__pdf="%PDF-2")
    assert run(root, "--apply") == 0
    assert tree(folder) == ["ag/Report1.pdf", "ag/Report2.pdf"]
    assert (folder / "ag" / "Report2.pdf").read_bytes() == b"%PDF-2"


def test_scl_only_student_with_leading_zero_phone(root):
    folder = student(root, "00123", Report3__pdf="%PDF-3", Report5__pdf="%PDF-5")
    assert run(root, "--apply") == 0
    assert tree(folder) == ["scl/Report3.pdf", "scl/Report5.pdf"]
    assert resolve_report_file("00123", "SCL", "Report5.pdf") == folder / "scl" / "Report5.pdf"


def test_mixed_student_with_psy_and_existing_report2other(root):
    folder = student(
        root,
        Report1__pdf="%PDF-1",
        Report2Other__pdf="%PDF-o",
        Report4__pdf="%PDF-4",
        PSY_ANX_Report__pdf="%PDF-a",
        PSY_DEP_Summary__pdf="%PDF-d",
    )
    assert run(root, "--apply") == 0
    assert tree(folder) == [
        "ag/Report1.pdf",
        "ag/Report2Other.pdf",
        "psy/PSY_ANX/PSY_ANX_Report.pdf",
        "psy/PSY_DEP/PSY_DEP_Summary.pdf",
        "scl/Report4.pdf",
    ]


def test_incomplete_historical_sets_stay_individually_downloadable(root):
    folder = student(root, Report3__pdf="%PDF-3", Report4__pdf="%PDF-4")
    before = {name: resolve_report_file(PHONE, "SCL", name) is not None for name in ("Report3.pdf", "Report5.pdf")}
    assert run(root, "--apply") == 0
    assert not (folder / "scl" / "Report5.pdf").exists()  # nothing is generated
    after = {name: resolve_report_file(PHONE, "SCL", name) is not None for name in ("Report3.pdf", "Report5.pdf")}
    assert before == after == {"Report3.pdf": True, "Report5.pdf": False}
    handle, path = open_report_file(PHONE, "SCL", "Report4.pdf")
    with handle:
        assert (handle.read(), path) == (b"%PDF-4", folder / "scl" / "Report4.pdf")


@pytest.mark.parametrize("package", sorted(REPORT_FILES))
def test_every_registered_psy_file_goes_to_its_package(root, package):
    files = {name.replace(".", "__"): f"%PDF-{name}" for name in REPORT_FILES[package].values()}
    folder = student(root, **files)
    assert run(root, "--apply") == 0
    assert tree(folder) == sorted(f"psy/{package}/{name}" for name in REPORT_FILES[package].values())


def test_a_future_registry_package_needs_no_code(root, monkeypatch):
    monkeypatch.setitem(REPORT_FILES, "PSY_FUTURE_SAMPLE", {"report": "PSY_FUTURE_SAMPLE_Report.pdf"})
    folder = student(root, PSY_FUTURE_SAMPLE_Report__pdf="%PDF-f", PSY_UNKNOWN_Report__pdf="%PDF-u")
    assert run(root, "--apply") == 0
    assert tree(folder) == ["PSY_UNKNOWN_Report.pdf", "psy/PSY_FUTURE_SAMPLE/PSY_FUTURE_SAMPLE_Report.pdf"]


def test_a_newly_generated_set_supersedes_historical_files(root):
    folder = student(root, Report1__pdf="%PDF-old1", Report2__pdf="%PDF-old2")
    with report_job(PHONE, "AG") as job:
        for name in ("Report1.pdf", "Report2.pdf", "Report2Other.pdf"):
            (job.staging / name).write_bytes(b"%PDF-new")
        publish_report_set(job, ("Report1.pdf", "Report2.pdf", "Report2Other.pdf"))
    assert run(root, "--apply") == 0
    assert (folder / "Report1.pdf").read_bytes() == b"%PDF-old1"  # left in place, never mixed in
    assert {p.read_bytes() for p in (folder / "ag").iterdir()} == {b"%PDF-new"}
    assert run(root, "--verify") == 0


def test_conflicting_destination_keeps_both_files(root):
    folder = student(root, Report3__pdf="%PDF-first")
    assert run(root, "--apply") == 0
    (folder / "Report3.pdf").write_bytes(b"%PDF-different")
    assert run(root, "--apply") == 1  # needs review
    assert (folder / "Report3.pdf").read_bytes() == b"%PDF-different"
    assert (folder / "scl" / "Report3.pdf").read_bytes() == b"%PDF-first"
    assert run(root, "--verify") == 1


def test_interrupted_move_is_finished_safely_on_rerun(root, monkeypatch):
    folder = student(root, Report1__pdf="%PDF-1", Report2__pdf="%PDF-2")
    real_unlink = Path.unlink

    def crash_after_copy(self, *args, **kwargs):
        if self.name == "Report1.pdf" and self.parent == folder:
            raise KeyboardInterrupt  # power loss after the verified copy, before the source is removed
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", crash_after_copy)
    with pytest.raises(KeyboardInterrupt):
        run(root, "--apply")
    monkeypatch.undo()
    monkeypatch.setattr("config.REPORTS_DIR", str(root))
    assert (folder / "Report1.pdf").exists() and (folder / "ag" / "Report1.pdf").exists()

    assert run(root, "--apply") == 0
    assert tree(folder) == ["ag/Report1.pdf", "ag/Report2.pdf"]
    (duplicate,) = _state(root).glob("quarantine-*/*/duplicates/Report1.pdf")  # identical source kept, not deleted
    assert duplicate.read_bytes() == b"%PDF-1"
    assert run(root, "--verify") == 0


def test_cut_short_copy_is_redone(root):
    folder = student(root, Report2__pdf="%PDF-complete")
    (folder / "ag").mkdir()
    (folder / "ag" / "Report2.pdf").write_bytes(b"%PDF-comp")  # partial copy from a crash
    _state(root).mkdir()
    digest = reorganize.sha256(folder / "Report2.pdf")
    record = {"action": "pending", "placed": f"{PHONE}/ag/Report2.pdf", "sha256": digest, "time": "2026-01-01"}
    (_state(root) / "reorganize-20260101-000000-000000-apply.jsonl").write_text(json.dumps(record) + "\n")
    assert run(root, "--apply") == 0
    assert tree(folder) == ["ag/Report2.pdf"] and (folder / "ag" / "Report2.pdf").read_bytes() == b"%PDF-complete"


def test_unknown_files_and_folders_are_left_alone(root):
    folder = student(root, Report1__pdf="%PDF-1", notes__txt="keep", StudySkillsReport__pdf="%PDF-s")
    (folder / "Tree3").mkdir()
    (folder / "Tree3" / "x.xml").write_text("x")
    (root / "default").mkdir()
    (root / "default" / "Report.pdf").write_bytes(b"%PDF-default")
    assert run(root, "--apply") == 0
    assert tree(folder) == ["StudySkillsReport.pdf", "Tree3/x.xml", "ag/Report1.pdf", "notes.txt"]
    assert (root / "default" / "Report.pdf").read_bytes() == b"%PDF-default"


def test_generated_intermediates_are_counted_and_only_quarantined_on_request(root, capsys):
    files = {f"Report4{PHONE}__docx": "d" * 10, "labels__json": "{}", f"fields_{PHONE}__json": "[]", "other__docx": "o"}
    folder = student(root, **files)
    assert run(root) == 0
    out = capsys.readouterr().out
    assert "intermediate_docx                              1 files" in out.replace("  ", " ") or (
        "intermediate_docx" in out and f"{PHONE}/Report4{PHONE}.docx" in out
    )
    assert run(root, "--apply") == 0
    assert len(tree(folder)) == 4  # listed, not moved
    assert run(root, "--apply", "--quarantine-intermediates") == 0
    assert tree(folder) == ["other.docx"]  # unknown DOCX untouched
    quarantined = sorted(p.name for p in _state(root).glob("quarantine-*/*/*"))
    assert quarantined == sorted([f"Report4{PHONE}.docx", "labels.json", f"fields_{PHONE}.json"])


def test_dry_run_is_the_default_and_changes_nothing(root):
    student(root, Report1__pdf="%PDF-1", Report3__pdf="%PDF-3", PSY_ANX_Report__pdf="%PDF-a", x__docx="x")
    before = snapshot(root)
    assert run(root) == 0
    assert run(root, "--dry-run", "--quarantine-intermediates") == 0
    assert snapshot(root) == before
    assert not any(_state(root).glob("quarantine-*"))


def test_apply_then_verify_then_repeat_is_idempotent(root):
    folder = student(root, Report1__pdf="%PDF-1", Report6__pdf="%PDF-6")
    assert run(root, "--verify") == 1  # not moved yet
    assert run(root, "--apply") == 0
    first = snapshot(root)
    assert run(root, "--apply") == 0
    assert snapshot(root) == first
    assert run(root, "--verify") == 0
    assert tree(folder) == ["ag/Report1.pdf", "scl/Report6.pdf"]


def test_single_phone_filter(root):
    one, other = student(root, "0911", Report1__pdf="%PDF-1"), student(root, "0912", Report1__pdf="%PDF-1")
    assert run(root, "--apply", "--phone", "0911") == 0
    assert tree(one) == ["ag/Report1.pdf"] and tree(other) == ["Report1.pdf"]
    assert run(root, "--apply", "--phone", "0999") == 1


def test_rollback_restores_the_original_layout(root):
    folder = student(root, Report1__pdf="%PDF-1", PSY_ANX_Report__pdf="%PDF-a", labels__json="{}")
    original = {k: v[0] for k, v in snapshot(root).items()}
    assert run(root, "--apply", "--quarantine-intermediates") == 0
    (manifest,) = _state(root).glob("reorganize-*-apply.jsonl")
    assert run(root, "--rollback", str(manifest)) == 0  # dry run first
    assert run(root, "--rollback", str(manifest), "--apply") == 0
    assert {k: v[0] for k, v in snapshot(root).items() if ".locks" not in k} == original
    assert not (folder / "ag").exists() and not (folder / "psy").exists()
    assert run(root, "--apply") == 0  # and the layout can be reorganized again afterwards
    assert run(root, "--verify") == 0


@pytest.mark.skipif(os.name == "nt", reason="symlinks need privileges on Windows")
def test_links_and_escapes_are_refused(root, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    folder = student(root, Report3__pdf="%PDF-3")
    (folder / "Report1.pdf").symlink_to(outside / "x.pdf")
    (folder / "scl").symlink_to(outside, target_is_directory=True)
    (root / "0999").symlink_to(outside, target_is_directory=True)
    assert run(root, "--apply") == 1
    assert list(outside.iterdir()) == [] and (folder / "Report3.pdf").exists()


def test_state_folder_must_be_outside_reports(root):
    with pytest.raises(SystemExit):
        reorganize.main(["--root", str(root), "--state-dir", str(root / "state")])
    with pytest.raises(SystemExit):
        reorganize.main(["--root", str(root), "--apply", "--verify"])


# --- confirmed leftovers of the first scheduler, and permanent cleanup ---

CHARTS = sorted(reorganize.INTERMEDIATE_CHARTS)
UNKNOWN = {"scatter1__png": "x", "Report1__docx": "x", "data__json": "{}", f"Brain{PHONE}__xlsx": "x"}


def unzip_folder(folder, name):
    tree_dir = folder / name
    (tree_dir / "word").mkdir(parents=True)
    (tree_dir / "[Content_Types].xml").write_text("<Types/>")
    (tree_dir / "word" / "document.xml").write_text("<document/>")
    return tree_dir


def test_chart_names_match_the_first_scheduler():
    assert len(CHARTS) == 6 + 8 + 5 + 18
    assert {"gague.png", "tube8.png", "bitwo5.png", "gaugeSecond18.png", "scatter.png"} <= set(CHARTS)
    assert "scatter1.png" not in CHARTS and "tube9.png" not in CHARTS and "gaugeSecond19.png" not in CHARTS


def _leftover_student(root):
    folder = student(root, Report1__pdf="%PDF-1", **{c.replace(".", "__"): "png" for c in CHARTS}, **UNKNOWN)
    student(root, **{f"Report2{PHONE}__docx": "docx", "labels__json": "{}"})
    unzip_folder(folder, "Tree")
    unzip_folder(folder, "Tree2")
    other = folder / "Tree3"
    other.mkdir()
    (other / "notes.txt").write_text("not a docx package")  # not a verified unzip folder
    (folder / ".locks").mkdir()
    (folder / ".locks" / "ag.lock").write_text("")
    return folder


def test_delete_is_dry_run_by_default_and_lists_everything(root, capsys):
    folder = _leftover_student(root)
    before = snapshot(root)
    assert run(root, "--delete-intermediates") == 0
    out = capsys.readouterr().out
    assert snapshot(root) == before
    assert sum("would_delete_intermediate_chart" in line and "/" in line for line in out.splitlines()) == len(CHARTS)
    assert "would_delete_intermediate_folder" in out and f"{PHONE}/Tree2" in out
    for unknown in ("scatter1.png", "Report1.docx", "data.json", f"Brain{PHONE}.xlsx", "Tree3"):
        assert f"left_in_place {PHONE}/{unknown}".replace(" ", "") in out.replace(" ", "")
    assert (folder / "Tree").is_dir()


def test_delete_removes_only_confirmed_leftovers(root):
    folder = _leftover_student(root)
    assert run(root, "--apply") == 0  # move the PDF first, as on the server
    assert run(root, "--apply", "--delete-intermediates") == 0
    assert tree(folder) == sorted(["Tree3/notes.txt", "ag/Report1.pdf", *(name.replace("__", ".") for name in UNKNOWN)])
    assert (folder / ".locks" / "ag.lock").exists()  # lock files are never touched
    manifests = [json.loads(line) for m in _state(root).glob("*-apply.jsonl") for line in m.read_text().splitlines()]
    deleted = [r for r in manifests if str(r["action"]).startswith("deleted_")]
    assert len(deleted) == len(CHARTS) + 2 + 2  # charts, Tree and Tree2, the DOCX and the JSON
    assert all("sha256" in r or r.get("files") for r in deleted)


def test_delete_purges_earlier_quarantines_and_redundant_duplicates(root, monkeypatch):
    folder = student(root, Report1__pdf="%PDF-1", labels__json="{}", **{f"Report4{PHONE}__docx": "docx"})
    unzip_folder(folder, "Tree")
    assert run(root, "--apply", "--quarantine-intermediates") == 0
    (folder / "Report1.pdf").write_bytes(b"%PDF-1")  # an identical leftover copy -> duplicate quarantine
    assert run(root, "--apply") == 0
    quarantined = sorted(p.name for p in _state(root).rglob("*") if p.is_file() and "quarantine-" in str(p))
    assert {"Report1.pdf", "labels.json", f"Report4{PHONE}.docx", "document.xml"} <= set(quarantined)
    stray = next(_state(root).glob("quarantine-*")) / "kept-by-owner.txt"
    stray.write_text("not recorded")

    assert run(root, "--apply", "--delete-intermediates") == 0
    left = sorted(p.relative_to(_state(root)).as_posix() for p in _state(root).rglob("*") if p.is_file())
    assert [p for p in left if "quarantine-" in p] == [stray.relative_to(_state(root)).as_posix()]
    assert any(p.endswith(".jsonl") for p in left)  # manifests stay
    assert (folder / "ag" / "Report1.pdf").read_bytes() == b"%PDF-1"
    assert run(root, "--verify") == 0


def test_changed_quarantine_files_and_missing_published_copies_are_kept(root):
    folder = student(root, Report1__pdf="%PDF-1", labels__json="{}")
    assert run(root, "--apply", "--quarantine-intermediates") == 0
    (folder / "Report1.pdf").write_bytes(b"%PDF-1")
    assert run(root, "--apply") == 0
    (labels,) = _state(root).glob("quarantine-*/*/labels.json")
    labels.write_text('{"edited": true}')
    (folder / "ag" / "Report1.pdf").write_bytes(b"%PDF-changed")  # the duplicate is no longer redundant
    assert run(root, "--apply", "--delete-intermediates") == 1  # needs review
    assert labels.exists() and next(_state(root).glob("quarantine-*/*/duplicates/Report1.pdf")).exists()


def test_quarantined_folders_roll_back(root):
    folder = student(root, Report1__pdf="%PDF-1")
    unzip_folder(folder, "Tree2")
    assert run(root, "--apply", "--quarantine-intermediates") == 0
    assert not (folder / "Tree2").exists()
    (manifest,) = _state(root).glob("reorganize-*-apply.jsonl")
    assert run(root, "--rollback", str(manifest), "--apply") == 0
    assert (folder / "Tree2" / "word" / "document.xml").exists()


def test_quarantine_and_delete_cannot_be_combined(root):
    with pytest.raises(SystemExit):
        run(root, "--apply", "--quarantine-intermediates", "--delete-intermediates")


# -- NAMA-09.0: --ensure, used by deployment/refresh-and-migrate.ps1 ----------------------


def ensure(root, capsys=None):
    code = reorganize.main(["--ensure", "--root", str(root), "--state-dir", str(_state(root))])
    return code


def test_ensure_only_verifies_an_organized_tree(root, capsys):
    folder = student(root, Report1__pdf="%PDF-1", Report3__pdf="%PDF-3")
    assert run(root, "--apply") == 0
    before = snapshot(root)
    manifests = sorted(_state(root).glob("reorganize-*.jsonl"))
    capsys.readouterr()
    assert ensure(root) == 0
    assert "REPORTS_RESULT verified_only" in capsys.readouterr().out
    assert snapshot(root) == before  # verification only: nothing moved or rewritten
    assert sorted(_state(root).glob("reorganize-*.jsonl")) == manifests  # no new apply manifest
    assert tree(folder) == ["ag/Report1.pdf", "scl/Report3.pdf"]


def test_ensure_moves_remaining_flat_pdfs_and_verifies(root, capsys):
    folder = student(root, Report2__pdf="%PDF-2", Report4__pdf="%PDF-4")
    capsys.readouterr()
    assert ensure(root) == 0
    assert "REPORTS_RESULT reorganized" in capsys.readouterr().out
    assert tree(folder) == ["ag/Report2.pdf", "scl/Report4.pdf"]
    assert ensure(root) == 0  # second run is verification only


def test_ensure_stops_on_a_conflict_without_moving_anything(root, capsys):
    folder = student(root, Report1__pdf="%PDF-1")
    assert run(root, "--apply") == 0  # Report1.pdf placed in ag/ by this utility
    (folder / "Report1.pdf").write_bytes(b"%PDF-different")  # a different flat copy appears
    student(root, "09120000002", Report3__pdf="%PDF-3")  # another student still waiting
    capsys.readouterr()
    before = snapshot(root)
    assert ensure(root) != 0
    out = capsys.readouterr().out
    assert "REPORTS_RESULT needs_review" in out and "conflict to review" in out
    assert snapshot(root) == before  # stopped before any move: nothing overwritten or deleted


def test_ensure_leaves_historical_files_beside_a_newer_generated_set(root, capsys):
    folder = student(root, Report1__pdf="%PDF-old")
    (folder / "ag").mkdir()
    (folder / "ag" / "Report1.pdf").write_bytes(b"%PDF-generated")
    assert ensure(root) == 0
    assert (folder / "Report1.pdf").read_bytes() == b"%PDF-old"
    assert (folder / "ag" / "Report1.pdf").read_bytes() == b"%PDF-generated"


def test_ensure_keeps_unknown_files_and_never_deletes(root, capsys):
    folder = student(root, Report1__pdf="%PDF-1", notes__txt="keep me")
    assert ensure(root) == 0
    assert (folder / "notes.txt").read_text() == "keep me"
    assert (folder / "ag" / "Report1.pdf").read_bytes() == b"%PDF-1"


def test_verify_accepts_psy_attempt_folders(root):
    package, names = next(iter(REPORT_FILES.items()))
    filename = names["report"]
    folder = student(root)
    attempt = folder / "psy" / package / "attempt-2"
    attempt.mkdir(parents=True)
    (folder / "psy" / package / filename).write_bytes(b"%PDF-a1")
    (attempt / filename).write_bytes(b"%PDF-a2")
    assert run(root, "--verify") == 0
    before = snapshot(root)
    assert ensure(root) == 0
    assert snapshot(root) == before  # attempt-specific reports are preserved untouched


def test_verify_rejects_non_pdfs_inside_attempt_folders(root):
    package = next(iter(REPORT_FILES))
    attempt = student(root) / "psy" / package / "attempt-3"
    attempt.mkdir(parents=True)
    (attempt / "Report.docx").write_bytes(b"docx")
    assert run(root, "--verify") == 1


def test_ensure_rejects_manual_modes(root):
    with pytest.raises(SystemExit):
        reorganize.main(["--ensure", "--apply", "--root", str(root), "--state-dir", str(_state(root))])
