"""Move historical report PDFs from Reports/<phone>/ into the categorized folders.

    python scripts/reorganize_reports.py --root "D:\\...\\Reports"              dry run (default)
    python scripts/reorganize_reports.py --root "D:\\...\\Reports" --apply
    python scripts/reorganize_reports.py --root "D:\\...\\Reports" --verify
    python scripts/reorganize_reports.py --root "D:\\...\\Reports" --rollback MANIFEST [--apply]
    options: --phone 0912...   --state-dir DIR
             --quarantine-intermediates   move confirmed generated leftovers to the quarantine (with --apply)
             --delete-intermediates       permanently delete confirmed generated leftovers, including
                                          earlier quarantined ones (with --apply; dry run lists them)

Filesystem only: no database, Redis, LibreOffice, network or report generation.
Stop the scheduler and the API before --apply.

Rules
* Report1/Report2/Report2Other.pdf -> <phone>/ag/, Report3-6.pdf -> <phone>/scl/, and every
  PDF named in the PSY package registry -> <phone>/psy/<PACKAGE>/. Names never change.
* Incomplete historical sets are moved as they are; nothing is generated.
* A kind folder holding any file this utility did not place is a newly generated
  set: historical files of that kind stay where they are ("superseded").
* A move is a hard link (or a verified copy), then removal of the source once the
  destination's SHA-256 matches. A different destination file is a conflict and
  both stay. An identical one is a duplicate: the source goes to quarantine.
  Nothing is ever deleted outright.
* Every step is appended (flushed to disk) to a JSON-lines manifest in the state
  folder outside Reports; this makes runs restartable and reversible (--rollback).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import stat
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config  # noqa: E402
from helper import report_output  # noqa: E402

PHONE_FOLDER = re.compile(r"\d{4,15}")  # student folders; default/, exports/ etc. are never touched
KIND_FOLDERS = {"ag", "scl", "psy"}
OBSOLETE_PDFS = {"StudySkillsReport.pdf"}  # separate study-skills output of 28 Nov 2026, never served
INTERMEDIATE_JSON = {"labels.json", "user_info.json", "report_text_replacements.json", "scl_calc_data.json"}
# Chart images the first AG scheduler (e825925, and the earlier sibling backends) saved into the
# student folder: Report1 gague, bar, tube1-8 (Gardner), bi, bitwo1-5 (NEO), horiz (Holland);
# Report2 secondbar, gaugeSecond1-18 (categories), scatter.
INTERMEDIATE_CHARTS = {
    *(f"{name}.png" for name in ("gague", "bar", "bi", "horiz", "secondbar", "scatter")),
    *(f"tube{n}.png" for n in range(1, 9)),
    *(f"bitwo{n}.png" for n in range(1, 6)),
    *(f"gaugeSecond{n}.png" for n in range(1, 19)),
}
# Unzipped working copies of a filled report DOCX (Report1/2 then Report3-6 and Report4 PSSHI).
INTERMEDIATE_FOLDERS = {"Tree", "Tree2", "Tree3", "Tree4", "Tree5", "TreeReport5", "TreeReport6", "StudySkillsTree"}
# NAMA-03 attempt folders inside psy/<PACKAGE>/ (attempt 1 lives in the package folder itself).
ATTEMPT_FOLDER = re.compile(r"attempt-(?:[2-9]|[1-9][0-9])")
NOT_MOVED_YET = "not moved yet: "
DRY_RUN_NAMES = {
    "moved": "would_move",
    "duplicate_source_quarantined": "would_quarantine_duplicate",
}


def report_kinds() -> dict[str, str]:
    """Final PDF name -> report kind, from the canonical names and the PSY package registry."""
    from helper.ag_report_plan import REPORT1, REPORT2, REPORT2_OTHER
    from helper.psy_reports import REPORT_FILES

    kinds = dict.fromkeys((REPORT1, REPORT2, REPORT2_OTHER), "AG")
    kinds.update(dict.fromkeys(("Report3.pdf", "Report4.pdf", "Report5.pdf", "Report6.pdf"), "SCL"))
    for package, files in REPORT_FILES.items():
        for name in files.values():
            kinds[name] = package
    return kinds


def intermediate_kind(name: str, phone: str) -> str | None:
    """Files the generators are known to have left in a phone folder."""
    docx = {f"Report{n}{phone}.docx" for n in (1, 2, 3, 4, 5, 6, "2Other")} | {f"StudySkillsReport{phone}.docx"}
    json_files = INTERMEDIATE_JSON | {f"fields_{phone}.json", f"fields_matched_{phone}.json"}
    if name in docx:
        return "intermediate_docx"
    if name in json_files:
        return "intermediate_json"
    if name in INTERMEDIATE_CHARTS:
        return "intermediate_chart"
    return None


def unzipped_docx(folder: Path) -> bool:
    """A generator's unzip folder: a DOCX package, without links anywhere inside."""
    if folder.name not in INTERMEDIATE_FOLDERS or is_link(folder) or not folder.is_dir():
        return False
    if not (folder / "[Content_Types].xml").is_file() or not (folder / "word" / "document.xml").is_file():
        return False
    for base, folders, files in os.walk(folder):
        for name in (*folders, *files):
            path = Path(base) / name
            if is_link(path) or not (path.is_dir() or regular_file(path)):
                return False
    return True


