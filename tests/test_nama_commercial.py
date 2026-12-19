"""NAMA-04 commercial cutover: NAMA is the only product, priced only by configuration."""

from __future__ import annotations

import pytest
from sqlalchemy import select

import config
from helper.assessment_pricing import ProductUnavailableError, quote_purchase_cart
from helper.db.sqlalchemy.models import CapacityLog, CapacityPackage
from services import purchase_gateway, purchase_orders
from tests.test_purchase_orders import evidence, purchaser, session, start_attempt  # noqa: F401

NAMA_ITEM = [{"category": "NAMA", "product_id": "NAMA", "quantity": 3}]
AG_ITEM = [{"category": "AG", "product_id": "AG", "quantity": 10}]


@pytest.fixture()
def nama_on(monkeypatch):
    # Environment pricing (before the staged pricing step); database pricing: test_admin_pricing.
    monkeypatch.setattr("helper.nama_pricing.tables_ready", lambda bind=None: False)
    monkeypatch.setattr(config, "NAMA_ENABLED", True)
    monkeypatch.setattr(config, "NAMA_UNIT_PRICE_TOMAN", None)


def test_price_configuration_contract():
    assert config._nama_unit_price("") is None
    assert config._nama_unit_price("0") is None
    assert config._nama_unit_price("-5") is None
    assert config._nama_unit_price("12.5") is None
    assert config._nama_unit_price(" 450000 ") == 450000


def test_without_a_price_nama_checkout_stays_closed(nama_on):
    with pytest.raises(ProductUnavailableError):
        quote_purchase_cart(NAMA_ITEM)
    response = purchase_gateway.create_purchase_order_action({"items": NAMA_ITEM}, {"user_id": 101, "role": "ins"})
    assert "قیمت نما" in str(response)


def test_old_products_are_closed_under_nama(nama_on, monkeypatch):
    monkeypatch.setattr(config, "NAMA_UNIT_PRICE_TOMAN", 1000)
    for items in (AG_ITEM, [{"category": "PSY", "product_id": "PSY_ANX", "quantity": 10}], NAMA_ITEM + AG_ITEM):
        with pytest.raises(ValueError):
            quote_purchase_cart(items)


def test_nama_cannot_be_bought_before_cutover(monkeypatch):
    monkeypatch.setattr(config, "NAMA_ENABLED", False)
    monkeypatch.setattr(config, "NAMA_UNIT_PRICE_TOMAN", 1000)
    with pytest.raises(ProductUnavailableError):
        quote_purchase_cart(NAMA_ITEM)


def test_priced_nama_order_credits_the_ordinary_balance_once(session, nama_on, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "NAMA_UNIT_PRICE_TOMAN", 450_000)
    order = purchase_orders.create_purchase_order(session, purchaser(), NAMA_ITEM, "nama-order-1")
    assert order.total_amount_toman == 1_350_000
    assert order.price_schedule_version == "nama-unit-450000"
    attempt = start_attempt(session, order)
    proof = evidence(order, attempt)
    purchase_orders.finalize_verified_payment(session, proof)
    purchase_orders.finalize_verified_payment(session, proof)  # replayed callback
    row = session.execute(select(CapacityPackage).where(CapacityPackage.package_name == "NAMA")).scalars().one()
    assert (row.allowed, row.total_allowed, row.used) == (3, 3, 0)
    assert row.capacity_id is not None  # same capacity parent as admin charges
    assert session.execute(select(CapacityLog.change).where(CapacityLog.package_name == "NAMA")).scalars().all() == [3]


def test_legacy_orders_cannot_be_paid_or_allocated_after_cutover(session, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "NAMA_ENABLED", False)
    order = purchase_orders.create_purchase_order(session, purchaser(), AG_ITEM, "legacy-order-1")
    attempt = start_attempt(session, order)
    monkeypatch.setattr(config, "NAMA_ENABLED", True)
    with pytest.raises(purchase_orders.OrderConflictError):
        purchase_orders.finalize_verified_payment(session, evidence(order, attempt))
    with pytest.raises(purchase_orders.OrderConflictError):
        purchase_orders.create_payment_attempt(session, order.order_id, purchaser(), "another-key")
    assert session.execute(select(CapacityPackage)).scalars().all() == []


def test_paid_legacy_order_replay_after_cutover_adds_nothing(session, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "NAMA_ENABLED", False)
    order = purchase_orders.create_purchase_order(session, purchaser(), AG_ITEM, "legacy-order-2")
    attempt = start_attempt(session, order)
    proof = evidence(order, attempt)
    purchase_orders.finalize_verified_payment(session, proof)
    before = [(row.package_name, row.allowed) for row in session.execute(select(CapacityPackage)).scalars()]
    monkeypatch.setattr(config, "NAMA_ENABLED", True)
    purchase_orders.finalize_verified_payment(session, proof)  # idempotent replay, no new capacity
    after = [(row.package_name, row.allowed) for row in session.execute(select(CapacityPackage)).scalars()]
    assert after == before


def test_purchase_does_not_depend_on_the_account_policy(session, nama_on, monkeypatch):  # noqa: F811
    from helper.db.sqlalchemy.models import NamaAccountPolicy

    monkeypatch.setattr(config, "NAMA_UNIT_PRICE_TOMAN", 450_000)
    session.add(
        NamaAccountPolicy(owner_user_id=101, ag_allowed=0, scl_allowed=0, psy_default_allowed=0, psy_rules_json="{}")
    )
    session.flush()
    order = purchase_orders.create_purchase_order(session, purchaser(), NAMA_ITEM, "nama-order-policy")
    attempt = start_attempt(session, order)
    purchase_orders.finalize_verified_payment(session, evidence(order, attempt))
    row = session.execute(select(CapacityPackage).where(CapacityPackage.package_name == "NAMA")).scalars().one()
    assert (row.allowed, row.total_allowed) == (3, 3)  # quantity only; the policy is untouched
    policy = session.execute(select(NamaAccountPolicy)).scalars().one()
    assert (policy.ag_allowed, policy.scl_allowed) == (0, 0)
