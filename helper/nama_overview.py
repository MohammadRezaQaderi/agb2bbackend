"""Compact NAMA read models for the management list and dashboard.

Everything here is batch-loaded: one query per table for a whole page of students, and
grouped counts for the dashboard. No per-student or per-package round trips, no report
history, no filesystem access. Callers pass only students they are already allowed to see;
the dashboard derives its own scope from the stored owner/consultant relation.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from helper import nama
from helper.db.sqlalchemy.models import (
    Consultant,
    NamaAssignment,
    NamaEntitlement,
    NamaPackageAttempt,
    Student,
    StudentPackageAccess,
)

CORE = ("AG", "SCL")
SCOPE_COLUMN = {
    "ins": Student.owner_user_id,
    "sch": Student.owner_user_id,
    "ocon": Student.consultant_user_id,
    "con": Student.consultant_user_id,
}


def _empty_package(name: str, allowed: int, used: int) -> dict[str, Any]:
    return {
        "package": name,
        "allowed": allowed,
        "used": used,
        "remaining": max(allowed - used, 0),
        "completed": 0,
        "in_progress": 0,
        "start": 0,
        "report": 0,
        "report_status": None,
    }


def list_summaries(session: Session, user_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """``{stu_user_id: summary}`` for one page of students (5 queries regardless of page size).

    summary = {
      "assigned": bool, "source": "ordinary"|"legacy_credit"|"legacy_migrated"|None,
      "packages": {"AG": {...}, "SCL": {...}}       # entitled core packages only
      "psy": {"packages": n, "allowed": n, "used": n, "remaining": n,
              "completed": n, "in_progress": n, "start_enabled": n, "report_enabled": n}
    }
    A package missing from ``packages`` (or ``psy.packages == 0``) is not part of the
    student's NAMA; it is "unavailable", never "incomplete".
    """
    ids = sorted({int(value) for value in user_ids if value is not None})
    if not ids:
        return {}
    summaries: dict[int, dict[str, Any]] = {
        stu_id: {"assigned": False, "source": None, "packages": {}, "psy": None} for stu_id in ids
    }
    for stu_id, source in session.execute(
        select(NamaAssignment.stu_user_id, NamaAssignment.source).where(NamaAssignment.stu_user_id.in_(ids))
    ):
        summaries[stu_id].update(assigned=True, source=source)

    packages: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    for stu_id, name, allowed, used in session.execute(
        select(
            NamaEntitlement.stu_user_id,
            NamaEntitlement.package_name,
            NamaEntitlement.attempts_allowed,
            NamaEntitlement.attempts_used,
        ).where(NamaEntitlement.stu_user_id.in_(ids), NamaEntitlement.attempts_allowed > 0)
    ):
        packages[stu_id][name] = _empty_package(name, int(allowed or 0), int(used or 0))

    for stu_id, name, start, report in session.execute(
        select(
            StudentPackageAccess.stu_user_id,
            StudentPackageAccess.package_name,
            StudentPackageAccess.permission,
            StudentPackageAccess.limit,
        ).where(StudentPackageAccess.stu_user_id.in_(ids))
    ):
        entry = packages.get(stu_id, {}).get(name)
        if entry is not None:
            entry["start"] = int(start or 0)
            entry["report"] = int(report or 0)

    for stu_id, name, state, count in session.execute(
        select(
            NamaPackageAttempt.stu_user_id,
            NamaPackageAttempt.package_name,
            NamaPackageAttempt.state,
            func.count(NamaPackageAttempt.id),
        )
        .where(NamaPackageAttempt.stu_user_id.in_(ids))
        .group_by(NamaPackageAttempt.stu_user_id, NamaPackageAttempt.package_name, NamaPackageAttempt.state)
    ):
        entry = packages.get(stu_id, {}).get(name)
        if entry is not None and state in ("completed", "in_progress"):
            entry[state] = int(count)

    # Report status of each core package's latest completed attempt (AG/SCL have one attempt).
    latest = (
        select(
            NamaPackageAttempt.stu_user_id,
            NamaPackageAttempt.package_name,
            func.max(NamaPackageAttempt.attempt_no).label("attempt_no"),
        )
        .where(
            NamaPackageAttempt.stu_user_id.in_(ids),
            NamaPackageAttempt.package_name.in_(CORE),
            NamaPackageAttempt.state == "completed",
        )
        .group_by(NamaPackageAttempt.stu_user_id, NamaPackageAttempt.package_name)
        .subquery()
    )
    for stu_id, name, status in session.execute(
        select(NamaPackageAttempt.stu_user_id, NamaPackageAttempt.package_name, NamaPackageAttempt.report_status).join(
            latest,
            and_(
                latest.c.stu_user_id == NamaPackageAttempt.stu_user_id,
                latest.c.package_name == NamaPackageAttempt.package_name,
                latest.c.attempt_no == NamaPackageAttempt.attempt_no,
            ),
        )
    ):
        entry = packages.get(stu_id, {}).get(name)
        if entry is not None:
            entry["report_status"] = status

    for stu_id, summary in summaries.items():
        owned = packages.get(stu_id, {})
        summary["packages"] = {name: owned[name] for name in CORE if name in owned}
        psy = [entry for name, entry in owned.items() if name not in CORE]
        summary["psy"] = {
            "packages": len(psy),
            "allowed": sum(entry["allowed"] for entry in psy),
            "used": sum(entry["used"] for entry in psy),
            "remaining": sum(entry["remaining"] for entry in psy),
            "completed": sum(entry["completed"] for entry in psy),
            "in_progress": sum(entry["in_progress"] for entry in psy),
            "start_enabled": sum(1 for entry in psy if entry["start"] == 1),
            "report_enabled": sum(1 for entry in psy if entry["report"] == 1),
        }
    return summaries


def attach_summaries(session: Session, students: list[dict[str, Any]]) -> list[dict[str, Any]]:
    summaries = list_summaries(session, [row.get("user_id") for row in students])
    for row in students:
        row["nama"] = summaries.get(int(row["user_id"])) if row.get("user_id") is not None else None
    return students


def dashboard(session: Session, *, role: str, user_id: int) -> dict[str, Any]:
    """Role-scoped overview. Student counts and attempt counts are reported separately; only
    active (non-archived) students are counted; packages a student is not entitled to are
    never counted as incomplete."""
    scope_column = SCOPE_COLUMN.get(role)
    if scope_column is None:
        raise nama.NamaError("forbidden")
    active = and_(scope_column == user_id, Student.is_archived == 0)

    students_active = session.execute(select(func.count(Student.user_id)).where(active)).scalar_one()
    students_archived = session.execute(
        select(func.count(Student.user_id)).where(scope_column == user_id, Student.is_archived == 1)
    ).scalar_one()
    with_nama = session.execute(
        select(func.count(NamaAssignment.id)).join(Student, Student.user_id == NamaAssignment.stu_user_id).where(active)
    ).scalar_one()

    attempt_rows = session.execute(
        select(
            NamaPackageAttempt.package_name, NamaPackageAttempt.state, NamaPackageAttempt.report_status, func.count()
        )
        .join(Student, Student.user_id == NamaPackageAttempt.stu_user_id)
        .where(active)
        .group_by(NamaPackageAttempt.package_name, NamaPackageAttempt.state, NamaPackageAttempt.report_status)
    ).all()
    entitled_rows = session.execute(
        select(NamaEntitlement.package_name, func.count(NamaEntitlement.id))
        .join(Student, Student.user_id == NamaEntitlement.stu_user_id)
        .where(active, NamaEntitlement.attempts_allowed > 0)
        .group_by(NamaEntitlement.package_name)
    ).all()
    psy_students = session.execute(
        select(func.count(func.distinct(NamaEntitlement.stu_user_id)))
        .join(Student, Student.user_id == NamaEntitlement.stu_user_id)
        .where(active, NamaEntitlement.attempts_allowed > 0, NamaEntitlement.package_name.notin_(CORE))
    ).scalar_one()

    components = {
        "AG": {"entitled": 0, "completed": 0, "in_progress": 0},
        "SCL": {"entitled": 0, "completed": 0, "in_progress": 0},
        "PSY": {"entitled": int(psy_students or 0), "completed": 0, "in_progress": 0},
    }
    for name, count in entitled_rows:
        if name in CORE:
            components[name]["entitled"] = int(count)
    completed = in_progress = reports_ready = 0
    for name, state, report_status, count in attempt_rows:
        key = name if name in CORE else "PSY"
        count = int(count)
        if state == "completed":
            completed += count
            components[key]["completed"] += count
            if report_status == "ready":
                reports_ready += count
        elif state == "in_progress":
            in_progress += count
            components[key]["in_progress"] += count
    for key in CORE:
        # One attempt each: entitled students who have not started yet.
        part = components[key]
        part["not_started"] = max(part["entitled"] - part["completed"] - part["in_progress"], 0)

    result: dict[str, Any] = {
        "students": {
            "active": int(students_active or 0),
            "archived": int(students_archived or 0),
            "with_nama": int(with_nama or 0),
            "without_nama": max(int(students_active or 0) - int(with_nama or 0), 0),
        },
        "attempts": {"completed": completed, "in_progress": in_progress, "reports_ready": reports_ready},
        "components": components,
    }
    if role in ("ins", "sch"):
        result["consultants"] = int(
            session.execute(
                select(func.count(Consultant.user_id)).where(Consultant.owner_user_id == user_id)
            ).scalar_one()
            or 0
        )
    if role in nama.CAPACITY_ROLES:
        # One number: ordinary + usable restricted credits, policy-blocked credits excluded.
        result["nama_available"] = nama.balance_view(session, user_id)["available"]
    return result
