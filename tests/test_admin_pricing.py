"""NAMA-07.1 admin-managed NAMA pricing: drafts, guarded activation, precedence over the
environment, concurrency and order price snapshots. Synthetic prices only."""

from __future__ import annotations

import threading

import pytest
from sqlalchemy import select, update

import config
from helper import nama_pricing
from helper.assessment_pricing import ProductUnavailableError, quote_purchase_cart
from helper.db.sqlalchemy.models import (
    AdminLog,
    Institute,
    NamaPriceActivation,
    NamaPriceState,
    PurchaseOrder,
    PurchaseOrderItem,
)
from helper.db.sqlalchemy.session import create_session
from services import purchase_gateway, purchase_orders
from tests.test_admin_panel import ADMIN_TOKEN, api, call, data, session_token  # noqa: F401
from tests.test_nama_core import INS, db, q  # noqa: F401

TIERS = [
    {"min_quantity": 1, "unit_price_toman": 520_000},
    {"min_quantity": 10, "unit_price_toman": 490_000},
    {"min_quantity": 25, "unit_price_toman": 460_000},
    {"min_quantity": 50, "unit_price_toman": 430_000},
    {"min_quantity": 100, "unit_price_toman": 400_000},
]
NAMA_ITEM = [{"category": "NAMA", "product_id": "NAMA", "quantity": 12}]


@pytest.fixture()
def priced(api, db, monkeypatch):  # noqa: F811
    """Pricing schema migrated: the state row exists, unconfigured."""
    nama_pricing.reset_cache()
    session = create_session()
    session.add(NamaPriceState(id=1, active_schedule_id=None, revision=0))
    session.commit()
    session.close()
    yield session_token(api)
    nama_pricing.reset_cache()


def overview(api, token):  # noqa: F811
    return data(call(api, token, "ag_admin_get_pricing"))


def draft(api, token, tiers=TIERS, note=None):  # noqa: F811
    return data(call(api, token, "ag_admin_save_pricing_draft", {"tiers": tiers, "note": note}))


def activate(api, token, schedule_id, revision, key):  # noqa: F811
    return call(
        api,
        token,
        "ag_admin_activate_pricing",
        {"schedule_id": schedule_id, "expected_revision": revision, "request_key": key},
    )


def purchaser():
    return {"user_id": INS, "role": "ins", "phone": "09110000001"}


# ----------------------------------------------------------------------------- lifecycle


def test_migrated_pricing_starts_unconfigured_and_closed(api, priced):  # noqa: F811
    pricing = overview(api, priced)
    assert pricing["managed"] is True and pricing["configured"] is False
    assert pricing["checkout_open"] is False and pricing["revision"] == 0 and pricing["source"] is None
    with pytest.raises(ProductUnavailableError):
        quote_purchase_cart(NAMA_ITEM)


def test_draft_is_saved_but_not_active_until_published(api, priced, db):  # noqa: F811
    saved = draft(api, priced, note="پیش‌نویس آزمایشی")
    assert saved["version"] == f"nama-schedule-{saved['schedule_id']}"
    assert [tier["max_quantity"] for tier in saved["tiers"]] == [9, 24, 49, 99, None]
    pricing = overview(api, priced)
    assert pricing["configured"] is False and pricing["drafts"][0]["schedule_id"] == saved["schedule_id"]

    published = data(activate(api, priced, saved["schedule_id"], 0, "publish-0001"))
    assert published == {
        **published,
        "revision": 1,
        "active_schedule_id": saved["schedule_id"],
        "previous_schedule_id": None,
    }
    assert published["checkout_open"] is True
    pricing = overview(api, priced)
    assert pricing["configured"] is True and pricing["source"] == "database"
    assert pricing["activated_by"] == "panel_admin" and pricing["history"][0]["new_schedule_id"] == saved["schedule_id"]
    quote = quote_purchase_cart(NAMA_ITEM)
    assert quote["items"][0]["unit_price_toman"] == 490_000  # 12 falls in the 10..24 tier


