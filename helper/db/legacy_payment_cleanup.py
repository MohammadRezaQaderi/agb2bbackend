"""Clears the legacy ``payment``/``payment_log`` history of a freshly restored AGB2B_COPY.

Run only by deployment/refresh-and-migrate.ps1, never against production AGB2B:

    --plan     read only: count, id range and SHA-256 of this run's rows, before the pre-conversion backup
    --apply    delete exactly the planned rows, in one transaction that also records a marker
    --verify   read only: both tables are empty and the marker belongs to this workflow

Every mode proves the server, the database and the restored generation first. A plan is bound to
its workflow and generation, so it can never be applied to another restore. The marker is written in
the deleting transaction: after a crash it tells a finished deletion from one that never happened.
Only table names, counts and hashes are printed or saved.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

DESTINATION = "AGB2B_COPY"
LEGACY_TABLES = ("payment", "payment_log")
MARKER_PREFIX = "legacy_payments_cleared:"
APPLICATION_LOCK = "AGB2B_COPY_REFRESH_MIGRATION"
LOCK_TIMEOUT_MS = 15000
PLAN_VERSION = 1

# Compared row by row, every column, before and after the deletion. All of them must exist.
PROTECTED_TABLES = frozenset(
    {
        "capacity",
        "capacity_package",
        "capacity_logs",
        "student_package_access",
        "stu",
        "users",
        "purchase_order",
        "purchase_order_item",
        "payment_attempt",
        "payment_verification",
        "capacity_allocation",
        "nama_account_policy",
        "nama_request",
        "nama_assignment",
        "nama_entitlement",
        "nama_package_attempt",
        "nama_conversion_run",
    }
)
# Any other table of these families is compared too, so a later migration is covered by default.
PROTECTED_FAMILIES = ("capacity", "nama_", "purchase_", "payment_", "product", "discounts", "using_discount")

_BLOCKERS = {
    "foreign_key": """SELECT name FROM sys.foreign_keys
        WHERE parent_object_id IN (OBJECT_ID(N'dbo.payment'), OBJECT_ID(N'dbo.payment_log'))
           OR referenced_object_id IN (OBJECT_ID(N'dbo.payment'), OBJECT_ID(N'dbo.payment_log'))""",
    "trigger": """SELECT name FROM sys.triggers
        WHERE parent_id IN (OBJECT_ID(N'dbo.payment'), OBJECT_ID(N'dbo.payment_log'))""",
    "database_code": """SELECT ISNULL(OBJECT_NAME(referencing_id), CONVERT(nvarchar(20), referencing_id))
        FROM sys.sql_expression_dependencies WHERE referenced_entity_name IN (N'payment', N'payment_log')""",
    "replicated_tracked_or_versioned": """SELECT name FROM sys.tables
        WHERE object_id IN (OBJECT_ID(N'dbo.payment'), OBJECT_ID(N'dbo.payment_log'))
          AND (is_published = 1 OR is_tracked_by_cdc = 1 OR temporal_type <> 0)""",
}


class LegacyPaymentError(RuntimeError):
    """The cleanup must stop; nothing was committed."""


def _workflow_id(value: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{32}", value or ""):
        raise LegacyPaymentError("the workflow id of the refresh state is missing or invalid")
    return value


def check_target(conn) -> str:
    """Prove the server, AGB2B_COPY and the generation restored by this run; return the generation."""
    from helper.db.rebuild_guards import verify_rebuild_connection

    generation = os.environ.get("AG_REBUILD_EXPECTED_GENERATION") or ""
    if (
        os.environ.get("AG_DB_DATABASE") != DESTINATION
        or os.environ.get("AG_REBUILD_EXPECTED_DATABASE") != DESTINATION
        or not os.environ.get("AG_REBUILD_EXPECTED_SERVER")
        or not re.fullmatch(r"[0-9a-f]{64}", generation)
    ):
        raise LegacyPaymentError("the refresh workflow did not bind this step to AGB2B_COPY and its generation")
    verify_rebuild_connection(conn)
    return generation


def check_dependencies(cur) -> None:
    allowed = cur.execute("SELECT ISNULL(HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'VIEW DEFINITION'), 0)").fetchone()
    if not allowed or int(allowed[0]) != 1:
        raise LegacyPaymentError("the login cannot see every dependency (VIEW DEFINITION is missing)")
    existing = {str(row[0]) for row in cur.execute("SELECT name FROM sys.tables WHERE schema_id = SCHEMA_ID(N'dbo')")}
    missing = sorted((PROTECTED_TABLES | set(LEGACY_TABLES) | {"schema_migrations"}) - existing)
    if missing:
        raise LegacyPaymentError(f"required tables are missing: {missing}")
    for kind, sql in _BLOCKERS.items():
        found = sorted(str(row[0]) for row in cur.execute(sql).fetchall())
        if found:
            raise LegacyPaymentError(f"unexpected {kind} on the legacy payment tables: {found}")


def _row_hashes(cur, table: str, hint: str, key: str) -> list[tuple[Any, str]]:
    # The JSON of a row names every column and keeps NULL apart from an empty value.
    rows = cur.execute(
        f"SELECT {key}, CONVERT(varchar(64), HASHBYTES('SHA2_256', "
        f"(SELECT t.* FOR JSON PATH, INCLUDE_NULL_VALUES)), 2) FROM dbo.[{table}] t WITH ({hint}, HOLDLOCK)"
    ).fetchall()
    if any(row[1] is None for row in rows):
        raise LegacyPaymentError(f"a row of {table} could not be hashed")
    return [(row[0], str(row[1])) for row in rows]


def legacy_state(cur, *, exclusive: bool = False) -> dict[str, dict[str, Any]]:
    state = {}
    for table in LEGACY_TABLES:
        rows = sorted(_row_hashes(cur, table, "TABLOCKX" if exclusive else "TABLOCK", "t.id"))
        digest = hashlib.sha256("".join(f"{key}:{value}\n" for key, value in rows).encode()).hexdigest()
        state[table] = {
            "rows": len(rows),
            "min_id": rows[0][0] if rows else None,
            "max_id": rows[-1][0] if rows else None,
            "sha256": digest,
        }
    return state


def protected_names(existing: Iterable[str]) -> list[str]:
    return sorted(
        name
        for name in existing
        if name not in LEGACY_TABLES and (name in PROTECTED_TABLES or name.startswith(PROTECTED_FAMILIES))
    )


def protected_state(cur) -> dict[str, tuple[int, str]]:
    """(rows, SHA-256 of every row) per protected table. The shared table locks last until the end."""
    existing = [
        str(row[0]) for row in cur.execute("SELECT name FROM sys.tables WHERE schema_id = SCHEMA_ID(N'dbo')").fetchall()
    ]
    state = {}
    for table in protected_names(existing):
        hashes = sorted(value for _key, value in _row_hashes(cur, table, "TABLOCK", "0"))
        state[table] = (len(hashes), hashlib.sha256("\n".join(hashes).encode()).hexdigest())
    return state


def _markers(cur) -> list[str]:
    return [
        str(row[0])
        for row in cur.execute(
            "SELECT name FROM dbo.schema_migrations WHERE LEFT(name, ?) = ?", len(MARKER_PREFIX), MARKER_PREFIX
        ).fetchall()
    ]


def _digest(content: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def marker_name(plan: dict[str, Any]) -> str:
    return f"{MARKER_PREFIX}{plan['workflow_id']}:{plan['plan_sha256']}"


def check_plan(plan: Any, *, workflow_id: str, generation: str) -> dict[str, Any]:
    if not isinstance(plan, dict) or plan.get("version") != PLAN_VERSION:
        raise LegacyPaymentError("the legacy payment plan is unreadable")
    content = {key: value for key, value in plan.items() if key != "plan_sha256"}
    if _digest(content) != plan.get("plan_sha256") or set(plan.get("tables") or {}) != set(LEGACY_TABLES):
        raise LegacyPaymentError("the legacy payment plan was changed after it was written")
    if plan["workflow_id"] != workflow_id or plan["generation"] != generation:
        raise LegacyPaymentError("the legacy payment plan belongs to another run or restore")
    return plan


def _begin(conn, *, lock_timeout_ms: int):
    cur = conn.cursor()
    cur.execute("SET XACT_ABORT ON")
    cur.execute(f"SET LOCK_TIMEOUT {int(lock_timeout_ms)}")
    cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
    lock = cur.execute(
        "SET NOCOUNT ON; DECLARE @result int; EXEC @result = sys.sp_getapplock @Resource = ?, @LockMode = 'Exclusive', "
        "@LockOwner = 'Session', @LockTimeout = 0, @DbPrincipal = 'public'; SELECT @result; SET NOCOUNT OFF;",
        APPLICATION_LOCK,
    ).fetchone()
    if int(lock[0]) < 0:
        raise LegacyPaymentError("another AGB2B_COPY migration runner holds the SQL lock")
    return conn.cursor()


def capture_plan(conn, *, workflow_id: str, lock_timeout_ms: int = LOCK_TIMEOUT_MS) -> dict[str, Any]:
    try:
        generation = check_target(conn)
        cur = _begin(conn, lock_timeout_ms=lock_timeout_ms)
        check_dependencies(cur)
        if _markers(cur):
            raise LegacyPaymentError("the legacy payments of this database were already cleared; they cannot be planned")
        content = {
            "version": PLAN_VERSION,
            "workflow_id": _workflow_id(workflow_id),
            "generation": generation,
            "tables": legacy_state(cur),
        }
        return {**content, "plan_sha256": _digest(content)}
    finally:
        conn.rollback()


def apply_plan(
    conn,
    plan: dict[str, Any],
    *,
    workflow_id: str,
    lock_timeout_ms: int = LOCK_TIMEOUT_MS,
    after_delete: Callable[[Any], None] | None = None,
) -> dict[str, Any]:
    """Delete exactly the planned rows. ``after_delete`` exists for fault tests only."""
    try:
        generation = check_target(conn)
        check_plan(plan, workflow_id=_workflow_id(workflow_id), generation=generation)
        cur = _begin(conn, lock_timeout_ms=lock_timeout_ms)
        # The exclusive locks come first: nothing below can change until the transaction ends.
        current = legacy_state(cur, exclusive=True)
        check_dependencies(cur)
        expected_marker = marker_name(plan)
        markers = _markers(cur)
        if markers:
            if markers != [expected_marker]:
                raise LegacyPaymentError("a cleanup marker of another run or plan exists")
            if any(table["rows"] for table in current.values()):
                raise LegacyPaymentError("legacy payment rows appeared after they were cleared")
            return {"result": "already_cleared", "tables": plan["tables"]}
        if current != plan["tables"]:
            raise LegacyPaymentError("the legacy payment rows changed after they were planned")

        before = protected_state(cur)
        for table in LEGACY_TABLES:
            deleted = cur.execute(f"DELETE FROM dbo.[{table}]").rowcount
            if deleted != plan["tables"][table]["rows"]:
                raise LegacyPaymentError(f"unexpected number of deleted {table} rows")
        if after_delete is not None:
            after_delete(cur)
        if any(table["rows"] for table in legacy_state(cur, exclusive=True).values()):
            raise LegacyPaymentError("legacy payment rows remain after the deletion")
        after = protected_state(cur)
        changed = sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))
        if changed:
            raise LegacyPaymentError(f"protected tables changed: {changed}")
        check_target(conn)
        cur.execute("INSERT INTO dbo.schema_migrations (name) VALUES (?)", expected_marker)
        conn.commit()
        return {
            "result": "cleared",
            "tables": plan["tables"],
            "protected_tables": len(before),
            "protected_rows": sum(rows for rows, _digest_value in before.values()),
        }
    finally:
        conn.rollback()


def verify(conn, *, workflow_id: str, lock_timeout_ms: int = LOCK_TIMEOUT_MS) -> None:
    try:
        check_target(conn)
        cur = _begin(conn, lock_timeout_ms=lock_timeout_ms)
        markers = _markers(cur)
        if len(markers) != 1 or not markers[0].startswith(f"{MARKER_PREFIX}{_workflow_id(workflow_id)}:"):
            raise LegacyPaymentError("this run has no cleanup marker in AGB2B_COPY")
        remaining = {table: value["rows"] for table, value in legacy_state(cur).items() if value["rows"]}
        if remaining:
            raise LegacyPaymentError(f"legacy payment rows exist after the cleanup: {remaining}")
    finally:
        conn.rollback()


def _connect():
    import pyodbc

    import config

    return pyodbc.connect(config.DB_CONN_STRING, autocommit=False)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Clear the legacy payment history of a refreshed AGB2B_COPY.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--plan", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--verify", action="store_true")
    parser.add_argument("--workflow-id", required=True)
    parser.add_argument("--plan-file", help="private plan file, outside the repository")
    parser.add_argument("--confirm-verified-backup", action="store_true")
    return parser


def _counts(tables: dict[str, dict[str, Any]]) -> str:
    return " ".join(f"{table}={tables[table]['rows']}" for table in LEGACY_TABLES)


def main(argv=None, *, connect: Callable[[], Any] = _connect, printer: Callable[[str], None] = print) -> int:
    args = _parser().parse_args(argv)

    import config

    if config.NAMA_ENABLED or config.MELLAT_ENABLED:
        raise LegacyPaymentError("NAMA and Mellat must stay disabled during the refresh")
    plan_file = Path(args.plan_file).resolve() if args.plan_file else None
    if not args.verify:
        if plan_file is None:
            raise LegacyPaymentError("--plan and --apply need --plan-file")
        if Path(__file__).resolve().parents[2] in plan_file.parents:
            raise LegacyPaymentError("keep the plan file outside the repository")
    if args.apply and not args.confirm_verified_backup:
        raise LegacyPaymentError("--apply needs --confirm-verified-backup (the pre-conversion backup of this run)")
    plan = None
    if args.apply:
        try:
            plan = json.loads(plan_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise LegacyPaymentError("the legacy payment plan is missing or unreadable") from None

    conn = connect()
    try:
        if args.plan:
            plan = capture_plan(conn, workflow_id=args.workflow_id)
            plan_file.write_text(json.dumps(plan, indent=1), encoding="utf-8")
            printer(f"LEGACY_PAYMENTS_PLANNED {_counts(plan['tables'])}")
        elif args.apply:
            result = apply_plan(conn, plan, workflow_id=args.workflow_id)
            if result["result"] == "already_cleared":
                printer(f"LEGACY_PAYMENTS_ALREADY_CLEARED {_counts(result['tables'])}")
            else:
                printer(
                    f"LEGACY_PAYMENTS_CLEARED {_counts(result['tables'])} "
                    f"protected_tables={result['protected_tables']} protected_rows={result['protected_rows']} unchanged"
                )
        else:
            verify(conn, workflow_id=args.workflow_id)
            printer("LEGACY_PAYMENTS_VERIFIED remaining=0")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:
        import pyodbc

        # A driver message can quote a row value; its SQLSTATE is enough to act on.
        detail = f"SQL Server error {exc.args[0] if exc.args else ''}" if isinstance(exc, pyodbc.Error) else exc
        print(f"STOPPED: {detail}", file=sys.stderr)
        sys.exit(1)
