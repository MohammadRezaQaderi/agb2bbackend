"""NAMA-04: convert legacy AG/SCL rights into restricted NAMA on the migrated copy.

Source: the authoritative legacy production database ``AGB2B`` (read only, SELECT only).
Destination: ``AGB2B_COPY`` (or the rehearsal copy), already rebuilt from a production
backup by ``helper.db.rebuild_database --final-copy`` and carrying the staged NAMA schema
(``helper/db/nama_migration.py``).

Phases (docs/nama/NAMA-04-migration.md):

* ``preflight`` (default, read only): reads both databases, builds the conversion plan,
  prints aggregate counts only and writes the private plan file (ids, no names or phones).
* ``apply``: requires the plan file of an unchanged source and destination (same plan
  hash) and a confirmed backup; one transaction writes everything or nothing.
* ``verify``: proves the result against the source and marks the run ``verified``, which
  is the readiness marker NAMA needs before it can be enabled.

Rules (owner decisions):

* Unused balance per account: AG+SCL = min(ag, scl), AG-only = ag - scl, SCL-only =
  scl - ag (total max(ag, scl)) as restricted legacy credits; no PSY, no signup grant.
* A student is entitled to P (AG or SCL) when the source shows P activated
  (``permission = 1``) or any quiz row of P. One attempt is used when quiz rows exist.
  Report-only access without activation or quiz rows is reported, not converted.
* Old product balances on the destination (AG, SCL, PSY, test purchases) are voided with
  a ledger row each; legacy credits come from the source, so test data can't leak in.
* Test payments are invalidated (open orders and attempts cancelled); the audit triggers
  forbid deleting purchase rows and are not touched.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from sqlalchemy import func, inspect, select, text, update
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

CORE = ("AG", "SCL")
ROLES = frozenset({"ins", "sch", "ocon"})
SOURCE_DATABASE = "AGB2B"
TARGET_DATABASES = frozenset({"AGB2B_COPY", "AGB2B_REHEARSAL_COPY"})
_WRITE = re.compile(
    r"\b(INSERT|UPDATE|DELETE|MERGE|EXEC|EXECUTE|ALTER|DROP|CREATE|TRUNCATE|GRANT|REVOKE|DENY|INTO|BACKUP|RESTORE|DBCC)\b",
    re.IGNORECASE,
)


class ConversionError(RuntimeError):
    """The conversion must stop; nothing was written."""


# --------------------------------------------------------------------------- source (read only)


class ReadOnlySource:
    """The legacy database, behind a guard that only lets single SELECT statements through."""

    def __init__(self, connection):
        self._connection = connection

    def rows(self, sql: str, *params) -> list[tuple]:
        statement = sql.strip().rstrip(";")
        if not re.match(r"(?is)^(SELECT|WITH)\b", statement) or ";" in statement or _WRITE.search(statement):
            raise ConversionError("the legacy source is read only")
        cursor = self._connection.cursor()
        try:
            cursor.execute(statement, params)
            return [tuple(row) for row in cursor.fetchall()]
        finally:
            cursor.close()

    def columns(self, table: str) -> set[str] | None:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
            raise ConversionError("invalid table name")
        cursor = self._connection.cursor()
        try:
            cursor.execute(f"SELECT * FROM {table} WHERE 1 = 0")
            return {column[0].lower() for column in cursor.description}
        except Exception:
            return None
        finally:
            cursor.close()


def _kind(value: Any) -> str:
    return (str(value).strip().upper() if value not in (None, "") else "") or "AG"


def _access_flags(raw: Any) -> dict[str, tuple[int, int]]:
    """stu.access JSON -> {package: (permission, limit)}, parsed like the architecture backfill."""
    try:
        data = json.loads(raw) if isinstance(raw, str) else (raw or {})
    except (TypeError, ValueError):
        return {"__invalid__": (0, 0)}
    if not isinstance(data, dict):
        return {}
    flags = {}
    for package, info in data.items():
        if isinstance(info, dict):
            permission, limit = int(bool(int(info.get("permission") or 0))), int(bool(int(info.get("limit") or 0)))
        elif isinstance(info, bool):
            permission, limit = int(info), 0
        else:
            try:
                permission, limit = int(bool(int(info or 0))), 0
            except (TypeError, ValueError):
                permission, limit = 0, 0
        flags[str(package).upper()] = (permission, limit)
    return flags


@dataclass
class SourceState:
    roles: dict[int, str]
    capacity: list[tuple[int, str, int, int]]  # user, package, allowed (remaining), used
    students: dict[int, dict[str, Any]]  # user -> owner, consultant, flags
    quiz: dict[int, dict[str, dict[int, int]]]  # user -> package -> quiz_id -> state
    purchase_rows: int
    fingerprint: str


def read_source(source: ReadOnlySource) -> SourceState:
    roles = {int(uid): str(role or "").lower() for uid, role in source.rows("SELECT user_id, role FROM users")}
    capacity = [
        (int(uid), str(name or "").upper(), int(allowed or 0), int(used or 0))
        for uid, name, allowed, used in source.rows("SELECT user_id, package_name, allowed, used FROM capacity_package")
        if uid is not None
    ]
    stu_columns = source.columns("stu") or set()
    owner = "owner_user_id" if "owner_user_id" in stu_columns else "ins_id"
    consultant = "consultant_user_id" if "consultant_user_id" in stu_columns else "con_id"
    students = {
        int(uid): {"owner": _int(own), "consultant": _int(con), "flags": _access_flags(access)}
        for uid, own, con, access in source.rows(f"SELECT user_id, {owner}, {consultant}, access FROM stu")
    }
    quiz: dict[int, dict[str, dict[int, int]]] = defaultdict(lambda: defaultdict(dict))
    table = "quiz_answer" if source.columns("quiz_answer") is not None else "quiz_attempt"
    for uid, kind, quiz_id, state in source.rows(f"SELECT user_id, quiz_kind, quiz_id, state FROM {table}"):
        if uid is not None and quiz_id is not None:
            quiz[int(uid)][_kind(kind)][int(quiz_id)] = int(state or 0)
    purchase_rows = 0
    if source.columns("purchase_order") is not None:
        purchase_rows = int(source.rows("SELECT COUNT(*) FROM purchase_order")[0][0])
    fingerprint = _sha(
        {
            "roles": sorted(roles.items()),
            "capacity": sorted(capacity),
            "students": sorted(
                (uid, item["owner"], item["consultant"], sorted(item["flags"].items()))
                for uid, item in students.items()
            ),
            "quiz": sorted(
                (uid, kind, sorted(states.items())) for uid, kinds in quiz.items() for kind, states in kinds.items()
            ),
            "purchase_rows": purchase_rows,
        }
    )
    return SourceState(roles, capacity, students, {k: dict(v) for k, v in quiz.items()}, purchase_rows, fingerprint)


def _int(value: Any) -> int | None:
    return int(value) if value not in (None, "") else None


def _sha(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- destination


def _account_map(session: Session) -> dict[int, int]:
    """Reconciled (merged) legacy accounts -> the keeper that holds their data now."""
    if not inspect(session.get_bind()).has_table("account_reconciliation_archive"):
        return {}
    pairs = session.execute(
        text(
            "SELECT DISTINCT source_user_id, keeper_user_id FROM account_reconciliation_archive "
            "WHERE keeper_user_id IS NOT NULL"
        )
    ).all()
    keepers: dict[int, set[int]] = defaultdict(set)
    for source_id, keeper_id in pairs:
        keepers[int(source_id)].add(int(keeper_id))
    return {source_id: next(iter(ids)) for source_id, ids in keepers.items() if len(ids) == 1}


@dataclass
class Plan:
    source_database: str
    target_database: str
    source_fingerprint: str
    target_fingerprint: str
    credits: dict[int, dict[str, int]] = field(default_factory=dict)  # account -> scope -> units
    rights: dict[int, dict[str, int]] = field(default_factory=dict)  # account -> AG/SCL remaining
    students: dict[int, dict[str, Any]] = field(default_factory=dict)  # stu -> owner, packages{P: used}, flags
    restore_flags: list[tuple[int, str, int, int]] = field(default_factory=list)
    clear_psy_flags: list[tuple[int, str]] = field(default_factory=list)
    voids: list[tuple[int, int]] = field(default_factory=list)  # capacity_package_id, allowed
    cancel_orders: list[str] = field(default_factory=list)
    cancel_attempts: list[int] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)
    counts: dict[str, Any] = field(default_factory=dict)

    @property
    def blocking(self) -> list[dict[str, Any]]:
        return [issue for issue in self.issues if issue["blocking"]]

    def body(self) -> dict[str, Any]:
        return {
            "source_database": self.source_database,
            "target_database": self.target_database,
            "source_fingerprint": self.source_fingerprint,
            "target_fingerprint": self.target_fingerprint,
            "credits": sorted((k, sorted(v.items())) for k, v in self.credits.items()),
            "students": sorted(
                (k, v["owner"], sorted(v["packages"].items()), sorted(v["flags"].items()))
                for k, v in self.students.items()
            ),
            "restore_flags": sorted(self.restore_flags),
            "clear_psy_flags": sorted(self.clear_psy_flags),
            "voids": sorted(self.voids),
            "cancel_orders": sorted(self.cancel_orders),
            "cancel_attempts": sorted(self.cancel_attempts),
        }

    @property
    def run_key(self) -> str:
        return _sha(self.body())

    def report(self) -> dict[str, Any]:
        """Shareable summary: aggregate counts and issue codes only, no identifiers."""
        issues = Counter((issue["code"], issue["blocking"]) for issue in self.issues)
        return {
            "source_database": self.source_database,
            "target_database": self.target_database,
            "source_fingerprint": self.source_fingerprint,
            "target_fingerprint": self.target_fingerprint,
            "plan_sha256": self.run_key,
            **self.counts,
            "issues": [
                {"code": code, "blocking": blocking, "count": count}
                for (code, blocking), count in sorted(issues.items())
            ],
            "ready_to_apply": not self.blocking,
        }

    def private(self) -> dict[str, Any]:
        return {"plan_sha256": self.run_key, "report": self.report(), "plan": self.body(), "issues": self.issues}


def _issue(plan: Plan, code: str, *, blocking: bool, **detail) -> None:
    plan.issues.append({"code": code, "blocking": blocking, **detail})


def build_plan(source: SourceState, session: Session, *, source_database: str, target_database: str) -> Plan:
    from helper.db.rebuild_database import EXPECTED_PACKAGE_GROUPS
    from helper.db.sqlalchemy.models import (
        CapacityLog,
        CapacityPackage,
        NamaAccountPolicy,  # noqa: F401  (policy rows are created lazily)
        NamaAssignment,
        NamaConversionRun,
        NamaEntitlement,
        NamaLegacyCredit,
        NamaPackageAttempt,
        PaymentAttempt,
        PaymentVerification,
        PurchaseOrder,
        QuizAttempt,
        Student,
        StudentPackageAccess,
        User,
    )
    from helper.db.sqlalchemy.models import CapacityAllocation

    dest_roles = {int(uid): str(role or "").lower() for uid, role in session.execute(select(User.user_id, User.role))}
    mapping = _account_map(session)

    def mapped(uid: int | None) -> int | None:
        if uid is None:
            return None
        if uid in dest_roles:
            return uid
        return mapping.get(uid)

    # --- accounts and unused balances -------------------------------------------------
    plan = Plan(source_database, target_database, source.fingerprint, "")
    seen = Counter((uid, name) for uid, name, _, _ in source.capacity)
    for (uid, name), count in seen.items():
        if count > 1 and (uid, name, count) not in EXPECTED_PACKAGE_GROUPS:
            _issue(plan, "duplicate_source_capacity", blocking=True, user_id=uid, package=name, rows=count)
    rights: dict[int, Counter] = defaultdict(Counter)
    for uid, name, allowed, used in source.capacity:
        if allowed < 0 or used < 0:
            _issue(plan, "negative_source_capacity", blocking=True, user_id=uid, package=name)
            continue
        if name not in CORE:
            if allowed or used:
                _issue(plan, "unexpected_source_psy_capacity", blocking=True, user_id=uid, package=name)
            continue
        if not allowed:
            continue
        target = mapped(uid)
        if target is None:
            _issue(plan, "source_account_missing_in_destination", blocking=True, user_id=uid)
            continue
        role = dest_roles.get(target)
        if role not in ROLES or source.roles.get(uid, role) not in ROLES:
            _issue(plan, "capacity_on_ineligible_role", blocking=True, user_id=uid, role=role)
            continue
        rights[target][name] += allowed
    from helper.nama import legacy_credit_composition

    for account, values in sorted(rights.items()):
        plan.rights[account] = {"AG": values["AG"], "SCL": values["SCL"]}
        composition = {
            scope: units for scope, units in legacy_credit_composition(values["AG"], values["SCL"]).items() if units
        }
        if composition:
            plan.credits[account] = composition

    # --- students ---------------------------------------------------------------------
    dest_students = {
        int(row.user_id): row
        for row in session.execute(
            select(Student.user_id, Student.owner_user_id, Student.education_level, Student.education_field)
        )
    }
    dest_quiz: dict[int, dict[str, dict[int, int]]] = defaultdict(lambda: defaultdict(dict))
    for uid, kind, quiz_id, state in session.execute(
        select(QuizAttempt.user_id, QuizAttempt.quiz_kind, QuizAttempt.quiz_id, QuizAttempt.state).where(
            QuizAttempt.quiz_kind.in_(CORE)
        )
    ):
        dest_quiz[int(uid)][kind][int(quiz_id)] = int(state or 0)
    dest_flags = {
        (int(uid), name): (int(permission or 0), int(limit or 0))
        for uid, name, permission, limit in session.execute(
            select(
                StudentPackageAccess.stu_user_id,
                StudentPackageAccess.package_name,
                StudentPackageAccess.permission,
                StudentPackageAccess.limit,
            )
        )
    }
    scopes = Counter()
    attempt_states = Counter()
    for uid, info in sorted(source.students.items()):
        flags = info["flags"]
        if "__invalid__" in flags:
            _issue(plan, "invalid_source_access_json", blocking=True, stu_id=uid)
            continue
        source_quiz = source.quiz.get(uid, {})
        if any(kind not in CORE for kind in source_quiz):
            _issue(plan, "unexpected_source_psy_assessment", blocking=True, stu_id=uid)
        packages: dict[str, int] = {}
        for name in CORE:
            permission, limit = flags.get(name, (0, 0))
            attempted = bool(source_quiz.get(name))
            if permission == 1 or attempted:
                packages[name] = 1 if attempted else 0
            elif limit == 1:
                _issue(plan, "report_only_without_activation", blocking=False, stu_id=uid, package=name)
        if any(name not in CORE and value != (0, 0) for name, value in flags.items()):
            _issue(plan, "unexpected_source_psy_access", blocking=True, stu_id=uid)
        target = mapped(uid)
        dest = dest_students.get(target) if target is not None else None
        if not packages:
            continue
        if dest is None:
            _issue(plan, "student_missing_in_destination", blocking=True, stu_id=uid)
            continue
        owner = mapped(info["owner"])
        if owner is None or dest_roles.get(owner) not in ROLES:
            _issue(plan, "student_owner_not_eligible", blocking=True, stu_id=uid)
            continue
        if dest.owner_user_id != owner:
            _issue(plan, "student_owner_differs", blocking=True, stu_id=uid)
            continue
        if (dest.education_level or "first") != "first" or dest.education_field:
            _issue(plan, "education_policy_differs", blocking=True, stu_id=uid)
        for name in packages:
            if source_quiz.get(name, {}) != dict(dest_quiz.get(target, {}).get(name, {})):
                _issue(plan, "quiz_state_differs", blocking=True, stu_id=uid, package=name)
        target_flags = {name: flags.get(name, (0, 0)) for name in CORE}
        plan.students[target] = {"owner": owner, "packages": packages, "flags": target_flags}
        scopes["+".join(sorted(packages))] += 1
        for name, used in packages.items():
            states = source_quiz.get(name, {})
            attempt_states[
                "none" if not used else "completed" if states and all(s == 2 for s in states.values()) else "unfinished"
            ] += 1
    # Flags: the source is authoritative for AG/SCL; test PSY flags on the copy are cleared.
    for uid, info in source.students.items():
        target = mapped(uid)
        if target is None or target not in dest_students or "__invalid__" in info["flags"]:
            continue
        for name in CORE:
            wanted = info["flags"].get(name, (0, 0))
            if dest_flags.get((target, name), (0, 0)) != wanted:
                plan.restore_flags.append((target, name, *wanted))
    for (uid, name), value in dest_flags.items():
        if name not in CORE and value != (0, 0):
            plan.clear_psy_flags.append((uid, name))
    source_ids = {mapped(uid) for uid in source.students}
    extra = [
        uid
        for uid in dest_students
        if uid not in source_ids and any(dest_flags.get((uid, n), (0, 0)) != (0, 0) for n in CORE)
    ]
    for uid in extra:
        _issue(plan, "destination_only_student_with_access", blocking=True, stu_id=uid)

    # --- existing NAMA state ----------------------------------------------------------
    existing = {
        "assignments": session.execute(select(func.count()).select_from(NamaAssignment)).scalar_one(),
        "entitlements": session.execute(select(func.count()).select_from(NamaEntitlement)).scalar_one(),
        "legacy_credits": session.execute(select(func.count()).select_from(NamaLegacyCredit)).scalar_one(),
        "attempts": session.execute(select(func.count()).select_from(NamaPackageAttempt)).scalar_one(),
        "ordinary_nama_rows": session.execute(
            select(func.count()).select_from(CapacityPackage).where(CapacityPackage.package_name == "NAMA")
        ).scalar_one(),
        "nama_ledger_rows": session.execute(
            select(func.count()).select_from(CapacityLog).where(CapacityLog.package_name.like("NAMA%"))
        ).scalar_one(),
    }
    run = session.execute(select(NamaConversionRun)).scalars().first()

    # --- old product balances to void -------------------------------------------------
    for package_id, allowed in session.execute(
        select(CapacityPackage.capacity_package_id, CapacityPackage.allowed).where(
            CapacityPackage.package_name != "NAMA", CapacityPackage.allowed != 0
        )
    ):
        if int(allowed) < 0:
            _issue(plan, "negative_destination_capacity", blocking=True, capacity_package_id=int(package_id))
        plan.voids.append((int(package_id), int(allowed)))

    # --- payments (all destination payments are tests; the source must have none) ------
    if source.purchase_rows:
        _issue(plan, "source_has_payments", blocking=True, rows=source.purchase_rows)
    orders = Counter(state for (state,) in session.execute(select(PurchaseOrder.state)))
    plan.cancel_orders = [
        order_id
        for (order_id,) in session.execute(
            select(PurchaseOrder.order_id).where(PurchaseOrder.state.in_(("draft", "pending")))
        )
    ]
    plan.cancel_attempts = [
        int(attempt_id)
        for (attempt_id,) in session.execute(
            select(PaymentAttempt.id).where(PaymentAttempt.state.in_(("created", "initialized")))
        )
    ]
    allocations = Counter()
    for product, quantity in session.execute(select(CapacityAllocation.product_id, CapacityAllocation.quantity)):
        allocations[product] += int(quantity)

    plan.target_fingerprint = _sha(
        {
            "students": sorted(
                (uid, row.owner_user_id, row.education_level, row.education_field) for uid, row in dest_students.items()
            ),
            "quiz": sorted(
                (uid, kind, sorted(states.items()))
                for uid, kinds in dest_quiz.items()
                for kind, states in kinds.items()
            ),
            "flags": sorted(dest_flags.items()),
            "voids": sorted(plan.voids),
            "orders": sorted(plan.cancel_orders),
            "attempts": sorted(plan.cancel_attempts),
            "existing": existing,
            "run": run.run_key if run else None,
        }
    )
    if run is None and any(existing.values()):
        _issue(plan, "nama_state_present", blocking=True, **existing)
    plan.counts = {
        "eligible_accounts_with_balance": len(plan.rights),
        "remaining_ag": sum(v["AG"] for v in plan.rights.values()),
        "remaining_scl": sum(v["SCL"] for v in plan.rights.values()),
        "restricted_credit_units": {
            scope: sum(c.get(scope, 0) for c in plan.credits.values()) for scope in ("AG+SCL", "AG", "SCL")
        },
        "restricted_credit_total": sum(sum(c.values()) for c in plan.credits.values()),
        "students_by_scope": dict(sorted(scopes.items())),
        "student_package_attempts": dict(sorted(attempt_states.items())),
        "flags_restored_from_source": len(plan.restore_flags),
        "psy_flags_cleared": len(plan.clear_psy_flags),
        "old_balances_voided": len(plan.voids),
        "old_units_voided": sum(allowed for _, allowed in plan.voids),
        "payments": {
            "orders_by_state": dict(sorted(orders.items())),
            "orders_to_cancel": len(plan.cancel_orders),
            "attempts_to_cancel": len(plan.cancel_attempts),
            "verifications": session.execute(select(func.count()).select_from(PaymentVerification)).scalar_one(),
            "allocated_units_by_product": dict(sorted(allocations.items())),
        },
        "existing_nama_state": existing,
        "already_applied": run.state if run else None,
    }
    return plan


# --------------------------------------------------------------------------- apply


def apply_plan(session: Session, plan: Plan, expected_plan_sha: str) -> str:
    """Write the conversion in the caller's transaction. Returns 'applied' or 'already_applied'."""
    from helper import nama, nama_attempts
    from helper.db.sqlalchemy.models import (
        CapacityPackage,
        NamaConversionRun,
        NamaEntitlement,
        NamaLegacyCredit,
        PaymentAttempt,
        PurchaseOrder,
        Student,
    )

    run = session.execute(select(NamaConversionRun)).scalars().first()
    if run is not None:
        if run.run_key == expected_plan_sha:
            return "already_applied"
        raise ConversionError("a different conversion was already applied to this database")
    if plan.blocking:
        raise ConversionError(f"preflight has {len(plan.blocking)} blocking issue(s)")
    if plan.run_key != expected_plan_sha:
        raise ConversionError("the source or destination changed since preflight; run preflight again")
    now = datetime.now()

    for account, composition in sorted(plan.credits.items()):
        for scope, units in sorted(composition.items()):
            row = NamaLegacyCredit(
                owner_user_id=account,
                scope=scope,
                total_allowed=units,
                allowed=units,
                used=0,
                conversion_run=plan.run_key,
            )
            session.add(row)
            session.flush()
            nama._log(
                session,
                user_id=account,
                capacity_id=None,
                package_id=None,
                package_name=f"{nama.LEGACY_LEDGER_PREFIX}{scope}",
                allowed=units,
                used=0,
                change=units,
            )

    for package_id, allowed in sorted(plan.voids):
        row = session.get(CapacityPackage, package_id)
        if row is None or int(row.allowed or 0) != allowed:
            raise ConversionError("a capacity balance changed during the conversion")
        nama._log(
            session,
            user_id=row.user_id,
            capacity_id=row.capacity_id,
            package_id=row.capacity_package_id,
            package_name=row.package_name,
            allowed=0,
            used=int(row.used or 0),
            change=-allowed,
        )
        row.allowed = 0
        row.edited_time = now
    session.flush()

    restore = {(uid, name): (permission, limit) for uid, name, permission, limit in plan.restore_flags}
    for uid, name in plan.clear_psy_flags:
        restore[(uid, name)] = (0, 0)
    for (uid, name), (permission, limit) in sorted(restore.items()):
        nama._set_flags(session, session.get(Student, uid), name, start=permission, report=limit)

    for uid, item in sorted(plan.students.items()):
        assignment = nama.create_legacy_migrated_assignment(
            session, uid, item["owner"], item["packages"], evidence=f"nama-04:{plan.run_key[:16]}"
        )
        for entitlement in session.execute(
            select(NamaEntitlement).where(NamaEntitlement.assignment_id == assignment.id)
        ).scalars():
            nama_attempts.adopt_legacy_attempt(session, entitlement)

    if plan.cancel_orders:
        session.execute(
            update(PurchaseOrder)
            .where(PurchaseOrder.order_id.in_(plan.cancel_orders), PurchaseOrder.state.in_(("draft", "pending")))
            .values(state="canceled", edited_time=now)
        )
    if plan.cancel_attempts:
        session.execute(
            update(PaymentAttempt)
            .where(PaymentAttempt.id.in_(plan.cancel_attempts), PaymentAttempt.state.in_(("created", "initialized")))
            .values(state="canceled", edited_time=now)
        )

    session.add(
        NamaConversionRun(
            run_key=plan.run_key,
            source_database=plan.source_database,
            target_database=plan.target_database,
            source_fingerprint=plan.source_fingerprint,
            state="applied",
            summary_json=json.dumps(plan.report(), sort_keys=True, ensure_ascii=False, default=str),
            applied_at=now,
        )
    )
    session.flush()
    return "applied"


