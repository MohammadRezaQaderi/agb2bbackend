"""Where final report PDFs live, and how a report set is generated and published.

Final PDFs are grouped per report kind below the student's phone folder:

    Reports/<phone>/ag/            AG: Report1.pdf, Report2.pdf (+ Report2Other.pdf)
    Reports/<phone>/scl/           SCL: Report3.pdf ... Report6.pdf
    Reports/<phone>/psy/<PACKAGE>/ one folder per PSY package, its own PDFs
    Reports/<phone>/psy/<PACKAGE>/attempt-<n>/  PSY attempt n >= 2 (kind "PSY_X@n")

Reports generated before this layout stay in the flat ``Reports/<phone>/``
folder; they are never moved, deleted or regenerated, and remain downloadable.

A job renders everything into its own staging folder below
``Reports/<phone>/.jobs/``, then publishes the complete, validated PDF set into
its kind folder, rolling back to the previous set if any move fails. The file
swap happens under a short publication lock that readers also take while they
open a report (``open_report_file``), so no reader ever opens a file from a
half-published set; it then streams from that open file. Only that kind's folder is touched, so one PSY package never affects
another. Concurrent jobs for the same student and kind are serialised by an
operating-system file lock, which is released when its holder exits or dies.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import sys
import time
import uuid
from collections.abc import Iterable, Iterator
from typing import BinaryIO
from dataclasses import dataclass
from pathlib import Path

import config
import helper.file_helper as file_helper

_PSY_PACKAGE = re.compile(r"PSY_[A-Z0-9]+(?:_[A-Z0-9]+)*")
_PSY_ATTEMPT = re.compile(r"(PSY_[A-Z0-9]+(?:_[A-Z0-9]+)*)@([2-9]|[1-9][0-9])")
_CORE_KINDS = {"AG": "ag", "SCL": "scl"}
_JOBS = ".jobs"
_LOCKS = ".locks"
_KEEP = ".rollback-incomplete"  # marks a job folder that still holds previous PDFs


class ReportOutputError(RuntimeError):
    """A report set could not be validated or published."""


def report_scope(kind: str) -> tuple[str, ...]:
    """Folder parts of a report kind below the phone folder, validated against traversal."""
    kind = str(kind or "").upper()
    if kind in _CORE_KINDS:
        return (_CORE_KINDS[kind],)
    if _PSY_PACKAGE.fullmatch(kind):
        return ("psy", kind)
    attempt = _PSY_ATTEMPT.fullmatch(kind)
    if attempt:
        # A later attempt lives inside its package folder; publishing attempt 1 only
        # replaces files there, so these sub-folders are never touched by it.
        return ("psy", attempt[1], f"attempt-{attempt[2]}")
    raise file_helper.FileValidationError(f"Unknown report kind: {kind!r}")


def phone_directory(phone: str) -> Path:
    """The student's report folder; the phone is kept verbatim, leading zeros included."""
    return Path(file_helper.safe_storage_path(config.REPORTS_DIR, file_helper.normalize_storage_filename(str(phone))))


def report_directory(phone: str, kind: str) -> Path:
    path = phone_directory(phone).joinpath(*report_scope(kind))
    path.resolve().relative_to(phone_directory(phone).resolve())
    return path


def resolve_report_file(phone: str, kind: str, file_name: str) -> Path | None:
    """The published PDF of a kind, or the historical flat copy for older reports.

    Once a kind folder holds a published set, only that set is used, so files of
    different generations are never mixed. Before that, the flat folder is used.
    """
    try:
        folder = report_directory(phone, kind)
        name = file_helper.normalize_storage_filename(file_name)
    except (file_helper.FileValidationError, ValueError):
        return None
    if _has_published_set(folder):
        candidate = folder / name
    elif "@" in str(kind):
        return None  # later attempts never fall back to the historical flat folder
    else:
        candidate = Path(file_helper.safe_storage_path(str(phone_directory(phone)), name))
    return candidate if candidate.is_file() else None


def _has_published_set(folder: Path) -> bool:
    return folder.is_dir() and any(path.suffix.lower() == ".pdf" and path.is_file() for path in folder.iterdir())


def open_report_file(phone: str, kind: str, file_name: str) -> tuple[BinaryIO, Path] | None:
    """Open the resolved report outside any publication; the caller closes the handle."""
    try:
        root = phone_directory(phone)
        scope = "-".join(report_scope(kind))
    except (file_helper.FileValidationError, ValueError):
        return None
    if not root.is_dir():
        return None
    with publication_lock(root, scope):
        path = resolve_report_file(phone, kind, file_name)
        return (open(path, "rb"), path) if path is not None else None