def folder_size(folder: Path) -> tuple[int, int]:
    files = [Path(base) / name for base, _, names in os.walk(folder) for name in names]
    return len(files), sum(path.stat().st_size for path in files)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_link(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path, "is_junction", lambda: False)())


def regular_file(path: Path) -> bool:
    return not is_link(path) and stat.S_ISREG(os.lstat(path).st_mode)


def transfer(source: Path, destination: Path) -> None:
    """Create ``destination`` with the source bytes and metadata; never overwrite."""
    try:
        os.link(source, destination)  # same volume: the same file, metadata included
        return
    except FileExistsError:
        raise
    except OSError:
        pass
    with open(source, "rb") as reader, open(destination, "xb") as writer:
        shutil.copyfileobj(reader, writer, 1 << 20)
        writer.flush()
        os.fsync(writer.fileno())
    shutil.copystat(source, destination)


class Manifest:
    def __init__(self, path: Path | None):
        self.path = path
        self._stream = open(path, "a", encoding="utf-8") if path else None

    def write(self, **record) -> None:
        if self._stream:
            record["time"] = dt.datetime.now(dt.timezone.utc).isoformat()
            self._stream.write(json.dumps(record, ensure_ascii=False) + "\n")
            self._stream.flush()
            os.fsync(self._stream.fileno())

    def close(self) -> None:
        if self._stream:
            self._stream.close()


def load_placed(state_dir: Path) -> dict[str, str]:
    """Report-folder files this utility placed (or started to place) in earlier runs."""
    placed: dict[str, str] = {}
    if not state_dir.is_dir():
        return placed
    records = []
    for manifest in state_dir.glob("*.jsonl"):
        for line in manifest.read_text(encoding="utf-8").splitlines():
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # a line cut short by an interruption
    for record in sorted(records, key=lambda item: item.get("time", "")):  # replayed in the order they happened
        if record.get("action") in {"pending", "moved"} and record.get("placed"):
            placed[record["placed"]] = record["sha256"]
        elif record.get("action") == "rolled_back" and record.get("placed"):
            placed.pop(record["placed"], None)
    return placed


@dataclass
class Totals:
    counts: dict[str, int] = field(default_factory=dict)
    sizes: dict[str, int] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)

    def add(self, action: str, size: int = 0) -> None:
        self.counts[action] = self.counts.get(action, 0) + 1
        self.sizes[action] = self.sizes.get(action, 0) + size


