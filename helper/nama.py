"""NAMA unified product: account policy, inventory, student assignment and entitlements.

Every function here works inside a caller-provided session, so one request is one
transaction. Integrity does not rest on Python checks alone:

* inventory is changed only by conditional UPDATEs (``allowed >= 1``), so it can never go
  negative, even when two requests race;
* ``nama_assignment.stu_user_id`` is UNIQUE, so a student can consume at most one unit;
* ``nama_request (actor_kind, actor_id, request_key)`` is UNIQUE, so a replayed request is
  recognised and answered with its first result;
* ``nama_entitlement (stu_user_id, package_name)`` is UNIQUE with a CHECK on the attempts.

On SQL Server the policy and inventory rows are read with UPDLOCK/HOLDLOCK, which
serialises allocations and policy edits of one account. Lock order is always
policy row -> inventory row -> student rows.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from helper.constants import PSY_PACKAGE_NAMES
from helper.db.sqlalchemy.models import (
    NAMA_PACKAGE,
    Capacity,
    CapacityLog,
    CapacityPackage,
    Consultant,
    NamaAccountPolicy,
    NamaAssignment,
    NamaEntitlement,
    NamaRequest,
    QuizAttempt,
    Student,
    StudentPackageAccess,
    User,
)

CAPACITY_ROLES = frozenset({"ins", "sch", "ocon"})
MANAGER_RELATION = {
    "ins": "owner_user_id",
    "sch": "owner_user_id",
    "ocon": "consultant_user_id",
    "con": "consultant_user_id",
}
CORE_ATTEMPTS = {"AG": 1, "SCL": 1}
PSY_ATTEMPTS = 4
MAX_CHARGE = 100_000
REQUEST_KEY_PATTERN = re.compile(r"[A-Za-z0-9._:\-]{8,100}")

MESSAGES = {
    "disabled": "سرویس نما هنوز فعال نشده است.",
    "forbidden": "شما به این عملیات دسترسی ندارید.",
    "invalid": "اطلاعات ارسال شده معتبر نیست.",
    "key_required": "شناسه یکتای درخواست (request_key) الزامی است.",
    "key_conflict": "این شناسه درخواست قبلاً برای عملیات دیگری استفاده شده است.",
    "account_not_found": "حساب موردنظر یافت نشد یا امکان داشتن ظرفیت نما را ندارد.",
    "student_not_found": "دانش‌آموز یافت نشد.",
    "student_archived": "دانش‌آموز بایگانی شده است.",
    "already_assigned": "برای این دانش‌آموز قبلاً نما تخصیص داده شده است.",
    "insufficient": "ظرفیت نمای شما کافی نیست.",
    "nothing_permitted": "سیاست دسترسی حساب شما هیچ آزمونی را مجاز نمی‌داند.",
    "legacy_unreconciled": "این دانش‌آموز دسترسی‌های قدیمی دارد و باید ابتدا توسط پشتیبانی تطبیق داده شود.",
    "not_entitled": "این دانش‌آموز مجوز این آزمون را ندارد.",
    "quota_exhausted": "سهمیه این آزمون برای دانش‌آموز تمام شده است.",
    "single_completion": "این آزمون فقط یک بار قابل انجام است و قبلاً تکمیل شده است.",
    "restart_required": "برای شروع نوبت بعدی، مدرسه، مؤسسه یا مشاور باید آن را فعال کند.",
    "attempt_open": "دانش‌آموز یک نوبت ناتمام دارد و می‌تواند همان را ادامه دهد.",
    "restart_not_needed": "دانش‌آموز هنوز نوبتی را تکمیل نکرده است؛ نیازی به فعال‌سازی نوبت بعدی نیست.",
    "busy": "درخواست هم‌زمان دیگری در حال انجام است؛ لطفاً دوباره تلاش کنید.",
}


class NamaError(Exception):
    def __init__(self, code: str, detail: Any = None):
        super().__init__(code)
        self.code = code
        self.detail = detail

    @property
    def message(self) -> str:
        return MESSAGES.get(self.code, MESSAGES["invalid"])


@dataclass(frozen=True)
class Actor:
    kind: str  # 'admin' | 'user' | 'system'
    actor_id: int
    role: str | None = None


# --------------------------------------------------------------------------- registry


def psy_packages() -> list[str]:
    return list(PSY_PACKAGE_NAMES)


def registry_packages() -> list[str]:
    return ["AG", "SCL", *psy_packages()]


def default_attempts(package_name: str) -> int:
    return CORE_ATTEMPTS.get(package_name, PSY_ATTEMPTS)


def validate_request_key(value: Any) -> str:
    key = str(value or "").strip()
    if not key:
        raise NamaError("key_required")
    if not REQUEST_KEY_PATTERN.fullmatch(key):
        raise NamaError("invalid", "request_key must be 8-100 characters of A-Z a-z 0-9 . _ : -")
    return key


def _locked(statement, model):
    return statement.with_hint(model, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql").execution_options(
        populate_existing=True
    )


# --------------------------------------------------------------------------- policy


def policy_view(row: NamaAccountPolicy | None) -> dict[str, Any]:
    rules = {}
    if row is not None:
        try:
            rules = {str(k): bool(v) for k, v in json.loads(row.psy_rules_json or "{}").items()}
        except (TypeError, ValueError):
            rules = {}
    return {
        "ag": True if row is None else bool(row.ag_allowed),
        "scl": True if row is None else bool(row.scl_allowed),
        "psy_default": True if row is None else bool(row.psy_default_allowed),
        "psy": {name: rules[name] for name in sorted(rules)},
        "version": 0 if row is None else int(row.version),
    }


def package_allowed(policy: Mapping[str, Any], package_name: str) -> bool:
    if package_name == "AG":
        return bool(policy["ag"])
    if package_name == "SCL":
        return bool(policy["scl"])
    return bool(policy["psy"].get(package_name, policy["psy_default"]))


def effective_scope(policy: Mapping[str, Any]) -> dict[str, int]:
    """Attempts each registered package gets under a policy (0 = prohibited)."""
    return {name: (default_attempts(name) if package_allowed(policy, name) else 0) for name in registry_packages()}


def eligible_account(session: Session, user_id: int) -> dict | None:
    row = session.execute(select(User.user_id, User.role).where(User.user_id == user_id)).mappings().first()
    if not row or row["role"] not in CAPACITY_ROLES:
        return None
    return dict(row)


def account_by_phone(session: Session, phone: str) -> dict:
    rows = session.execute(select(User.user_id, User.role).where(User.phone == str(phone))).mappings().all()
    eligible = [dict(row) for row in rows if row["role"] in CAPACITY_ROLES]
    if len(eligible) != 1:
        raise NamaError("account_not_found")
    return eligible[0]


def lock_policy(session: Session, owner_user_id: int) -> NamaAccountPolicy:
    """Return the account's policy row under an update lock, creating the default row if missing."""
    statement = _locked(select(NamaAccountPolicy).where(NamaAccountPolicy.owner_user_id == owner_user_id), NamaAccountPolicy)
    row = session.execute(statement).scalars().first()
    if row is None:
        row = NamaAccountPolicy(
            owner_user_id=owner_user_id,
            ag_allowed=True,
            scl_allowed=True,
            psy_default_allowed=True,
            psy_rules_json="{}",
            version=1,
        )
        session.add(row)
        session.flush()
    return row