# --------------------------------------------------------------------------- verify


def verify(session: Session, source: SourceState, *, mark: bool = True) -> list[dict[str, Any]]:
    """Prove the converted state against the source. Marks the run verified when clean."""
    from helper import nama_attempts
    from helper.db.sqlalchemy.models import (
        CapacityLog,
        CapacityPackage,
        NamaAssignment,
        NamaConversionRun,
        NamaEntitlement,
        NamaLegacyCredit,
        NamaPackageAttempt,
        PurchaseOrder,
        StudentPackageAccess,
    )

    problems: list[dict[str, Any]] = []

    def problem(code: str, **detail) -> None:
        problems.append({"code": code, **detail})

    run = session.execute(select(NamaConversionRun)).scalars().first()
    if run is None:
        return [{"code": "not_applied"}]
    if run.source_fingerprint != source.fingerprint:
        problem("source_changed_since_apply")
    summary = json.loads(run.summary_json)
    plan = build_plan(source, session, source_database=run.source_database, target_database=run.target_database)

    credits: dict[int, dict[str, tuple[int, int]]] = defaultdict(dict)
    for row in session.execute(select(NamaLegacyCredit)).scalars():
        credits[row.owner_user_id][row.scope] = (row.allowed, row.used)
        if row.allowed < 0 or row.used < 0 or row.total_allowed != row.allowed + row.used:
            problem("credit_counts_invalid", account=row.owner_user_id)
    for account, rights in plan.rights.items():
        held = credits.get(account, {})
        total = {scope: sum(held.get(scope, (0, 0))) for scope in ("AG+SCL", "AG", "SCL")}
        if total["AG+SCL"] + total["AG"] != rights["AG"] or total["AG+SCL"] + total["SCL"] != rights["SCL"]:
            problem("rights_not_conserved", account=account)
        if sum(total.values()) != max(rights["AG"], rights["SCL"]):
            problem("credit_total_differs", account=account)
    for account in set(credits) - set(plan.rights):
        problem("credit_without_source_rights", account=account)
    if session.execute(
        select(func.count()).select_from(CapacityPackage).where(CapacityPackage.package_name == "NAMA")
    ).scalar_one():
        problem("ordinary_nama_created")  # no signup or other grant for migrated accounts
    for (name,) in session.execute(
        select(CapacityPackage.package_name).where(CapacityPackage.package_name != "NAMA", CapacityPackage.allowed != 0)
    ):
        problem("old_product_balance_remaining", package=name)
    if session.execute(
        select(func.count()).select_from(CapacityPackage).where(CapacityPackage.allowed < 0)
    ).scalar_one():
        problem("negative_balance")

    assignments = defaultdict(list)
    for row in session.execute(select(NamaAssignment)).scalars():
        assignments[row.stu_user_id].append(row)
    entitlements = defaultdict(dict)
    for row in session.execute(select(NamaEntitlement)).scalars():
        entitlements[row.stu_user_id][row.package_name] = row
    expected = {uid: item for uid, item in json.loads(json.dumps(plan.students)).items()}
    expected = {int(uid): item for uid, item in expected.items()}
    for uid, item in expected.items():
        rows = assignments.get(uid, [])
        if len(rows) != 1 or rows[0].source != "legacy_migrated" or rows[0].owner_user_id != item["owner"]:
            problem("assignment_missing_or_wrong", stu_id=uid)
            continue
        got = {name: row.attempts_used for name, row in entitlements.get(uid, {}).items()}
        if got != item["packages"]:
            problem("entitlements_differ", stu_id=uid)
        for name, used in item["packages"].items():
            if used:
                attempt = (
                    session.execute(
                        select(NamaPackageAttempt).where(
                            NamaPackageAttempt.stu_user_id == uid, NamaPackageAttempt.package_name == name
                        )
                    )
                    .scalars()
                    .all()
                )
                states = source.quiz.get(uid, {}).get(name, {})
                quizzes = set(nama_attempts.package_quiz_ids(name))
                done = quizzes <= {qid for qid, state in states.items() if state == 2}
                if len(attempt) != 1 or attempt[0].state != ("completed" if done else "in_progress"):
                    problem("attempt_not_preserved", stu_id=uid, package=name)
        flags = dict(
            (
                (name, (int(p or 0), int(limit or 0)))
                for name, p, limit in session.execute(
                    select(
                        StudentPackageAccess.package_name, StudentPackageAccess.permission, StudentPackageAccess.limit
                    ).where(StudentPackageAccess.stu_user_id == uid)
                )
            )
        )
        for name, wanted in item["flags"].items():
            if flags.get(name, (0, 0)) != tuple(wanted):
                problem("flags_differ", stu_id=uid, package=name)
    for uid in set(assignments) - set(expected):
        problem("unexpected_assignment", stu_id=uid)
    if session.execute(
        select(func.count())
        .select_from(NamaEntitlement)
        .join(NamaAssignment, NamaAssignment.id == NamaEntitlement.assignment_id)
        .where(NamaAssignment.source == "legacy_migrated", NamaEntitlement.package_name.notin_(CORE))
    ).scalar_one():
        problem("psy_entitlement_on_migrated_student")
    if session.execute(
        select(func.count())
        .select_from(StudentPackageAccess)
        .where(
            StudentPackageAccess.package_name.notin_(CORE),
            (StudentPackageAccess.permission != 0) | (StudentPackageAccess.limit != 0),
        )
    ).scalar_one():
        problem("psy_access_remaining")
    if session.execute(
        select(func.count()).select_from(PurchaseOrder).where(PurchaseOrder.state.in_(("draft", "pending")))
    ).scalar_one():
        problem("open_test_orders_remaining")
    signup_rows = session.execute(
        select(func.count()).select_from(CapacityLog).where(CapacityLog.package_name == "NAMA")
    ).scalar_one()
    if signup_rows:
        problem("ordinary_nama_ledger_rows")
    if summary.get("restricted_credit_total") != sum(sum(v[0] + v[1] for v in c.values()) for c in credits.values()):
        problem("summary_differs")
    if not problems and mark and run.state != "verified":
        run.state = "verified"
        run.verified_at = datetime.now()
        session.flush()
    return problems