class Reorganizer:
    def __init__(
        self,
        root: Path,
        state_dir: Path,
        *,
        apply: bool = False,
        quarantine: bool = False,
        delete: bool = False,
        write_manifest: bool = True,
        out=print,
    ):
        self.root = Path(os.path.abspath(root))
        self.state_dir = Path(os.path.abspath(state_dir))
        self.apply = apply
        self.quarantine_intermediates = quarantine and apply
        self.delete_intermediates = delete  # acts only with apply; a dry run lists what would go
        self.out = out
        self.kinds = report_kinds()
        self.placed = load_placed(self.state_dir)
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        self.quarantine_root = self.state_dir / f"quarantine-{stamp}"
        manifest_path = None
        if write_manifest:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            manifest_path = self.state_dir / f"reorganize-{stamp}-{'apply' if apply else 'dry-run'}.jsonl"
        self.manifest = Manifest(manifest_path)
        self.totals = Totals()

    def relative(self, path: Path) -> str:
        return Path(os.path.abspath(path)).relative_to(self.root).as_posix()

    def phones(self, only: str | None) -> list[Path]:
        folders = []
        for entry in sorted(self.root.iterdir()):
            if (only is not None and entry.name != only) or not PHONE_FOLDER.fullmatch(entry.name):
                continue
            if is_link(entry) or not entry.is_dir():
                self.note(entry.name, "skipped_unsafe_folder", "")
                continue
            folders.append(entry)
        if only is not None and not folders:
            self.totals.problems.append(f"no student folder named {only!r}")
        return folders

    def note(self, phone: str, action: str, name: str, size: int = 0, **record) -> None:
        self.totals.add(action, size)
        self.manifest.write(action=action, phone=phone, name=name, size=size, **record)
        suffix = f"  -> {record['placed']}" if record.get("placed") else ""
        self.out(f"  {action:<34} {phone}/{name}{suffix}")

    # -- reorganize ------------------------------------------------------------------
    def run(self, only: str | None = None) -> Totals:
        self.manifest.write(action="start", root=str(self.root), apply=self.apply, phone=only)
        for folder in self.phones(only):
            self.process(folder)
        if self.delete_intermediates:
            self.purge_quarantine(only)
        self.manifest.write(action="finish", counts=self.totals.counts)
        self.manifest.close()
        return self.totals

    def process(self, folder: Path) -> None:
        phone = folder.name
        by_kind: dict[str, list[Path]] = {}
        for entry in sorted(folder.iterdir()):
            if entry.name.startswith(".") or entry.name in KIND_FOLDERS:
                continue
            if is_link(entry):
                self.note(phone, "skipped_link", entry.name)
            elif entry.is_dir() and unzipped_docx(entry):
                self.leftover(entry, phone, "intermediate_folder")
            elif entry.is_dir():
                self.note(phone, "unknown_folder_left_in_place", entry.name)
            elif not regular_file(entry):
                self.note(phone, "skipped_special_file", entry.name)
            elif entry.name in self.kinds:
                by_kind.setdefault(self.kinds[entry.name], []).append(entry)
            elif entry.name in OBSOLETE_PDFS:
                self.note(phone, "obsolete_pdf_left_in_place", entry.name, entry.stat().st_size)
            elif kind := intermediate_kind(entry.name, phone):
                self.leftover(entry, phone, kind)
            else:
                self.note(phone, "unknown_file_left_in_place", entry.name, entry.stat().st_size)
        for kind, files in by_kind.items():
            self.process_kind(folder, kind, files)

    def leftover(self, entry: Path, phone: str, kind: str) -> None:
        """A confirmed generated leftover: listed, quarantined or (explicitly) deleted."""
        folder = entry.is_dir()
        count, size = folder_size(entry) if folder else (1, entry.stat().st_size)
        if self.delete_intermediates:
            if not self.apply:
                self.note(phone, f"would_delete_{kind}", entry.name, size, files=count)
                return
            record = {"files": count} if folder else {"sha256": sha256(entry)}
            if folder:
                shutil.rmtree(entry)
            else:
                entry.unlink()
            self.note(phone, f"deleted_{kind}", entry.name, size, source=str(entry), **record)
        elif self.quarantine_intermediates:
            if folder:
                self.move_folder(entry, self.quarantine_root / phone / entry.name, phone, f"quarantined_{kind}")
            else:
                self.move(entry, self.quarantine_root / phone / entry.name, phone, f"quarantined_{kind}")
        else:
            self.note(phone, kind, entry.name, size, files=count)

    def move_folder(self, source: Path, destination: Path, phone: str, action: str) -> None:
        count, size = folder_size(source)
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(source, destination)  # same volume
        except OSError:
            shutil.copytree(source, destination, symlinks=True)
            if folder_size(destination) != (count, size):
                shutil.rmtree(destination)
                self.totals.problems.append(f"{phone}/{source.name}: folder copy verification failed, kept")
                return
            shutil.rmtree(source)
        self.note(
            phone, action, source.name, size, source=str(source), target=str(destination), folder=True, files=count
        )

    # -- permanent cleanup of earlier quarantines ----------------------------------------
    def purge_quarantine(self, only: str | None = None) -> None:
        """Delete quarantined leftovers and redundant duplicate PDFs, as recorded and unchanged."""
        records = []
        for manifest in self.state_dir.glob("*.jsonl"):
            if manifest == self.manifest.path:
                continue
            for line in manifest.read_text(encoding="utf-8").splitlines():
                with contextlib.suppress(json.JSONDecodeError):
                    records.append(json.loads(line))
        for record in records:
            action = str(record.get("action", ""))
            if not (action.startswith("quarantined_intermediate") or action == "duplicate_source_quarantined"):
                continue
            phone, name = record.get("phone", ""), record.get("name", "")
            if only is not None and phone != only:
                continue
            target = Path(record["target"])
            try:
                inside = target.resolve().relative_to(self.state_dir)
            except ValueError:
                continue
            if not inside.parts or not inside.parts[0].startswith("quarantine-") or not target.exists():
                continue  # only ever our own quarantine, and nothing already gone
            if record.get("folder"):
                if not unzipped_docx(target):
                    self.totals.problems.append(f"quarantined folder changed, kept: {target}")
                    continue
                count, size = folder_size(target)
                if self.apply:
                    shutil.rmtree(target)
                self.note(
                    phone,
                    "deleted_quarantined_folder" if self.apply else "would_delete_quarantined_folder",
                    name,
                    size,
                    source=str(target),
                    files=count,
                )
                continue
            if not regular_file(target) or sha256(target) != record.get("sha256"):
                self.totals.problems.append(f"quarantined file changed since, kept: {target}")
                continue
            if action == "duplicate_source_quarantined":
                published = self.root / record.get("duplicate_of", "")
                if not published.is_file() or sha256(published) != record["sha256"]:
                    self.totals.problems.append(f"published copy missing or different, duplicate kept: {target}")
                    continue
                kind = "duplicate_pdf"
            elif intermediate_kind(name, phone) is None:
                continue  # never delete a name that is not a confirmed leftover
            else:
                kind = "quarantined_file"
            size = target.stat().st_size
            if self.apply:
                target.unlink()
            self.note(
                phone,
                f"deleted_{kind}" if self.apply else f"would_delete_{kind}",
                name,
                size,
                source=str(target),
                sha256=record["sha256"],
            )
        if self.apply:
            for quarantine in self.state_dir.glob("quarantine-*"):
                for base, _, _ in sorted(os.walk(quarantine), key=lambda item: -len(item[0])):
                    with contextlib.suppress(OSError):
                        Path(base).rmdir()  # only empty folders

    def kind_folder(self, folder: Path, kind: str) -> Path:
        target = folder.joinpath(*report_output.report_scope(kind))
        probe = target
        while not probe.exists() and probe != folder:
            probe = probe.parent
        probe.resolve().relative_to(folder.resolve())  # refuses symlink or junction escapes
        return target

    def process_kind(self, folder: Path, kind: str, files: list[Path]) -> None:
        phone = folder.name
        try:
            target = self.kind_folder(folder, kind)
        except ValueError:
            self.totals.problems.append(f"{phone}: the {kind} folder points outside the student folder")
            for source in files:
                self.note(phone, "unsafe_destination_left_in_place", source.name, source.stat().st_size)
            return
        if not self.historical_folder(target):
            for source in files:
                self.note(
                    phone,
                    "superseded_left_in_place",
                    source.name,
                    source.stat().st_size,
                    placed=self.relative(target / source.name),
                )
            return
        if not self.apply:
            for source in files:
                self.place(source, target / source.name, phone)
            return
        scope = "-".join(report_output.report_scope(kind))
        # The same locks as report generation and downloads: no job or reader sees a half move.
        with report_output.scope_lock(phone, kind), report_output.publication_lock(folder, scope):
            for source in files:
                self.place(source, target / source.name, phone)

    def historical_folder(self, target: Path) -> bool:
        """Absent, empty, or holding only files this utility placed: not a generated set."""
        if not target.exists():
            return True
        if is_link(target) or not target.is_dir():
            return False
        return all(regular_file(entry) and self.relative(entry) in self.placed for entry in target.iterdir())

    def place(self, source: Path, destination: Path, phone: str) -> None:
        size, source_hash = source.stat().st_size, sha256(source)
        placed = self.relative(destination)
        if destination.exists():
            if not regular_file(destination):
                self.totals.problems.append(f"{phone}/{source.name}: {placed} is not a regular file")
                self.note(phone, "conflict", source.name, size, placed=placed)
                return
            destination_hash = sha256(destination)
            if destination_hash == source_hash:
                self.move(
                    source,
                    self.quarantine_root / phone / "duplicates" / source.name,
                    phone,
                    "duplicate_source_quarantined",
                    duplicate_of=placed,
                )
                return
            if self.placed.get(placed) == source_hash:
                # Our own copy, cut short by an interruption: it is redone from the untouched source.
                if self.apply:
                    destination.unlink()
                self.note(phone, "incomplete_copy_redone", source.name, size, placed=placed)
            else:
                self.totals.problems.append(f"{phone}/{source.name}: a different file is already at {placed}")
                self.note(
                    phone,
                    "conflict",
                    source.name,
                    size,
                    placed=placed,
                    source_sha256=source_hash,
                    destination_sha256=destination_hash,
                )
                return
        self.move(source, destination, phone, "moved", sha=source_hash, placed=placed)

    def move(
        self, source: Path, destination: Path, phone: str, action: str, *, sha: str | None = None, **record
    ) -> None:
        size, sha = source.stat().st_size, sha or sha256(source)
        record.update(source=str(source), target=str(destination), sha256=sha)
        if not self.apply:
            self.note(phone, DRY_RUN_NAMES.get(action, f"would_{action}"), source.name, size, **record)
            return
        destination.parent.mkdir(parents=True, exist_ok=True)
        self.manifest.write(action="pending", phone=phone, name=source.name, **record)
        transfer(source, destination)
        if sha256(destination) != sha:
            self.totals.problems.append(f"{phone}/{source.name}: verification failed, source kept")
            self.note(phone, "verification_failed", source.name, size, **record)
            return
        if record.get("placed"):
            self.placed[record["placed"]] = sha
        self.note(phone, action, source.name, size, **record)
        source.unlink()

    # -- verify ------------------------------------------------------------------------
    def verify(self, only: str | None = None) -> Totals:
        """Read-only: nothing left to move, report folders hold PDFs only, recorded moves intact."""
        for folder in self.phones(only):
            for entry in sorted(folder.iterdir()):
                if entry.name not in self.kinds or not regular_file(entry):
                    continue
                try:
                    target = self.kind_folder(folder, self.kinds[entry.name])
                except ValueError:
                    self.totals.problems.append(f"unsafe report folder for {folder.name}/{entry.name}")
                    continue
                destination = target / entry.name
                if not self.historical_folder(target):
                    self.totals.add("superseded_left_in_place")
                elif destination.exists() and sha256(destination) != sha256(entry):
                    self.totals.problems.append(f"conflict to review: {folder.name}/{entry.name}")
                else:
                    self.totals.problems.append(f"not moved yet: {folder.name}/{entry.name}")
            for report_folder in [folder / "ag", folder / "scl", *sorted((folder / "psy").glob("*"))]:
                if report_folder.parent.name == "psy" and not report_output._PSY_PACKAGE.fullmatch(report_folder.name):
                    self.totals.problems.append(f"unexpected folder: {self.relative(report_folder)}")
                if report_folder.is_dir():
                    for entry in report_folder.iterdir():
                        if (
                            report_folder.parent.name == "psy"
                            and ATTEMPT_FOLDER.fullmatch(entry.name)
                            and entry.is_dir()
                            and not is_link(entry)
                        ):
                            # NAMA-03: later PSY attempts keep their own PDFs in attempt-<n>/.
                            for attempt_entry in entry.iterdir():
                                if not regular_file(attempt_entry) or attempt_entry.suffix.lower() != ".pdf":
                                    self.totals.problems.append(
                                        f"not a PDF in a report folder: {self.relative(attempt_entry)}"
                                    )
                            self.totals.add("psy_attempt_folder_verified")
                        elif not regular_file(entry) or entry.suffix.lower() != ".pdf":
                            self.totals.problems.append(f"not a PDF in a report folder: {self.relative(entry)}")
        for placed, digest in sorted(self.placed.items()):
            if only is not None and not placed.startswith(f"{only}/"):
                continue
            path = self.root / placed
            if not path.is_file():
                self.totals.problems.append(f"recorded move missing: {placed}")
            elif sha256(path) != digest:
                self.totals.problems.append(f"recorded file changed since the move: {placed}")
            else:
                self.totals.add("recorded_move_verified")
        return self.totals


