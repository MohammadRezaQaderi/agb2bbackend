"""Gateway handlers for the NAMA actions (admin, management and student).

Each balance-changing action is one database transaction guarded by a request key. The
handlers return the project's usual response envelope; failures add ``error_code`` (and
sometimes ``error_detail``) so clients can react without parsing the Persian message.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy.exc import IntegrityError, OperationalError

import config
from helper import nama
from helper.api_responses import business_error, service_response
from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.models import NamaAssignment
from helper.log_sanitizer import exception_text
from helper.tracking import get_tracking_code

logger = logging.getLogger(__name__)


def _error(method_type: str, exc: nama.NamaError) -> dict:
    response = business_error(method_type, exc.message)
    response["error_code"] = exc.code
    if exc.detail is not None:
        response["error_detail"] = exc.detail
    return response


def _ok(method_type: str, data: Any, message: str = "") -> dict:
    return service_response(method_type, get_tracking_code(), data, message)


def _guarded(method_type: str, work: Callable[[], Any], message: str = "") -> dict:
    if not config.NAMA_ENABLED:
        return _error(method_type, nama.NamaError("disabled"))
    reason = _readiness()
    if reason is not None:
        return _error(method_type, nama.NamaError(reason))
    try:
        return _ok(method_type, work(), message)
    except nama.NamaError as exc:
        return _error(method_type, exc)
    except OperationalError as exc:
        logger.error("NAMA operation hit a lock or connection error: %s", exception_text(exc))
        return _error(method_type, nama.NamaError("busy"))


def _readiness() -> str | None:
    from helper import nama_attempts
    from helper.db.sqlalchemy import session as db_session

    return nama_attempts.readiness(db_session.get_engine())


def run_idempotent(
    actor: nama.Actor,
    raw_key: Any,
    action: str,
    target: str,
    work: Callable[[Any, Any], dict],
    on_conflict: Callable[[], None] | None = None,
) -> dict:
    """Run ``work(session, request)`` once per (actor, key); a replay returns the first result."""
    key = nama.validate_request_key(raw_key)
    try:
        with session_scope() as session:
            existing = nama.find_request(session, actor, key)
            if existing is not None:
                return nama.replay(existing, action, target)
            request = nama.open_request(session, actor, key, action, target)
            return work(session, request)
    except IntegrityError as exc:
        # A concurrent request with the same key, or a constraint (e.g. one NAMA per student)
        # that the other request satisfied first. The transaction was rolled back entirely.
        with session_scope() as session:
            existing = nama.find_request(session, actor, key)
            if existing is not None and existing.result_json:
                return nama.replay(existing, action, target)
        if on_conflict is not None:
            on_conflict()
        logger.error("NAMA %s was rolled back by a constraint: %s", action, exception_text(exc))
        raise nama.NamaError("busy") from None


# --------------------------------------------------------------------------- admin


def _admin(admin_context) -> nama.Actor:
    return nama.Actor("admin", int((admin_context or {}).get("id") or 0), "admin")


def _account(phone: Any) -> dict:
    with session_scope() as session:
        return nama.account_by_phone(session, str(phone or ""))


CHARGED = "ظرفیت نما با موفقیت افزوده شد."
POLICY_CHANGED = "سیاست دسترسی حساب به‌روزرسانی شد."


def _audited(audit, session, result: dict, user_id: int, message: str) -> dict:
    """Commit the admin audit row together with the change it describes."""
    if audit is not None:
        audit.record(session, target_user_id=user_id, message=message)
    return result


def admin_charge(request_data: dict, admin_context=None, audit=None) -> dict:
    def work():
        reason = request_data.get("reason")
        if reason is not None and (not isinstance(reason, str) or len(reason.strip()) > 300):
            # The reason is kept in the admin audit log with the request (NAMA-07).
            raise nama.NamaError("invalid", "reason must be text of at most 300 characters")
        account = _account(request_data.get("phone"))
        result = run_idempotent(
            _admin(admin_context),
            request_data.get("request_key"),
            "admin_charge",
            f"account:{account['user_id']}:count:{request_data.get('count')}",
            lambda session, request: _audited(
                audit,
                session,
                nama.charge(session, request, account["user_id"], request_data.get("count")),
                account["user_id"],
                CHARGED,
            ),
        )
        return {"user_id": account["user_id"], **result}

    return _guarded("UPDATE", work, CHARGED)


def admin_get_balance(request_data: dict, admin_context=None) -> dict:
    def work():
        account = _account(request_data.get("phone"))
        with session_scope() as session:
            return {"user_id": account["user_id"], "role": account["role"], **nama.balance_view(session, account["user_id"])}

    return _guarded("SELECT", work)


def admin_get_policy(request_data: dict, admin_context=None) -> dict:
    def work():
        account = _account(request_data.get("phone"))
        with session_scope() as session:
            return {"user_id": account["user_id"], "policy": nama.get_policy(session, account["user_id"])}

    return _guarded("SELECT", work)


def admin_set_policy(request_data: dict, admin_context=None, audit=None) -> dict:
    def work():
        account = _account(request_data.get("phone"))
        changes = {field: request_data.get(field) for field in ("ag", "scl", "psy_default", "psy")}
        key = request_data.get("request_key") or f"policy-{uuid.uuid4().hex}"
        return run_idempotent(
            _admin(admin_context),
            key,
            "policy_update",
            f"account:{account['user_id']}",
            lambda session, request: _audited(
                audit,
                session,
                _policy_work(session, request, account["user_id"], changes),
                account["user_id"],
                POLICY_CHANGED,
            ),
        )

    return _guarded("UPDATE", work, POLICY_CHANGED)


def _policy_work(session, request, owner_user_id, changes):
    result = nama.set_policy(session, owner_user_id, changes)
    request.owner_user_id = owner_user_id
    # nama_request keeps the old and new policy: the admin audit trail of policy changes.
    return nama.close_request(session, request, {"user_id": owner_user_id, **result})


def admin_get_history(request_data: dict, admin_context=None) -> dict:
    def work():
        account = _account(request_data.get("phone"))
        with session_scope() as session:
            return {
                "user_id": account["user_id"],
                "entries": nama.history(
                    session, account["user_id"], before_id=request_data.get("before_id"), limit=request_data.get("limit")
                ),
            }

    return _guarded("SELECT", work)


# --------------------------------------------------------------------------- management


def _user(user_info: dict) -> nama.Actor:
    return nama.Actor("user", int(user_info["user_id"]), user_info.get("role"))


def _capacity_owner(user_info: dict) -> int:
    if user_info.get("role") not in nama.CAPACITY_ROLES:
        raise nama.NamaError("forbidden")
    return int(user_info["user_id"])


def get_balance(request_data: dict, user_info: dict) -> dict:
    def work():
        owner = _capacity_owner(user_info)
        with session_scope() as session:
            return nama.balance_view(session, owner)

    return _guarded("SELECT", work)


def get_dashboard(request_data: dict, user_info: dict) -> dict:
    """Role-scoped management overview (students, attempts, reports, usable NAMA)."""

    def work():
        from helper import nama_overview

        actor = _user(user_info)
        with session_scope() as session:
            return nama_overview.dashboard(
                session,
                role=actor.role or "",
                user_id=actor.actor_id,
                range_days=request_data.get("range_days", 30),
                include_trend=request_data.get("include_trend") is not False,
            )

    return _guarded("SELECT", work)


def get_history(request_data: dict, user_info: dict) -> dict:
    def work():
        owner = _capacity_owner(user_info)
        with session_scope() as session:
            return {
                "entries": nama.history(
                    session, owner, before_id=request_data.get("before_id"), limit=request_data.get("limit")
                )
            }

    return _guarded("SELECT", work)


def allocate(request_data: dict, user_info: dict) -> dict:
    def work():
        actor = _user(user_info)
        _capacity_owner(user_info)
        stu_id = request_data.get("stu_id")

        def conflict():
            with session_scope() as session:
                taken = session.query(NamaAssignment.id).filter(NamaAssignment.stu_user_id == int(stu_id)).first()
            if taken:
                raise nama.NamaError("already_assigned")

        return run_idempotent(
            actor,
            request_data.get("request_key"),
            "allocate",
            f"student:{stu_id}",
            lambda session, request: nama.allocate(session, request, actor, stu_id),
            on_conflict=conflict,
        )

    return _guarded("UPDATE", work, "نما برای دانش‌آموز فعال شد.")


def get_student(request_data: dict, user_info: dict) -> dict:
    def work():
        with session_scope() as session:
            student = nama.authorize_manager(session, _user(user_info), request_data.get("stu_id"))
            return nama.student_view(session, student.user_id)

    return _guarded("SELECT", work)


def set_permissions(request_data: dict, user_info: dict) -> dict:
    def work():
        with session_scope() as session:
            return nama.set_permissions(
                session, _user(user_info), request_data.get("stu_id"), request_data.get("updates")
            )

    return _guarded("UPDATE", work, "دسترسی‌های دانش‌آموز به‌روزرسانی شد.")


def set_permissions_legacy_shape(request_data: dict, user_info: dict) -> dict:
    """``ag_change_student_access`` under NAMA: {stu_id, kind, permission, limit}, no capacity used."""
    return set_permissions(
        {
            "stu_id": request_data.get("stu_id"),
            "updates": [
                {"package": request_data.get("kind"), "start": request_data.get("permission"), "report": request_data.get("limit")}
            ],
        },
        user_info,
    )


def set_permissions_legacy_batch(request_data: dict, user_info: dict) -> dict:
    """``ag_change_student_access_batch`` under NAMA; all updates succeed or none do."""

    def work():
        updates = request_data.get("updates") or []
        if not isinstance(updates, list) or not updates:
            raise nama.NamaError("invalid", "updates is required")
        by_student: dict[Any, list] = {}
        for item in updates:
            if not isinstance(item, dict):
                raise nama.NamaError("invalid")
            by_student.setdefault(item.get("stu_id"), []).append(
                {"package": item.get("kind"), "start": item.get("permission"), "report": item.get("limit")}
            )
        actor = _user(user_info)
        with session_scope() as session:
            return [nama.set_permissions(session, actor, stu_id, items) for stu_id, items in by_student.items()]

    return _guarded("UPDATE", work, "دسترسی‌های دانش‌آموزان به‌روزرسانی شد.")


# --------------------------------------------------------------------------- student


def student_get_entitlements(request_data: dict, user_info: dict) -> dict:
    def work():
        if user_info.get("role") != "stu":
            raise nama.NamaError("forbidden")
        with session_scope() as session:
            view = nama.student_view(session, int(user_info["user_id"]))
        # Students see only assessments whose start flag is on; nothing else is listed or counted.
        view["packages"] = [package for package in view["packages"] if package["start"] == 1]
        return view

    return _guarded("SELECT", work)


# --------------------------------------------------------------------------- attempts and history


def _report_file_exists(phone: str):
    from helper.report_output import resolve_report_file

    return lambda storage_kind, file_name, _phone: resolve_report_file(phone, storage_kind, file_name) is not None


def student_start_attempt(request_data: dict, user_info: dict) -> dict:
    """Resume the student's unfinished attempt of a package, or start the next one."""

    def work():
        from helper import nama_attempts

        if user_info.get("role") != "stu":
            raise nama.NamaError("forbidden")
        for _ in range(3):
            try:
                with session_scope() as session:
                    return nama_attempts.start_attempt(
                        session, int(user_info["user_id"]), request_data.get("package")
                    )
            except IntegrityError:
                # A concurrent start created the attempt first; its reservation was rolled
                # back with this transaction, so the next try resumes that attempt.
                continue
        raise nama.NamaError("busy")

    return _guarded("INSERT", work)


def student_get_history(request_data: dict, user_info: dict) -> dict:
    """The student's attempts per package; report files only where their report flag is on."""

    def work():
        from helper import nama_attempts

        if user_info.get("role") != "stu":
            raise nama.NamaError("forbidden")
        phone = str(user_info.get("phone") or "")
        with session_scope() as session:
            return nama_attempts.history(
                session,
                int(user_info["user_id"]),
                package_name=request_data.get("package"),
                phone=phone,
                include_reports=True,
                file_exists=_report_file_exists(phone),
                student_api=True,
            )

    return _guarded("SELECT", work)


def get_student_history(request_data: dict, user_info: dict) -> dict:
    """An authorised manager's view of a student's attempts and reports (any report flag)."""

    def work():
        from helper import nama_attempts
        from helper.db.sqlalchemy.models import User

        with session_scope() as session:
            student = nama.authorize_manager(session, _user(user_info), request_data.get("stu_id"))
            phone = str(session.get(User, student.user_id).phone or "")
            return nama_attempts.history(
                session,
                student.user_id,
                package_name=request_data.get("package"),
                phone=phone,
                include_reports=True,
                file_exists=_report_file_exists(phone),
                student_api=False,
            )

    return _guarded("SELECT", work)
