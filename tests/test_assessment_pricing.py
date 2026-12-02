import pytest
from unittest.mock import AsyncMock
from fastapi import FastAPI
from fastapi.testclient import TestClient

from helper.assessment_pricing import (
    ASSESSMENT_PRICES,
    PRICE_CURRENCY,
    PRICE_QUANTITIES,
    ProductUnavailableError,
    calculate_draft_total,
    public_price_catalog,
    quote_assessment,
)
from services.other import other_gateway
from services.payment_foundation import (
    OrderState,
    VerifiedPayment,
    assert_order_owner,
    create_order_snapshot,
    transition_order,
)
import routers.action_helpers as action_helpers
import routers.actions as actions


EXPECTED = {
    "نمای هوش": {10: 260000, 20: 220000, 50: 180000, 100: 160000},
    "نمای اضطراب": {10: 250000, 20: 210000, 50: 170000, 100: 140000},
    "نمای افسردگی": {10: 250000, 20: 210000, 50: 170000, 100: 140000},
    "نمای وسواس": {10: 250000, 20: 210000, 50: 170000, 100: 140000},
    "نمای شخصیت (MBTI)": {10: 230000, 20: 190000, 50: 150000, 100: 120000},
    "نمای هوش‌های چندگانه (گاردنر)": {10: 280000, 20: 240000, 50: 200000, 100: 180000},
    "نمای رابطه با والدین": {10: 265000, 20: 225000, 50: 185000, 100: 155000},
    "نمای راهبردهای مواجهه با تنش": {10: 250000, 20: 210000, 50: 170000, 100: 140000},
    "نمای آسیب روانی (SCL90)": {10: 280000, 20: 240000, 50: 200000, 100: 180000},
    "نمای نیازهای اساسی (گلسر)": {10: 250000, 20: 210000, 50: 170000, 100: 140000},
    "نمای صفات (نئو)": {10: 250000, 20: 210000, 50: 170000, 100: 140000},
    "نمای انگیزه تحصیلی": {10: 250000, 20: 210000, 50: 170000, 100: 140000},
    "نمای مهارت‌های مطالعاتی": {10: 250000, 20: 210000, 50: 170000, 100: 140000},
    "نمای وابستگی به بازی و اینترنت": {10: 250000, 20: 210000, 50: 170000, 100: 140000},
    "نمای مهارت‌های اجتماعی": {10: 250000, 20: 210000, 50: 170000, 100: 140000},
}


@pytest.mark.parametrize("item", ASSESSMENT_PRICES, ids=lambda item: item.name)
def test_all_owner_price_entries_and_totals(item):
    expected = EXPECTED[item.name]
    assert dict(item.prices_toman) == expected
    for quantity in PRICE_QUANTITIES:
        if item.available:
            unit_price, total = calculate_draft_total(item.name, quantity)
            assert unit_price == expected[quantity]
            assert total == expected[quantity] * quantity
        else:
            assert item.price_for(quantity) == expected[quantity]
            assert item.price_for(quantity) * quantity == expected[quantity] * quantity


def test_catalog_exposes_approved_iq_mapping_and_unavailable_parent_prices():
    catalog = public_price_catalog()
    assert catalog["currency"] == "IRT"
    assert catalog["payment_enabled"] is False
    assert len(catalog["items"]) == 15
    by_name = {item["assessment_name"]: item for item in catalog["items"]}
    iq = by_name["نمای هوش"]
    assert iq["product_id"] == "PSY_EQ_IQ"
    assert iq["available"] is True
    assert "EQ" in iq["description"] and "ریون" in iq["description"]
    assert iq["unit_prices_toman"] == EXPECTED["نمای هوش"]

    parents = by_name["نمای رابطه با والدین"]
    assert parents["product_id"] is None
    assert parents["available"] is False
    assert parents["availability_status"] == "unavailable"
    assert parents["unit_prices_toman"] == EXPECTED["نمای رابطه با والدین"]
    assert parents["mapping_note"] == "این محصول هنوز در سامانه موجود نیست."


@pytest.mark.parametrize("quantity", [0, 5, 15, 101, True, "10", 10.0])
def test_unsupported_or_non_integer_quantities_are_rejected(quantity):
    with pytest.raises(ValueError):
        quote_assessment("PSY_ANX", quantity)


@pytest.mark.parametrize("product_id", [None, "PSY_PARENT", "AG", "unknown"])
def test_unresolved_and_unknown_products_cannot_be_quoted(product_id):
    with pytest.raises(ValueError):
        quote_assessment(product_id, 10)


@pytest.mark.parametrize("quantity", PRICE_QUANTITIES)
def test_iq_assessment_uses_approved_combined_product_mapping_and_prices(quantity):
    quote = quote_assessment("PSY_EQ_IQ", quantity)
    assert quote["assessment_name"] == "نمای هوش"
    assert quote["available"] is True
    assert quote["unit_price_toman"] == EXPECTED["نمای هوش"][quantity]
    assert quote["total_amount_toman"] == EXPECTED["نمای هوش"][quantity] * quantity


