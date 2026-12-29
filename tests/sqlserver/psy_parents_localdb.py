"""PSY_PARENTS on a disposable SQL Server LocalDB: refresh rows, approval-file hashes, grants and sync.

Not collected by a plain pytest run, because it needs Windows and LocalDB. CI runs it as:
    python -m pytest tests/sqlserver/psy_parents_localdb.py
It creates its own LocalDB instance and removes it. All rows are synthetic; no server is contacted.
It does not run the whole refresh (restore, 18,850 accounts, conversion); it covers the statements
whose result depends on the package list.
"""

import json
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

import pyodbc
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from helper import nama
from helper.db import account_reconciliation as account
from helper.db import db_creator, live_migration, nama_migration, rebuild_database
from quiz_packages.psy.generated_manifest import PACKAGE_NAMES

pyodbc.pooling = False
INSTANCE = "AGB2BPsyParentsTest"
NEW = "PSY_PARENTS"
REVIEWED = tuple(name for name in PACKAGE_NAMES if name != NEW)
LOSER, KEEPER, SCHOOL, OCON = 6740, 6739, 11589, 1

SEED = f"""
SET IDENTITY_INSERT users ON;
INSERT users (user_id, phone, password, role) VALUES ({LOSER}, '1', 'x', 'ins'), ({KEEPER}, '2', 'x', 'ins'),
    ({SCHOOL}, '3', 'x', 'sch'), ({OCON}, '4', 'x', 'ocon'),
    (501, '501', 'x', 'stu'), (502, '502', 'x', 'stu'), (503, '503', 'x', 'stu'),
    (504, '504', 'x', 'stu'), (505, '505', 'x', 'stu'), (506, '506', 'x', 'stu');
SET IDENTITY_INSERT users OFF;
INSERT stu (user_id, first_name, access, owner_user_id)
SELECT user_id, N'Synthetic', N'{{}}', {KEEPER} FROM users WHERE role = 'stu';
INSERT capacity (user_id) VALUES ({LOSER}), ({KEEPER}), ({SCHOOL});
INSERT capacity_package (capacity_id, package_name, user_id, total_allowed, allowed, used)
SELECT capacity_id, N'AG', user_id, 3, 2, 1 FROM capacity;
"""


def connect(database, autocommit=False):
    return pyodbc.connect(
        f"DRIVER={{ODBC Driver 17 for SQL Server}};SERVER=(localdb)\\{INSTANCE};DATABASE={database};Trusted_Connection=yes;",
        autocommit=autocommit,
        timeout=30,
    )


@pytest.fixture(scope="module")
def conn():
    found = shutil.which("SqlLocalDB.exe")
    tool = found or str(sorted(Path(r"C:\Program Files\Microsoft SQL Server").glob("*/Tools/Binn/SqlLocalDB.exe"))[-1])
    existing = subprocess.run([tool, "info"], capture_output=True, text=True, check=True).stdout.split()
    assert INSTANCE not in existing, f"{INSTANCE} already exists; not touching it"
    folder = Path(tempfile.gettempdir()) / f"agb2b-psy-parents-{uuid.uuid4().hex}"
    folder.mkdir()
    subprocess.run([tool, "create", INSTANCE, "-s"], check=True, capture_output=True)
    try:
        master = connect("master", autocommit=True)
        master.cursor().execute(
            f"CREATE DATABASE AGB2B_COPY ON (NAME = data, FILENAME = '{folder}\\copy.mdf') "
            f"LOG ON (NAME = logs, FILENAME = '{folder}\\copy.ldf')"
        )
        master.close()
        connection = connect("AGB2B_COPY")
        cur = connection.cursor()
        db_creator.create_tables(connection, cur, db_creator.DEFAULT_TABLES)
        cur.execute(SEED)
        connection.commit()
        live_migration.ensure_migration_log_table(connection, cur, False)
        yield connection
        connection.close()
    finally:
        subprocess.run([tool, "stop", INSTANCE, "-k"], check=False, capture_output=True)
        subprocess.run([tool, "delete", INSTANCE], check=False, capture_output=True)
        shutil.rmtree(folder, ignore_errors=True)


def rows(conn, sql, *params):
    return [tuple(row) for row in conn.cursor().execute(sql, *params).fetchall()]


def policy_view(conn):
    """The parts of a live preview that are compared with the owner's private approval file."""
    snapshot = account.read_snapshot(conn.cursor())
    merged = set(account.ACCOUNT_MERGES) | set(account.ACCOUNT_MERGES.values())
    plan = {
        **snapshot,
        "capacity_transfer_inventory": [r for r in snapshot["capacity_rows"] if int(r["user_id"]) in merged],
        "capacity_collisions": account._capacity_collisions(snapshot["capacity_rows"]),
    }
    return {
        "references": account.policy_reference_hash(plan),
        "fingerprints": account.approval_policy_fingerprints(plan),
        "collisions": sorted(item["decision_key"] for item in account._policy_capacity_collisions(plan)),
    }, account.sha256(snapshot["references"])


