"""The whole payment lifecycle, and its races, on a disposable SQL Server LocalDB.

Not collected by a plain pytest run, because it needs Windows and LocalDB. CI runs it as:
    python -m pytest tests/sqlserver/payment_lifecycle_localdb.py
It creates its own LocalDB instance and removes it. All rows are synthetic and the bank is fake.
Every test of tests/test_payment_lifecycle.py and tests/test_mellat_test_mode.py runs here too, on the real purchase schema.
"""

import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pyodbc
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import test_payment_lifecycle as lifecycle
from test_mellat_test_mode import *  # noqa: F403 - collects its tests here
from test_payment_lifecycle import *  # noqa: F403 - collects its tests here

from helper import nama_pricing
from helper.db import db_creator, live_migration, nama_migration
from services import purchase_orders

pyodbc.pooling = False
INSTANCE = "AGB2BPaymentLifecycleTest"
PURCHASE_TABLES = (
    "capacity_allocation",
    "payment_verification",
    "payment_attempt",
    "purchase_order_item",
    "purchase_order",
)
OTHER_TABLES = ("capacity_logs", "capacity_package", "capacity", "api_logs", "tokens", "ins", "sch", "users")


def url():
    return (
        f"DRIVER={{ODBC Driver 17 for SQL Server}};SERVER=(localdb)\\{INSTANCE};"
        "DATABASE=AGB2B_COPY;Trusted_Connection=yes;"
    )


@pytest.fixture(scope="module")
def server():
    found = shutil.which("SqlLocalDB.exe")
    tool = found or str(sorted(Path(r"C:\Program Files\Microsoft SQL Server").glob("*/Tools/Binn/SqlLocalDB.exe"))[-1])
    existing = subprocess.run([tool, "info"], capture_output=True, text=True, check=True).stdout.split()
    assert INSTANCE not in existing, f"{INSTANCE} already exists; not touching it"
    folder = Path(tempfile.gettempdir()) / f"agb2b-payment-{uuid.uuid4().hex}"
    folder.mkdir()
    subprocess.run([tool, "create", INSTANCE, "-s"], check=True, capture_output=True)
    try:
        master = pyodbc.connect(url().replace("AGB2B_COPY", "master"), autocommit=True, timeout=60)
        master.execute(
            f"CREATE DATABASE AGB2B_COPY ON (NAME = data, FILENAME = '{folder}\\copy.mdf') "
            f"LOG ON (NAME = logs, FILENAME = '{folder}\\copy.ldf')"
        )
        master.close()
        connection = pyodbc.connect(url(), timeout=30)
        cursor = connection.cursor()
        db_creator.create_tables(connection, cursor, db_creator.DEFAULT_TABLES)
        db_creator.create_purchase_schema(connection, cursor)
        live_migration.ensure_migration_log_table(connection, cursor, False)
        for migration in nama_migration.NAMA_MIGRATIONS:
            migration.apply(connection, cursor, False)
        # No price is published here; without this row the configured synthetic price applies.
        cursor.execute("DELETE dbo.nama_price_state")
        connection.commit()
        connection.close()
        yield
    finally:
        subprocess.run([tool, "stop", INSTANCE, "-k"], check=False, capture_output=True)
        subprocess.run([tool, "delete", INSTANCE], check=False, capture_output=True)
        shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def shop(server, monkeypatch):
    """Replaces the SQLite fixture. Orders can't be deleted, so the purchase tables are made anew."""
    connection = pyodbc.connect(url(), timeout=30)
    cursor = connection.cursor()
    for table in PURCHASE_TABLES:
        cursor.execute(f"DROP TABLE dbo.{table}")
    for table in OTHER_TABLES:
        cursor.execute(f"DELETE dbo.{table}")
    connection.commit()
    db_creator.create_purchase_schema(connection, cursor)
    nama_migration.migration_allow_nama_order_items(connection, cursor, False)
    connection.commit()
    connection.close()
    engine = create_engine("mssql+pyodbc://", creator=lambda: pyodbc.connect(url(), timeout=30), hide_parameters=True)
    yield lifecycle.open_shop(engine, monkeypatch)
    nama_pricing.reset_cache()
    engine.dispose()


def test_a_second_start_waits_while_the_bank_issues_the_first_link(shop, monkeypatch):
    first, second = shop.order(lifecycle.SCL, key="tab-1"), shop.order(lifecycle.SCL, key="tab-2")
    at_the_bank, answer_now = threading.Event(), threading.Event()
    original = shop.bank.bpPayRequest

    def slow(**kwargs):
        at_the_bank.set()
        assert answer_now.wait(30)
        return original(**kwargs)

    monkeypatch.setattr(shop.bank, "bpPayRequest", slow)
    with ThreadPoolExecutor(2) as pool:
        winner = pool.submit(shop.start, first)
        assert at_the_bank.wait(30)
        loser = pool.submit(shop.start, second)
        time.sleep(2)
        assert not loser.done(), "the second start did not wait for the account lock"
        answer_now.set()
        assert winner.result(30)["tracking_code"]
        assert lifecycle.OPEN in loser.result(30)["error"]
    assert shop.bank.issued == 1
    assert lifecycle.books()["orders"][second] == "draft"


def test_a_claim_waits_for_a_start_that_was_first(shop):
    draft = shop.order(lifecycle.SCL, key="tab-2")
    order_id, attempt, ref = shop.started(lifecycle.AG)
    shop.bank.on["verify"] = "61"
    with Session(shop_engine()) as session, session.begin(), ThreadPoolExecutor(1) as pool:
        purchase_orders._lock_account(session, 41)
        answer = pool.submit(shop.callback, attempt, ref)
        time.sleep(2)
        assert not answer.done() and shop.bank.calls == []
        session.commit()
        assert answer.result(30) == ("verification_pending", order_id)
    assert lifecycle.UNCERTAIN in shop.start(draft)["error"]


def test_an_account_lock_does_not_stop_other_accounts_or_sign_in(shop):
    with Session(shop_engine()) as session, session.begin():
        purchase_orders._lock_account(session, 41)
        with Session(shop_engine()) as other, other.begin():
            other.execute(text("SET LOCK_TIMEOUT 3000"))
            assert other.execute(text("SELECT phone FROM users WHERE user_id = 41")).scalar_one()
            purchase_orders._lock_account(other, 42)


def shop_engine():
    return lifecycle.session_module.get_engine()


@pytest.mark.parametrize(
    "scenario",
    [
        lifecycle.test_starts_racing_an_unclear_callback_never_pay_after_it,
        lifecycle.test_only_one_of_many_concurrent_starts_gets_a_bank_page,
        lifecycle.test_concurrent_starts_of_one_order_share_its_bank_page,
        lifecycle.test_a_forged_cancellation_racing_the_real_payment_does_not_lose_it,
    ],
)
@pytest.mark.parametrize("snapshot", ["ON", "OFF"])
def test_races_with_and_without_row_versioning(shop, snapshot, scenario):
    """Neither isolation setting lets a start succeed after the claim, and nothing deadlocks."""
    connection = pyodbc.connect(url().replace("AGB2B_COPY", "master"), autocommit=True, timeout=30)
    connection.execute(f"ALTER DATABASE AGB2B_COPY SET READ_COMMITTED_SNAPSHOT {snapshot} WITH ROLLBACK IMMEDIATE")
    connection.close()
    shop_engine().dispose()
    scenario(shop)