def test_invalid_tables_are_rejected_and_never_stored(api, priced):  # noqa: F811
    for tiers in (
        [{"min_quantity": 2, "unit_price_toman": 5}],
        [{"min_quantity": 1, "unit_price_toman": 0}],
        [{"min_quantity": 1, "unit_price_toman": 5}, {"min_quantity": 1, "unit_price_toman": 4}],
        [
            {"min_quantity": 1, "unit_price_toman": 5},
            {"min_quantity": 20, "unit_price_toman": 4},
            {"min_quantity": 10, "unit_price_toman": 3},
        ],
        [{"min_quantity": 1, "unit_price_toman": 5.5}],
        [{"min_quantity": 1, "unit_price_toman": "5"}],
        [{"min_quantity": 1, "unit_price_toman": nama_pricing.MAX_UNIT_PRICE_TOMAN + 1}],
        [{"min_quantity": i + 1, "unit_price_toman": 9} for i in range(6)],
        [],
    ):
        response = call(api, priced, "ag_admin_save_pricing_draft", {"tiers": tiers})
        assert response.get("error_code") == "invalid", tiers
    assert overview(api, priced)["drafts"] == []


def test_publication_is_idempotent_and_conflicts_are_rejected(api, priced, db):  # noqa: F811
    first, second = draft(api, priced)["schedule_id"], draft(api, priced, TIERS[:2])["schedule_id"]
    assert data(activate(api, priced, first, 0, "publish-0001"))["revision"] == 1
    replay = data(activate(api, priced, first, 0, "publish-0001"))
    assert replay["replayed"] is True and replay["revision"] == 1
    # A second admin still looking at revision 0 cannot overwrite the newer publication.
    stale = activate(api, priced, second, 0, "publish-0002")
    assert stale["error_code"] == "conflict"
    assert activate(api, priced, first, 1, "publish-0003")["error_code"] == "unchanged"
    assert activate(api, priced, second, 1, "publish-0001")["error_code"] == "conflict"  # key reuse
    assert data(activate(api, priced, second, 1, "publish-0004"))["previous_schedule_id"] == first
    history = q(
        db,
        select(
            NamaPriceActivation.revision, NamaPriceActivation.previous_schedule_id, NamaPriceActivation.new_schedule_id
        ),
    )
    assert sorted(history) == [(1, None, first), (2, first, second)]


def test_closing_checkout_is_an_explicit_publication(api, priced):  # noqa: F811
    schedule = draft(api, priced)["schedule_id"]
    data(activate(api, priced, schedule, 0, "publish-0001"))
    closed = data(activate(api, priced, None, 1, "close-00001"))
    assert closed["active_schedule_id"] is None and closed["checkout_open"] is False
    with pytest.raises(ProductUnavailableError):
        quote_purchase_cart(NAMA_ITEM)


