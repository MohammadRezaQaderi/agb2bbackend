"""The legacy payment cleanup on a disposable SQL Server LocalDB, with real backups and restores.

Not collected by a plain pytest run, because it needs Windows and LocalDB. CI runs it as:
    python -m pytest tests/sqlserver/legacy_payment_cleanup_localdb.py
It creates its own LocalDB instance and removes it. All rows are synthetic; no server is contacted.
"""

import json
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import pyodbc
import pytest

from helper.db import db_creator, nama_migration
from helper.db import legacy_payment_cleanup as cleanup
from helper.db.live_migration import ensure_migration_log_table, mark_migration_applied
from helper.db.rebuild_guards import database_generation

pyodbc.pooling = False
INSTANCE = "AGB2BLegacyPaymentTest"
RUN = "a" * 32
OTHER_RUN = "b" * 32
PRIVATE = ("09120000001", "synthetic-token", "SYNTH-BANK-REF")
CAPACITY_TABLES = (
    "users",
    "stu",
    "capacity",
    "capacity_package",
    "capacity_logs",
    "student_package_access",
    "purchase_order",
    "purchase_order_item",
    "payment_attempt",
    "payment_verification",
    "capacity_allocation",
    "nama_account_policy",
    "nama_assignment",
    "nama_entitlement",
    "nama_package_attempt",
    "nama_price_state",
)

SEED = """
SET IDENTITY_INSERT users ON;
INSERT users (user_id, phone, password, role) VALUES (1, '1', 'x', 'ins'), (2, '2', 'x', 'sch'), (100, '3', 'x', 'stu');
SET IDENTITY_INSERT users OFF;
INSERT stu (user_id, first_name, access, owner_user_id) VALUES (100, N'Synthetic', N'{"AG":{"permission":1,"limit":0}}', 1);
INSERT capacity (user_id) VALUES (1), (2);
INSERT capacity_package (capacity_id, package_name, user_id, total_allowed, allowed, used)
VALUES (1, N'NAMA', 1, 30, 25, 5), (2, N'NAMA', 2, 10, 10, 0);
INSERT capacity_logs (user_id, capacity_id, capacity_package_id, package_name, allowed, used, change)
VALUES (1, 1, 1, N'NAMA', 30, 0, 30), (1, 1, 1, N'NAMA', 25, 5, -5), (2, 2, 2, N'NAMA', 10, 0, 10);
INSERT student_package_access (stu_user_id, owner_user_id, package_name, permission) VALUES (100, 1, N'AG', 1);
"""
SEED_NEW_FLOW = """
INSERT nama_assignment (stu_user_id, owner_user_id, source, snapshot_json) VALUES (100, 1, 'ordinary', N'{}');
INSERT nama_entitlement (assignment_id, stu_user_id, package_name, attempts_allowed, attempts_used) VALUES (1, 100, N'AG', 1, 1);
INSERT nama_package_attempt (stu_user_id, package_name, attempt_no, storage_kind, entitlement_id) VALUES (100, N'AG', 1, 'AG', 1);
INSERT purchase_order (order_id, purchaser_user_id, purchaser_role, purchaser_profile_id, idempotency_key,
    request_fingerprint, currency, total_amount_toman, price_schedule_version, state)
VALUES ('order-1', 1, 'ins', 1, 'key-1', REPLICATE('f', 64), 'IRT', 5000, 'v1', 'paid'),
       ('order-2', 2, 'sch', 1, 'key-2', REPLICATE('e', 64), 'IRT', 1000, 'v1', 'pending');
INSERT purchase_order_item (order_id, category, product_id, product_name, quantity, unit_price_toman, line_total_toman,
    currency, price_source, price_schedule_version) VALUES ('order-1', 'NAMA', 'NAMA', N'NAMA', 5, 1000, 5000, 'IRT', 's', 'v1');
INSERT payment_attempt (attempt_id, order_id, attempt_number, idempotency_key, amount_toman, currency, state)
VALUES ('attempt-1', 'order-1', 1, 'key-1', 5000, 'IRT', 'verified');
INSERT payment_verification (payment_attempt_id, order_id, provider, provider_reference, outcome, amount_toman, currency,
    verified, verified_at) VALUES (1, 'order-1', 'mellat', 'SYNTH-BANK-REF', 'succeeded', 5000, 'IRT', 1, SYSUTCDATETIME());
INSERT capacity_allocation (order_id, order_item_id, purchaser_user_id, capacity_package_id, product_id, quantity,
    idempotency_key, payment_verification_id) VALUES ('order-1', 1, 1, 1, 'NAMA', 5, 'key-1', 1);
"""