# --------------------------------------------------------------------------- operator entry point


def _connect(database: str):
    import pyodbc

    import config

    connection = config.DB_CONN_STRING.replace(f"DATABASE={config.DB_DATABASE};", f"DATABASE={database};")
    if f"DATABASE={database};" not in connection:
        raise ConversionError("could not build the connection string")
    return pyodbc.connect(connection, autocommit=False)


def check_identity(source_conn, target_conn, *, source_database: str, target_database: str, server: str) -> None:
    """Both connections must be exactly the named databases on the named server."""
    if target_database not in TARGET_DATABASES:
        raise ConversionError("the destination must be AGB2B_COPY or AGB2B_REHEARSAL_COPY")
    if target_database == source_database or target_database == SOURCE_DATABASE:
        raise ConversionError("source and destination must be different databases; AGB2B is never written")
    if os.environ.get("AG_DB_DATABASE") != target_database:
        raise ConversionError("AG_DB_DATABASE must name the destination")
    for conn, expected in ((source_conn, source_database), (target_conn, target_database)):
        name, actual_server = (
            conn.cursor().execute("SELECT DB_NAME(), CONVERT(nvarchar(128), SERVERPROPERTY('ServerName'))").fetchone()
        )
        if name != expected or actual_server.casefold() != server.casefold():
            raise ConversionError(f"connected to {name} on another server than expected")
    source_conn.rollback()


