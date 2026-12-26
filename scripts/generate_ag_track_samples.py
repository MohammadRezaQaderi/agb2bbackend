"""Operator-only acceptance run: one student's AG report set for each second-cycle track.

    python scripts/generate_ag_track_samples.py --phone 00949176731 --output-root "D:\\...\\ReportAcceptance"

For each of the four high school tracks the real AG scheduler handler runs on the
student's existing answers, with the student's education replaced in memory only.
The result is <output-root>/<phone>/<track>/Report1.pdf, Report2.pdf and Report2Other.pdf.

Read-only by construction:
* every database write the handler makes (report status, labels, scores, result
  states, guidance fields, error log) is replaced by an in-memory no-op;
* the AG scorer notes unanswered questions in memory instead of as
  quiz_missing_answers rows (write-only audit rows that scoring never reads);
* all SQL sent during the run passes a guard that aborts on anything but SELECT;
* nothing is queued, no capacity is used, and Redis is never opened;
* the production report root is never written: the handler publishes into a
  private staging folder under the output root, which must lie outside it.

Nothing about the student is printed except the track names and PDF names.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import logging
import shutil
import sys
import uuid
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TRACKS = {  # registered field -> output folder, the same pairs the scheduler routes on
    "mathematics": "riazi",
    "experimental": "tajrobi",
    "humanities": "ensani",
    "technical_vocational_work_knowledge": "fani",
}
EXPECTED_PDFS = ("Report1.pdf", "Report2.pdf", "Report2Other.pdf")
WRITE_PREFIXES = ("INSERT", "UPDATE", "DELETE", "MERGE", "CREATE", "ALTER", "DROP", "TRUNCATE", "EXEC", "GRANT")


class ReadOnlyViolation(RuntimeError):
    """The run tried to change the database; it is stopped before anything is sent."""


@contextlib.contextmanager
def read_only_database():
    """Refuse every statement that is not a read, on the shared engine, for the whole run."""
    from sqlalchemy import event

    from helper.db.sqlalchemy.engine import get_engine

    engine = get_engine()

    def guard(conn, cursor, statement, parameters, context, executemany):
        words = statement.lstrip().split(None, 1)
        verb = words[0].upper() if words else ""
        if verb in WRITE_PREFIXES or (verb == "WITH" and any(w in statement.upper() for w in WRITE_PREFIXES[:4])):
            raise ReadOnlyViolation(f"refused a {verb} statement during the acceptance run")

    event.listen(engine, "before_cursor_execute", guard)
    try:
        yield
    finally:
        event.remove(engine, "before_cursor_execute", guard)


def _no_writes(scheduler_module):
    """The handler's write calls, replaced by in-memory equivalents."""
    from helper.db.sqlalchemy.queries.quiz_labels import _serialize_json_object

    def labels_in_memory(**kwargs):
        # What upsert_quiz_labels would return after storing them, without storing them.
        return {"labels": json.loads(_serialize_json_object(kwargs["labels"], "labels"))}

    return [
        mock.patch.object(scheduler_module, "update_redis_log_status", lambda **kwargs: None),
        mock.patch.object(scheduler_module, "upsert_quiz_labels", labels_in_memory),
        mock.patch.object(scheduler_module, "upsert_score", lambda **kwargs: None),
        mock.patch.object(scheduler_module, "upsert_result_state", lambda **kwargs: None),
        mock.patch.object(scheduler_module, "upsert_hedayat_fields", lambda **kwargs: None),
    ]