def _tool(name):
    found = shutil.which(name)
    if found:
        return found
    matches = sorted(Path(r"C:\Program Files\Microsoft SQL Server").glob(f"*/Tools/Binn/{name}"))
    assert matches, f"{name} was not found"
    return str(matches[-1])


def connect(database, autocommit=False):
    return pyodbc.connect(
        f"DRIVER={{ODBC Driver 17 for SQL Server}};SERVER=(localdb)\\{INSTANCE};DATABASE={database};Trusted_Connection=yes;",
        autocommit=autocommit,
        timeout=30,
    )


def run_sql(sql, database="AGB2B_COPY"):
    conn = connect(database, autocommit=True)
    try:
        cur = conn.cursor()
        cur.execute(sql)
        while cur.nextset():  # BACKUP and RESTORE finish only after all their messages are read
            pass
    finally:
        conn.close()


def snapshot(tables, database="AGB2B_COPY"):
    conn = connect(database, autocommit=True)
    try:
        return {
            t: [tuple(r) for r in conn.cursor().execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()] for t in tables
        }
    finally:
        conn.close()


def legacy_rows(database="AGB2B_COPY"):
    return snapshot(cleanup.LEGACY_TABLES, database)


def add_legacy(ids, log_ids, database="AGB2B"):
    for table, values in (("payment", ids), ("payment_log", log_ids)):
        for value in values:
            run_sql(
                f"SET IDENTITY_INSERT {table} ON; INSERT {table} (id, payment_id, user_id, phone, state, status, price, "
                f"saleReferenceId, message, token, product_data) VALUES ({value}, {value}, 1, N'09120000001', N'MellatSettle', "
                f"N'SUCCESS', 1000, N'SYNTH-BANK-REF', 'message', N'synthetic-token', N'{{}}'); SET IDENTITY_INSERT {table} OFF;",
                database,
            )


@pytest.fixture(scope="session")
def server():
    tool = _tool("SqlLocalDB.exe")
    existing = subprocess.run([tool, "info"], capture_output=True, text=True, check=True).stdout.split()
    assert INSTANCE not in existing, f"{INSTANCE} already exists; not touching it"
    # Not a pytest temporary folder: its owner-only permissions keep LocalDB out.
    folder = Path(tempfile.gettempdir()) / f"agb2b-legacy-payment-{uuid.uuid4().hex}"
    folder.mkdir()
    subprocess.run([tool, "create", INSTANCE, "-s"], check=True, capture_output=True)
    try:
        run_sql(
            f"CREATE DATABASE AGB2B ON (NAME = data, FILENAME = '{folder}\\src.mdf') "
            f"LOG ON (NAME = logs, FILENAME = '{folder}\\src.ldf')",
            "master",
        )
        conn = connect("AGB2B")
        cur = conn.cursor()
        db_creator.create_tables(conn, cur, db_creator.DEFAULT_TABLES)
        cur.execute(SEED)
        conn.commit()
        db_creator.create_purchase_schema(conn, cur)
        ensure_migration_log_table(conn, cur, False)
        for migration in nama_migration.NAMA_MIGRATIONS:
            migration.apply(conn, cur, False)
            mark_migration_applied(conn, cur, migration.name, False)
        cur.execute(SEED_NEW_FLOW)
        conn.commit()
        conn.close()
        yield folder
    finally:
        subprocess.run([tool, "stop", INSTANCE, "-k"], check=False, capture_output=True)
        subprocess.run([tool, "delete", INSTANCE], check=False, capture_output=True)
        shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def restore(server, monkeypatch):
    """Back up AGB2B and restore it as AGB2B_COPY, as Refresh does; bind the new generation."""

    def _restore(*, backup=None):
        path = backup or server / f"{uuid.uuid4().hex}.bak"
        if backup is None:
            run_sql(f"BACKUP DATABASE AGB2B TO DISK = '{path}' WITH COPY_ONLY, CHECKSUM, INIT", "master")
        run_sql(
            "IF DB_ID('AGB2B_COPY') IS NOT NULL ALTER DATABASE AGB2B_COPY SET SINGLE_USER WITH ROLLBACK IMMEDIATE; "
            f"RESTORE DATABASE AGB2B_COPY FROM DISK = '{path}' WITH REPLACE, CHECKSUM, RECOVERY, "
            f"MOVE 'data' TO '{server}\\copy.mdf', MOVE 'logs' TO '{server}\\copy.ldf'; "
            "ALTER DATABASE AGB2B_COPY SET MULTI_USER; ALTER DATABASE AGB2B_COPY SET ALLOW_SNAPSHOT_ISOLATION ON;",
            "master",
        )
        conn = connect("AGB2B_COPY", autocommit=True)
        name = conn.cursor().execute("SELECT CONVERT(nvarchar(128), SERVERPROPERTY('ServerName'))").fetchone()[0]
        monkeypatch.setenv("AG_REBUILD_EXPECTED_SERVER", name)
        monkeypatch.setenv("AG_REBUILD_EXPECTED_GENERATION", database_generation(conn))
        conn.close()
        return path

    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    monkeypatch.setenv("AG_REBUILD_EXPECTED_DATABASE", "AGB2B_COPY")
    monkeypatch.setenv("AG_FINAL_COPY_MODE", "1")
    return _restore


