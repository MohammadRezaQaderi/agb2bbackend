"""Read-only admin panel actions (NAMA-07): dashboard, accounts, transactions, audit, pricing.

Every action runs behind ``/ag_api/admin_request`` (admin token or admin session). Counts come
from grouped queries over the page or the whole table, never one query per student, and no
action reads the report filesystem. Nothing here changes data: capacity grants and policy
changes stay on the existing idempotent NAMA admin actions (``ag_nama_charge``,
``ag_nama_set_policy``); prices stay environment configuration (see ``validate_pricing``).
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import Integer, and_, case, cast, false, func, inspect, or_, select, true

import config
from helper import nama
from helper.api_responses import business_error, service_response
from helper.constants import PACKAGE_DISPLAY_NAMES, PSY_PACKAGE_TITLES
from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.models import (
    NAMA_PACKAGE,
    Admin,
    AdminLog,
    CapacityAllocation,
    CapacityLog,
    CapacityPackage,
    Consultant,
    Institute,
    NamaAccountPolicy,
    NamaAssignment,
    NamaPackageAttempt,
    NamaRequest,
    OwnerConsultant,
    PaymentAttempt,
    PurchaseOrder,
    PurchaseOrderItem,
    School,
    Student,
    User,
)
from helper.tracking import get_tracking_code

ACCOUNT_ROLES = ("ins", "sch", "ocon")
ALL_ROLES = ("ins", "sch", "ocon", "con")
ORDER_STATES = ("draft", "pending", "paid", "failed", "canceled", "expired")
PAGE_SIZES = (10, 20, 50, 100)
# Admin actions that change something (or sign-in); the audit page shows these by default.
MUTATION_ACTIONS = (
    "ag_nama_charge",
    "ag_nama_set_policy",
    "ag_admin_save_pricing_draft",
    "ag_admin_activate_pricing",
    "ag_change_capacity",
    "ag_admin_signin",
    "ag_admin_signout",
)
# Business operations shown on the dashboard (sign-ins stay on the audit page).
DASHBOARD_ACTIONS = ("ag_nama_charge", "ag_nama_set_policy", "ag_change_capacity", "ag_admin_activate_pricing")
# Only these request fields are ever shown back from the audit log.
AUDIT_DETAIL_KEYS = (
    "count", "reason", "ag", "scl", "psy_default", "psy", "kind", "phone",
    "tiers", "note", "schedule_id", "expected_revision",
)
REPORT_PENDING = ("pending", "queued", "generating")


class PanelError(Exception):
    pass


def _ok(method_type: str, data: Any) -> dict:
    return service_response(method_type, get_tracking_code(), data, "")


def _run(method_type: str, work) -> dict:
    try:
        return _ok(method_type, work())
    except PanelError as exc:
        return business_error(method_type, str(exc))


def _int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(number, low), high)


def _page(data: dict) -> tuple[int, int]:
    size = _int(data.get("page_size"), 20, 1, 100)
    size = size if size in PAGE_SIZES else 20
    return _int(data.get("page"), 1, 1, 100_000), size


def _date(value: Any, end: bool = False) -> datetime | None:
    if not value:
        return None
    try:
        day = date.fromisoformat(str(value)[:10])
    except ValueError:
        raise PanelError("تاریخ معتبر نیست.") from None
    start = datetime(day.year, day.month, day.day)
    return start + timedelta(days=1) if end else start


def _nama_schema(session) -> bool:
    inspector = inspect(session.get_bind())
    return all(inspector.has_table(name) for name in ("nama_request", "nama_assignment", "nama_package_attempt"))


def _account_name():
    consultant_name = func.trim(
        func.coalesce(OwnerConsultant.first_name, "") + " " + func.coalesce(OwnerConsultant.last_name, "")
    )
    return func.coalesce(Institute.name, School.name, consultant_name)


def _account_query(*columns):
    return (
        select(*columns)
        .select_from(User)
        .outerjoin(Institute, Institute.user_id == User.user_id)
        .outerjoin(School, School.user_id == User.user_id)
        .outerjoin(OwnerConsultant, OwnerConsultant.user_id == User.user_id)
    )


def _month_columns(session, column):
    """(year, month) group-by expressions for the current dialect (SQL Server or SQLite)."""
    if session.get_bind().dialect.name == "sqlite":
        return cast(func.strftime("%Y", column), Integer), cast(func.strftime("%m", column), Integer)
    return func.year(column), func.month(column)


def _months(count: int = 12) -> list[str]:
    today = date.today()
    year, month = today.year, today.month
    keys = []
    for _ in range(count):
        keys.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return list(reversed(keys))


def _window_start(count: int = 12) -> datetime:
    first = _months(count)[0]
    return datetime(int(first[:4]), int(first[5:]), 1)


def _family(package_name: str) -> str:
    return "PSY" if str(package_name).upper().startswith("PSY_") else str(package_name).upper()


def package_catalog() -> list[dict]:
    """The registry (AG, SCL and every PSY package) with Persian titles, for policy editing."""
    return [
        {
            "package": name,
            "family": _family(name),
            "title": PACKAGE_DISPLAY_NAMES.get(name) or PSY_PACKAGE_TITLES.get(name, name),
        }
        for name in nama.registry_packages()
    ]


# --------------------------------------------------------------------------- dashboard


def dashboard(request_data, admin_context=None, action_type="ag_admin_dashboard") -> dict:
    def work():
        with session_scope() as session:
            roles = dict(
                session.execute(
                    select(User.role, func.count()).where(User.role.in_(ALL_ROLES)).group_by(User.role)
                ).all()
            )
            students_total, students_active = session.execute(
                select(func.count(), func.sum(case((Student.is_archived == true(), 0), else_=1))).select_from(Student)
            ).one()
            by_owner_role = [
                {"role": role, "students": int(count)}
                for role, count in session.execute(
                    select(User.role, func.count())
                    .select_from(Student)
                    .join(User, User.user_id == Student.owner_user_id)
                    .where(Student.is_archived == false())
                    .group_by(User.role)
                ).all()
                if role in ACCOUNT_ROLES
            ]
            capacity = session.execute(
                select(
                    func.coalesce(func.sum(CapacityPackage.total_allowed), 0),
                    func.coalesce(func.sum(CapacityPackage.used), 0),
                    func.coalesce(func.sum(CapacityPackage.allowed), 0),
                )
                .join(User, User.user_id == CapacityPackage.user_id)
                .where(CapacityPackage.package_name == NAMA_PACKAGE, User.role.in_(ACCOUNT_ROLES))
            ).one()
            data = {
                "nama_enabled": bool(config.NAMA_ENABLED),
                "accounts": {role: int(roles.get(role, 0)) for role in ALL_ROLES},
                "students": {"registered": int(students_total or 0), "active": int(students_active or 0)},
                "students_by_owner_role": by_owner_role,
                "capacity": {"granted": int(capacity[0]), "allocated": int(capacity[1]), "remaining": int(capacity[2])},
                "capacity_by_month": _capacity_by_month(session),
                "recent_operations": _audit_rows(session, {"actions": DASHBOARD_ACTIONS}, limit=8)[0],
                "nama": None,
            }
            if _nama_schema(session):
                data["nama"] = _nama_activity(session)
            return data

    return _run("SELECT", work)


def _capacity_by_month(session) -> list[dict]:
    year, month = _month_columns(session, CapacityLog.created_time)
    rows = session.execute(
        select(
            year,
            month,
            func.sum(case((CapacityLog.change > 0, CapacityLog.change), else_=0)),
            func.sum(case((CapacityLog.change < 0, -CapacityLog.change), else_=0)),
        )
        .where(CapacityLog.package_name == NAMA_PACKAGE, CapacityLog.created_time >= _window_start())
        .group_by(year, month)
    ).all()
    found = {f"{int(y):04d}-{int(m):02d}": (int(g or 0), int(a or 0)) for y, m, g, a in rows}
    return [{"month": key, "granted": found.get(key, (0, 0))[0], "allocated": found.get(key, (0, 0))[1]} for key in _months()]


def _nama_activity(session) -> dict:
    assignments = dict(session.execute(select(NamaAssignment.source, func.count()).group_by(NamaAssignment.source)).all())
    attempts: dict[str, dict[str, int]] = {family: {"in_progress": 0, "completed": 0} for family in ("AG", "SCL", "PSY")}
    reports = {"ready": 0, "pending": 0, "failed": 0, "not_requested": 0}
    for package_name, state, report_status, count in session.execute(
        select(NamaPackageAttempt.package_name, NamaPackageAttempt.state, NamaPackageAttempt.report_status, func.count())
        .group_by(NamaPackageAttempt.package_name, NamaPackageAttempt.state, NamaPackageAttempt.report_status)
    ).all():
        family = _family(package_name)
        if family in attempts and state in attempts[family]:
            attempts[family][state] += int(count)
        if state == "completed":
            key = "ready" if report_status == "ready" else "failed" if report_status == "failed" else (
                "pending" if report_status in REPORT_PENDING else "not_requested"
            )
            reports[key] += int(count)
    year, month = _month_columns(session, NamaPackageAttempt.completed_at)
    completed = defaultdict(lambda: {"AG": 0, "SCL": 0, "PSY": 0})
    for y, m, package_name, count in session.execute(
        select(year, month, NamaPackageAttempt.package_name, func.count())
        .where(NamaPackageAttempt.state == "completed", NamaPackageAttempt.completed_at >= _window_start())
        .group_by(year, month, NamaPackageAttempt.package_name)
    ).all():
        completed[f"{int(y):04d}-{int(m):02d}"][_family(package_name)] += int(count)
    return {
        "students_with_nama": {
            "ordinary": int(assignments.get("ordinary", 0)),
            "legacy_migrated": int(assignments.get("legacy_migrated", 0)),
        },
        "attempts": attempts,
        # One report set per completed attempt (a set may hold several PDF files).
        "report_sets": reports,
        "completed_by_month": [{"month": key, **completed[key]} for key in _months()],
    }


# --------------------------------------------------------------------------- accounts


def list_accounts(request_data, admin_context=None, action_type="ag_admin_list_accounts") -> dict:
    data = request_data if isinstance(request_data, dict) else {}

    def work():
        page, size = _page(data)
        roles = [data["role"]] if data.get("role") in ACCOUNT_ROLES else list(ACCOUNT_ROLES)
        name = _account_name()
        conditions = [User.role.in_(roles)]
        term = str(data.get("q") or "").strip()[:100]
        if term:
            conditions.append(or_(name.contains(term), User.phone.contains(term)))
        with session_scope() as session:
            total = session.execute(_account_query(func.count()).where(*conditions)).scalar_one()
            rows = session.execute(
                _account_query(User.user_id, User.phone, User.role, User.created_time, name.label("name"))
                .where(*conditions)
                .order_by(User.user_id.desc())
                .offset((page - 1) * size)
                .limit(size)
            ).all()
            ids = [row.user_id for row in rows]
            students = _student_counts(session, ids)
            balances = _balances(session, ids)
            policies = _policies(session, ids) if _nama_schema(session) else {}
            items = [
                {
                    "user_id": row.user_id,
                    "name": (row.name or "").strip() or None,
                    "phone": row.phone,
                    "role": row.role,
                    "created_time": row.created_time,
                    "students": students.get(row.user_id, {"total": 0, "active": 0}),
                    "capacity": balances.get(row.user_id, {"granted": 0, "allocated": 0, "remaining": 0}),
                    "policy": _policy_summary(policies.get(row.user_id)),
                }
                for row in rows
            ]
        return {"items": items, "total": int(total), "page": page, "page_size": size}

    return _run("SELECT", work)


def _student_counts(session, ids: list[int]) -> dict[int, dict[str, int]]:
    if not ids:
        return {}
    rows = session.execute(
        select(
            Student.owner_user_id,
            func.count(),
            func.sum(case((Student.is_archived == true(), 0), else_=1)),
        )
        .where(Student.owner_user_id.in_(ids))
        .group_by(Student.owner_user_id)
    ).all()
    return {owner: {"total": int(total), "active": int(active or 0)} for owner, total, active in rows}


def _balances(session, ids: list[int]) -> dict[int, dict[str, int]]:
    if not ids:
        return {}
    rows = session.execute(
        select(CapacityPackage.user_id, CapacityPackage.total_allowed, CapacityPackage.used, CapacityPackage.allowed).where(
            CapacityPackage.user_id.in_(ids), CapacityPackage.package_name == NAMA_PACKAGE
        )
    ).all()
    return {
        user_id: {"granted": int(total or 0), "allocated": int(used or 0), "remaining": int(allowed or 0)}
        for user_id, total, used, allowed in rows
    }


def _policies(session, ids: list[int]) -> dict[int, NamaAccountPolicy]:
    if not ids:
        return {}
    return {
        row.owner_user_id: row
        for row in session.execute(select(NamaAccountPolicy).where(NamaAccountPolicy.owner_user_id.in_(ids))).scalars()
    }


def _policy_summary(row: NamaAccountPolicy | None) -> dict:
    view = nama.policy_view(row)
    psy = nama.psy_packages()
    allowed_psy = sum(1 for name in psy if nama.package_allowed(view, name))
    return {
        "ag": view["ag"],
        "scl": view["scl"],
        "psy_allowed": allowed_psy,
        "psy_total": len(psy),
        "psy_default": view["psy_default"],
        "is_default": row is None or (view["ag"] and view["scl"] and view["psy_default"] and not view["psy"]),
    }


def get_account(request_data, admin_context=None, action_type="ag_admin_get_account") -> dict:
    data = request_data if isinstance(request_data, dict) else {}

    def work():
        user_id = _int(data.get("user_id"), 0, 0, 2_000_000_000)
        with session_scope() as session:
            row = session.execute(
                _account_query(User.user_id, User.phone, User.role, User.created_time, _account_name().label("name")).where(
                    User.user_id == user_id
                )
            ).first()
            if row is None or row.role not in ACCOUNT_ROLES:
                # CON and other roles never own NAMA inventory.
                raise PanelError("حساب مالک ظرفیت نما (مؤسسه، مدرسه یا مشاور مستقل) یافت نشد.")
            nama_ready = _nama_schema(session)
            policy_row = _policies(session, [user_id]).get(user_id) if nama_ready else None
            consultants = 0
            if row.role in ("ins", "sch"):
                consultants = session.execute(
                    select(func.count()).select_from(Consultant).where(Consultant.owner_user_id == user_id)
                ).scalar_one()
            with_nama = 0
            if nama_ready:
                with_nama = session.execute(
                    select(func.count()).select_from(NamaAssignment).where(NamaAssignment.owner_user_id == user_id)
                ).scalar_one()
            return {
                "account": {
                    "user_id": row.user_id,
                    "name": (row.name or "").strip() or None,
                    "phone": row.phone,
                    "role": row.role,
                    "created_time": row.created_time,
                    "consultants": int(consultants),
                    "students": {**_student_counts(session, [user_id]).get(user_id, {"total": 0, "active": 0}), "with_nama": int(with_nama)},
                },
                "capacity": _balances(session, [user_id]).get(user_id, {"granted": 0, "allocated": 0, "remaining": 0}),
                "policy": nama.policy_view(policy_row) if nama_ready else None,
                "packages": package_catalog(),
                "capacity_history": capacity_history(session, user_id) if nama_ready else [],
                "purchases": _orders(session, {"user_id": user_id}, 1, 20)[0],
            }

    return _run("SELECT", work)


def capacity_history(session, user_id: int, limit: int = 100) -> list[dict]:
    """The account's NAMA ledger with the source of each line as recorded, never guessed.

    source: the NAMA request action (registration_grant, admin_charge, allocate,
    legacy_conversion), ``purchase`` when a verified purchase allocation matches the ledger line,
    else ``unrecorded``. The admin and the charge reason come from the request and the admin log.
    """
    rows = session.execute(
        select(CapacityLog, NamaRequest.action, NamaRequest.actor_kind, NamaRequest.actor_id, NamaRequest.request_key, NamaRequest.stu_user_id)
        .outerjoin(NamaRequest, NamaRequest.capacity_log_id == CapacityLog.id)
        .where(CapacityLog.user_id == user_id, CapacityLog.package_name == NAMA_PACKAGE)
        .order_by(CapacityLog.id.desc())
        .limit(limit)
    ).all()
    purchases = {
        (created, quantity): order_id
        for order_id, quantity, created in session.execute(
            select(CapacityAllocation.order_id, CapacityAllocation.quantity, CapacityAllocation.created_time).where(
                CapacityAllocation.purchaser_user_id == user_id, CapacityAllocation.product_id == NAMA_PACKAGE
            )
        ).all()
    }
    admin_ids = {actor_id for _, _, kind, actor_id, _, _ in rows if kind == "admin"}
    admins = dict(session.execute(select(Admin.id, Admin.admin_name).where(Admin.id.in_(admin_ids))).all()) if admin_ids else {}
    reasons = _charge_reasons(session, user_id)
    entries = []
    for log, action, actor_kind, actor_id, request_key, stu_user_id in rows:
        order_id = purchases.get((log.created_time, log.change)) if action is None and (log.change or 0) > 0 else None
        source = action or ("purchase" if order_id else "unrecorded")
        entries.append(
            {
                "id": log.id,
                "time": log.created_time,
                "source": source,
                "change": int(log.change or 0),
                "remaining_after": int(log.allowed or 0),
                "allocated_after": int(log.used or 0),
                "actor": admins.get(actor_id) if actor_kind == "admin" else actor_kind,
                "reason": reasons.get(request_key) if action == "admin_charge" else None,
                "reference": order_id or (f"student:{stu_user_id}" if stu_user_id else None),
            }
        )
    return entries


def _charge_reasons(session, user_id: int) -> dict[str, str]:
    reasons = {}
    for (raw,) in session.execute(
        select(AdminLog.request_data).where(AdminLog.action_type == "ag_nama_charge", AdminLog.target_user_id == user_id)
    ).all():
        details = _json(raw)
        if details.get("request_key") and details.get("reason"):
            reasons[str(details["request_key"])] = str(details["reason"])[:300]
    return reasons


# --------------------------------------------------------------------------- transactions


def list_transactions(request_data, admin_context=None, action_type="ag_admin_list_transactions") -> dict:
    data = request_data if isinstance(request_data, dict) else {}

    def work():
        page, size = _page(data)
        with session_scope() as session:
            items, total = _orders(session, data, page, size)
            states = dict(session.execute(select(PurchaseOrder.state, func.count()).group_by(PurchaseOrder.state)).all())
        return {
            "items": items,
            "total": total,
            "page": page,
            "page_size": size,
            "states": {state: int(states.get(state, 0)) for state in ORDER_STATES},
        }

    return _run("SELECT", work)


def _orders(session, filters: dict, page: int, size: int) -> tuple[list[dict], int]:
    conditions = []
    if filters.get("user_id"):
        conditions.append(PurchaseOrder.purchaser_user_id == _int(filters["user_id"], 0, 0, 2_000_000_000))
    if filters.get("state"):
        if filters["state"] not in ORDER_STATES:
            raise PanelError("وضعیت سفارش معتبر نیست.")
        conditions.append(PurchaseOrder.state == filters["state"])
    start, end = _date(filters.get("date_from")), _date(filters.get("date_to"), end=True)
    if start:
        conditions.append(PurchaseOrder.created_time >= start)
    if end:
        conditions.append(PurchaseOrder.created_time < end)
    term = str(filters.get("q") or "").strip()[:100]
    query = _account_query(PurchaseOrder, User.phone, User.role, _account_name().label("name")).join(
        PurchaseOrder, PurchaseOrder.purchaser_user_id == User.user_id
    )
    count_query = _account_query(func.count()).join(PurchaseOrder, PurchaseOrder.purchaser_user_id == User.user_id)
    if term:
        conditions.append(or_(_account_name().contains(term), User.phone.contains(term), PurchaseOrder.order_id.contains(term)))
    total = session.execute(count_query.where(*conditions)).scalar_one()
    rows = session.execute(
        query.where(*conditions).order_by(PurchaseOrder.id.desc()).offset((page - 1) * size).limit(size)
    ).all()
    order_ids = [row[0].order_id for row in rows]
    items_by_order = defaultdict(list)
    attempts = defaultdict(list)
    granted = {}
    if order_ids:
        for item in session.execute(select(PurchaseOrderItem).where(PurchaseOrderItem.order_id.in_(order_ids))).scalars():
            items_by_order[item.order_id].append(
                {
                    "product_id": item.product_id,
                    "product_name": item.product_name,
                    "quantity": item.quantity,
                    "unit_price_toman": item.unit_price_toman,
                    "line_total_toman": item.line_total_toman,
                }
            )
        for attempt in session.execute(
            select(PaymentAttempt).where(PaymentAttempt.order_id.in_(order_ids)).order_by(PaymentAttempt.attempt_number)
        ).scalars():
            attempts[attempt.order_id].append(
                {
                    "attempt_number": attempt.attempt_number,
                    "provider": attempt.provider,
                    "state": attempt.state,
                    "amount_toman": attempt.amount_toman,
                    "created_time": attempt.created_time,
                    "completed_at": attempt.completed_at,
                }
            )
        granted = dict(
            session.execute(
                select(CapacityAllocation.order_id, func.sum(CapacityAllocation.quantity))
                .where(CapacityAllocation.order_id.in_(order_ids))
                .group_by(CapacityAllocation.order_id)
            ).all()
        )
    result = []
    for order, phone, role, name in rows:
        lines = items_by_order[order.order_id]
        result.append(
            {
                "order_id": order.order_id,
                "account": {"user_id": order.purchaser_user_id, "name": (name or "").strip() or None, "phone": phone, "role": role},
                "state": order.state,
                "total_amount_toman": order.total_amount_toman,
                "quantity": sum(line["quantity"] for line in lines),
                "items": lines,
                "price_schedule_version": order.price_schedule_version,
                "created_time": order.created_time,
                "paid_at": order.paid_at,
                "canceled_at": order.canceled_at,
                "payment_attempts": attempts[order.order_id],
                # Capacity actually added by the verified payment (0 until verification).
                "capacity_granted": int(granted.get(order.order_id) or 0),
            }
        )
    return result, int(total)


# --------------------------------------------------------------------------- audit


def list_audit(request_data, admin_context=None, action_type="ag_admin_list_audit") -> dict:
    data = request_data if isinstance(request_data, dict) else {}

    def work():
        page, size = _page(data)
        with session_scope() as session:
            items, total = _audit_rows(session, data, page=page, limit=size)
            actions = [
                action
                for (action,) in session.execute(select(AdminLog.action_type).group_by(AdminLog.action_type)).all()
            ]
        return {"items": items, "total": total, "page": page, "page_size": size, "actions": sorted(actions)}

    return _run("SELECT", work)


def _audit_rows(session, filters: dict, page: int = 1, limit: int = 20) -> tuple[list[dict], int]:
    conditions = []
    if filters.get("actions"):
        conditions.append(AdminLog.action_type.in_(filters["actions"]))
    elif filters.get("action"):
        conditions.append(AdminLog.action_type == str(filters["action"])[:100])
    elif filters.get("mutations_only", True):
        conditions.append(AdminLog.action_type.in_(MUTATION_ACTIONS))
    term = str(filters.get("q") or "").strip()[:100]
    if term:
        conditions.append(
            or_(AdminLog.admin_name.contains(term), AdminLog.target_phone.contains(term), AdminLog.tracking_code.contains(term))
        )
    start, end = _date(filters.get("date_from")), _date(filters.get("date_to"), end=True)
    if start:
        conditions.append(AdminLog.created_time >= start)
    if end:
        conditions.append(AdminLog.created_time < end)
    where = and_(*conditions) if conditions else true()
    total = session.execute(select(func.count()).select_from(AdminLog).where(where)).scalar_one()
    rows = session.execute(
        select(AdminLog).where(where).order_by(AdminLog.id.desc()).offset((page - 1) * limit).limit(limit)
    ).scalars()
    items = [
        {
            "id": row.id,
            "time": row.created_time,
            "admin_id": row.admin_id,
            "admin_name": row.admin_name,
            "action": row.action_type,
            "target_user_id": row.target_user_id,
            "target_phone": row.target_phone,
            "status": row.response_status,
            "ok": str(row.response_status or "") == "200",
            "message": row.response_message,
            "tracking_code": row.tracking_code,
            "details": {key: value for key, value in _json(row.request_data).items() if key in AUDIT_DETAIL_KEYS},
        }
        for row in rows
    ]
    return items, int(total)


def _json(raw: Any) -> dict:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


# --------------------------------------------------------------------------- pricing


def _pricing_call(method_type: str, work) -> dict:
    """Pricing actions: PricingError carries an error_code the panel acts on (conflict etc.)."""
    from helper import nama_pricing

    try:
        return _ok(method_type, work())
    except nama_pricing.PricingError as exc:
        return {**business_error(method_type, exc.message), "error_code": exc.code}
    except PanelError as exc:
        return business_error(method_type, str(exc))


def get_pricing(request_data, admin_context=None, action_type="ag_admin_get_pricing") -> dict:
    """The active NAMA prices, their source, saved schedules and publication history."""
    from helper import nama_pricing

    def work():
        with session_scope() as session:
            data = nama_pricing.overview(session)
        return {
            **data,
            "checkout_open": bool(config.NAMA_ENABLED and data["configured"]),
            "nama_enabled": bool(config.NAMA_ENABLED),
            "max_tiers": config.NAMA_MAX_PRICE_TIERS,
            "max_quantity": config.NAMA_MAX_PURCHASE_QUANTITY,
            "max_unit_price": nama_pricing.MAX_UNIT_PRICE_TOMAN,
            "env": {"tiers": "AG_NAMA_PRICE_TIERS", "unit": "AG_NAMA_UNIT_PRICE_TOMAN"},
        }

    return _pricing_call("SELECT", work)


def validate_pricing(request_data, admin_context=None, action_type="ag_admin_validate_pricing") -> dict:
    """Check a proposed tier table with the server rules; changes nothing."""
    from helper import nama_pricing

    data = request_data if isinstance(request_data, dict) else {}

    def work():
        tiers, errors = nama_pricing.validate_tiers(data.get("tiers"))
        return {
            "valid": not errors,
            "errors": [
                {"tier": index + 1, "field": field, "message": message}
                for index, problems in sorted(errors.items())
                for field, message in problems.items()
            ],
            "tiers": nama_pricing.tier_ranges(tiers) if not errors else [],
        }

    return _pricing_call("SELECT", work)


def _admin_id(admin_context) -> int:
    admin_id = (admin_context or {}).get("id")
    if not admin_id:
        raise PanelError("مدیر شناسایی نشد.")
    return admin_id


def _require_pricing_schema(session) -> None:
    from helper import nama_pricing

    if not nama_pricing.tables_ready(session.get_bind()):
        raise PanelError("جدول‌های قیمت‌گذاری هنوز ایجاد نشده‌اند (مرحله 2027_03_10_create_nama_pricing).")


def save_pricing_draft(request_data, admin_context=None, action_type="ag_admin_save_pricing_draft", audit=None) -> dict:
    """Save a validated tier table as an immutable, inactive schedule."""
    from helper import nama_pricing

    data = request_data if isinstance(request_data, dict) else {}

    def work():
        admin_id = _admin_id(admin_context)
        with session_scope() as session:
            _require_pricing_schema(session)
            schedule_id = nama_pricing.save_draft(session, admin_id, data.get("tiers"), data.get("note"))
            tiers = nama_pricing.tier_ranges(nama_pricing._schedule_tiers(session, schedule_id))
            if audit is not None:
                audit.record(session)
        return {"schedule_id": schedule_id, "version": nama_pricing.schedule_version(schedule_id), "tiers": tiers}

    return _pricing_call("INSERT", work)


def activate_pricing(request_data, admin_context=None, action_type="ag_admin_activate_pricing", audit=None) -> dict:
    """Publish a saved schedule, or close checkout with ``schedule_id: null``.

    Requires ``expected_revision`` (the revision the admin reviewed) and a ``request_key``."""
    from helper import nama_pricing

    data = request_data if isinstance(request_data, dict) else {}

    def work():
        admin_id = _admin_id(admin_context)
        if "schedule_id" not in data:
            raise PanelError("پیکربندی مورد نظر مشخص نیست.")
        with session_scope() as session:
            _require_pricing_schema(session)
            result = nama_pricing.activate(
                session, admin_id, data.get("schedule_id"), data.get("expected_revision"), data.get("request_key")
            )
            if audit is not None:
                audit.record(session)
        return {**result, "checkout_open": bool(config.NAMA_ENABLED and result["active_schedule_id"] is not None)}

    return _pricing_call("UPDATE", work)