def _target_session(target_database: str) -> Session:
    from urllib.parse import quote_plus

    from sqlalchemy import create_engine

    import config

    connection = config.DB_CONN_STRING.replace(f"DATABASE={config.DB_DATABASE};", f"DATABASE={target_database};")
    engine = create_engine(f"mssql+pyodbc:///?odbc_connect={quote_plus(connection)}", future=True)
    return Session(engine.execution_options(isolation_level="SERIALIZABLE"))


def _check_schema(session: Session) -> None:
    from helper.db.nama_migration import NAMA_MIGRATIONS, REQUIRED_TABLES

    inspector = inspect(session.get_bind())
    missing = sorted(
        name for name in REQUIRED_TABLES | {"purchase_order", "quiz_attempt"} if not inspector.has_table(name)
    )
    if missing:
        raise ConversionError(f"destination schema incomplete: {missing}; run helper/db/nama_migration.py")
    applied = {name for (name,) in session.execute(text("SELECT name FROM schema_migrations"))}
    pending = [migration.name for migration in NAMA_MIGRATIONS if migration.name not in applied]
    if pending:
        raise ConversionError(f"NAMA migrations not applied: {pending}")


def main(argv: Iterable[str] | None = None, *, printer: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(description="Legacy AG/SCL -> NAMA conversion (NAMA-04).")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preflight", action="store_true", help="read only (default)")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--verify", action="store_true")
    parser.add_argument("--source-database", default=SOURCE_DATABASE)
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--expected-server", required=True)
    parser.add_argument("--plan-file", required=True, help="private plan file (outside the repository)")
    parser.add_argument("--confirm-verified-backup", action="store_true")
    args = parser.parse_args(list(argv) if argv is not None else None)

    import config

    if config.NAMA_ENABLED:
        raise ConversionError("stop the API and scheduler and keep AG_NAMA_ENABLED=0 while converting")
    if config.MELLAT_ENABLED:
        raise ConversionError("disable Mellat (AG_MELLAT_ENABLED=false) while converting")
    plan_file = Path(args.plan_file).resolve()
    if Path(__file__).resolve().parents[2] in plan_file.parents:
        raise ConversionError("keep the plan file outside the repository")

    source_conn = _connect(args.source_database)
    target_conn = _connect(args.target_database)
    try:
        check_identity(
            source_conn,
            target_conn,
            source_database=args.source_database,
            target_database=args.target_database,
            server=args.expected_server,
        )
    finally:
        target_conn.close()
    try:
        source = read_source(ReadOnlySource(source_conn))
        with _target_session(args.target_database) as session:
            _check_schema(session)
            if args.verify:
                problems = verify(session, source)
                if problems:
                    session.rollback()
                    printer(
                        json.dumps({"result": "VERIFY_FAILED", "problems": dict(Counter(p["code"] for p in problems))})
                    )
                    return 2
                session.commit()
                printer(json.dumps({"result": "NAMA_CONVERSION_VERIFIED"}))
                return 0
            plan = build_plan(
                source, session, source_database=args.source_database, target_database=args.target_database
            )
            if not args.apply:
                session.rollback()
                plan_file.parent.mkdir(parents=True, exist_ok=True)
                plan_file.write_text(
                    json.dumps(plan.private(), ensure_ascii=False, indent=1, default=str), encoding="utf-8"
                )
                printer(json.dumps(plan.report(), ensure_ascii=False, indent=1, default=str))
                return 0 if not plan.blocking else 3
            if not args.confirm_verified_backup:
                raise ConversionError("--apply needs --confirm-verified-backup (a COPY_ONLY backup of the destination)")
            expected = json.loads(plan_file.read_text(encoding="utf-8"))["plan_sha256"]
            result = apply_plan(session, plan, expected)
            if read_source(ReadOnlySource(source_conn)).fingerprint != source.fingerprint:
                session.rollback()
                raise ConversionError("the source changed during the conversion; nothing was written")
            session.commit()
            printer(json.dumps({"result": result.upper(), "plan_sha256": plan.run_key}))
            return 0
    finally:
        source_conn.rollback()
        source_conn.close()


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConversionError as exc:
        print(f"STOPPED: {exc}", file=sys.stderr)
        sys.exit(1)
