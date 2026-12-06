"""Optional target guard shared by guarded rebuild subprocesses."""

from __future__ import annotations

import os


def verify_rebuild_connection(conn) -> None:
    """Verify child connections before any reads or writes when run by rebuild."""
    expected_database = os.environ.get("AG_REBUILD_EXPECTED_DATABASE")
    expected_server = os.environ.get("AG_REBUILD_EXPECTED_SERVER")
    if expected_database is None and expected_server is None:
        return
    if expected_database != "AGB2B_REHEARSAL_COPY" or os.environ.get("AG_DB_DATABASE") != expected_database:
        raise RuntimeError("STOP: invalid explicit database target in rebuild subprocess.")
    if not expected_server:
        raise RuntimeError("STOP: explicit expected SQL Server is missing in rebuild subprocess.")
    row = conn.cursor().execute("SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')), DB_NAME()").fetchone()
    if row is None or str(row[1]) != expected_database or str(row[0]).casefold() != expected_server.casefold():
        raise RuntimeError("STOP: actual SQL Server/database differs from rebuild target.")