def rollback(manifest_path: Path, state_dir: Path, *, apply: bool, out=print) -> Totals:
    """Undo one --apply manifest, newest move first, wherever nothing has changed since."""
    totals = Totals()
    records = []
    for line in manifest_path.read_text(encoding="utf-8").splitlines():
        with contextlib.suppress(json.JSONDecodeError):
            records.append(json.loads(line))
    done = [
        r
        for r in records
        if r.get("action") == "moved"
        or str(r.get("action", "")).startswith("quarantined_")
        or r.get("action") == "duplicate_source_quarantined"
    ]
    state_dir.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    log = Manifest(state_dir / f"rollback-{stamp}-{'apply' if apply else 'dry-run'}.jsonl")
    for record in reversed(done):
        source, target, label = Path(record["source"]), Path(record["target"]), f"{record['phone']}/{record['name']}"
        if source.exists():
            totals.problems.append(f"{label}: its original place is occupied again; left as is")
            continue
        if record.get("folder"):
            if not unzipped_docx(target):
                totals.problems.append(f"{label}: the moved folder is missing or changed; left as is")
                continue
            if apply:
                shutil.move(target, source)  # a rename on the same volume
            action = "rolled_back" if apply else "would_roll_back"
            totals.add(action)
            log.write(action=action, source=str(source), folder=True)
            out(f"  {action:<34} {label}")
            continue
        if not target.is_file() or sha256(target) != record["sha256"]:
            totals.problems.append(f"{label}: the moved file is missing or changed; left as is")
            continue
        if apply:
            transfer(target, source)
            if sha256(source) != record["sha256"]:
                totals.problems.append(f"{label}: restore verification failed")
                continue
            target.unlink()
            for folder in (target.parent, target.parent.parent):
                if folder.name in KIND_FOLDERS or folder.parent.name == "psy" or folder.name.startswith("quarantine-"):
                    with contextlib.suppress(OSError):
                        folder.rmdir()  # only when it became empty
        action = "rolled_back" if apply else "would_roll_back"
        totals.add(action)
        log.write(action=action, placed=record.get("placed"), source=str(source), sha256=record["sha256"])
        out(f"  {action:<34} {label}")
    log.close()
    return totals


