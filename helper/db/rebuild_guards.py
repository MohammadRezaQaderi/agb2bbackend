"""Optional target guard shared by guarded rebuild subprocesses."""

from __future__ import annotations

import os
import hashlib
import json

AUTHORIZED_MIGRATION_DATABASES = {"AGB2B_REHEARSAL_COPY", "AGB2B_COPY"}
PROTECTED_DATABASE = "AGB2B"


def database_generation(conn) -> str:
    """Return a stable fingerprint for the restored database generation.

    restorehistory is included because a second restore can retain names and
    schema while replacing all user data. Failing to read msdb is intentional:
    an unobservable generation cannot be safely migrated.
    """
    cur = conn.cursor()
    identity = cur.execute(
        """SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')), DB_NAME(), d.create_date,
                  drs.database_guid
           FROM sys.databases d
           JOIN sys.database_recovery_status drs ON drs.database_id=d.database_id
           WHERE d.database_id=DB_ID()"""
    ).fetchone()
    if identity is None:
        raise RuntimeError("STOP: could not read current database generation identity.")
    files = cur.execute(
        "SELECT file_id,type_desc,physical_name FROM sys.master_files WHERE database_id=DB_ID() ORDER BY file_id"
    ).fetchall()
    restore = cur.execute(
        """SELECT TOP (1) rh.restore_history_id,rh.restore_date,rh.restore_type,
                         bs.backup_set_uuid,rh.destination_database_name
           FROM msdb.dbo.restorehistory rh
           LEFT JOIN msdb.dbo.backupset bs ON bs.backup_set_id=rh.backup_set_id
           WHERE rh.destination_database_name=DB_NAME()
           ORDER BY rh.restore_history_id DESC"""
    ).fetchone()
    if restore is None:
        raise RuntimeError("STOP: SQL Server restore history is unavailable for this database.")
    payload = {
        "server": str(identity[0]).casefold(),
        "database": str(identity[1]),
        "create_date": identity[2].isoformat() if hasattr(identity[2], "isoformat") else str(identity[2]),
        "database_guid": str(identity[3]).casefold(),
        "files": [tuple(str(value) for value in row) for row in files],
        "restore": [value.isoformat() if hasattr(value, "isoformat") else str(value) for value in restore],
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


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
    expected_generation = os.environ.get("AG_REBUILD_EXPECTED_GENERATION")
    if final_mode and not expected_generation:
        raise RuntimeError("STOP: final-copy migration requires a captured database generation fingerprint.")
    if expected_generation and database_generation(conn) != expected_generation:
        raise RuntimeError("STOP: AGB2B_COPY generation or restore history changed during migration.")
