from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import Session
from fastapi import FastAPI
from fastapi.testclient import TestClient

from helper.db.sqlalchemy.base import Base
from helper.db.sqlalchemy.models import CapacityAllocation, CapacityPackage, Institute, PaymentAttempt, User
from services.purchase_orders import get_purchase_order
from services import mellat_payments
from services.payment_providers.mellat import (
    MellatConfigurationError,
    MellatGateway,
    MellatInitializationRejected,
    MellatSettings,
    parse_callback,
    toman_to_rial,
)
from routers import payment_callbacks


@pytest.fixture
def db_factory():
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(User(user_id=101, phone="09120000001", password="unused", role="ins"))
        session.add(Institute(user_id=101, ins_id=1001, name="Fabricated institute"))
        session.commit()
    factory = lambda: Session(engine, expire_on_commit=False)
    yield factory
    Base.metadata.drop_all(engine)
    engine.dispose()


def settings(**overrides):
    values = {
        "enabled": True,
        "terminal_id": "123",
        "username": "merchant-test",
        "password": "not-a-real-secret",
        "callback_url": "https://test.example.invalid/ag_api/payment/mellat/callback",
        "return_url": "https://shop.example.invalid/payment/result",
    }
    values.update(overrides)
    return MellatSettings(**values)


class StubGateway:
    def __init__(self, _settings, *, ref_id="998877", settle=True, error=None):
        self.ref_id = ref_id
        self.settle = settle
        self.error = error
        self.initialized = []
        self.verified = []

    def initialize(self, *, sale_order_id, amount_toman):
        self.initialized.append((sale_order_id, amount_toman))
        if self.error:
            raise self.error
        return self.ref_id, f"https://bpm.shaparak.ir/pgwchannel/result.mellat?RefId={self.ref_id}"

    def verify_and_settle(self, *, attempt_id, sale_reference_id):
        self.verified.append((attempt_id, sale_reference_id))
        if self.error:
            raise self.error
        return self.settle


def test_integer_toman_conversion_and_validation():
    assert toman_to_rial(160_000) == 1_600_000
    for value in (0, -1, True, 1.5, "100"):
        with pytest.raises(ValueError):
            toman_to_rial(value)


def test_soap_initialization_uses_bank_protocol_and_returns_refid_only():
    calls = []

    class Service:
        def bpPayRequest(self, **args):
            calls.append(args)
            return "0,246810"

        def bpVerifyRequest(self, **args):
            calls.append(("verify", args))
            return "0"

        def bpSettleRequest(self, **args):
            calls.append(("settle", args))
            return "0"

    gateway = MellatGateway(settings(), client_factory=lambda *_: SimpleNamespace(service=Service()))
    ref, redirect = gateway.initialize(sale_order_id=12, amount_toman=160_000)
    assert ref == "246810"
    assert redirect.endswith("?RefId=246810")
    assert calls[0]["orderId"] == 12
    assert calls[0]["amount"] == 1_600_000
    assert calls[0]["callBackUrl"] == settings().callback_url
    assert calls[0]["payerId"] == 12

    assert gateway.verify_and_settle(attempt_id=12, sale_reference_id="87654321") is True
    assert calls[1][1] == {
        "terminalId": 123,
        "userName": "merchant-test",
        "userPassword": "not-a-real-secret",
        "orderId": 12,
        "saleOrderId": 12,
        "saleReferenceId": 87654321,
    }
    assert calls[2][0] == "settle"


@pytest.mark.parametrize("result", ["1,error", "0", "garbage,ref"])
def test_initialization_rejects_non_success_or_malformed_provider_result(result):
    class Service:
        def bpPayRequest(self, **_):
            return result

    gateway = MellatGateway(settings(), client_factory=lambda *_: SimpleNamespace(service=Service()))
    with pytest.raises(MellatInitializationRejected):
        gateway.initialize(sale_order_id=1, amount_toman=1000)