@pytest.fixture
def copy(restore):
    """A fresh AGB2B_COPY with 3 payment rows (with id gaps) and 2 payment_log rows."""
    run_sql("DELETE payment; DELETE payment_log", "AGB2B")
    add_legacy((2, 5, 40), (1, 9))
    restore()
    return restore


def plan(run=RUN):
    conn = connect("AGB2B_COPY")
    try:
        return cleanup.capture_plan(conn, workflow_id=run)
    finally:
        conn.close()


def apply(value, run=RUN, **kwargs):
    conn = connect("AGB2B_COPY")
    try:
        return cleanup.apply_plan(conn, value, workflow_id=run, **kwargs)
    finally:
        conn.close()


def verify(run=RUN):
    conn = connect("AGB2B_COPY")
    try:
        cleanup.verify(conn, workflow_id=run)
    finally:
        conn.close()


def assert_untouched(before_capacity, before_legacy):
    assert snapshot(CAPACITY_TABLES) == before_capacity
    assert legacy_rows() == before_legacy
    assert snapshot(["schema_migrations"])["schema_migrations"] == [
        row for row in snapshot(["schema_migrations"])["schema_migrations"] if not row[0].startswith("legacy_payments")
    ]


def test_clears_only_the_legacy_rows_and_leaves_the_source_alone(copy):
    source = snapshot((*CAPACITY_TABLES, *cleanup.LEGACY_TABLES), "AGB2B")
    before = snapshot(CAPACITY_TABLES)
    captured = plan()
    assert captured["tables"]["payment"]["rows"] == 3 and captured["tables"]["payment"]["max_id"] == 40
    assert len(legacy_rows()["payment"]) == 3, "planning deletes nothing"

    result = apply(captured)

    assert result["result"] == "cleared"
    assert result["protected_tables"] >= len(cleanup.PROTECTED_TABLES)
    assert legacy_rows() == {"payment": [], "payment_log": []}
    assert snapshot(CAPACITY_TABLES) == before
    assert len(before["purchase_order"]) == 2 and len(before["capacity_allocation"]) == 1
    assert snapshot((*CAPACITY_TABLES, *cleanup.LEGACY_TABLES), "AGB2B") == source
    verify()


def test_a_later_refresh_with_other_rows_or_none_needs_no_fixed_values(copy):
    apply(plan())
    run_sql("DELETE payment; DELETE payment_log", "AGB2B")
    add_legacy((7,), ())
    copy()
    assert len(legacy_rows()["payment"]) == 1, "a refresh brings the source rows back"
    assert apply(plan(OTHER_RUN), OTHER_RUN)["tables"]["payment"]["rows"] == 1
    verify(OTHER_RUN)

    run_sql("DELETE payment", "AGB2B")
    copy()
    assert apply(plan())["result"] == "cleared"
    verify()


def test_resume_after_the_commit_deletes_nothing_twice(copy):
    captured = plan()
    apply(captured)
    before = snapshot(CAPACITY_TABLES)
    assert apply(captured)["result"] == "already_cleared"
    assert snapshot(CAPACITY_TABLES) == before

    add_legacy((41,), (), "AGB2B_COPY")
    with pytest.raises(cleanup.LegacyPaymentError, match="appeared after"):
        apply(captured)
    with pytest.raises(cleanup.LegacyPaymentError, match="exist after the cleanup"):
        verify()
    assert len(legacy_rows()["payment"]) == 1, "an unexpected later row is never deleted"