def get_policy(session: Session, owner_user_id: int) -> dict[str, Any]:
    row = session.get(NamaAccountPolicy, owner_user_id)
    return policy_view(row)


def set_policy(session: Session, owner_user_id: int, changes: Mapping[str, Any]) -> dict[str, Any]:
    """Apply an admin policy change. Inventory and existing assignments are never touched."""
    if eligible_account(session, owner_user_id) is None:
        raise NamaError("account_not_found")
    known = set(psy_packages())
    updates: dict[str, bool] = {}
    for field in ("ag", "scl", "psy_default"):
        if field in changes and changes[field] is not None:
            updates[field] = _flag(changes[field])
    psy_changes = changes.get("psy") or {}
    if not isinstance(psy_changes, Mapping):
        raise NamaError("invalid", "psy must be an object of package -> 0|1")
    unknown = sorted(str(name) for name in psy_changes if str(name) not in known)
    if unknown:
        raise NamaError("invalid", {"unknown_packages": unknown})
    if not updates and not psy_changes:
        raise NamaError("invalid", "no policy change given")

    row = lock_policy(session, owner_user_id)
    old = policy_view(row)
    if "ag" in updates:
        row.ag_allowed = updates["ag"]
    if "scl" in updates:
        row.scl_allowed = updates["scl"]
    if "psy_default" in updates:
        row.psy_default_allowed = updates["psy_default"]
    rules = dict(old["psy"])
    for name, value in psy_changes.items():
        rules[str(name)] = _flag(value)
    row.psy_rules_json = json.dumps(rules, sort_keys=True)
    row.version = int(row.version or 1) + 1
    session.flush()
    return {"old": old, "new": policy_view(row)}