@contextlib.contextmanager
def scope_lock(phone: str, kind: str) -> Iterator[None]:
    """The job lock of one student's report kind, for tools that change its files."""
    root = phone_directory(phone)
    (root / _LOCKS).mkdir(parents=True, exist_ok=True)
    with _exclusive_lock(root / _LOCKS / f"{'-'.join(report_scope(kind))}.lock"):
        yield


@contextlib.contextmanager
def publication_lock(root: Path, scope: str) -> Iterator[None]:
    """Held while a report set is swapped in, and by readers while they open a report."""
    (root / _LOCKS).mkdir(parents=True, exist_ok=True)
    with _exclusive_lock(root / _LOCKS / f"{scope}.publish.lock"):
        yield


@dataclass(frozen=True)
class ReportJob:
    phone: str
    kind: str
    staging: Path
    target: Path


@contextlib.contextmanager
def report_job(phone: str, kind: str) -> Iterator[ReportJob]:
    """Exclusive staging folder for one generation of one student's report kind."""
    root = phone_directory(phone)
    target = report_directory(phone, kind)
    scope = "-".join(report_scope(kind))
    (root / _LOCKS).mkdir(parents=True, exist_ok=True)
    with _exclusive_lock(root / _LOCKS / f"{scope}.lock"):
        staging = root / _JOBS / f"{scope}-{uuid.uuid4().hex}"
        staging.mkdir(parents=True)
        try:
            yield ReportJob(str(phone), kind, staging, target)
        finally:
            if not (staging / _KEEP).exists():
                shutil.rmtree(staging, ignore_errors=True)
            with contextlib.suppress(OSError):
                (root / _JOBS).rmdir()  # only when no other job is running


def publish_report_set(job: ReportJob, expected: Iterable[str]) -> tuple[Path, ...]:
    """Validate the expected staged PDFs and make them the kind's only published files."""
    names = [file_helper.normalize_storage_filename(name) for name in expected]
    if not names or len(set(names)) != len(names) or any(not name.lower().endswith(".pdf") for name in names):
        raise ReportOutputError(f"Invalid expected report set: {names}")
    for name in names:
        _validate_pdf(job.staging / name)

    job.target.mkdir(parents=True, exist_ok=True)
    with publication_lock(phone_directory(job.phone), "-".join(report_scope(job.kind))):
        return _swap_report_set(job, names)


def _swap_report_set(job: ReportJob, names: list[str]) -> tuple[Path, ...]:
    backup = job.staging / ".previous"
    backup.mkdir()
    previous = sorted(path.name for path in job.target.iterdir() if path.is_file())
    for name in previous:  # a second name for each old file; nothing leaves the folder yet
        _keep_copy(job.target / name, backup / name)

    # Each new PDF atomically replaces its old version, so the folder is never empty
    # and a reader never falls back to an older flat-folder report mid-publication.
    replaced: list[str] = []
    removed: list[str] = []
    try:
        for name in names:
            _replace(job.staging / name, job.target / name)
            replaced.append(name)
        for name in previous:
            if name not in names:
                (job.target / name).unlink()
                removed.append(name)
    except BaseException:
        unrestored = []
        for name in reversed(replaced + removed):
            try:
                if name in previous:
                    _replace(backup / name, job.target / name)
                else:
                    (job.target / name).unlink()
            except OSError:
                unrestored.append(name)
                with contextlib.suppress(OSError):
                    (job.target / name).unlink()  # never leave a new file beside old ones
        if unrestored:
            # Never delete the only copy of a previous report: keep the job folder for recovery.
            (job.staging / _KEEP).write_text("\n".join(unrestored), encoding="utf-8")
            raise ReportOutputError(
                f"Publishing failed and previous reports remain in {backup}: {unrestored}"
            ) from sys.exc_info()[1]
        raise
    return tuple(job.target / name for name in names)


def _replace(source: Path, destination: Path, attempts: int = 40) -> None:
    """os.replace, retried while Windows reports the target as open by a finishing download."""
    for attempt in range(attempts):
        try:
            os.replace(source, destination)
            return
        except PermissionError:
            if os.name != "nt" or attempt == attempts - 1:
                raise
            time.sleep(0.25)


def _keep_copy(source: Path, destination: Path) -> None:
    try:
        os.link(source, destination)
    except OSError:  # file systems without hard links
        shutil.copy2(source, destination)


def _validate_pdf(path: Path) -> None:
    if not path.is_file() or path.stat().st_size < 5:
        raise ReportOutputError(f"Report was not rendered: {path.name}")
    with path.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            raise ReportOutputError(f"Report is not a PDF: {path.name}")


@contextlib.contextmanager
def _exclusive_lock(path: Path) -> Iterator[None]:
    """Blocking OS lock; the operating system releases it if the holder dies."""
    with open(path, "a+b") as handle:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            while True:
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)  # retries for ~10 s, then raises
                    break
                except OSError:
                    continue
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
