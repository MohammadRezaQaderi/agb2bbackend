from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routers.action_helpers as action_helpers
import routers.actions as actions
from helper import assessment_pricing
from helper.assessment_pricing import (
    ASSESSMENT_PRICES,
    PRICE_CURRENCY,
    PRICE_QUANTITIES,
    ProductUnavailableError,
    calculate_draft_total,
    public_price_catalog,
    quote_assessment,
    quote_purchase_cart,
)
from services.other import other_gateway
from services.payment_foundation import (
    OrderState,
    VerifiedPayment,
    assert_order_owner,
    create_order_snapshot,
    transition_order,
)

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


def test_catalog_exposes_approved_iq_mapping_and_parent_prices():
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
    assert parents["product_id"] == "PSY_PARENTS"
    assert parents["available"] is True
    assert parents["availability_status"] == "available"
    assert parents["unit_prices_toman"] == EXPECTED["نمای رابطه با والدین"]
    assert {item["available"] for item in catalog["items"]} == {True}  # no assessment has its own switch


def test_catalog_exposes_server_owned_legacy_ag_scl_price_tiers():
    catalog = public_price_catalog()
    assert catalog["legacy_packages"]["AG"]["prices_toman"] == {
        10: 1600000,
        20: 2900000,
        50: 5800000,
        100: 9600000,
    }
    assert catalog["legacy_packages"]["SCL"]["prices_toman"] == catalog["legacy_packages"]["AG"]["prices_toman"]


def test_purchase_cart_quote_combines_legacy_and_psy_server_prices():
    quote = quote_purchase_cart(
        [
            {"category": "AG", "product_id": "AG", "quantity": 20},
            {"category": "SCL", "product_id": "SCL", "quantity": 10},
            {"category": "PSY", "product_id": "PSY_ANX", "quantity": 50},
            {"category": "PSY", "product_id": "PSY_EQ_IQ", "quantity": 10},
        ]
    )
    assert [line["key"] for line in quote["items"]] == [
        "AG",
        "SCL",
        "PSY:PSY_ANX",
        "PSY:PSY_EQ_IQ",
    ]
    assert [line["line_total_toman"] for line in quote["items"]] == [
        2900000,
        1600000,
        8500000,
        2600000,
    ]
    assert quote["total_amount_toman"] == 15600000
    assert quote["currency"] == "IRT"
    assert quote["payment_enabled"] is False


def test_owner_screenshot_example_matches_backend_catalog_and_mixed_quote():
    quote = quote_purchase_cart(
        [
            {"category": "PSY", "product_id": "PSY_EQ_IQ", "quantity": 50},
            {"category": "AG", "product_id": "AG", "quantity": 20},
            {"category": "PSY", "product_id": "PSY_GARDNER", "quantity": 10},
        ]
    )
    assert [line["line_total_toman"] for line in quote["items"]] == [
        9000000,
        2900000,
        2800000,
    ]
    assert quote["total_amount_toman"] == 14700000
    assert quote["currency"] == "IRT"
    assert quote["payment_enabled"] is False


@pytest.mark.parametrize(
    "items",
    [
        [],
        [{"category": "AG", "product_id": "SCL", "quantity": 10}],
        [{"category": "AG", "product_id": "AG", "quantity": 101}],
        [
            {"category": "PSY", "product_id": "PSY_ANX", "quantity": 10},
            {"category": "PSY", "product_id": "PSY_ANX", "quantity": 20},
        ],
        [{"category": "PSY", "product_id": None, "assessment_name": "نمای رابطه با والدین", "quantity": 10}],
    ],
)
def test_purchase_cart_rejects_invalid_duplicate_or_unavailable_lines(items):
    with pytest.raises((ValueError, ProductUnavailableError)):
        quote_purchase_cart(items)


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
def test_parent_assessment_is_quoted_like_the_others(quantity):
    unit = EXPECTED["نمای رابطه با والدین"][quantity]
    quote = quote_assessment("PSY_PARENTS", quantity)
    assert (quote["unit_price_toman"], quote["total_amount_toman"]) == (unit, unit * quantity)
    assert calculate_draft_total("نمای رابطه با والدین", quantity) == (unit, unit * quantity)
    cart = quote_purchase_cart([{"category": "PSY", "product_id": "PSY_PARENTS", "quantity": quantity}])
    assert cart["total_amount_toman"] == unit * quantity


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
    closed = replace(assessment_pricing._PRICES_BY_PRODUCT_ID["PSY_ANX"], available=False)
    monkeypatch.setitem(assessment_pricing._PRICES_BY_PRODUCT_ID, "PSY_ANX", closed)
    denied = other_gateway.quote_assessment_price(
        {"product_id": "PSY_ANX", "quantity": 100},
        {"user_id": 5, "role": "ins"},
    )
    assert denied["error_code"] == "PRODUCT_UNAVAILABLE"
    assert denied["error"] == "این ارزیابی فعلاً موجود نیست."


def test_cart_quote_action_is_authenticated_and_returns_backend_quote(monkeypatch):
    monkeypatch.setattr(other_gateway, "get_tracking_code", lambda: "mock-track")
    allowed = other_gateway.quote_purchase_cart_action(
        {"items": [{"category": "AG", "product_id": "AG", "quantity": 10}]},
        {"user_id": 9, "role": "ins"},
    )
    assert allowed["response"]["data"]["total_amount_toman"] == 1600000

    denied = other_gateway.quote_purchase_cart_action(
        {"items": [{"category": "AG", "product_id": "AG", "quantity": 10}]},
        {"user_id": 9, "role": "stu"},
    )
    assert denied["status"] != 200 or denied.get("tracking_code") is None


def test_cart_quote_action_is_registered_as_authenticated_select(monkeypatch):
    authorizer = AsyncMock(return_value=(True, "", {"user_id": 9, "role": "ins"}))
    monkeypatch.setattr(action_helpers.auth_context, "authorizer", authorizer)
    monkeypatch.setattr(other_gateway, "get_tracking_code", lambda: "mock-track")
    app = FastAPI()
    app.include_router(actions.router)
    response = TestClient(app).post(
        "/ag_api/select_request",
        json={
            "action_type": "ag_quote_purchase_cart",
            "request_data": {
                "items": [
                    {"category": "PSY", "product_id": "PSY_EQ_IQ", "quantity": 50},
                    {"category": "AG", "product_id": "AG", "quantity": 20},
                    {"category": "PSY", "product_id": "PSY_GARDNER", "quantity": 10},
                ],
            },
        },
    )
    payload = response.json()
    quote = payload["response"]["data"]
    assert [line["line_total_toman"] for line in quote["items"]] == [
        9000000,
        2900000,
        2800000,
    ]
    assert quote["total_amount_toman"] == 14700000
    assert quote["currency"] == "IRT"
    assert quote["payment_enabled"] is False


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


def test_failed_order_transition_requires_an_explicit_terminal_policy():
    order = create_order_snapshot({"user_id": 123, "role": "sch"}, "PSY_ANX", 10)
    original_state = order.state
    with pytest.raises(ValueError, match="سیاست نهایی‌سازی سفارش ناموفق"):
        transition_order(order, OrderState.FAILED)
    assert order.state is original_state