def read_only_runtime(provider, missing_answers: list):
    """The same AG runtime, with unanswered questions noted in memory instead of in the database."""
    from quiz_packages.ag.legacy_v1.runtime import score_user as score_v1
    from quiz_packages.ag.legacy_v2.runtime import score_user as score_v2

    if provider.scorer not in (score_v1, score_v2):
        raise RuntimeError("the student's AG answers use a scoring version this utility does not support")

    def score_user(user_id):
        return provider.scorer(
            user_id, record_missing_answer=lambda uid, question_id: missing_answers.append(question_id)
        )

    return dataclasses.replace(provider, scorer=score_user)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def generate(phone: str, output_root: Path, replace: bool = False) -> dict[str, list[str]]:
    import config
    import scheduler.scheduler as scheduler_module
    from helper.db.sqlalchemy import session_scope
    from helper.db.sqlalchemy.queries.report_downloads import get_student_user_id_by_phone

    reports_root = Path(config.REPORTS_DIR)
    if _inside(output_root, reports_root) or _inside(reports_root, output_root):
        raise SystemExit("The output root must be outside the report root and must not contain it.")
    student_folder = output_root / phone
    # Staging left by an interrupted earlier run; only this utility's own names.
    for stale in [*output_root.glob(".acceptance-*"), *student_folder.glob(".partial-*")]:
        if stale.is_dir() and not stale.is_symlink():
            shutil.rmtree(stale)
    targets = {field: student_folder / folder for field, folder in TRACKS.items()}
    taken = [t.name for t in targets.values() if t.exists() and any(t.iterdir())]
    if taken and not replace:
        raise SystemExit(f"Acceptance folders already hold files: {', '.join(taken)}. Use --replace to redo them.")

    results: dict[str, list[str]] = {}
    with read_only_database():
        with session_scope() as session:
            user_id = get_student_user_id_by_phone(session=session, phone=phone)
        if user_id is None:
            raise SystemExit("No student is registered with that phone number.")

        worker = object.__new__(scheduler_module.AGReportScheduler)  # no Redis connection is opened
        worker._log_error = lambda user_id, kind, error: logging.error("acceptance run failed: %s", error)
        real_student_info = scheduler_module.AGReportScheduler._get_student_info
        runtime = read_only_runtime(worker._validate_quiz_data(str(user_id), "AG"), missing := [])

        for field, target in targets.items():
            staging = output_root / f".acceptance-{uuid.uuid4().hex}"

            def student_info(self, uid, field=field):
                student, *rest = real_student_info(self, uid)
                # In-memory copy only; the registered education is never written back.
                return ({**student, "education_level": "second", "education_field": field}, *rest)

            with contextlib.ExitStack() as patches:
                for patch in _no_writes(scheduler_module):
                    patches.enter_context(patch)
                patches.enter_context(mock.patch.object(config, "REPORTS_DIR", str(staging)))
                patches.enter_context(mock.patch.object(worker, "_get_student_info", student_info.__get__(worker)))
                try:
                    worker._handle_ag_report(str(user_id), runtime)
                    published = staging / phone / "ag"
                    names = sorted(p.name for p in published.iterdir() if p.is_file())
                    if names != sorted(EXPECTED_PDFS):
                        raise RuntimeError(f"{target.name}: expected {list(EXPECTED_PDFS)}, got {names}")
                    # The track folder appears only once it holds all three PDFs.
                    partial = student_folder / f".partial-{target.name}-{uuid.uuid4().hex}"
                    partial.mkdir(parents=True)
                    for name in EXPECTED_PDFS:
                        shutil.move(str(published / name), str(partial / name))
                    if target.exists():
                        shutil.rmtree(target)
                    partial.rename(target)
                finally:
                    shutil.rmtree(staging, ignore_errors=True)
            results[target.name] = sorted(p.name for p in target.iterdir())
            print(f"{target.name}: {', '.join(results[target.name])}")
        if missing:
            print(f"unanswered AG questions (scored as unanswered, not stored): {len(set(missing))}")
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--phone", required=True, help="The student's phone number exactly as registered.")
    parser.add_argument("--output-root", required=True, type=Path, help="Private folder outside the report root.")
    parser.add_argument("--replace", action="store_true", help="Redo tracks whose acceptance folder already exists.")
    args = parser.parse_args(argv)
    if not args.phone.isdigit():
        parser.error("--phone must contain digits only")
    results = generate(args.phone, args.output_root, replace=args.replace)
    total = sum(len(names) for names in results.values())
    print(f"done: {total} PDFs in {len(results)} track folders under {args.output_root / args.phone}")
    return 0 if total == len(TRACKS) * len(EXPECTED_PDFS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
