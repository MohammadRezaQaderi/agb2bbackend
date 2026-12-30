"""Compact NAMA read models for the management list and dashboard.

Everything here is batch-loaded: one query per table for a whole page of students, and
grouped counts for the dashboard. No per-student or per-package round trips, no report
history, no filesystem access. Callers pass only students they are already allowed to see;
the dashboard derives its own scope from the stored owner/consultant relation.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import Date, and_, cast, func, null, select
from sqlalchemy.orm import Session

from helper import nama
from helper.db.sqlalchemy.models import (
    Consultant,
    Institute,
    OwnerConsultant,
    RedisLog,
    School,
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
        "start_state": "available",
    }


def list_summaries(
    session: Session, user_ids: Iterable[int], package: str | None = None
) -> dict[int, dict[str, Any]]:
    """``{stu_user_id: summary}`` for one page of students (5 queries regardless of page size).

    summary = {
      "assigned": bool, "source": "ordinary"|"legacy_migrated"|None,
      "packages": {"AG": {...}, "SCL": {...}}       # entitled core packages only
      "psy": {"packages": n, "allowed": n, "used": n, "remaining": n,
              "completed": n, "in_progress": n, "start_enabled": n, "report_enabled": n}
    }
    With ``package`` (a راه‌نما package) the summary also has "selected": the same details as a
    core package, or None when it is not in the student's NAMA.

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

    selected = str(package or "").strip().upper()
    detailed = (*CORE, selected) if selected and selected not in CORE else CORE
    packages: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    restarts: dict[tuple[int, str], int | None] = {}
    for stu_id, name, allowed, used, restart in session.execute(
        select(
            NamaEntitlement.stu_user_id,
            NamaEntitlement.package_name,
            NamaEntitlement.attempts_allowed,
            NamaEntitlement.attempts_used,
            NamaEntitlement.restart_after_attempt,
        ).where(NamaEntitlement.stu_user_id.in_(ids), NamaEntitlement.attempts_allowed > 0)
    ):
        packages[stu_id][name] = _empty_package(name, int(allowed or 0), int(used or 0))
        restarts[stu_id, name] = restart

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

    # Report status of each detailed package's latest completed attempt (AG/SCL have one attempt).
    latest = (
        select(
            NamaPackageAttempt.stu_user_id,
            NamaPackageAttempt.package_name,
            func.max(NamaPackageAttempt.attempt_no).label("attempt_no"),
        )
        .where(
            NamaPackageAttempt.stu_user_id.in_(ids),
            NamaPackageAttempt.package_name.in_(detailed),
            NamaPackageAttempt.state == "completed",
        )
        .group_by(NamaPackageAttempt.stu_user_id, NamaPackageAttempt.package_name)
        .subquery()
    )
    for stu_id, name, status, attempt_no in session.execute(
        select(
            NamaPackageAttempt.stu_user_id,
            NamaPackageAttempt.package_name,
            NamaPackageAttempt.report_status,
            NamaPackageAttempt.attempt_no,
        ).join(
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
            entry["start_state"] = _state_after(entry, restarts[stu_id, name] == attempt_no)

    for owned in packages.values():
        for name in detailed:
            entry = owned.get(name)
            if entry is None:
                continue
            if entry["in_progress"]:
                entry["start_state"] = "in_progress"
            elif not entry["completed"] and not entry["remaining"]:
                entry["start_state"] = "quota_exhausted"
    for stu_id, summary in summaries.items():
        owned = packages.get(stu_id, {})
        summary["packages"] = {name: owned[name] for name in CORE if name in owned}
        psy = [entry for name, entry in owned.items() if name not in CORE]
        if len(detailed) > len(CORE):
            summary["selected"] = owned.get(selected)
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


def _state_after(entry: dict[str, Any], restart_enabled: bool) -> str:
    """``nama_attempts.start_state`` of a package with a completed and no unfinished attempt."""
    from helper.nama_attempts import SINGLE_COMPLETION

    if entry["package"] in SINGLE_COMPLETION:
        return "single_completion"
    if not entry["remaining"]:
        return "quota_exhausted"
    return "available" if restart_enabled else "restart_required"


def attach_summaries(
    session: Session, students: list[dict[str, Any]], package: str | None = None
) -> list[dict[str, Any]]:
    summaries = list_summaries(session, [row.get("user_id") for row in students], package)
    for row in students:
        row["nama"] = summaries.get(int(row["user_id"])) if row.get("user_id") is not None else None
    return students


TREND_RANGES = (7, 30)
ACTIVITY_LIMIT = 10


def _day(session: Session, column):
    """Calendar day of a timestamp, grouped in the database (SQL Server CAST, SQLite date())."""
    return func.date(column) if session.get_bind().dialect.name == "sqlite" else cast(column, Date)


def _as_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _account_name(session: Session, role: str, user_id: int) -> str | None:
    if role in ("ins", "sch"):
        model = Institute if role == "ins" else School
        return session.execute(select(model.name).where(model.user_id == user_id)).scalar_one_or_none()
    model = OwnerConsultant if role == "ocon" else Consultant
    row = session.execute(select(model.first_name, model.last_name).where(model.user_id == user_id)).first()
    return " ".join(part for part in (row or ()) if part) or None


def dashboard(
    session: Session, *, role: str, user_id: int, range_days: Any = 30, include_trend: bool = True
) -> dict[str, Any]:
    """Role-scoped overview. Student counts and attempt counts are reported separately; only
    active (non-archived) students are counted; packages a student is not entitled to are
    never counted as incomplete. Every query is a grouped or bounded query over the caller's
    stored relation; nothing reads files or answers/scores."""
    scope_column = SCOPE_COLUMN.get(role)
    if scope_column is None:
        raise nama.NamaError("forbidden")
    try:
        range_days = int(range_days)
    except (TypeError, ValueError):
        range_days = 30
    if range_days not in TREND_RANGES:
        range_days = 30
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
        select(
            NamaEntitlement.package_name,
            func.count(NamaEntitlement.id),
            func.coalesce(func.sum(NamaEntitlement.attempts_allowed), 0),
            func.coalesce(func.sum(NamaEntitlement.attempts_used), 0),
        )
        .join(Student, Student.user_id == NamaEntitlement.stu_user_id)
        .where(active, NamaEntitlement.attempts_allowed > 0)
        .group_by(NamaEntitlement.package_name)
    ).all()
    psy_students = session.execute(
        select(func.count(func.distinct(NamaEntitlement.stu_user_id)))
        .join(Student, Student.user_id == NamaEntitlement.stu_user_id)
        .where(active, NamaEntitlement.attempts_allowed > 0, NamaEntitlement.package_name.notin_(CORE))
    ).scalar_one()

    # Students whose start permission is on now ("has access"), inside their NAMA only.
    access_join = and_(
        StudentPackageAccess.stu_user_id == NamaEntitlement.stu_user_id,
        StudentPackageAccess.package_name == NamaEntitlement.package_name,
        StudentPackageAccess.permission == 1,
    )
    with_access = (
        select(func.count(func.distinct(NamaEntitlement.stu_user_id)))
        .join(Student, Student.user_id == NamaEntitlement.stu_user_id)
        .join(StudentPackageAccess, access_join)
        .where(active, NamaEntitlement.attempts_allowed > 0)
    )
    access = {
        **{key: with_access.where(NamaEntitlement.package_name == key) for key in CORE},
        "PSY": with_access.where(NamaEntitlement.package_name.notin_(CORE)),
    }

    components = {
        "AG": {"entitled": 0, "completed": 0, "in_progress": 0},
        "SCL": {"entitled": 0, "completed": 0, "in_progress": 0},
        "PSY": {"entitled": int(psy_students or 0), "completed": 0, "in_progress": 0},
    }
    psy_allowed = psy_reserved = psy_package_rows = 0
    for name, count, allowed, used in entitled_rows:
        if name in CORE:
            components[name]["entitled"] = int(count)
        else:
            psy_package_rows += int(count)
            psy_allowed += int(allowed)
            psy_reserved += int(used)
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
    for key, part in components.items():
        part["access"] = int(session.execute(access[key]).scalar_one() or 0)
    for key in CORE:
        # One attempt each: entitled students who have not started yet.
        part = components[key]
        part["not_started"] = max(part["entitled"] - part["completed"] - part["in_progress"], 0)
    # PSY is attempt-based: unreserved attempts are "not started".
    components["PSY"].update(
        packages=psy_package_rows,
        attempts_allowed=psy_allowed,
        not_started=max(psy_allowed - psy_reserved, 0),
    )

    # Historical AG/SCL attempts adopted from the legacy system have no NAMA report status;
    # count them when the latest report job for that student and assessment finished
    # (redis_logs.status = 2). This is the job log, not a check of the PDF files.
    latest_job = (
        select(RedisLog.user_id.label("user_id"), RedisLog.kind.label("kind"), func.max(RedisLog.id).label("id"))
        .join(Student, Student.user_id == RedisLog.user_id)
        .where(active, RedisLog.kind.in_(CORE))
        .group_by(RedisLog.user_id, RedisLog.kind)
        .subquery()
    )
    historical_reports = session.execute(
        select(func.count(NamaPackageAttempt.id))
        .join(Student, Student.user_id == NamaPackageAttempt.stu_user_id)
        .join(
            latest_job,
            and_(
                latest_job.c.user_id == NamaPackageAttempt.stu_user_id,
                latest_job.c.kind == NamaPackageAttempt.package_name,
            ),
        )
        .join(RedisLog, RedisLog.id == latest_job.c.id)
        .where(
            active,
            NamaPackageAttempt.origin == "legacy_adopted",
            NamaPackageAttempt.state == "completed",
            NamaPackageAttempt.report_status == "none",
            RedisLog.status == 2,
        )
    ).scalar_one()

    result: dict[str, Any] = {
        "account_name": _account_name(session, role, user_id),
        "students": {
            "defined": int(students_active or 0) + int(students_archived or 0),
            "active": int(students_active or 0),
            "archived": int(students_archived or 0),
            "with_nama": int(with_nama or 0),
            "without_nama": max(int(students_active or 0) - int(with_nama or 0), 0),
        },
        "attempts": {
            "completed": completed,
            "in_progress": in_progress,
            "reports_ready": reports_ready,
            "reports_historical": int(historical_reports or 0),
        },
        "components": components,
        "activity": _activity(session, active),
    }
    if include_trend:
        result["trend"] = _trend(session, active, range_days)
    if role in ("ins", "sch"):
        result["consultants"] = int(
            session.execute(
                select(func.count(Consultant.user_id)).where(Consultant.owner_user_id == user_id)
            ).scalar_one()
            or 0
        )
    if role in nama.CAPACITY_ROLES:
        # The one unified NAMA balance (units left to allocate).
        result["nama_available"] = nama.balance_view(session, user_id)["remaining"]
    return result


def _trend(session: Session, active, range_days: int) -> dict[str, Any]:
    """Daily counts for the last ``range_days`` days (today included), zero-filled."""
    today = date.today()
    start = today - timedelta(days=range_days - 1)
    since = datetime.combine(start, datetime.min.time())
    series = {"completed": {}, "reports_ready": {}, "allocations": {}}

    def grouped(name, column, *conditions, joined_model, link):
        day = _day(session, column)
        rows = session.execute(
            select(day, func.count())
            .select_from(joined_model)
            .join(Student, Student.user_id == link)
            .where(active, column >= since, *conditions)
            .group_by(day)
        ).all()
        for value, count in rows:
            series[name][_as_date(value)] = int(count)

    grouped(
        "completed",
        NamaPackageAttempt.completed_at,
        NamaPackageAttempt.state == "completed",
        joined_model=NamaPackageAttempt,
        link=NamaPackageAttempt.stu_user_id,
    )
    grouped(
        "reports_ready",
        NamaPackageAttempt.report_updated_at,
        NamaPackageAttempt.report_status == "ready",
        joined_model=NamaPackageAttempt,
        link=NamaPackageAttempt.stu_user_id,
    )
    grouped(
        "allocations",
        NamaAssignment.created_time,
        NamaAssignment.source == "ordinary",  # migrated assignments are not allocations
        joined_model=NamaAssignment,
        link=NamaAssignment.stu_user_id,
    )
    days = [start + timedelta(days=offset) for offset in range(range_days)]
    return {
        "range_days": range_days,
        "days": [
            {
                "date": day.isoformat(),
                "completed": series["completed"].get(day, 0),
                "reports_ready": series["reports_ready"].get(day, 0),
                "allocations": series["allocations"].get(day, 0),
            }
            for day in days
        ],
    }


def _activity(session: Session, active) -> list[dict[str, Any]]:
    """The latest operational events for students in scope (bounded; no scores or answers)."""
    name = (func.coalesce(Student.first_name, "") + " " + func.coalesce(Student.last_name, "")).label("name")
    events: list[dict[str, Any]] = []

    def collect(kind, column, statement):
        for stu_id, student_name, package, at in session.execute(
            statement.where(active, column.isnot(None)).order_by(column.desc()).limit(ACTIVITY_LIMIT)
        ):
            events.append(
                {
                    "type": kind,
                    "time": at,
                    "stu_id": stu_id,
                    "student": (student_name or "").strip(),
                    "package": package,
                }
            )

    attempt = (NamaPackageAttempt.stu_user_id, name, NamaPackageAttempt.package_name)
    collect(
        "allocated",
        NamaAssignment.created_time,
        select(
            NamaAssignment.stu_user_id,
            name,
            func.cast(None, NamaPackageAttempt.package_name.type),
            NamaAssignment.created_time,
        )
        .join(Student, Student.user_id == NamaAssignment.stu_user_id)
        .where(NamaAssignment.source == "ordinary"),
    )
    collect(
        "started",
        NamaPackageAttempt.started_at,
        select(*attempt, NamaPackageAttempt.started_at)
        .join(Student, Student.user_id == NamaPackageAttempt.stu_user_id)
        .where(NamaPackageAttempt.origin == "nama"),
    )
    collect(
        "completed",
        NamaPackageAttempt.completed_at,
        select(*attempt, NamaPackageAttempt.completed_at)
        .join(Student, Student.user_id == NamaPackageAttempt.stu_user_id)
        .where(NamaPackageAttempt.state == "completed", NamaPackageAttempt.origin == "nama"),
    )
    collect(
        "report_ready",
        NamaPackageAttempt.report_updated_at,
        select(*attempt, NamaPackageAttempt.report_updated_at)
        .join(Student, Student.user_id == NamaPackageAttempt.stu_user_id)
        .where(NamaPackageAttempt.report_status == "ready"),
    )
    events.sort(key=lambda event: event["time"], reverse=True)
    return events[:ACTIVITY_LIMIT]
