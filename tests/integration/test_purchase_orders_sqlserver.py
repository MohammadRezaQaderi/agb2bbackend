"""Opt-in concurrency tests for an empty, disposable SQL Server database.

Run only with AGB2B_DISPOSABLE_SQLSERVER_TEST_URL set to a dedicated database
whose name ends in `_disposable`, plus the exact destructive-test confirmation
variable below. These tests create and drop the ORM test schema.
"""

from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from helper.db.sqlalchemy.base import Base
from helper.db.sqlalchemy.models import (
    CapacityAllocation,
    CapacityPackage,
    Institute,
    PaymentVerification,
    PurchaseOrder,
    User,
)
from services import purchase_orders
from services.payment_foundation import VerifiedPayment

_CONFIRMATION = "I_WILL_DROP_THIS_EMPTY_DISPOSABLE_DATABASE"
_REDIRECT_HOSTS = {"mock": {"payment.test.invalid"}}


@pytest.fixture
def sqlserver_sessions():
    url = os.getenv("AGB2B_DISPOSABLE_SQLSERVER_TEST_URL")
    confirmation = os.getenv("AGB2B_CONFIRM_DISPOSABLE_SQLSERVER_TESTS")
    if not url or confirmation != _CONFIRMATION:
        pytest.skip("Dedicated disposable SQL Server URL and explicit drop confirmation are required.")

    engine = create_engine(url, pool_pre_ping=True, pool_size=8)
    if engine.dialect.name != "mssql":
        engine.dispose()
        pytest.fail("SQL Server integration URL must use the mssql dialect.")
    schema_created = False
    try:
        with engine.connect() as connection:
            database_name = connection.execute(text("SELECT DB_NAME()")).scalar_one()
            if not database_name.lower().endswith("_disposable"):
                pytest.fail("Refusing SQL Server integration: database name must end with _disposable.")
            table_count = connection.execute(
                text("SELECT COUNT(*) FROM sys.tables WHERE is_ms_shipped = 0")
            ).scalar_one()
            if table_count:
                pytest.fail("Refusing SQL Server integration: disposable database is not empty.")

        schema_created = True
        Base.metadata.create_all(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        with sessions.begin() as session:
            session.add(User(user_id=101, phone="09120000001", password="unused", role="ins"))
            session.add(Institute(user_id=101, ins_id=1001, name="Disposable concurrency test"))
        yield sessions
    finally:
        if schema_created:
            Base.metadata.drop_all(engine)
        engine.dispose()


def _prepare_order(sessions, items, key: str):
    with sessions.begin() as session:
        order = purchase_orders.create_purchase_order(
            session,
            {"user_id": 101, "role": "ins"},
            items,
            key,
        )
        attempt = purchase_orders.create_payment_attempt(
            session, order.order_id, {"user_id": 101, "role": "ins"}, f"attempt-{key}"
        )
        initialization = purchase_orders.record_payment_initialization(
            session,
            order.order_id,
            attempt.attempt_id,
            {"user_id": 101, "role": "ins"},
            purchase_orders.PaymentInitialization(
                provider="mock",
                provider_payment_id=f"ref-{uuid4()}",
                redirect_url=f"https://payment.test.invalid/{uuid4()}",
            ),
            provider_redirect_hosts=_REDIRECT_HOSTS,
        )
        attempt_id = initialization.attempt.attempt_id
        provider_reference = initialization.attempt.provider_payment_id
        order_id = order.order_id
        total = order.total_amount_toman
    return purchase_orders.VerifiedPaymentEvidence(
        payment=VerifiedPayment(True, total, "IRT", provider_reference),
        provider="mock",
        order_id=order_id,
        payment_attempt_id=attempt_id,
        verified_at=datetime.utcnow(),
    )


def _race_two(sessions, evidence):
    barrier = threading.Barrier(2)

    def worker():
        barrier.wait(timeout=15)
        return purchase_orders.finalize_verified_payment_with_retry(sessions, evidence)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return list(pool.map(lambda _index: worker(), range(2)))


def test_sqlserver_concurrent_duplicate_callback_allocates_same_order_once(sqlserver_sessions):
    evidence = _prepare_order(
        sqlserver_sessions,
        [{"category": "AG", "product_id": "AG", "quantity": 10}],
        f"same-order-{uuid4()}",
    )
    assert _race_two(sqlserver_sessions, evidence) == [evidence.order_id, evidence.order_id]

    with sqlserver_sessions() as session:
        order = session.execute(select(PurchaseOrder).where(PurchaseOrder.order_id == evidence.order_id)).scalar_one()
        capacity = session.execute(
            select(CapacityPackage).where(
                CapacityPackage.user_id == 101,
                CapacityPackage.package_name == "AG",
            )
        ).scalar_one()
        assert order.state == "paid"
        assert capacity.allowed == capacity.total_allowed == 10
        assert (
            session.execute(
                select(func.count())
                .select_from(CapacityAllocation)
                .where(CapacityAllocation.order_id == evidence.order_id)
            ).scalar_one()
            == 1
        )
        assert (
            session.execute(
                select(func.count())
                .select_from(PaymentVerification)
                .where(PaymentVerification.order_id == evidence.order_id)
            ).scalar_one()
            == 1
        )


def test_sqlserver_two_orders_serialize_creation_of_same_missing_capacity_key(sqlserver_sessions):
    first = _prepare_order(
        sqlserver_sessions,
        [{"category": "PSY", "product_id": "PSY_NEO", "quantity": 10}],
        f"same-key-a-{uuid4()}",
    )
    second = _prepare_order(
        sqlserver_sessions,
        [{"category": "PSY", "product_id": "PSY_NEO", "quantity": 20}],
        f"same-key-b-{uuid4()}",
    )
    barrier = threading.Barrier(2)

    def worker(evidence):
        barrier.wait(timeout=15)
        return purchase_orders.finalize_verified_payment_with_retry(sqlserver_sessions, evidence)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(worker, (first, second)))
    assert set(results) == {first.order_id, second.order_id}

    with sqlserver_sessions() as session:
        capacity_rows = (
            session.execute(
                select(CapacityPackage).where(
                    CapacityPackage.user_id == 101,
                    CapacityPackage.package_name == "PSY_NEO",
                )
            )
            .scalars()
            .all()
        )
        assert len(capacity_rows) == 1
        assert capacity_rows[0].allowed == capacity_rows[0].total_allowed == 30
        assert (
            session.execute(
                select(func.count()).select_from(CapacityAllocation).where(CapacityAllocation.product_id == "PSY_NEO")
            ).scalar_one()
            == 2
        )