@pytest.mark.parametrize("verify,settle,expected", [("43", "45", True), ("9", "0", False), ("0", "9", False)])
def test_verify_and_settle_status_handling(verify, settle, expected):
    calls = []

    class Service:
        def bpVerifyRequest(self, **_):
            calls.append("verify")
            return verify

        def bpSettleRequest(self, **_):
            calls.append("settle")
            return settle

    gateway = MellatGateway(settings(), client_factory=lambda *_: SimpleNamespace(service=Service()))
    assert gateway.verify_and_settle(attempt_id=3, sale_reference_id="456") is expected
    assert calls == (["verify", "settle"] if verify in {"0", "43"} else ["verify"])


@pytest.mark.parametrize("url", [
    "http://bpm.shaparak.ir/callback",
    "https://user:pass@bpm.shaparak.ir/callback",
    "https://bpm.shaparak.ir:444/callback",
])
def test_settings_reject_unsafe_callback_or_payment_urls(url):
    with pytest.raises(MellatConfigurationError):
        MellatGateway(settings(callback_url=url))
    with pytest.raises(MellatConfigurationError):
        MellatGateway(settings(payment_url=url))


def test_settings_reject_untrusted_payment_host_but_allow_configured_https_callback():
    with pytest.raises(MellatConfigurationError):
        MellatGateway(settings(payment_url="https://evil.example/callback"))
    MellatGateway(settings(callback_url="https://merchant.example/callback"))


@pytest.mark.parametrize("url", ["http://shop.example/result", "https://user@shop.example/result", "https://shop.example:444/result", "https://shop.example/result#frag"])
def test_settings_require_safe_https_return_url(url):
    with pytest.raises(MellatConfigurationError):
        MellatGateway(settings(return_url=url))


def test_settings_require_return_url_when_payment_is_enabled():
    with pytest.raises(MellatConfigurationError):
        MellatGateway(settings(return_url=""))


def test_callback_requires_all_numeric_gateway_fields():
    valid = {
        "RefId": "123",
        "ResCode": "0",
        "SaleOrderId": "4",
        "SaleReferenceId": "567",
    }
    assert parse_callback(valid).sale_order_id == 4
    for key, bad in (("RefId", "abc"), ("SaleOrderId", "4.0"), ("SaleReferenceId", "")):
        invalid = {**valid, key: bad}
        with pytest.raises(ValueError):
            parse_callback(invalid)


def test_start_creates_server_priced_attempt_and_is_idempotent(db_factory):
    gateways = []

    def factory(config):
        gateway = StubGateway(config)
        gateways.append(gateway)
        return gateway

    args = {
        "user_info": {"user_id": 101, "role": "ins"},
        "items": [{"category": "PSY", "product_id": "PSY_EQ_IQ", "quantity": 10}],
        "order_idempotency_key": "order-one",
        "attempt_idempotency_key": "attempt-one",
        "settings": settings(),
        "session_factory": db_factory,
        "gateway_factory": factory,
    }
    response = mellat_payments.start_mellat_purchase(**args)
    assert response["total_amount_toman"] == 2_600_000
    assert response["currency"] == "IRT"
    assert gateways[0].initialized[0][1] == 2_600_000
    repeated = mellat_payments.start_mellat_purchase(**args)
    assert repeated["redirect_url"] == response["redirect_url"]
    assert len(gateways) == 1
    with db_factory() as session:
        attempt = session.execute(select(PaymentAttempt)).scalar_one()
        assert attempt.provider_payment_id == "998877"
        assert attempt.state == "initialized"


def test_uncertain_initialization_is_not_repeated_and_definite_failure_is_retryable(db_factory):
    args = {
        "user_info": {"user_id": 101, "role": "ins"},
        "items": [{"category": "AG", "product_id": "AG", "quantity": 10}],
        "order_idempotency_key": "order-uncertain",
        "attempt_idempotency_key": "attempt-uncertain",
        "settings": settings(),
        "session_factory": db_factory,
        "gateway_factory": lambda config: StubGateway(config, error=RuntimeError("network")),
    }
    with pytest.raises(mellat_payments.MellatPaymentPending):
        mellat_payments.start_mellat_purchase(**args)
    with pytest.raises(mellat_payments.MellatPaymentPending):
        mellat_payments.start_mellat_purchase(**args)

    args.update(
        order_idempotency_key="order-rejected",
        attempt_idempotency_key="attempt-rejected",
        gateway_factory=lambda config: StubGateway(config, error=MellatInitializationRejected("rejected")),
    )
    with pytest.raises(MellatInitializationRejected):
        mellat_payments.start_mellat_purchase(**args)
    with db_factory() as session:
        states = list(session.execute(select(PaymentAttempt.state)).scalars())
    assert "failed" in states


