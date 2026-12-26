"""NAMA-09.0 gates for the one-command AGB2B_COPY refresh (deployment/refresh-and-migrate.ps1).

Read-only checks the coordinator runs around the destructive refresh and the NAMA stages:

    --check-report-queue    refuse while report jobs for AGB2B_COPY are still queued
    --affected-pm2-json F   list other PM2 processes that write AGB2B_COPY or run this checkout
    --completion-gates      NAMA conversion verified, NAMA and Mellat off, pricing unconfigured;
                            with --legacy-payments-cleared also no legacy payment rows left

AGB2B_COPY is a disposable test database: NAMA test data in it never blocks a refresh.
The only production safeguard is the explicit cutover lock file kept by the coordinator.
Nothing here writes to a database, Redis or the filesystem.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from pathlib import PureWindowsPath

DESTINATION = "AGB2B_COPY"
PROTECTED = "AGB2B"
APPROVED_APIS = frozenset({"ag-test-api-primary-1", "ags-test-student-api-primary-1"})
TRUE_VALUES = {"1", "true", "yes", "on"}

EXIT_QUEUE_BUSY = 4
EXIT_GATES_FAILED = 5


def _truthy(value) -> bool:
    return str(value or "").strip().casefold() in TRUE_VALUES


def completion_problems(
    *,
    nama_enabled: bool,
    mellat_enabled: bool,
    conversion_state: str | None,
    active_price_schedule,
    legacy_payment_rows: int = 0,
) -> list[str]:
    problems = []
    if nama_enabled:
        problems.append("AG_NAMA_ENABLED must stay off until the cutover approval")
    if mellat_enabled:
        problems.append("Mellat must stay disabled")
    if conversion_state != "verified":
        problems.append(f"nama_conversion_run.state is {conversion_state or 'missing'}, not verified")
    if active_price_schedule is not None:
        problems.append("commercial NAMA pricing is configured; it must stay unconfigured")
    if legacy_payment_rows:
        problems.append(f"{legacy_payment_rows} legacy payment rows remain")
    return problems


def affected_pm2_processes(payload, *, repository_root: str) -> dict[str, str]:
    """Other PM2 processes (report scheduler, workers) bound to AGB2B_COPY or to this checkout.

    The two approved APIs are handled by the coordinator itself and are not listed. A process
    bound to production AGB2B is never reported, so it can never be stopped by the refresh.
    """
    if not isinstance(payload, list):
        raise ValueError("PM2 process inventory must be a JSON array.")
    root = PureWindowsPath(str(repository_root)).as_posix().rstrip("/").casefold()
    result: dict[str, str] = {}
    for process in payload:
        if not isinstance(process, dict) or not isinstance(process.get("name"), str):
            continue
        name = process["name"]
        if name in APPROVED_APIS:
            continue
        env = process.get("pm2_env") if isinstance(process.get("pm2_env"), dict) else {}
        cwd = PureWindowsPath(str(env.get("pm_cwd") or "")).as_posix().rstrip("/").casefold()
        variables = env.get("env") if isinstance(env.get("env"), dict) else {}
        databases = {str(v) for k, v in variables.items() if str(k).casefold() == "ag_db_database"}
        if PROTECTED in databases and DESTINATION not in databases:
            continue
        if cwd == root or DESTINATION in databases:
            if name in result:
                raise ValueError("PM2 returned duplicate entries for an affected process.")
            result[name] = str(env.get("status") or "unknown")
    return result


def _sqlserver_table_exists(cursor) -> Callable[[str], bool]:
    def exists(table: str) -> bool:
        return cursor.execute("SELECT OBJECT_ID(?, N'U')", f"dbo.{table}").fetchone()[0] is not None

    return exists


def _connect_destination():
    import pyodbc

    import config

    if os.environ.get("AG_DB_DATABASE") != DESTINATION:
        raise RuntimeError("AG_DB_DATABASE must name AGB2B_COPY")
    connection = pyodbc.connect(config.DB_CONN_STRING, autocommit=False)
    name = connection.cursor().execute("SELECT DB_NAME()").fetchone()[0]
    if name != DESTINATION:
        connection.close()
        raise RuntimeError("connected to another database than AGB2B_COPY")
    return connection


def _check_report_queue(printer) -> int:
    import redis

    import config

    client = redis.Redis(
        host=config.REDIS_HOST, port=int(config.REDIS_PORT), db=int(config.REDIS_DB), password=config.REDIS_PASSWORD
    )
    try:
        pending = int(client.llen(config.REDIS_QUEUE_NAME))
    finally:
        client.close()
    if pending:
        printer(f"REPORT_QUEUE_BUSY pending={pending}")
        return EXIT_QUEUE_BUSY
    printer("REPORT_QUEUE_EMPTY")
    return 0


def _completion_gates(printer, *, legacy_payments_cleared: bool = False) -> int:
    import config

    connection = _connect_destination()
    try:
        cursor = connection.cursor()
        exists = _sqlserver_table_exists(cursor)
        state = None
        if exists("nama_conversion_run"):
            row = cursor.execute("SELECT state FROM nama_conversion_run WHERE singleton = 1").fetchone()
            state = row[0] if row else None
        schedule = None
        if exists("nama_price_state"):
            row = cursor.execute("SELECT active_schedule_id FROM nama_price_state WHERE id = 1").fetchone()
            schedule = row[0] if row else None
        legacy_rows = 0
        if legacy_payments_cleared:
            legacy_rows = cursor.execute(
                "SELECT (SELECT COUNT(*) FROM dbo.payment) + (SELECT COUNT(*) FROM dbo.payment_log)"
            ).fetchone()[0]
    finally:
        connection.rollback()
        connection.close()
    problems = completion_problems(
        nama_enabled=config.NAMA_ENABLED,
        mellat_enabled=config.MELLAT_ENABLED,
        conversion_state=state,
        active_price_schedule=schedule,
        legacy_payment_rows=legacy_rows,
    )
    if problems:
        printer("COMPLETION_GATES_FAILED " + "; ".join(problems))
        return EXIT_GATES_FAILED
    printer(
        "COMPLETION_GATES_PASS conversion=verified nama=off mellat=off pricing=unconfigured"
        + (" legacy_payments=cleared" if legacy_payments_cleared else "")
    )
    return 0


def main(argv=None, *, printer: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(description="NAMA-09.0 refresh gates (read-only).")
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check-report-queue", action="store_true")
    modes.add_argument("--affected-pm2-json")
    modes.add_argument("--completion-gates", action="store_true")
    parser.add_argument("--repository-root")
    parser.add_argument("--legacy-payments-cleared", action="store_true")
    args = parser.parse_args(argv)
    if args.check_report_queue:
        return _check_report_queue(printer)
    if args.completion_gates:
        return _completion_gates(printer, legacy_payments_cleared=args.legacy_payments_cleared)
    if not args.repository_root:
        parser.error("--affected-pm2-json needs --repository-root")
    with open(args.affected_pm2_json, encoding="utf-8-sig") as handle:
        payload = json.load(handle)
    printer(json.dumps(affected_pm2_processes(payload, repository_root=args.repository_root), sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