def test_sqlserver_package_wide_ag_scl_and_psy_keys_remain_separate(sqlserver_sessions):
    evidence = _prepare_order(
        sqlserver_sessions,
        [
            {"category": "AG", "product_id": "AG", "quantity": 10},
            {"category": "SCL", "product_id": "SCL", "quantity": 20},
            {"category": "PSY", "product_id": "PSY_ANX", "quantity": 10},
            {"category": "PSY", "product_id": "PSY_NEO", "quantity": 10},
        ],
        f"key-isolation-{uuid4()}",
    )
    assert purchase_orders.finalize_verified_payment_with_retry(sqlserver_sessions, evidence) == evidence.order_id

    with sqlserver_sessions() as session:
        capacities = {
            row.package_name: row.allowed
            for row in session.execute(select(CapacityPackage).where(CapacityPackage.user_id == 101)).scalars()
        }
        assert {key: capacities[key] for key in ("AG", "SCL", "PSY_ANX", "PSY_NEO")} == {
            "AG": 10,
            "SCL": 20,
            "PSY_ANX": 10,
            "PSY_NEO": 10,
        }


def test_sqlserver_partial_failure_rolls_back_verification_order_and_capacity(sqlserver_sessions, monkeypatch):
    evidence = _prepare_order(
        sqlserver_sessions,
        [
            {"category": "AG", "product_id": "AG", "quantity": 10},
            {"category": "SCL", "product_id": "SCL", "quantity": 10},
        ],
        f"rollback-{uuid4()}",
    )
    original = purchase_orders._locked_capacity
    calls = 0

    def fail_after_one(session, user_id, product_id):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("Injected failure after first capacity update")
        return original(session, user_id, product_id)

    monkeypatch.setattr(purchase_orders, "_locked_capacity", fail_after_one)
    with pytest.raises(RuntimeError, match="Injected failure"):
        purchase_orders.finalize_verified_payment_with_retry(sqlserver_sessions, evidence)
    monkeypatch.setattr(purchase_orders, "_locked_capacity", original)

    with sqlserver_sessions() as session:
        order = session.execute(select(PurchaseOrder).where(PurchaseOrder.order_id == evidence.order_id)).scalar_one()
        assert order.state == "pending"
        assert (
            session.execute(
                select(func.count())
                .select_from(PaymentVerification)
                .where(PaymentVerification.order_id == evidence.order_id)
            ).scalar_one()
            == 0
        )
        assert (
            session.execute(
                select(func.count())
                .select_from(CapacityAllocation)
                .where(CapacityAllocation.order_id == evidence.order_id)
            ).scalar_one()
            == 0
        )
        assert session.execute(select(CapacityPackage).where(CapacityPackage.user_id == 101)).scalars().all() == []


def test_sqlserver_retry_wrapper_recovers_from_injected_deadlock(sqlserver_sessions, monkeypatch):
    original = purchase_orders.finalize_verified_payment
    fake_evidence = SimpleNamespace(order_id="simulated-deadlock-retry")
    calls = 0

    def deadlock_once(session, evidence):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise DBAPIError("UPDATE", {}, Exception("[SQL Server] (1205) deadlock victim"))
        return SimpleNamespace(order_id=evidence.order_id)

    monkeypatch.setattr(purchase_orders, "finalize_verified_payment", deadlock_once)
    delays = []
    assert (
        purchase_orders.finalize_verified_payment_with_retry(
            sqlserver_sessions,
            fake_evidence,
            retry_delay_seconds=0.01,
            sleep=delays.append,
        )
        == fake_evidence.order_id
    )
    assert calls == 2
    assert delays == [0.01]
    monkeypatch.setattr(purchase_orders, "finalize_verified_payment", original)
