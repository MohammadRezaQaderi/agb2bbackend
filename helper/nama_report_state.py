"""Report state of every row of the access page, so its report icon tells the truth before a click.

The state is the one the report dialog and the download route act on: AG/SCL come from the report
catalog rules, راه‌نما packages from their attempts. Batch loaded for the page; for managers only,
whose list already holds nothing but their own students.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from helper import nama_attempts
from helper.db.sqlalchemy.models import NamaEntitlement, NamaPackageAttempt, RedisLog
from helper.db.sqlalchemy.queries.reports import list_quiz_attempts_for_users
from helper.report_catalog import REPORT_STATUS_MESSAGES, build_student_report_catalog

CORE = ("AG", "SCL")


def _entry(files: list[dict[str, Any]], status: str) -> dict[str, Any]:
    return {
        "status": status,
        "message": REPORT_STATUS_MESSAGES[status],
        "ready": sum(1 for item in files if item["can_download"]),
        "total": len(files),
    }


def _latest_jobs(session: Session, ids: list[int]) -> dict[tuple[int, str], int | None]:
    rows = session.execute(
        select(RedisLog.user_id, RedisLog.kind, RedisLog.status)
        .where(RedisLog.user_id.in_(ids), RedisLog.kind.in_(CORE))
        .order_by(RedisLog.created_time, RedisLog.id)
    )
    return {(user_id, str(kind).upper()): status for user_id, kind, status in rows}


def _latest_status(attempts: list[NamaPackageAttempt], phone: str, file_exists: Callable) -> dict[str, Any]:
    """One راه‌نما package: the state of its newest completed attempt, the ready files of all of them."""
    completed = [attempt for attempt in attempts if attempt.state == "completed"]
    if not completed:
        return _entry([], "quiz_incomplete")
    files = [nama_attempts.report_files(attempt, phone, file_exists) for attempt in completed]
    newest = files[-1]
    waiting = [item["status"] for item in newest if item["status"] != "ready"]
    status = waiting[0] if waiting else ("ready" if newest else "not_available")
    return _entry([item for group in files for item in group], status)


def attach_report_states(session: Session, students: list[dict[str, Any]], package: str | None = None) -> None:
    """Add ``report_state`` to every AG/SCL (and the selected package's) entry of ``row["nama"]``.

    ``nama.psy.reports`` counts the packages: ``ready`` holds those with at least one ready file,
    ``states`` the state of each package's newest completed attempt.
    """
    from helper.quiz.quiz_data_extractor import get_package_quiz_counts
    from helper.report_output import resolve_report_file

    rows = [row for row in students if (row.get("nama") or {}).get("assigned")]
    ids = [int(row["user_id"]) for row in rows]
    if not ids:
        return
    quiz_counts = get_package_quiz_counts(list(CORE))
    jobs = _latest_jobs(session, ids)
    answers: dict[tuple[int, str], list[dict]] = defaultdict(list)
    for item in list_quiz_attempts_for_users(session, ids, list(CORE)):
        answers[item["user_id"], str(item["quiz_kind"]).upper()].append(item)
    owned: dict[int, list[str]] = defaultdict(list)
    for stu_id, name in session.execute(
        select(NamaEntitlement.stu_user_id, NamaEntitlement.package_name).where(
            NamaEntitlement.stu_user_id.in_(ids), NamaEntitlement.attempts_allowed > 0
        )
    ):
        if name not in CORE:
            owned[stu_id].append(name)
    attempts: dict[tuple[int, str], list[NamaPackageAttempt]] = defaultdict(list)
    for attempt in session.execute(
        select(NamaPackageAttempt)
        .where(NamaPackageAttempt.stu_user_id.in_(ids), NamaPackageAttempt.package_name.not_in(CORE))
        .order_by(NamaPackageAttempt.attempt_no)
    ).scalars():
        attempts[attempt.stu_user_id, attempt.package_name].append(attempt)

    selected = str(package or "").strip().upper()
    for row in rows:
        stu_id, phone, summary = int(row["user_id"]), str(row.get("phone") or ""), row["nama"]

        def exists(kind: str, file_name: str, _phone: str = "", phone: str = phone) -> bool:
            return bool(phone) and resolve_report_file(phone, kind, file_name) is not None

        for name, entry in summary["packages"].items():
            products = build_student_report_catalog(
                access={name: {"permission": 1, "limit": 1}},
                quiz_counts=quiz_counts,
                attempts_by_package={name: answers[stu_id, name]},
                queue_statuses={name: jobs.get((stu_id, name))},
                file_available=exists,
                include_advisor_reports=True,
                product_filter=name,
                require_report_permission=False,
                education_level=row.get("education_level"),
            )["products"]
            entry["report_state"] = _entry(products[0]["reports"], products[0]["status"])
        states = {name: _latest_status(attempts[stu_id, name], phone, exists) for name in owned[stu_id]}
        summary["psy"]["reports"] = {
            "ready": sum(1 for state in states.values() if state["ready"]),
            "states": dict(Counter(state["status"] for state in states.values())),
        }
        if summary.get("selected") and selected in states:
            summary["selected"]["report_state"] = states[selected]