def _flag(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value in (0, 1, "0", "1"):
        return str(value) == "1"
    raise NamaError("invalid", "permission values must be 0 or 1")


# --------------------------------------------------------------------------- inventory


def _capacity_parent(session: Session, user_id: int) -> Capacity:
    parent = session.execute(
        select(Capacity).where(Capacity.user_id == user_id).order_by(Capacity.capacity_id).limit(1)
    ).scalars().first()
    if parent is None:
        parent = Capacity(user_id=user_id)
        session.add(parent)
        session.flush()
    return parent


def nama_row(session: Session, owner_user_id: int, *, create: bool, lock: bool = True) -> CapacityPackage | None:
    statement = select(CapacityPackage).where(
        CapacityPackage.user_id == owner_user_id,
        CapacityPackage.package_name == NAMA_PACKAGE,
    )
    row = session.execute(_locked(statement, CapacityPackage) if lock else statement).scalars().first()
    if row is None and create:
        parent = _capacity_parent(session, owner_user_id)
        row = CapacityPackage(
            capacity_id=parent.capacity_id,
            user_id=owner_user_id,
            package_name=NAMA_PACKAGE,
            total_allowed=0,
            allowed=0,
            used=0,
        )
        session.add(row)
        session.flush()
    return row


def _log(session: Session, *, user_id: int, capacity_id, package_id, package_name: str, allowed: int, used: int, change: int) -> CapacityLog:
    entry = CapacityLog(
        user_id=user_id,
        capacity_id=capacity_id,
        capacity_package_id=package_id,
        package_name=package_name,
        allowed=allowed,
        used=used,
        change=change,
    )
    session.add(entry)
    session.flush()
    return entry


def _refresh(session: Session, row) -> None:
    session.flush()
    session.refresh(row)


def credit(session: Session, owner_user_id: int, count: int) -> tuple[CapacityPackage, CapacityLog]:
    """Add ordinary NAMA units (registration grant, admin charge, future purchase)."""
    row = nama_row(session, owner_user_id, create=True)
    session.execute(
        update(CapacityPackage)
        .where(CapacityPackage.capacity_package_id == row.capacity_package_id)
        .values(
            allowed=func.coalesce(CapacityPackage.allowed, 0) + count,
            total_allowed=func.coalesce(CapacityPackage.total_allowed, 0) + count,
        )
    )
    _refresh(session, row)
    entry = _log(
        session,
        user_id=owner_user_id,
        capacity_id=row.capacity_id,
        package_id=row.capacity_package_id,
        package_name=NAMA_PACKAGE,
        allowed=row.allowed,
        used=row.used or 0,
        change=count,
    )
    return row, entry


def _debit_ordinary(session: Session, owner_user_id: int) -> CapacityLog:
    row = nama_row(session, owner_user_id, create=False)
    if row is None:
        raise NamaError("insufficient")
    result = session.execute(
        update(CapacityPackage)
        .where(CapacityPackage.capacity_package_id == row.capacity_package_id, CapacityPackage.allowed >= 1)
        .values(allowed=CapacityPackage.allowed - 1, used=func.coalesce(CapacityPackage.used, 0) + 1)
    )
    if result.rowcount != 1:
        raise NamaError("insufficient")
    _refresh(session, row)
    return _log(
        session,
        user_id=owner_user_id,
        capacity_id=row.capacity_id,
        package_id=row.capacity_package_id,
        package_name=NAMA_PACKAGE,
        allowed=row.allowed,
        used=row.used,
        change=-1,
    )


def grant_registration(session: Session, user_id: int) -> bool:
    """One ordinary NAMA unit for a newly registered ins/sch/ocon account, exactly once."""
    if eligible_account(session, user_id) is None:
        return False
    existing = session.execute(
        select(NamaRequest.id).where(
            NamaRequest.actor_kind == "system",
            NamaRequest.actor_id == user_id,
            NamaRequest.request_key == "registration-grant",
        )
    ).first()
    if existing:
        return False
    request = NamaRequest(
        actor_kind="system",
        actor_id=user_id,
        request_key="registration-grant",
        action="registration_grant",
        target=f"account:{user_id}",
        owner_user_id=user_id,
    )
    session.add(request)
    session.flush()  # the unique key makes a concurrent second grant fail here
    lock_policy(session, user_id)
    row, entry = credit(session, user_id, 1)
    request.capacity_log_id = entry.id
    request.result_json = json.dumps({"granted": 1, "allowed": row.allowed})
    session.flush()
    return True


def legacy_nama_units(remaining_ag: int, remaining_scl: int) -> int:
    """Unused legacy AG/SCL capacity becomes ordinary NAMA: max(remaining AG, remaining SCL)."""
    return max(int(remaining_ag or 0), int(remaining_scl or 0), 0)


# --------------------------------------------------------------------------- idempotency


def find_request(session: Session, actor: Actor, key: str) -> NamaRequest | None:
    return session.execute(
        select(NamaRequest).where(
            NamaRequest.actor_kind == actor.kind,
            NamaRequest.actor_id == actor.actor_id,
            NamaRequest.request_key == key,
        )
    ).scalars().first()


def replay(request: NamaRequest, action: str, target: str) -> dict[str, Any]:
    if request.action != action or request.target != target:
        raise NamaError("key_conflict")
    result = json.loads(request.result_json or "{}")
    return {**result, "replayed": True}


def open_request(session: Session, actor: Actor, key: str, action: str, target: str) -> NamaRequest:
    request = NamaRequest(actor_kind=actor.kind, actor_id=actor.actor_id, request_key=key, action=action, target=target)
    session.add(request)
    session.flush()
    return request


def close_request(session: Session, request: NamaRequest, result: Mapping[str, Any]) -> dict[str, Any]:
    request.result_json = json.dumps(result, ensure_ascii=False, default=str)
    session.flush()
    return dict(result)


# --------------------------------------------------------------------------- charge and allocation


def charge(session: Session, request: NamaRequest, owner_user_id: int, count: Any) -> dict[str, Any]:
    if isinstance(count, bool) or not isinstance(count, int) and not str(count).isdigit():
        raise NamaError("invalid", "count must be a positive integer")
    count = int(count)
    if count <= 0 or count > MAX_CHARGE:
        raise NamaError("invalid", f"count must be between 1 and {MAX_CHARGE}")
    if eligible_account(session, owner_user_id) is None:
        raise NamaError("account_not_found")
    row, entry = credit(session, owner_user_id, count)
    request.owner_user_id = owner_user_id
    request.capacity_log_id = entry.id
    return close_request(
        session,
        request,
        {"charged": count, "balance": {"allowed": row.allowed, "used": row.used or 0, "total_allowed": row.total_allowed}},
    )


def _student(session: Session, stu_user_id: Any) -> Student:
    try:
        stu_user_id = int(stu_user_id)
    except (TypeError, ValueError):
        raise NamaError("invalid", "stu_id must be an integer") from None
    student = session.get(Student, stu_user_id)
    if student is None:
        raise NamaError("student_not_found")
    return student


def _lock_student_row(session: Session, stu_user_id: int) -> Student:
    from helper.student_lifecycle import lock_row

    if not lock_row(session, stu_user_id):
        raise NamaError("student_not_found")
    return session.execute(
        select(Student).where(Student.user_id == stu_user_id).execution_options(populate_existing=True)
    ).scalar_one()


def authorize_manager(session: Session, actor: Actor, stu_user_id: Any) -> Student:
    """Load a student the acting account may manage, using stored relations only."""
    relation = MANAGER_RELATION.get(actor.role or "")
    if actor.kind != "user" or relation is None:
        raise NamaError("forbidden")
    student = _student(session, stu_user_id)
    if getattr(student, relation) != actor.actor_id:
        # Same answer as for an unknown student, so other tenants' ids are not disclosed.
        raise NamaError("student_not_found")
    return student


def has_legacy_entitlement(session: Session, stu_user_id: int) -> bool:
    granted = session.execute(
        select(StudentPackageAccess.id).where(
            StudentPackageAccess.stu_user_id == stu_user_id, StudentPackageAccess.permission == 1
        ).limit(1)
    ).first()
    attempted = session.execute(select(QuizAttempt.id).where(QuizAttempt.user_id == stu_user_id).limit(1)).first()
    return bool(granted or attempted)


def allocate(
    session: Session,
    request: NamaRequest,
    actor: Actor,
    stu_user_id: Any,
) -> dict[str, Any]:
    if actor.kind != "user" or actor.role not in CAPACITY_ROLES:
        raise NamaError("forbidden")
    owner_user_id = actor.actor_id
    policy = policy_view(lock_policy(session, owner_user_id))
    student = authorize_manager(session, actor, stu_user_id)
    # Same row lock as profile edits (helper.student_lifecycle): an edit and an allocation of
    # one student serialise, so a profile can never change after its NAMA is issued.
    student = _lock_student_row(session, student.user_id)
    if student.is_archived:
        raise NamaError("student_archived")
    if session.execute(select(NamaAssignment.id).where(NamaAssignment.stu_user_id == student.user_id)).first():
        raise NamaError("already_assigned")
    if has_legacy_entitlement(session, student.user_id):
        raise NamaError("legacy_unreconciled")

    # One unified balance: the current policy at this moment decides the student's packages,
    # whatever purchase or charge the unit came from.
    source = "ordinary"
    packages = effective_scope(policy)
    future = PSY_ATTEMPTS if policy["psy_default"] else 0
    if not any(packages.values()):
        raise NamaError("nothing_permitted")  # nothing consumed
    entry = _debit_ordinary(session, owner_user_id)

    snapshot = {
        "source": source,
        "policy_version": policy["version"],
        "policy": policy,
        "packages": packages,
        "registry": psy_packages(),
        "future_psy_attempts": future,
    }
    assignment = NamaAssignment(
        stu_user_id=student.user_id,
        owner_user_id=owner_user_id,
        source=source,
        request_id=request.id,
        snapshot_json=json.dumps(snapshot, sort_keys=True),
        future_psy_attempts=future,
        created_by=actor.actor_id,
    )
    session.add(assignment)
    session.flush()  # UNIQUE(stu_user_id) stops a concurrent second allocation here
    granted = {name: attempts for name, attempts in packages.items() if attempts > 0}
    for name, attempts in granted.items():
        session.add(
            NamaEntitlement(
                assignment_id=assignment.id,
                stu_user_id=student.user_id,
                package_name=name,
                attempts_allowed=attempts,
                attempts_used=0,
                origin="allocation",
            )
        )
        _set_flags(session, student, name, start=0, report=0)
    session.flush()
    request.owner_user_id = owner_user_id
    request.stu_user_id = student.user_id
    request.capacity_log_id = entry.id
    return close_request(
        session,
        request,
        {"assignment_id": assignment.id, "stu_id": student.user_id, "source": source, "packages": granted},
    )


def create_legacy_migrated_assignment(
    session: Session,
    stu_user_id: int,
    owner_user_id: int,
    used_attempts: Mapping[str, int],
    *,
    evidence: str,
) -> NamaAssignment:
    """Represent an existing AG/SCL student as restricted NAMA (NAMA-04 migration).

    No inventory is debited and no ledger row is written; existing access flags, answers,
    scores and reports are left exactly as they are.
    """
    names = sorted(used_attempts)
    if not names or any(name not in CORE_ATTEMPTS for name in names):
        raise NamaError("invalid", "legacy migration covers AG and SCL only")
    packages = {name: (1 if name in used_attempts else 0) for name in registry_packages()}
    assignment = NamaAssignment(
        stu_user_id=stu_user_id,
        owner_user_id=owner_user_id,
        source="legacy_migrated",
        snapshot_json=json.dumps(
            {"source": "legacy_migrated", "packages": packages, "registry": psy_packages(), "future_psy_attempts": 0, "evidence": evidence},
            sort_keys=True,
        ),
        future_psy_attempts=0,
    )
    session.add(assignment)
    session.flush()
    for name in names:
        used = min(max(int(used_attempts[name] or 0), 0), 1)
        session.add(
            NamaEntitlement(
                assignment_id=assignment.id,
                stu_user_id=stu_user_id,
                package_name=name,
                attempts_allowed=1,
                attempts_used=used,
                origin="legacy_migrated",
            )
        )
    session.flush()
    return assignment


# --------------------------------------------------------------------------- permissions and quotas


def _set_flags(session: Session, student: Student, package_name: str, *, start: int | None, report: int | None) -> dict[str, int]:
    row = session.execute(
        select(StudentPackageAccess).where(
            StudentPackageAccess.stu_user_id == student.user_id,
            StudentPackageAccess.package_name == package_name,
        )
    ).scalars().first()
    if row is None:
        row = StudentPackageAccess(
            stu_user_id=student.user_id,
            owner_user_id=student.owner_user_id,
            consultant_user_id=student.consultant_user_id,
            package_name=package_name,
            permission=0,
            limit=0,
        )
        session.add(row)
    if start is not None:
        row.permission = start
    if report is not None:
        row.limit = report
    flags = {"start": int(row.permission or 0), "report": int(row.limit or 0)}
    _sync_access_json(student, package_name, flags)
    session.flush()
    return flags


def _sync_access_json(student: Student, package_name: str, flags: Mapping[str, int]) -> None:
    try:
        access = json.loads(student.access or "{}")
        if not isinstance(access, dict):
            access = {}
    except (TypeError, ValueError):
        access = {}
    access[package_name] = {"permission": flags["start"], "limit": flags["report"]}
    student.access = json.dumps(access, ensure_ascii=False)


def set_permissions(session: Session, actor: Actor, stu_user_id: Any, updates: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Toggle start/report flags inside the student's entitlement. Never touches inventory.

    ``restart`` is a separate permission: it opens exactly one next attempt after a completed one.
    Turning ``start`` off and on never does that.
    """
    student = authorize_manager(session, actor, stu_user_id)
    updates = list(updates or [])
    if any(isinstance(item, Mapping) and item.get("restart") is not None for item in updates):
        _require_same_owner(session, actor, student)
    if not updates:
        raise NamaError("invalid", "updates is required")
    entitlements = _entitlements(session, student.user_id)
    planned = []
    for item in updates:
        if not isinstance(item, Mapping):
            raise NamaError("invalid")
        package_name = str(item.get("package") or item.get("kind") or "").strip().upper()
        entitlement = entitlements.get(package_name)
        if entitlement is None or entitlement.attempts_allowed <= 0:
            raise NamaError("not_entitled", {"package": package_name})
        start = None if item.get("start") is None else int(_flag(item["start"]))
        report = None if item.get("report") is None else int(_flag(item["report"]))
        restart = None if item.get("restart") is None else int(_flag(item["restart"]))
        if start is None and report is None and restart is None:
            raise NamaError("invalid", "start, report or restart is required")
        planned.append((package_name, start, report, restart))
    result = {}
    for name, start, report, restart in planned:
        if restart is not None:
            _set_restart(session, actor, student, name, enable=bool(restart))
            if restart and start is None:
                start = 1  # an enabled next attempt must also be startable
        result[name] = _set_flags(session, student, name, start=start, report=report)
    return {"stu_id": student.user_id, "packages": result}


def _require_same_owner(session: Session, actor: Actor, student: Student) -> None:
    """A school's or institute's counselor acts for that account only, as in ``games.access``.

    The student edit form does not check it, so a wrong assignment must not open another school's student.
    """
    if actor.role != "con":
        return
    owner = session.scalar(select(Consultant.owner_user_id).where(Consultant.user_id == actor.actor_id))
    if owner is None or owner != student.owner_user_id:
        raise NamaError("student_not_found")


def _set_restart(session: Session, actor: Actor, student: Student, package_name: str, *, enable: bool) -> None:
    from helper import nama_attempts
    from helper.student_lifecycle import audit

    # The same row lock as starting an attempt, so enabling and starting run one after the other.
    entitlement = nama_attempts._locked_entitlement(session, student.user_id, package_name)
    nama_attempts.adopt_legacy_attempt(session, entitlement)
    attempts = nama_attempts.attempts_of(session, student.user_id, package_name)
    done = nama_attempts.last_completed_no(attempts)
    if enable:
        if student.is_archived:
            raise NamaError("student_archived")
        state = nama_attempts.start_state(entitlement, attempts)
        if state == "in_progress":
            raise NamaError("attempt_open", {"package": package_name})
        if state in ("single_completion", "quota_exhausted"):
            raise NamaError(state, {"package": package_name})
        if done is None:
            raise NamaError("restart_not_needed", {"package": package_name})
    value = done if enable else None
    if entitlement.restart_after_attempt == value:
        return
    entitlement.restart_after_attempt = value
    audit(
        session,
        actor_user_id=actor.actor_id,
        action="nama_next_attempt",
        stu_user_id=student.user_id,
        detail={"package": package_name, "enabled": enable, "after_attempt": done},
    )
    session.flush()


def _entitlements(session: Session, stu_user_id: int) -> dict[str, NamaEntitlement]:
    rows = session.execute(select(NamaEntitlement).where(NamaEntitlement.stu_user_id == stu_user_id)).scalars().all()
    return {row.package_name: row for row in rows}


def reserve_attempt(session: Session, stu_user_id: int, package_name: str) -> int:
    """Consume one attempt of a package and return its number (start of a new attempt, NAMA-03)."""
    result = session.execute(
        update(NamaEntitlement)
        .where(
            NamaEntitlement.stu_user_id == stu_user_id,
            NamaEntitlement.package_name == package_name,
            NamaEntitlement.attempts_used < NamaEntitlement.attempts_allowed,
        )
        .values(attempts_used=NamaEntitlement.attempts_used + 1)
    )
    if result.rowcount != 1:
        exists = _entitlements(session, stu_user_id).get(package_name)
        raise NamaError("quota_exhausted" if exists else "not_entitled")
    row = _entitlements(session, stu_user_id)[package_name]
    session.refresh(row)
    return int(row.attempts_used)


# --------------------------------------------------------------------------- reads


def student_view(session: Session, stu_user_id: int) -> dict[str, Any]:
    assignment = session.execute(
        select(NamaAssignment).where(NamaAssignment.stu_user_id == stu_user_id)
    ).scalars().first()
    flags = {
        row.package_name: {"start": int(row.permission or 0), "report": int(row.limit or 0)}
        for row in session.execute(
            select(StudentPackageAccess).where(StudentPackageAccess.stu_user_id == stu_user_id)
        ).scalars()
    }
    from helper import nama_attempts

    attempts: dict[str, list] = {}
    for attempt in nama_attempts.attempts_of(session, stu_user_id):
        attempts.setdefault(attempt.package_name, []).append(attempt)
    packages = []
    for name, row in sorted(_entitlements(session, stu_user_id).items()):
        flag = flags.get(name, {"start": 0, "report": 0})
        state = nama_attempts.start_state(row, attempts.get(name, []))
        remaining = nama_attempts.usable_attempts(row)
        packages.append(
            {
                "package": name,
                "attempts_allowed": row.attempts_allowed,
                "attempts_used": row.attempts_used,
                "attempts_remaining": remaining,
                "start": flag["start"],
                "report": flag["report"],
                "start_state": state,
                "can_start": int(flag["start"] == 1 and state == "available"),
            }
        )
    return {
        "stu_id": stu_user_id,
        "assignment": None
        if assignment is None
        else {
            "id": assignment.id,
            "source": assignment.source,
            "created_time": assignment.created_time,
            "future_psy_attempts": assignment.future_psy_attempts,
        },
        "packages": packages,
    }


def entitled_packages(session: Session, stu_user_id: int) -> set[str]:
    rows = session.execute(
        select(NamaEntitlement.package_name).where(
            NamaEntitlement.stu_user_id == stu_user_id, NamaEntitlement.attempts_allowed > 0
        )
    ).scalars()
    return set(rows)


def balance_view(session: Session, owner_user_id: int) -> dict[str, Any]:
    """The account's single NAMA inventory plus its current policy (kept separate).

    granted   = every unit ever added (registration grant, admin charge, purchase, conversion)
    allocated = units consumed by allocations to students
    remaining = units available for the next allocation, under whatever the policy is then
    Students migrated with historical access hold assignments without any debit; they are not
    counted as allocated.
    """
    row = nama_row(session, owner_user_id, create=False, lock=False)
    return {
        "granted": int(row.total_allowed or 0) if row else 0,
        "allocated": int(row.used or 0) if row else 0,
        "remaining": int(row.allowed or 0) if row else 0,
        "policy": get_policy(session, owner_user_id),
    }


def history(session: Session, owner_user_id: int, *, before_id: Any = None, limit: Any = 50) -> list[dict[str, Any]]:
    try:
        limit = min(max(int(limit or 50), 1), 200)
        before_id = int(before_id) if before_id not in (None, "") else None
    except (TypeError, ValueError):
        raise NamaError("invalid", "limit and before_id must be integers") from None
    statement = (
        select(CapacityLog, NamaRequest.action, NamaRequest.stu_user_id, NamaRequest.actor_kind)
        .outerjoin(NamaRequest, NamaRequest.capacity_log_id == CapacityLog.id)
        .where(
            CapacityLog.user_id == owner_user_id,
            CapacityLog.package_name == NAMA_PACKAGE,
        )
        .order_by(CapacityLog.id.desc())
        .limit(limit)
    )
    if before_id is not None:
        statement = statement.where(CapacityLog.id < before_id)
    entries = []
    for log, action, stu_user_id, actor_kind in session.execute(statement):
        entries.append(
            {
                "id": log.id,
                "time": log.created_time,
                "action": action or "adjustment",
                "actor": actor_kind,
                "change": log.change,
                "allowed_after": log.allowed,
                "used_after": log.used,
                "stu_id": stu_user_id,
            }
        )
    return entries


def ledger_totals(session: Session, owner_user_id: int) -> dict[str, int]:
    """Reconciliation of the ordinary pool: allowed = Σchange, total = Σ(+), used = −Σ(−)."""
    changes = [
        int(value or 0)
        for value in session.execute(
            select(CapacityLog.change).where(
                CapacityLog.user_id == owner_user_id, CapacityLog.package_name == NAMA_PACKAGE
            )
        ).scalars()
    ]
    return {
        "allowed": sum(changes),
        "total_allowed": sum(change for change in changes if change > 0),
        "used": -sum(change for change in changes if change < 0),
    }


# --------------------------------------------------------------------------- future packages


def sync_future_packages(session: Session, *, apply: bool, limit: int = 500, after_id: int = 0) -> dict[str, Any]:
    """Give genuinely new PSY packages to ordinary assignments whose snapshot allows future packages.

    Idempotent: existing entitlement rows (granted, used or restricted) are never modified,
    and UNIQUE(stu_user_id, package_name) prevents duplicates. Runs in explicit batches.
    """
    registry = psy_packages()
    assignments = session.execute(
        select(NamaAssignment)
        .where(
            NamaAssignment.source == "ordinary",
            NamaAssignment.future_psy_attempts > 0,
            NamaAssignment.id > after_id,
        )
        .order_by(NamaAssignment.id)
        .limit(limit)
    ).scalars().all()
    planned = []
    for assignment in assignments:
        snapshot = json.loads(assignment.snapshot_json or "{}")
        known = set(snapshot.get("registry") or [])
        existing = set(_entitlements(session, assignment.stu_user_id))
        for name in registry:
            if name not in known and name not in existing:
                planned.append((assignment, name))
    if apply:
        for assignment, name in planned:
            session.add(
                NamaEntitlement(
                    assignment_id=assignment.id,
                    stu_user_id=assignment.stu_user_id,
                    package_name=name,
                    attempts_allowed=assignment.future_psy_attempts,
                    attempts_used=0,
                    origin="future_sync",
                )
            )
            student = session.get(Student, assignment.stu_user_id)
            has_flags = session.execute(
                select(StudentPackageAccess.id).where(
                    StudentPackageAccess.stu_user_id == assignment.stu_user_id,
                    StudentPackageAccess.package_name == name,
                )
            ).first()
            if student is not None and not has_flags:
                _set_flags(session, student, name, start=0, report=0)
        session.flush()
    return {
        "checked": len(assignments),
        "granted": [{"assignment_id": a.id, "stu_id": a.stu_user_id, "package": n} for a, n in planned],
        "next_after_id": assignments[-1].id if len(assignments) == limit else None,
        "applied": apply,
    }


def report_access(session: Session, stu_user_id: int, access: Mapping[str, Any]) -> dict[str, Any]:
    """Access map for report catalogs: an entitled package counts as accessible even when the
    student's start flag is off, so turning start off never hides reports. Report-view
    (``limit``) is kept as stored."""
    result = {name: (dict(value) if isinstance(value, Mapping) else value) for name, value in access.items()}
    for name in entitled_packages(session, stu_user_id):
        current = result.get(name)
        current = dict(current) if isinstance(current, Mapping) else {"permission": 0, "limit": 0}
        current["permission"] = 1
        result[name] = current
    return result
