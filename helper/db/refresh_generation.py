"""Emit the current SQL Server database-generation fingerprint for the refresh coordinator."""

from __future__ import annotations


def main() -> None:
    import pyodbc
    import config
    import os

    from helper.db.rebuild_guards import database_generation

    conn = pyodbc.connect(config.DB_CONN_STRING, autocommit=True)
    try:
        row = conn.cursor().execute(
            "SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')),DB_NAME()"
        ).fetchone()
        expected_server = os.environ.get("AG_REBUILD_EXPECTED_SERVER")
        expected_database = os.environ.get("AG_REBUILD_EXPECTED_DATABASE")
        if row is None or (expected_server and str(row[0]).casefold() != expected_server.casefold()):
            raise RuntimeError("STOP: generation capture connected to an unexpected SQL Server.")
        if row is None or (expected_database and str(row[1]) != expected_database) or str(row[1]) == "AGB2B":
            raise RuntimeError("STOP: generation capture is not bound to the authorized COPY database.")
        print(database_generation(conn), flush=True)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