@pytest.mark.parametrize("quantity", PRICE_QUANTITIES)
def test_parent_assessment_retains_prices_but_is_not_quoteable(quantity):
    with pytest.raises(ProductUnavailableError):
        quote_assessment(None, quantity, "نمای رابطه با والدین")
    with pytest.raises(ProductUnavailableError):
        calculate_draft_total("نمای رابطه با والدین", quantity)


def test_quote_is_server_calculated_in_toman_and_never_enables_payment():
    quote = quote_assessment("PSY_ANX", 100)
    assert quote["unit_price_toman"] == 140000
    assert quote["total_amount_toman"] == 14000000
    assert quote["currency"] == PRICE_CURRENCY == "IRT"
    assert quote["payment_enabled"] is False


def test_price_catalog_and_quote_actions_are_restricted_to_purchasers(monkeypatch):
    monkeypatch.setattr(other_gateway, "get_tracking_code", lambda: "mock-track")
    denied = other_gateway.get_assessment_price_catalog({}, {"role": "stu"})
    assert denied["status"] != 200 or denied.get("tracking_code") is None

    allowed = other_gateway.quote_assessment_price(
        {"product_id": "PSY_ANX", "quantity": 20},
        {"user_id": 5, "role": "ins"},
    )
    assert allowed["response"]["data"]["total_amount_toman"] == 4200000


def test_unavailable_quote_returns_controlled_domain_error(monkeypatch):
    denied = other_gateway.quote_assessment_price(
        {"assessment_name": "نمای رابطه با والدین", "quantity": 100},
        {"user_id": 5, "role": "ins"},
    )
    assert denied["error_code"] == "PRODUCT_UNAVAILABLE"
    assert denied["error"] == "این ارزیابی فعلاً موجود نیست."


def test_quote_action_is_authenticated_and_returns_backend_quote(monkeypatch):
    authorizer = AsyncMock(return_value=(True, "", {"user_id": 9, "role": "ins"}))
    monkeypatch.setattr(action_helpers.auth_context, "authorizer", authorizer)
    app = FastAPI()
    app.include_router(actions.router)
    response = TestClient(app).post(
        "/ag_api/select_request",
        json={
            "action_type": "ag_quote_assessment_price",
            "request_data": {"product_id": "PSY_GARDNER", "quantity": 50},
        },
    )
    payload = response.json()
    assert response.status_code == 200
    assert payload["response"]["data"]["unit_price_toman"] == 200000
    assert payload["response"]["data"]["total_amount_toman"] == 10000000
    authorizer.assert_awaited_once()


def test_order_snapshot_is_immutable_and_bound_to_authenticated_purchaser():
    purchaser = {"user_id": 123, "role": "ocon"}
    snapshot = create_order_snapshot(purchaser, "PSY_MBTI", 10)
    assert snapshot.unit_price_toman == 230000
    assert snapshot.total_amount_toman == 2300000
    assert snapshot.state is OrderState.DRAFT
    assert_order_owner(snapshot, purchaser)
    with pytest.raises(PermissionError):
        assert_order_owner(snapshot, {"user_id": 124, "role": "ocon"})
    with pytest.raises(ValueError):
        create_order_snapshot({"user_id": 123, "role": "con"}, "PSY_MBTI", 10)


def test_order_cannot_be_marked_paid_without_verified_matching_payment():
    order = create_order_snapshot({"user_id": 123, "role": "ins"}, "PSY_ANX", 10)
    pending = transition_order(order, OrderState.PENDING)
    with pytest.raises(ValueError):
        transition_order(
            pending,
            OrderState.PAID,
            VerifiedPayment(False, 2500000, "IRT", "ref-1"),
        )
    with pytest.raises(ValueError):
        transition_order(
            pending,
            OrderState.PAID,
            VerifiedPayment(True, 1, "IRT", "ref-1"),
        )
    paid = transition_order(
        pending,
        OrderState.PAID,
        VerifiedPayment(True, 2500000, "IRT", "ref-1"),
    )
    assert paid.state is OrderState.PAID
    assert transition_order(paid, OrderState.PAID) is paid
    with pytest.raises(ValueError):
        transition_order(paid, OrderState.FAILED)


def test_failed_order_cannot_become_paid():
    order = create_order_snapshot({"user_id": 123, "role": "sch"}, "PSY_ANX", 10)
    failed = transition_order(order, OrderState.FAILED)
    with pytest.raises(ValueError):
        transition_order(
            failed,
            OrderState.PAID,
            VerifiedPayment(True, 2500000, "IRT", "ref-2"),
        )