def test_successful_callback_finalizes_once_and_keeps_mellat_references_distinct(db_factory):
    gateway = StubGateway(settings())
    result = mellat_payments.start_mellat_purchase(
        {"user_id": 101, "role": "ins"},
        [{"category": "PSY", "product_id": "PSY_EQ_IQ", "quantity": 10}],
        "order-success",
        "attempt-success",
        settings=settings(),
        session_factory=db_factory,
        gateway_factory=lambda _: gateway,
    )
    with db_factory() as session:
        attempt = session.execute(select(PaymentAttempt)).scalar_one()
        sale_order_id = attempt.id
    callback = {
        "RefId": "998877",
        "ResCode": "0",
        "SaleOrderId": str(sale_order_id),
        "SaleReferenceId": "1122334455",
    }
    assert mellat_payments.handle_mellat_callback(
        callback, settings=settings(), session_factory=db_factory, gateway_factory=lambda _: gateway
    ).status_category == "paid"
    assert mellat_payments.handle_mellat_callback(
        callback, settings=settings(), session_factory=db_factory, gateway_factory=lambda _: gateway
    ).outcome == "duplicate_success"
    assert gateway.verified == [(sale_order_id, "1122334455")]
    with db_factory() as session:
        attempt = session.execute(select(PaymentAttempt)).scalar_one()
        verification = session.execute(select(mellat_payments.PaymentVerification)).scalar_one()
        capacity = session.execute(select(CapacityPackage)).scalar_one()
        assert attempt.provider_payment_id == "998877"
        assert verification.provider_payment_id == "998877"
        assert verification.provider_reference == "1122334455"
        assert capacity.package_name == "PSY_EQ_IQ" and capacity.allowed == 10
        assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 1


@pytest.mark.parametrize("paid", [False, True])
def test_authenticated_order_status_exposes_safe_order_and_latest_attempt(db_factory, paid):
    gateway = StubGateway(settings())
    start = mellat_payments.start_mellat_purchase(
        {"user_id": 101, "role": "ins"},
        [{"category": "AG", "product_id": "AG", "quantity": 10}],
        f"status-order-{paid}", f"status-attempt-{paid}", settings=settings(),
        session_factory=db_factory, gateway_factory=lambda _: gateway,
    )
    with db_factory() as session:
        attempt = session.execute(select(PaymentAttempt)).scalar_one()
        if paid:
            sale_order_id = attempt.id
        else:
            sale_order_id = None
    if paid:
        mellat_payments.handle_mellat_callback(
            {"RefId": "998877", "ResCode": "0", "SaleOrderId": str(sale_order_id), "SaleReferenceId": "112233"},
            settings=settings(), session_factory=db_factory, gateway_factory=lambda _: gateway,
        )
    with db_factory() as session:
        data = get_purchase_order(session, start["order_id"], {"user_id": 101, "role": "ins"})
        assert data["state"] == ("paid" if paid else "pending")
        assert data["currency"] == "IRT" and data["total_amount_toman"] > 0
        assert data["expires_at"] is not None and data["items"]
        assert data["latest_payment_attempt"]["state"] == ("verified" if paid else "initialized")
        assert data["latest_payment_attempt"]["attempt_number"] == 1
        assert "provider_payment_id" not in str(data) and "redirect_url" not in str(data)
        with pytest.raises(PermissionError):
            get_purchase_order(session, start["order_id"], {"user_id": 102, "role": "ins"})
        for invalid in (None, "", "  ", "not-a-uuid"):
            with pytest.raises(ValueError):
                get_purchase_order(session, invalid, {"user_id": 101, "role": "ins"})


