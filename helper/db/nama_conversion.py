"""NAMA-04: convert legacy AG/SCL rights into NAMA on the migrated copy.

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

* Unused balance per account: max(remaining AG, remaining SCL) units added to the one
  unified NAMA balance (owner decision, NAMA-05B revision); no PSY, no signup grant.
* A student is entitled to P (AG or SCL) when the source shows P activated
  (``permission = 1``) or any quiz row of P. One attempt is used when quiz rows exist.
  Report-only access without activation or quiz rows is reported, not converted.
* Old product balances on the destination (AG, SCL, PSY, test purchases) are voided with
  a ledger row each; converted NAMA comes from the source, so test data can't leak in.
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
# A read-only database restored from the same verified backup as the destination. It holds
# the legacy state exactly as it was copied, so the conversion is compared against the
# copied data instead of a production database that kept taking writes after the backup.
SOURCE_SNAPSHOT_DATABASE = "AGB2B_SOURCE_SNAPSHOT"
SOURCE_DATABASES = frozenset({SOURCE_DATABASE, SOURCE_SNAPSHOT_DATABASE})
_RESTORED_FROM_SQL = """
SELECT TOP (1) CONVERT(nvarchar(64), bs.backup_set_uuid), bs.database_name
FROM msdb.dbo.restorehistory rh
JOIN msdb.dbo.backupset bs ON bs.backup_set_id = rh.backup_set_id
WHERE rh.destination_database_name = DB_NAME()
ORDER BY rh.restore_history_id DESC
"""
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
        self.dialect = "sqlite" if type(connection).__module__.startswith("sqlite3") else "mssql"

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
    # Legacy quiz rows without answers. helper/db/migrate_quiz_answers.py never migrates
    # them (its reviewed "skipped" count), so they are neither attempts nor evidence.
    empty_quiz: set[tuple[int, str, int]] = field(default_factory=set)


# Short answer payloads are parsed exactly like the quiz migration; anything longer than
# this holds at least one answer in practice and is not fetched (5 million answers).
_SHORT_ANSWERS = 128


def _legacy_role(value: Any) -> str:
    """Legacy role names as the rebuild normalizes them (wCon is the legacy name of ocon)."""
    role = str(value or "").strip().lower()
    return "ocon" if role == "wcon" else role


def _quiz_rows(source: ReadOnlySource, table: str) -> list[tuple]:
    columns = source.columns(table) or set()
    if "answers" not in columns:
        return [(*row, None, False) for row in source.rows(f"SELECT user_id, quiz_kind, quiz_id, state FROM {table}")]
    if source.dialect == "sqlite":
        length, short = "LENGTH(answers)", "answers"
        limit = _SHORT_ANSWERS
    else:  # DATALENGTH works for NTEXT/TEXT and NVARCHAR; bytes are 2 per character
        length, short = "DATALENGTH(answers)", "CAST(answers AS nvarchar(max))"
        limit = _SHORT_ANSWERS * 2
    rows = source.rows(
        f"SELECT user_id, quiz_kind, quiz_id, state, "
        f"CASE WHEN answers IS NULL THEN NULL WHEN {length} <= {limit} THEN {short} END, "
        f"CASE WHEN answers IS NULL THEN 0 WHEN {length} <= {limit} THEN 0 ELSE 1 END "
        f"FROM {table}"
    )
    return [
        (uid, kind, quiz_id, state, short_answers, bool(long))
        for uid, kind, quiz_id, state, short_answers, long in rows
    ]


def _has_answers(short_answers: Any, long: bool) -> bool:
    if long:
        return True
    from helper.db.migrate_quiz_answers import parse

    try:
        return bool(parse(short_answers))
    except (TypeError, ValueError):
        return True  # malformed rows stop the quiz migration itself; never hide them here


def read_source(source: ReadOnlySource) -> SourceState:
    roles = {int(uid): _legacy_role(role) for uid, role in source.rows("SELECT user_id, role FROM users")}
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
    empty_quiz: set[tuple[int, str, int]] = set()
    table = "quiz_answer" if source.columns("quiz_answer") is not None else "quiz_attempt"
    for uid, kind, quiz_id, state, short_answers, long in _quiz_rows(source, table):
        if uid is None or quiz_id is None:
            continue
        if table == "quiz_answer" and not _has_answers(short_answers, long):
            empty_quiz.add((int(uid), _kind(kind), int(quiz_id)))
            continue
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
            "empty_quiz": sorted(empty_quiz),
        }
    )
    return SourceState(
        roles, capacity, students, {k: dict(v) for k, v in quiz.items()}, purchase_rows, fingerprint, empty_quiz
    )


def _int(value: Any) -> int | None:
    return int(value) if value not in (None, "") else None


def _sha(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- destination


def _retired_capacity(session: Session) -> dict[tuple[int, str], int]:
    """Approved retirements: (account, package) -> unused units archived and removed.

    ``helper/db/account_reconciliation.py`` archives a retired account's capacity rows
    (record type ``retirement_capacity_package``, no keeper) under the owner's signed
    ``archive_remove`` decision. They are not transferred, so they convert to nothing.
    """
    if not inspect(session.get_bind()).has_table("account_reconciliation_archive"):
        return {}
    archived: dict[tuple[int, str], int] = {}
    for user_id, payload in session.execute(
        text(
            "SELECT source_user_id, payload_json FROM account_reconciliation_archive "
            "WHERE record_type = 'retirement_capacity_package' AND keeper_user_id IS NULL"
        )
    ):
        try:
            row = json.loads(payload)
            key = (int(user_id), str(row["package_name"]).upper())
            archived[key] = archived.get(key, 0) + int(row["allowed"])
        except (TypeError, ValueError, KeyError):
            continue  # unreadable evidence never excuses a missing account
    return archived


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
    credits: dict[int, int] = field(default_factory=dict)  # account -> unified NAMA units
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
            "credits": sorted(self.credits.items()),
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

    dest_roles = {int(uid): _legacy_role(role) for uid, role in session.execute(select(User.user_id, User.role))}
    mapping = _account_map(session)
    retired = _retired_capacity(session)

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
            if uid not in dest_roles and retired.get((uid, name)) == allowed:
                # Reviewed retirement: archived with this exact balance, nothing to convert.
                _issue(plan, "retired_account_capacity_archived", blocking=False, user_id=uid, package=name)
                continue
            _issue(plan, "source_account_missing_in_destination", blocking=True, user_id=uid)
            continue
        role = dest_roles.get(target)
        if role not in ROLES or source.roles.get(uid, role) not in ROLES:
            _issue(plan, "capacity_on_ineligible_role", blocking=True, user_id=uid, role=role)
            continue
        rights[target][name] += allowed
    from helper.nama import legacy_nama_units

    for account, values in sorted(rights.items()):
        plan.rights[account] = {"AG": values["AG"], "SCL": values["SCL"]}
        units = legacy_nama_units(values["AG"], values["SCL"])
        if units:
            plan.credits[account] = units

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
    for uid, kind, quiz_id in sorted(source.empty_quiz):
        if kind not in CORE:  # even an empty legacy PSY row is unexpected data
            _issue(plan, "unexpected_source_psy_assessment", blocking=True, stu_id=uid)
            continue
        _issue(plan, "empty_legacy_quiz_row_not_migrated", blocking=False, stu_id=uid, package=kind, quiz_id=quiz_id)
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
    # Closing these would hide money the bank has confirmed; an operator settles them first.
    unfinished = session.execute(
        select(func.count(func.distinct(PurchaseOrder.order_id)))
        .join(PaymentVerification, PaymentVerification.order_id == PurchaseOrder.order_id)
        .where(PurchaseOrder.state.in_(("draft", "pending")), PaymentVerification.outcome == "succeeded")
    ).scalar_one()
    if unfinished:
        _issue(plan, "confirmed_payment_not_allocated", blocking=True, orders=int(unfinished))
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
        "nama_units_total": sum(plan.credits.values()),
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
    from helper import nama, nama_attempts, nama_quality
    from helper.db.sqlalchemy.models import (
        CapacityPackage,
        NamaConversionRun,
        NamaEntitlement,
        NamaRequest,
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

    for account, units in sorted(plan.credits.items()):
        # One system request per account marks the ledger row as the conversion and makes a
        # second conversion of the same account impossible (unique actor/key).
        request = NamaRequest(
            actor_kind="system",
            actor_id=account,
            request_key="legacy-conversion",
            action="legacy_conversion",
            target=f"account:{account}:units:{units}",
            owner_user_id=account,
        )
        session.add(request)
        session.flush()
        row, entry = nama.credit(session, account, units)
        request.capacity_log_id = entry.id
        request.result_json = json.dumps({"converted": units, "allowed": row.allowed})
        session.flush()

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
    # NAMA-10: the adopted completed attempts start as confirmed_clear (no calculation).
    nama_quality.seed_historical(session)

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
        NamaAttemptQuality,
        NamaConversionRun,
        NamaEntitlement,
        NamaPackageAttempt,
        NamaRequest,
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

    nama_rows = {
        int(row.user_id): row
        for row in session.execute(select(CapacityPackage).where(CapacityPackage.package_name == "NAMA")).scalars()
    }
    for account, row in nama_rows.items():
        if row.allowed < 0 or (row.used or 0) < 0 or row.total_allowed != row.allowed + (row.used or 0):
            problem("nama_counts_invalid", account=account)
    for account, rights in plan.rights.items():
        row = nama_rows.get(account)
        granted = int(row.total_allowed or 0) if row else 0
        if granted != max(rights["AG"], rights["SCL"]):
            problem("nama_total_differs", account=account)  # exactly max(AG, SCL) unused units
    for account in set(nama_rows) - set(plan.rights):
        problem("nama_without_source_rights", account=account)  # e.g. a signup gift on a migrated account
    other_requests = session.execute(
        select(func.count()).select_from(NamaRequest).where(NamaRequest.action != "legacy_conversion")
    ).scalar_one()
    if other_requests:
        problem("non_conversion_nama_requests", rows=other_requests)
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
    ledger = session.execute(
        select(func.count(), func.coalesce(func.sum(CapacityLog.change), 0)).where(CapacityLog.package_name == "NAMA")
    ).one()
    if ledger[0] != len(plan.credits) or int(ledger[1]) != sum(plan.credits.values()):
        problem("nama_ledger_differs")  # one conversion row per account, nothing else
    if summary.get("nama_units_total") != sum(int(row.total_allowed or 0) for row in nama_rows.values()):
        problem("summary_differs")
    if session.execute(
        select(func.count())
        .select_from(NamaPackageAttempt)
        .where(
            NamaPackageAttempt.origin == "legacy_adopted",
            NamaPackageAttempt.state == "completed",
            ~select(NamaAttemptQuality.id).where(NamaAttemptQuality.attempt_id == NamaPackageAttempt.id).exists(),
        )
    ).scalar_one():
        problem("attempt_quality_missing")  # NAMA-10 initialisation of converted attempts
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


def check_identity(
    source_conn,
    target_conn,
    *,
    source_database: str,
    target_database: str,
    server: str,
    source_backup_set_guid: str | None = None,
) -> None:
    """Both connections must be exactly the named databases on the named server."""
    if source_database not in SOURCE_DATABASES:
        raise ConversionError("the source must be AGB2B or the read-only AGB2B_SOURCE_SNAPSHOT")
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
    if source_database == SOURCE_SNAPSHOT_DATABASE:
        check_snapshot_source(source_conn, target_conn, source_backup_set_guid)
    source_conn.rollback()
    target_conn.rollback()


def check_snapshot_source(source_conn, target_conn, backup_set_guid: str | None) -> None:
    """The snapshot must be read only and restored from the same backup set as the destination."""
    if not backup_set_guid:
        raise ConversionError("the snapshot source needs --source-backup-set-guid from the refresh state")
    read_only = (
        source_conn.cursor().execute("SELECT is_read_only FROM sys.databases WHERE database_id = DB_ID()").fetchone()
    )
    if not read_only or not int(read_only[0]):
        raise ConversionError("AGB2B_SOURCE_SNAPSHOT must be READ_ONLY")
    restored = {}
    for label, conn in (("snapshot", source_conn), ("destination", target_conn)):
        row = conn.cursor().execute(_RESTORED_FROM_SQL).fetchone()
        if row is None:
            raise ConversionError(f"no SQL Server restore history for the {label}")
        restored[label] = (str(row[0]).strip("{}").casefold(), str(row[1]))
    expected = backup_set_guid.strip("{}").casefold()
    for label, (guid, database) in restored.items():
        if guid != expected or database != SOURCE_DATABASE:
            raise ConversionError(
                f"the {label} was not restored from the verified AGB2B backup set "
                f"(expected={expected} actual={guid} database={database})"
            )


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
    parser.add_argument("--source-database", default=SOURCE_DATABASE, choices=sorted(SOURCE_DATABASES))
    parser.add_argument("--source-backup-set-guid", help="backup set both the snapshot and destination came from")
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
            source_backup_set_guid=args.source_backup_set_guid,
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
