"""Optional target guard shared by guarded rebuild subprocesses."""

from __future__ import annotations

import os

AUTHORIZED_MIGRATION_DATABASES = {"AGB2B_REHEARSAL_COPY", "AGB2B_COPY"}
PROTECTED_DATABASE = "AGB2B"


def verify_rebuild_connection(conn) -> None:
    """Verify child connections before any reads or writes when run by rebuild."""
    expected_database = os.environ.get("AG_REBUILD_EXPECTED_DATABASE")
    expected_server = os.environ.get("AG_REBUILD_EXPECTED_SERVER")
    final_mode = os.environ.get("AG_FINAL_COPY_MODE", "").casefold() in {"1", "true", "yes", "on"}
    configured_database = os.environ.get("AG_DB_DATABASE")
    if configured_database and configured_database.casefold() == PROTECTED_DATABASE.casefold():
        raise RuntimeError("STOP: production AGB2B is never a migration write target.")
    if expected_database is None and expected_server is None and not final_mode:
        return
    if (
        expected_database not in AUTHORIZED_MIGRATION_DATABASES
        or expected_database == PROTECTED_DATABASE
        or configured_database != expected_database
    ):
        raise RuntimeError("STOP: invalid explicit database target in rebuild subprocess.")
    if not expected_server:
        raise RuntimeError("STOP: explicit expected SQL Server is missing in rebuild subprocess.")
    row = conn.cursor().execute("SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')), DB_NAME()").fetchone()
    if row is None or str(row[1]) != expected_database or str(row[0]).casefold() != expected_server.casefold():
        raise RuntimeError("STOP: actual SQL Server/database differs from rebuild target.")