def test_uncertain_verify_outcome_preserves_initialized_attempt(db_factory):
    gateway = StubGateway(settings(), error=RuntimeError("network"))
    start = mellat_payments.start_mellat_purchase(
        {"user_id": 101, "role": "ins"}, [{"category": "AG", "product_id": "AG", "quantity": 10}],
        "uncertain-callback-order", "uncertain-callback-attempt", settings=settings(), session_factory=db_factory,
        gateway_factory=lambda _: StubGateway(settings()),
    )
    with db_factory() as session:
        attempt = session.execute(select(PaymentAttempt)).scalar_one()
        sale_order_id = attempt.id
    result = mellat_payments.handle_mellat_callback(
        {"RefId": "998877", "ResCode": "0", "SaleOrderId": str(sale_order_id), "SaleReferenceId": "112233"},
        settings=settings(), session_factory=db_factory, gateway_factory=lambda _: gateway,
    )
    assert result.status_category == "pending" and result.order_id == start["order_id"]
    with db_factory() as session:
        assert session.execute(select(PaymentAttempt.state)).scalar_one() == "initialized"
        assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 0


def test_order_status_is_registered_on_authenticated_select_endpoint(monkeypatch, db_factory):
    from routers import actions, action_helpers
    from unittest.mock import AsyncMock

    start = mellat_payments.start_mellat_purchase(
        {"user_id": 101, "role": "ins"}, [{"category": "AG", "product_id": "AG", "quantity": 10}],
        "endpoint-order", "endpoint-attempt", settings=settings(), session_factory=db_factory,
        gateway_factory=lambda config: StubGateway(config),
    )
    authorizer = AsyncMock(return_value=(True, "", {"user_id": 101, "role": "ins"}))
    monkeypatch.setattr(action_helpers.auth_context, "authorizer", authorizer)
    monkeypatch.setattr(mellat_payments, "create_session", db_factory)
    app = FastAPI()
    app.include_router(actions.router)
    response = TestClient(app).post(
        "/ag_api/select_request",
        json={"action_type": "ag_get_purchase_order", "request_data": {"order_id": start["order_id"]}},
    )
    assert response.status_code == 200
    assert response.json()["response"]["data"]["latest_payment_attempt"]["state"] == "initialized"
    assert "provider_payment_id" not in str(response.json()) and "redirect_url" not in str(response.json())
    authorizer.assert_awaited_once()


def test_bad_refs_failed_verify_and_nonzero_callback_never_allocate(db_factory):
    gateway = StubGateway(settings(), settle=False)
    mellat_payments.start_mellat_purchase(
        {"user_id": 101, "role": "ins"},
        [{"category": "AG", "product_id": "AG", "quantity": 10}],
        "order-fail",
        "attempt-fail",
        settings=settings(),
        session_factory=db_factory,
        gateway_factory=lambda _: gateway,
    )
    with db_factory() as session:
        attempt = session.execute(select(PaymentAttempt)).scalar_one()
        sale_order_id = attempt.id
    bad_ref = {"RefId": "bad", "ResCode": "0", "SaleOrderId": str(sale_order_id), "SaleReferenceId": "55"}
    assert "معتبر نیست" in mellat_payments.handle_mellat_callback(
        bad_ref, settings=settings(), session_factory=db_factory, gateway_factory=lambda _: gateway
    ).message
    nonzero = {**bad_ref, "RefId": "998877", "ResCode": "17"}
    assert mellat_payments.handle_mellat_callback(nonzero, settings=settings(), session_factory=db_factory).status_category == "pending"
    valid = {**bad_ref, "RefId": "998877"}
    assert "تأیید" in mellat_payments.handle_mellat_callback(
        valid, settings=settings(), session_factory=db_factory, gateway_factory=lambda _: gateway
    ).message
    with db_factory() as session:
        assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 0
        assert session.execute(select(func.count()).select_from(CapacityPackage)).scalar_one() == 0


@pytest.mark.parametrize("mutation", ["expired", "amount"])
def test_expired_or_amount_mismatched_attempt_is_not_sent_to_gateway(db_factory, mutation):
    gateway = StubGateway(settings())
    mellat_payments.start_mellat_purchase(
        {"user_id": 101, "role": "ins"},
        [{"category": "AG", "product_id": "AG", "quantity": 10}],
        f"order-{mutation}",
        f"attempt-{mutation}",
        settings=settings(),
        session_factory=db_factory,
        gateway_factory=lambda _: gateway,
    )
    with db_factory() as session:
        attempt = session.execute(select(PaymentAttempt)).scalar_one()
        sale_order_id = attempt.id
        if mutation == "expired":
            attempt.expires_at = datetime(2000, 1, 1)
        else:
            attempt.amount_toman += 1
        session.commit()
    result = mellat_payments.handle_mellat_callback(
        {
            "RefId": "998877",
            "ResCode": "0",
            "SaleOrderId": str(sale_order_id),
            "SaleReferenceId": "112233",
        },
        settings=settings(),
        session_factory=db_factory,
        gateway_factory=lambda _: gateway,
    )
    assert "به پایان" in result.message if mutation == "expired" else "مطابقت" in result.message
    assert gateway.verified == []
    with db_factory() as session:
        assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 0