def test_killed_during_the_deletion_rolls_back_and_can_be_resumed(copy, tmp_path):
    captured = plan()
    before, legacy = snapshot(CAPACITY_TABLES), legacy_rows()
    plan_file = tmp_path / "plan.json"
    plan_file.write_text(json.dumps(captured), encoding="utf-8")
    script = (
        "import json, sys, time\n"
        "sys.path.insert(0, 'tests/sqlserver')\n"
        "import legacy_payment_cleanup_localdb as t\n"
        "def hang(cur):\n    print('DELETED', flush=True)\n    time.sleep(60)\n"
        "t.apply(json.load(open(sys.argv[1])), after_delete=hang)\n"
    )
    process = subprocess.Popen([sys.executable, "-c", script, str(plan_file)], stdout=subprocess.PIPE, text=True)
    assert process.stdout.readline().strip() == "DELETED"
    process.kill()
    process.wait()

    for _ in range(40):
        try:
            assert_untouched(before, legacy)
            result = apply(captured)
            break
        except cleanup.LegacyPaymentError as exc:  # the dead session still holds the runner lock
            assert "holds the SQL lock" in str(exc)
            time.sleep(0.5)
    assert result["result"] == "cleared"
    assert snapshot(CAPACITY_TABLES) == before
    verify()


def test_a_failure_after_the_deletion_rolls_back(copy):
    captured, before, legacy = plan(), snapshot(CAPACITY_TABLES), legacy_rows()
    with pytest.raises(pyodbc.Error):
        apply(captured, after_delete=lambda cur: cur.execute("SELECT 1 / 0").fetchall())
    assert_untouched(before, legacy)
    with pytest.raises(cleanup.LegacyPaymentError, match="no cleanup marker"):
        verify()


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE capacity_package SET allowed = allowed + CASE user_id WHEN 1 THEN 1 ELSE -1 END",
        'UPDATE stu SET access = N\'{"ag":{"permission":1,"limit":0}}\'',
        "UPDATE stu SET first_name = N'synthetic'",
        "DELETE TOP (1) FROM capacity_logs",
        "UPDATE nama_entitlement SET attempts_allowed = 2",
        "UPDATE purchase_order SET state = 'failed' WHERE order_id = 'order-2'",
        "UPDATE nama_price_state SET revision = 1",
    ],
)
def test_any_protected_change_rolls_everything_back(copy, change):
    captured, before, legacy = plan(), snapshot(CAPACITY_TABLES), legacy_rows()
    with pytest.raises(cleanup.LegacyPaymentError, match="protected tables changed"):
        apply(captured, after_delete=lambda cur: cur.execute(change))
    assert_untouched(before, legacy)


@pytest.mark.parametrize(
    "drift",
    [
        "UPDATE payment SET price = price + 1 WHERE id = 5",
        "UPDATE payment SET token = N'Synthetic-token' WHERE id = 5",
        "UPDATE payment_log SET result = N'' WHERE id = 1",
        "DELETE payment WHERE id = 40",
        "INSERT payment_log (payment_id, user_id, phone) VALUES (1, 1, N'0')",
    ],
)
def test_rows_changed_after_the_plan_are_not_deleted(copy, drift):
    captured = plan()
    run_sql(drift)
    before, legacy = snapshot(CAPACITY_TABLES), legacy_rows()
    with pytest.raises(cleanup.LegacyPaymentError, match="changed after they were planned"):
        apply(captured)
    assert_untouched(before, legacy)


def test_evidence_of_another_restore_or_run_is_rejected(copy, monkeypatch):
    captured = plan()
    with pytest.raises(cleanup.LegacyPaymentError, match="another run or restore"):
        apply(captured, OTHER_RUN)
    with pytest.raises(cleanup.LegacyPaymentError, match="changed after it was written"):
        apply({**captured, "generation": "c" * 64})

    stale = cleanup.os.environ["AG_REBUILD_EXPECTED_GENERATION"]
    copy()  # the same rows, but another restore
    before, legacy = snapshot(CAPACITY_TABLES), legacy_rows()
    with pytest.raises(cleanup.LegacyPaymentError, match="another run or restore"):
        apply(captured)
    monkeypatch.setenv("AG_REBUILD_EXPECTED_GENERATION", stale)
    with pytest.raises(RuntimeError, match="generation or restore history changed"):
        apply(captured)
    assert_untouched(before, legacy)


