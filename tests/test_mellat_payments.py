from contextlib import contextmanager
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

import config
from helper.db.sqlalchemy.base import Base
from helper.db.sqlalchemy.models import (
    Institute,
    PaymentVerification,
    User,
)
from services import mellat_gateway, purchase_orders
from services.payment_foundation import OrderState, VerifiedPayment


class FakeMellatService:
    def __init__(self, pay_result="0,ref-123", verify_result="0", settle_result="0"):
        self.pay_result = pay_result
        self.verify_result = verify_result
        self.settle_result = settle_result
        self.pay_args = None
        self.verify_args = None
        self.settle_args = None

    def bpPayRequest(self, **kwargs):
        self.pay_args = kwargs
        return self.pay_result

    def bpVerifyRequest(self, **kwargs):
        self.verify_args = kwargs
        return self.verify_result

    def bpSettleRequest(self, **kwargs):
        self.settle_args = kwargs
        return self.settle_result


class FakeMellatClient:
    def __init__(self, service):
        self.service = service


def configure_mellat(monkeypatch):
    monkeypatch.setattr(config, "MELLAT_ENABLED", True)
    monkeypatch.setattr(config, "MELLAT_USERNAME", "test-user")
    monkeypatch.setattr(config, "MELLAT_PASSWORD", "test-password")
    monkeypatch.setattr(config, "MELLAT_TERMINAL_ID", "123456")
    monkeypatch.setattr(
        config,
        "MELLAT_CALLBACK_URL",
        "https://api.example.test/ag_api/payment/mellat/callback",
    )
    monkeypatch.setattr(
        config,
        "MELLAT_PAYMENT_URL",
        "https://bpm.shaparak.ir/pgwchannel/result.mellat?RefId=",
    )


def test_payment_request_converts_toman_to_rial_and_returns_trusted_redirect(monkeypatch):
    configure_mellat(monkeypatch)
    service = FakeMellatService()
    now = datetime(2026, 12, 3, 12, 34, 56, tzinfo=ZoneInfo("Asia/Tehran"))

    initialization = mellat_gateway.create_payment_initialization(
        17,
        1_470_000,
        now=now,
        client_factory=lambda: FakeMellatClient(service),
    )

    assert service.pay_args["amount"] == 14_700_000
    assert service.pay_args["orderId"] == 17
    assert service.pay_args["payerId"] == 17
    assert service.pay_args["localDate"] == "20261203"
    assert service.pay_args["localTime"] == "123456"
    assert service.pay_args["callBackUrl"] == config.MELLAT_CALLBACK_URL
    assert initialization.provider == "mellat"
    assert initialization.provider_payment_id == "ref-123"
    assert initialization.redirect_url == (
        "https://bpm.shaparak.ir/pgwchannel/result.mellat?RefId=ref-123"
    )


def test_payment_request_rejects_nonzero_bank_response(monkeypatch):
    configure_mellat(monkeypatch)
    client = FakeMellatClient(FakeMellatService(pay_result="42,"))
    with pytest.raises(mellat_gateway.MellatGatewayError, match="42"):
        mellat_gateway.create_payment_initialization(17, 1000, client_factory=lambda: client)


def test_payment_request_rejects_rial_amount_outside_sql_integer_range(monkeypatch):
    configure_mellat(monkeypatch)
    with pytest.raises(ValueError, match="محدوده"):
        mellat_gateway.create_payment_initialization(
            17, 214_748_365, client_factory=lambda: FakeMellatClient(FakeMellatService())
        )


def test_verify_and_settle_uses_attempt_id_and_bank_sale_reference(monkeypatch):
    configure_mellat(monkeypatch)
    service = FakeMellatService()
    result = mellat_gateway.verify_and_settle(
        17,
        "987654321",
        client_factory=lambda: FakeMellatClient(service),
    )

    assert result.status == "settled"
    assert service.verify_args["orderId"] == 17
    assert service.verify_args["saleOrderId"] == 17
    assert service.verify_args["saleReferenceId"] == 987654321
    assert service.settle_args == service.verify_args