def test_refresh_rows_approval_hashes_and_grants(conn, monkeypatch):
    cur = conn.cursor()

    # What the reviewed 14-package code produced, and what the approval file was made from.
    with monkeypatch.context() as patch:
        patch.setattr(live_migration, "PSY_PACKAGE_NAMES", REVIEWED)
        live_migration.migration_psy_capacity_packages(conn, cur, False)
    reviewed, reviewed_raw = policy_view(conn)
    assert f"{LOSER}->{KEEPER}:PSY_ANX" in reviewed["collisions"]

    # The new code adds one zero row per account and nothing else; a second run adds nothing.
    before = rows(conn, "SELECT * FROM capacity_package ORDER BY capacity_package_id")
    live_migration.migration_psy_capacity_packages(conn, cur, False)
    after = rows(conn, "SELECT * FROM capacity_package ORDER BY capacity_package_id")
    assert after[: len(before)] == before and len(after) == len(before) + 3
    live_migration.migration_psy_capacity_packages(conn, cur, False)
    assert rows(conn, "SELECT * FROM capacity_package ORDER BY capacity_package_id") == after

    # The approval file still matches, although the raw reference counts did change.
    current, current_raw = policy_view(conn)
    assert current == reviewed and current_raw != reviewed_raw

    # A real balance in the new package is never accepted silently.
    for user_id in (LOSER, KEEPER):
        cur.execute(
            "UPDATE capacity_package SET allowed=1,total_allowed=1 WHERE user_id=? AND package_name=?", user_id, NEW
        )
        assert policy_view(conn)[0] != reviewed
        conn.rollback()
    assert policy_view(conn)[0] == reviewed
    conn.commit()

    for migrate in (
        live_migration.migration_grant_psy_capacity_to_ins_ocon,
        live_migration.migration_grant_psy_capacity_to_sch,
    ):
        migrate(conn, cur, False)
        conn.commit()
    granted = rows(
        conn,
        "SELECT user_id, package_name, total_allowed, allowed, used FROM capacity_package "
        "WHERE package_name <> N'AG' ORDER BY user_id, package_name",
    )
    assert sorted(granted) == sorted(
        (user_id, name, 1, 1, 0) for user_id in (LOSER, KEEPER, SCHOOL, OCON) for name in rebuild_database.PSY
    )
    assert (
        rows(conn, "SELECT total_allowed, allowed, used FROM capacity_package WHERE package_name=N'AG'")
        == [(3, 2, 1)] * 3
    )
    assert rows(conn, "SELECT COUNT(*) FROM capacity_logs WHERE [change]=1") == [(4 * 15,)]


def test_existing_student_sync_is_idempotent_and_touches_only_eligible_students(conn):
    cur = conn.cursor()
    db_creator.create_purchase_schema(conn, cur)
    for migration in nama_migration.NAMA_MIGRATIONS:
        migration.apply(conn, cur, False)
    conn.commit()
    old, new = json.dumps({"registry": REVIEWED}), json.dumps({"registry": PACKAGE_NAMES})
    for student, source, snapshot, future in (
        (501, "ordinary", old, 4),  # allocated before the package existed
        (502, "ordinary", old, 0),  # allocated without future packages
        (503, "ordinary", new, 4),  # the package existed and was not permitted
        (504, "legacy_migrated", new, 0),  # carried over from the old system
        (506, "ordinary", old, 4),  # already holds the package
    ):  # 505 has no NAMA allocation
        cur.execute(
            "INSERT nama_assignment (stu_user_id, owner_user_id, source, snapshot_json, future_psy_attempts) VALUES (?,?,?,?,?)",
            student,
            KEEPER,
            source,
            snapshot,
            future,
        )
    cur.execute(
        "INSERT nama_entitlement (assignment_id, stu_user_id, package_name, attempts_allowed, attempts_used, origin) "
        "SELECT id, 506, ?, 4, 2, 'allocation' FROM nama_assignment WHERE stu_user_id=506",
        NEW,
    )
    cur.execute(
        "INSERT nama_entitlement (assignment_id, stu_user_id, package_name, attempts_allowed, attempts_used, origin) "
        "SELECT a.id, a.stu_user_id, p.name, 4, 1, 'allocation' FROM nama_assignment a "
        f"CROSS JOIN (VALUES {','.join('(?)' for _ in REVIEWED)}) p(name) WHERE a.stu_user_id IN (501, 506)",
        *REVIEWED,
    )
    conn.commit()

    entitlements = (
        "SELECT stu_user_id, package_name, attempts_allowed, attempts_used, origin FROM nama_entitlement ORDER BY id"
    )
    ledger = "SELECT * FROM capacity_logs ORDER BY id"
    balances = "SELECT * FROM capacity_package ORDER BY capacity_package_id"
    before, untouched = rows(conn, entitlements), (rows(conn, ledger), rows(conn, balances))
    conn.commit()

    engine = create_engine("mssql+pyodbc://", creator=lambda: connect("AGB2B_COPY"))
    try:

        def sync(apply):
            with Session(engine) as session, session.begin():
                return [(g["stu_id"], g["package"]) for g in nama.sync_future_packages(session, apply=apply)["granted"]]

        assert sync(False) == [(501, NEW)]
        assert rows(conn, entitlements) == before  # the dry run writes nothing
        conn.commit()
        assert sync(True) == [(501, NEW)]
        assert sync(True) == [] and sync(False) == []
    finally:
        engine.dispose()
    assert rows(conn, entitlements) == [*before, (501, NEW, 4, 0, "future_sync")]
    assert (rows(conn, ledger), rows(conn, balances)) == untouched  # no capacity is charged
    assert rows(conn, "SELECT stu_user_id, permission, [limit] FROM student_package_access") == [(501, 0, 0)]