def test_feature_gate_prevents_any_order_creation(db_factory):
    with pytest.raises(mellat_payments.MellatPaymentUnavailable):
        mellat_payments.start_mellat_purchase(
            {"user_id": 101, "role": "ins"},
            [{"category": "AG", "product_id": "AG", "quantity": 10}],
            "disabled-order",
            "disabled-attempt",
            settings=settings(enabled=False),
            session_factory=db_factory,
        )
    with db_factory() as session:
        assert session.execute(select(func.count()).select_from(PaymentAttempt)).scalar_one() == 0


def test_environment_configuration_defaults_disabled_and_requires_explicit_endpoints(monkeypatch):
    for name in (
        "AG_MELLAT_ENABLED",
        "AG_MELLAT_TERMINAL_ID",
        "AG_MELLAT_USERNAME",
        "AG_MELLAT_PASSWORD",
        "AG_MELLAT_CALLBACK_URL",
        "AG_MELLAT_RETURN_URL",
        "AG_MELLAT_WSDL_URL",
        "AG_MELLAT_PAYMENT_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    assert MellatSettings.from_env().enabled is False
    monkeypatch.setenv("AG_MELLAT_ENABLED", "true")
    with pytest.raises(MellatConfigurationError):
        MellatSettings.from_env()


def test_callback_http_route_parses_bank_form_without_auth(monkeypatch):
    received = {}

    def handle(fields, *, settings):
        received.update(fields)
        assert settings.enabled is False
        return "callback received"

    monkeypatch.setattr(payment_callbacks, "handle_mellat_callback", handle)
    app = FastAPI()
    app.include_router(payment_callbacks.router)
    response = TestClient(app).post(
        "/ag_api/payment/mellat/callback",
        data={"RefId": "123", "ResCode": "0", "SaleOrderId": "4", "SaleReferenceId": "567"},
    )
    assert response.status_code == 200
    assert response.text == "callback received"
    assert received["SaleReferenceId"] == "567"


def test_callback_redirect_is_configured_https_and_contains_only_order_id(monkeypatch):
    from services.mellat_payments import MellatCallbackResult

    monkeypatch.setattr(payment_callbacks.MellatSettings, "from_env", classmethod(lambda cls: settings()))
    monkeypatch.setattr(
        payment_callbacks, "handle_mellat_callback",
        lambda fields, *, settings: MellatCallbackResult("order-safe", "paid", "paid", "ok"),
    )
    app = FastAPI()
    app.include_router(payment_callbacks.router)
    response = TestClient(app).post(
        "/ag_api/payment/mellat/callback",
        data={"RefId": "secret-ref", "ResCode": "0", "SaleOrderId": "71", "SaleReferenceId": "secret-sale-ref", "redirect_url": "https://evil.example"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "https://shop.example.invalid/payment/result?order_id=order-safe"
    assert all(value not in response.headers["location"] for value in ("secret-ref", "secret-sale-ref", "evil.example", "71"))


def test_invalid_callback_redirect_is_generic_without_order_id(monkeypatch):
    from services.mellat_payments import MellatCallbackResult

    monkeypatch.setattr(payment_callbacks.MellatSettings, "from_env", classmethod(lambda cls: settings()))
    monkeypatch.setattr(payment_callbacks, "handle_mellat_callback", lambda fields, *, settings: MellatCallbackResult(None, "invalid_callback", "unknown", "invalid"))
    app = FastAPI()
    app.include_router(payment_callbacks.router)
    response = TestClient(app).post("/ag_api/payment/mellat/callback", data={"next": "https://evil.example"}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "https://shop.example.invalid/payment/result"