def test_concurrent_publications_apply_exactly_once(api, priced, db):  # noqa: F811
    schedules = [draft(api, priced)["schedule_id"], draft(api, priced, TIERS[:3])["schedule_id"]]
    results = []
    barrier = threading.Barrier(2)

    def publish(index):
        barrier.wait()
        results.append(activate(api, priced, schedules[index], 0, f"race-key-{index:04d}"))

    threads = [threading.Thread(target=publish, args=(index,)) for index in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    winners = [result for result in results if "error" not in result]
    assert len(winners) == 1
    assert all(result.get("error_code") in {"conflict", "busy", None} for result in results)
    state = q(db, select(NamaPriceState.revision, NamaPriceState.active_schedule_id))[0]
    assert state == (1, winners[0]["response"]["data"]["active_schedule_id"])
    assert len(q(db, select(NamaPriceActivation.id))) == 1


# ----------------------------------------------------------------------------- precedence


def test_environment_prices_are_ignored_once_pricing_is_database_managed(api, priced, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "NAMA_UNIT_PRICE_TOMAN", 777_000)
    pricing = overview(api, priced)
    assert pricing["environment_ignored"] is True and pricing["configured"] is False
    with pytest.raises(ProductUnavailableError):
        quote_purchase_cart(NAMA_ITEM)  # the environment cannot reopen checkout
    schedule = draft(api, priced)["schedule_id"]
    data(activate(api, priced, schedule, 0, "publish-0001"))
    assert quote_purchase_cart(NAMA_ITEM)["items"][0]["unit_price_toman"] == 490_000


def test_without_the_state_row_the_environment_still_prices(api, monkeypatch):  # noqa: F811
    nama_pricing.reset_cache()
    monkeypatch.setattr(config, "NAMA_UNIT_PRICE_TOMAN", 777_000)
    assert quote_purchase_cart(NAMA_ITEM)["items"][0]["unit_price_toman"] == 777_000
    assert overview(api, session_token(api))["source"] == "environment"


# ----------------------------------------------------------------------------- orders


def test_orders_keep_their_price_snapshot_after_price_changes(api, priced, db):  # noqa: F811
    first = draft(api, priced)["schedule_id"]
    data(activate(api, priced, first, 0, "publish-0001"))
    session = create_session()
    session.execute(update(Institute).where(Institute.user_id == INS).values(ins_id=9001))  # SQLite leaves it NULL
    session.flush()
    order = purchase_orders.create_purchase_order(session, purchaser(), NAMA_ITEM, "snapshot-order-0001")
    session.commit()
    order_id, total, version = order.order_id, order.total_amount_toman, order.price_schedule_version
    session.close()
    assert total == 12 * 490_000 and version == f"nama-schedule-{first}"

    cheaper = draft(api, priced, [{"min_quantity": 1, "unit_price_toman": 100_000}])["schedule_id"]
    data(activate(api, priced, cheaper, 1, "publish-0002"))
    data(activate(api, priced, None, 2, "close-00003"))
    row = q(
        db,
        select(PurchaseOrder.total_amount_toman, PurchaseOrder.price_schedule_version).where(
            PurchaseOrder.order_id == order_id
        ),
    )
    item = q(
        db,
        select(PurchaseOrderItem.unit_price_toman, PurchaseOrderItem.price_schedule_version).where(
            PurchaseOrderItem.order_id == order_id
        ),
    )
    assert row == [(12 * 490_000, f"nama-schedule-{first}")]
    assert item == [(490_000, f"nama-schedule-{first}")]


def test_checkout_uses_the_active_server_prices(api, priced, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "NAMA_ENABLED", True)
    closed = purchase_gateway.create_purchase_order_action(
        {"items": NAMA_ITEM, "idempotency_key": "closed-0001"}, purchaser()
    )
    assert "قیمت نما" in str(closed)
    schedule = draft(api, priced)["schedule_id"]
    data(activate(api, priced, schedule, 0, "publish-0001"))
    quote = quote_purchase_cart([{"category": "NAMA", "product_id": "NAMA", "quantity": 100}])
    assert quote["total_amount_toman"] == 100 * 400_000
    assert [tier["unit_price_toman"] for tier in quote["tiers"]] == [tier["unit_price_toman"] for tier in TIERS]


# ----------------------------------------------------------------------------- authorization and audit


def test_pricing_mutations_need_a_session_and_are_attributed(api, priced, db):  # noqa: F811
    assert call(api, ADMIN_TOKEN, "ag_admin_save_pricing_draft", {"tiers": TIERS})["status"] == 404
    assert call(api, "adm_forged", "ag_admin_activate_pricing", {"schedule_id": None})["status"] == 404
    schedule = draft(api, priced)["schedule_id"]
    data(activate(api, priced, schedule, 0, "publish-0001"))
    logged = q(
        db,
        select(AdminLog.action_type, AdminLog.admin_name, AdminLog.response_status).where(
            AdminLog.action_type.like("ag_admin_%pricing%")
        ),
    )
    assert ("ag_admin_save_pricing_draft", "panel_admin", "200") in logged
    assert ("ag_admin_activate_pricing", "panel_admin", "200") in logged
    audit = data(call(api, priced, "ag_admin_list_audit", {"action": "ag_admin_activate_pricing"}))["items"]
    assert audit[0]["details"]["schedule_id"] == schedule and audit[0]["details"]["expected_revision"] == 0
