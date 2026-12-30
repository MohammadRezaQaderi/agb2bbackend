"""The student games on a disposable SQL Server LocalDB, next to the project's own schema.

Not collected by a plain pytest run, because it needs Windows and LocalDB. CI runs it as:
    python tests/sqlserver/games_localdb.py
It creates its own LocalDB instance and removes it. All rows are synthetic; no server is contacted.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pyodbc

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

INSTANCE = "AGB2BGamesTest"
DATABASE = "games_test"


def _tool():
    found = shutil.which("SqlLocalDB.exe")
    if found:
        return found
    return str(sorted(Path(r"C:\Program Files\Microsoft SQL Server").glob("*/Tools/Binn/SqlLocalDB.exe"))[-1])


def _connection_string(database):
    return (
        f"DRIVER={{ODBC Driver 17 for SQL Server}};SERVER=(localdb)\\{INSTANCE};"
        f"DATABASE={database};Trusted_Connection=yes;"
    )


def main() -> int:
    from helper.db import db_creator, nama_migration

    tool = _tool()
    for step in ("stop", "delete"):
        subprocess.run([tool, step, INSTANCE], check=False, capture_output=True)
    subprocess.run([tool, "create", INSTANCE, "-s"], check=True, capture_output=True)
    try:
        with pyodbc.connect(_connection_string("master"), autocommit=True, timeout=60) as master:
            master.execute(f"CREATE DATABASE {DATABASE}")
            # The refresh workflow switches this on for AGB2B_COPY as well.
            master.execute(f"ALTER DATABASE {DATABASE} SET ALLOW_SNAPSHOT_ISOLATION ON")
        connection = pyodbc.connect(_connection_string(DATABASE))
        db_creator.create_tables(connection, connection.cursor(), db_creator.DEFAULT_TABLES)
        nama_migration.migration_student_games_access(connection, connection.cursor(), False)
        connection.commit()
        connection.close()
        environment = {**os.environ, "GAMES_TEST_MSSQL": _connection_string(DATABASE), "PYTHONIOENCODING": "utf-8"}
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-rs", "tests/games"], cwd=ROOT, env=environment, check=False
        ).returncode
    finally:
        subprocess.run([tool, "stop", INSTANCE, "-k"], check=False, capture_output=True)
        subprocess.run([tool, "delete", INSTANCE], check=False, capture_output=True)


if __name__ == "__main__":
    raise SystemExit(main())