def ensure(root: Path, state_dir: Path, *, out=print) -> tuple[Totals, str]:
    """Verify; move remaining flat historical PDFs only if the plan has no conflicts.

    Returns the last totals and ``verified_only``, ``reorganized`` or ``needs_review``.
    A tree that is already organized is only verified. Anything other than PDFs still
    waiting in a flat student folder (a conflict, an unexpected folder, a changed recorded
    move) stops before any move. Nothing is regenerated, overwritten or deleted.
    """
    first = Reorganizer(root, state_dir, write_manifest=False, out=out).verify()
    if not first.problems:
        return first, "verified_only"
    if any(not problem.startswith(NOT_MOVED_YET) for problem in first.problems):
        return first, "needs_review"
    plan = Reorganizer(root, state_dir, out=out).run()
    if plan.problems:
        return plan, "needs_review"
    applied = Reorganizer(root, state_dir, apply=True, out=out).run()
    if applied.problems:
        return applied, "needs_review"
    final = Reorganizer(root, state_dir, write_manifest=False, out=out).verify()
    return final, "needs_review" if final.problems else "reorganized"


def default_state_dir(root: Path) -> Path:
    root = Path(os.path.abspath(root))
    return root.parent / f"{root.name}_reorganization"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Move historical report PDFs into the categorized folders.")
    parser.add_argument("--root", type=Path, help="the Reports folder (with --ensure: default AG_REPORTS_DIR)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--ensure",
        action="store_true",
        help="verify; move remaining flat PDFs only when the plan is conflict-free, then verify again",
    )
    mode.add_argument("--dry-run", action="store_true", help="show the plan only (default)")
    mode.add_argument("--verify", action="store_true", help="read-only check after --apply")
    mode.add_argument("--rollback", type=Path, metavar="MANIFEST", help="undo the moves of an --apply manifest")
    parser.add_argument("--apply", action="store_true", help="perform the moves, or the rollback")
    parser.add_argument("--phone", help="only this student folder")
    parser.add_argument("--state-dir", type=Path, help="manifests and quarantine; outside --root")
    parser.add_argument(
        "--quarantine-intermediates",
        action="store_true",
        help="with --apply, move confirmed generated leftovers to the quarantine",
    )
    parser.add_argument(
        "--delete-intermediates",
        action="store_true",
        help="with --apply, PERMANENTLY delete confirmed generated leftovers and earlier quarantined ones",
    )
    args = parser.parse_args(argv)
    if args.root is None:
        if not args.ensure:
            parser.error("--root is required")
        args.root = Path(config.REPORTS_DIR)
    if args.ensure and (args.apply or args.phone or args.quarantine_intermediates or args.delete_intermediates):
        parser.error("--ensure works on the whole Reports folder and decides itself whether to move")

    root = Path(os.path.abspath(args.root))
    if not root.is_dir() or is_link(root):
        parser.error(f"--root is not a real folder: {root}")
    state_dir = Path(os.path.abspath(args.state_dir or default_state_dir(root)))
    if state_dir == root or root in state_dir.parents:
        parser.error("--state-dir must be outside --root")
    if args.apply and (args.dry_run or args.verify):
        parser.error("--apply cannot be combined with --dry-run or --verify")
    config.REPORTS_DIR = str(root)  # the shared path and lock helpers work on this root

    if args.ensure:
        totals, outcome = ensure(root, state_dir)
        print(f"REPORTS_RESULT {outcome}")
    elif args.verify:
        totals = Reorganizer(root, state_dir, write_manifest=False).verify(args.phone)
    elif args.rollback:
        totals = rollback(args.rollback, state_dir, apply=args.apply)
    else:
        if args.quarantine_intermediates and args.delete_intermediates:
            parser.error("choose either --quarantine-intermediates or --delete-intermediates")
        if args.quarantine_intermediates and not args.apply:
            print("note: --quarantine-intermediates only acts with --apply; leftovers are listed instead")
        print(f"{'APPLY' if args.apply else 'DRY RUN - nothing is changed'}: {root}")
        reorganizer = Reorganizer(
            root,
            state_dir,
            apply=args.apply,
            quarantine=args.quarantine_intermediates,
            delete=args.delete_intermediates,
        )
        totals = reorganizer.run(args.phone)
        print(f"manifest: {reorganizer.manifest.path}")
    print("summary:")
    for action in sorted(totals.counts):
        print(f"  {action:<34} {totals.counts[action]:>7} files {totals.sizes.get(action, 0) / 1048576:>10.2f} MB")
    for problem in totals.problems:
        print(f"REVIEW: {problem}")
    print("result: " + ("needs review" if totals.problems else "ok"))
    return 1 if totals.problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