def test_another_database_or_server_is_refused(copy, monkeypatch):
    captured = plan()
    source = legacy_rows("AGB2B")
    conn = connect("AGB2B")
    with pytest.raises(RuntimeError, match="actual SQL Server/database differs"):
        cleanup.apply_plan(conn, captured, workflow_id=RUN)
    conn.close()
    monkeypatch.setenv("AG_REBUILD_EXPECTED_SERVER", "ANOTHER-SERVER")
    with pytest.raises(RuntimeError, match="actual SQL Server/database differs"):
        apply(captured)
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B")
    with pytest.raises(cleanup.LegacyPaymentError, match="did not bind"):
        apply(captured)
    assert legacy_rows("AGB2B") == source and len(source["payment"]) == 3


@pytest.mark.parametrize(
    ("create", "reason"),
    [
        ("CREATE TABLE extra (id INT REFERENCES payment(id))", "foreign_key"),
        ("CREATE TRIGGER trg_extra ON payment AFTER DELETE AS UPDATE capacity_package SET allowed = 0", "trigger"),
        ("CREATE VIEW extra_view AS SELECT id FROM dbo.payment_log", "database_code"),
        ("DROP TABLE nama_attempt_quality; DROP TABLE nama_package_attempt", "required tables are missing"),
    ],
)
def test_unexpected_dependencies_stop_both_steps(copy, create, reason):
    captured = plan()
    run_sql(create)
    legacy = legacy_rows()
    for step in (plan, lambda: apply(captured)):
        with pytest.raises(cleanup.LegacyPaymentError, match=reason):
            step()
    assert legacy_rows() == legacy


def test_locks_time_out_and_block_capacity_writers(copy):
    captured, before, legacy = plan(), snapshot(CAPACITY_TABLES), legacy_rows()
    holder = connect("AGB2B_COPY")
    holder.cursor().execute("UPDATE capacity_package SET used = used WHERE user_id = 1")
    with pytest.raises(pyodbc.Error, match="1222"):
        apply(captured, lock_timeout_ms=500)
    holder.rollback()
    holder.close()
    assert_untouched(before, legacy)

    blocked = []

    def write_meanwhile(_cur):
        for sql in (
            "UPDATE capacity_package SET allowed = 0",
            "INSERT payment (payment_id, user_id, phone) VALUES (1, 1, '0')",
        ):
            with pytest.raises(pyodbc.Error, match="1222"):
                run_sql(f"SET LOCK_TIMEOUT 500; {sql}")
            blocked.append(sql)

    assert apply(captured, after_delete=write_meanwhile)["result"] == "cleared"
    assert len(blocked) == 2
    assert snapshot(CAPACITY_TABLES) == before


def test_another_migration_runner_is_refused(copy):
    captured, legacy = plan(), legacy_rows()
    runner = connect("AGB2B_COPY", autocommit=True)
    runner.cursor().execute(
        f"EXEC sys.sp_getapplock @Resource = N'{cleanup.APPLICATION_LOCK}', @LockMode = 'Exclusive', "
        "@LockOwner = 'Session', @LockTimeout = 0, @DbPrincipal = 'public'"
    )
    with pytest.raises(cleanup.LegacyPaymentError, match="holds the SQL lock"):
        apply(captured)
    runner.close()
    assert legacy_rows() == legacy


def test_the_command_line_prints_and_saves_no_private_data(copy, tmp_path):
    lines, path = [], tmp_path / "plan.json"
    common = ["--workflow-id", RUN]
    options = dict(connect=lambda: connect("AGB2B_COPY"), printer=lines.append)
    assert cleanup.main(["--plan", *common, "--plan-file", str(path)], **options) == 0
    saved = path.read_text(encoding="utf-8")
    assert cleanup.main(["--apply", "--confirm-verified-backup", *common, "--plan-file", str(path)], **options) == 0
    assert cleanup.main(["--apply", "--confirm-verified-backup", *common, "--plan-file", str(path)], **options) == 0
    assert cleanup.main(["--verify", *common], **options) == 0
    assert [line.split()[0] for line in lines] == [
        "LEGACY_PAYMENTS_PLANNED",
        "LEGACY_PAYMENTS_CLEARED",
        "LEGACY_PAYMENTS_ALREADY_CLEARED",
        "LEGACY_PAYMENTS_VERIFIED",
    ]
    assert not any(secret in saved + "\n".join(lines) for secret in PRIVATE)