def test_verify_failure_never_calls_settle(monkeypatch):
    configure_mellat(monkeypatch)
    service = FakeMellatService(verify_result="17")
    result = mellat_gateway.verify_and_settle(
        17,
        "987654321",
        client_factory=lambda: FakeMellatClient(service),
    )
    assert result.status == "verification_pending"
    assert result.settle_code is None
    assert service.settle_args is None


def test_settle_failure_never_reports_success(monkeypatch):
    configure_mellat(monkeypatch)
    service = FakeMellatService(settle_result="45")
    result = mellat_gateway.verify_and_settle(
        17,
        "987654321",
        client_factory=lambda: FakeMellatClient(service),
    )
    assert result.status == "settlement_pending"
    assert result.verify_code == "0"
    assert result.settle_code == "45"


def test_redirect_builder_rejects_untrusted_payment_host(monkeypatch):
    configure_mellat(monkeypatch)
    monkeypatch.setattr(
        config,
        "MELLAT_PAYMENT_URL",
        "https://bpm.shaparak.ir.evil.test/result.mellat?RefId=",
    )
    with pytest.raises(mellat_gateway.MellatGatewayError):
        mellat_gateway.build_redirect_url("ref-123")


def test_payment_adapter_requires_explicit_enablement(monkeypatch):
    configure_mellat(monkeypatch)
    monkeypatch.setattr(config, "MELLAT_ENABLED", False)
    with pytest.raises(mellat_gateway.MellatGatewayError, match="فعال نشده"):
        mellat_gateway.create_payment_initialization(
            17, 1000, client_factory=lambda: FakeMellatClient(FakeMellatService())
        )


@pytest.fixture
def session():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        db.add(User(user_id=101, phone="09120000001", password="unused", role="ins"))
        db.add(Institute(user_id=101, ins_id=1001, name="Test institute"))
        db.commit()
        yield db
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_mellat_ref_id_and_sale_reference_id_are_persisted_separately(session):
    order = purchase_orders.create_purchase_order(
        session,
        {"user_id": 101, "role": "ins"},
        [{"category": "AG", "product_id": "AG", "quantity": 10}],
        "mellat-distinct-references",
    )
    attempt = purchase_orders.create_payment_attempt(
        session, order.order_id, {"user_id": 101, "role": "ins"}, "mellat-attempt"
    )
    attempt.provider = "mellat"
    attempt.provider_payment_id = "mellat-ref-id-123"
    session.flush()

    evidence = purchase_orders.VerifiedPaymentEvidence(
        payment=VerifiedPayment(
            verified=True,
            amount_toman=order.total_amount_toman,
            currency=order.currency,
            provider_reference="mellat-sale-reference-456",
        ),
        provider="mellat",
        order_id=order.order_id,
        payment_attempt_id=attempt.attempt_id,
        verified_at=datetime(2026, 12, 3, 10, 0, 0),
        provider_payment_id="mellat-ref-id-123",
    )
    purchase_orders.finalize_verified_payment(session, evidence)

    verification = session.execute(select(PaymentVerification)).scalars().one()
    assert verification.provider_reference == "mellat-sale-reference-456"
    assert attempt.provider_payment_id == "mellat-ref-id-123"
    assert order.state == OrderState.PAID.value



def test_terminal_payment_attempt_does_not_create_another_bank_request(monkeypatch):
    from services import purchase_gateway

    monkeypatch.setattr(purchase_gateway.config, "MELLAT_ENABLED", True)
    attempt = SimpleNamespace(
        id=17,
        attempt_id="attempt-uuid",
        amount_toman=1000,
        currency="IRT",
        state="verified",
        provider="mellat",
        provider_payment_id="ref-123",
    )

    class FakeSession:
        pass

    @contextmanager
    def fake_scope():
        yield FakeSession()

    monkeypatch.setattr(purchase_gateway, "session_scope", fake_scope)
    monkeypatch.setattr(purchase_gateway, "create_payment_attempt", lambda *_args, **_kwargs: attempt)
    monkeypatch.setattr(
        purchase_gateway,
        "create_payment_initialization",
        lambda *_args, **_kwargs: pytest.fail("A terminal attempt must never call bpPayRequest"),
    )

    response = purchase_gateway.start_mellat_payment_action(
        {"order_id": "order-123", "idempotency_key": "attempt-1"},
        {"user_id": 101, "role": "ins"},
    )
    assert "نهایی شده" in response["response"]["message"]
