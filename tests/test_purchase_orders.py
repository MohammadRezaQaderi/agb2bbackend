from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.dialects import mssql
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from helper.db.sqlalchemy.base import Base
from helper.db.sqlalchemy.models import (
    CapacityAllocation,
    CapacityLog,
    CapacityPackage,
    Institute,
    OwnerConsultant,
    PaymentVerification,
    PurchaseOrder,
    PurchaseOrderItem,
    School,
    User,
)
from services import purchase_orders
from services.payment_foundation import OrderState, VerifiedPayment

MOCK_PROVIDER_REDIRECT_HOSTS = {"mock": {"pay.example.test", "sandbox.example.test"}}


@pytest.fixture
def session():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        db.add_all(
            [
                User(user_id=101, phone="09120000001", password="unused", role="ins"),
                User(user_id=202, phone="09120000002", password="unused", role="sch"),
                User(user_id=303, phone="09120000003", password="unused", role="ocon"),
                Institute(user_id=101, ins_id=1001, name="Test institute"),
                School(user_id=202, sch_id=2002, name="Test school"),
                OwnerConsultant(user_id=303, ocon_id=3003, first_name="Test", last_name="Consultant"),
            ]
        )
        db.commit()
        yield db
    Base.metadata.drop_all(engine)
    engine.dispose()


def purchaser(user_id=101, role="ins"):
    return {"user_id": user_id, "role": role}


def mixed_items():
    return [
        {"category": "PSY", "product_id": "PSY_EQ_IQ", "quantity": 50},
        {"category": "AG", "product_id": "AG", "quantity": 20},
        {"category": "PSY", "product_id": "PSY_GARDNER", "quantity": 10},
        {"category": "SCL", "product_id": "SCL", "quantity": 10},
    ]


def start_attempt(db, order):
    attempt = purchase_orders.create_payment_attempt(
        db, order.order_id, purchaser(), "payment-retry", now=datetime(2026, 1, 1)
    )
    initialized = purchase_orders.record_payment_initialization(
        db,
        order.order_id,
        attempt.attempt_id,
        purchaser(),
        purchase_orders.PaymentInitialization(
            provider="mock",
            provider_payment_id=f"mock-payment-{attempt.attempt_id}",
            redirect_url=f"https://sandbox.example.test/pay/{attempt.attempt_id}",
        ),
        provider_redirect_hosts=MOCK_PROVIDER_REDIRECT_HOSTS,
        now=datetime(2026, 1, 1),
    )
    return initialized.attempt


def evidence(order, attempt, amount=None, *, verified=True, reference=None):
    return purchase_orders.VerifiedPaymentEvidence(
        payment=VerifiedPayment(
            verified=verified,
            amount_toman=order.total_amount_toman if amount is None else amount,
            currency=order.currency,
            provider_reference=reference or attempt.provider_payment_id,
        ),
        provider="mock",
        order_id=order.order_id,
        payment_attempt_id=attempt.attempt_id,
        verified_at=datetime(2026, 1, 2),
    )


def failed_evidence(order, attempt, *, outcome="failed", verified=True):
    return purchase_orders.VerifiedPaymentFailure(
        provider="mock",
        provider_reference=attempt.provider_payment_id,
        order_id=order.order_id,
        payment_attempt_id=attempt.attempt_id,
        amount_toman=order.total_amount_toman,
        currency=order.currency,
        outcome=outcome,
        provider_response_verified=verified,
        verified_at=datetime(2026, 1, 2),
    )


def test_order_snapshots_mixed_server_quote_and_allocates_specific_capacities(session):
    # Expected from the current quote API: EQ/Raven 9m + AG 2.9m + Gardner
    # 2.8m + SCL legacy 1.6m = 16.3m Tomans.
    order = purchase_orders.create_purchase_order(
        session, purchaser(), mixed_items(), "retry-1", now=datetime(2026, 1, 1)
    )
    lines = (
        session.execute(select(PurchaseOrderItem).where(PurchaseOrderItem.order_id == order.order_id)).scalars().all()
    )
    assert order.total_amount_toman == 16_300_000
    assert sum(line.line_total_toman for line in lines) == order.total_amount_toman
    assert order.currency == "IRT"
    assert order.purchaser_profile_id == 1001
    assert order.state == OrderState.DRAFT.value
    assert all(line.unit_price_toman * line.quantity == line.line_total_toman for line in lines)
    assert {line.price_schedule_version for line in lines} == {
        "assessment-prices-phase1-2026",
        "legacy-package-catalog",
    }
    assert order.price_schedule_version == "assessment-prices-phase1-2026+legacy-package-catalog"
    assert session.execute(select(CapacityAllocation)).scalars().all() == []

    attempt = start_attempt(session, order)
    paid = purchase_orders.finalize_verified_payment(session, evidence(order, attempt))
    assert paid.state == OrderState.PAID.value
    capacities = {row.package_name: row.allowed for row in session.execute(select(CapacityPackage)).scalars().all()}
    assert capacities == {"AG": 20, "SCL": 10, "PSY_EQ_IQ": 50, "PSY_GARDNER": 10}
    assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 4
    assert session.execute(select(func.count()).select_from(PaymentVerification)).scalar_one() == 1


def test_payment_allocation_repairs_understated_total_allowed_without_changing_used(session):
    order = purchase_orders.create_purchase_order(
        session,
        purchaser(),
        [{"category": "AG", "product_id": "AG", "quantity": 20}],
        "understated-total-allowed",
        now=datetime(2026, 1, 1),
    )
    existing = CapacityPackage(
        user_id=101,
        package_name="AG",
        total_allowed=0,
        allowed=7,
        used=3,
    )
    session.add(existing)
    session.flush()

    attempt = start_attempt(session, order)
    paid = purchase_orders.finalize_verified_payment(session, evidence(order, attempt))
    package = (
        session.execute(
            select(CapacityPackage).where(
                CapacityPackage.user_id == 101,
                CapacityPackage.package_name == "AG",
            )
        )
        .scalars()
        .one()
    )

    assert paid.state == OrderState.PAID.value
    assert package.allowed == 27
    assert package.used == 3
    assert package.total_allowed == 30


def test_order_retry_is_idempotent_but_key_cannot_be_reused_for_other_request(session):
    first = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "AG", "product_id": "AG", "quantity": 20}], "same-key"
    )
    retry = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "AG", "product_id": "AG", "quantity": 20}], "same-key"
    )
    assert retry.order_id == first.order_id
    with pytest.raises(purchase_orders.OrderConflictError):
        purchase_orders.create_purchase_order(
            session, purchaser(), [{"category": "AG", "product_id": "AG", "quantity": 10}], "same-key"
        )
    assert session.execute(select(func.count()).select_from(PurchaseOrder)).scalar_one() == 1


def test_idempotency_key_is_normalized_and_malformed_items_are_rejected(session):
    original = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "AG", "product_id": "AG", "quantity": 10}], " trim-key "
    )
    retry = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "AG", "product_id": "AG", "quantity": 10}], "trim-key"
    )
    assert retry.order_id == original.order_id
    with pytest.raises(ValueError, match="اقلام"):
        purchase_orders.create_purchase_order(session, purchaser(), [None], "invalid-line")


def test_capacity_natural_key_is_package_name_and_null_legacy_rows_are_not_allocated(session):
    session.add_all(
        [
            CapacityPackage(user_id=101, package_name=None, allowed=0, used=0, total_allowed=0),
            CapacityPackage(user_id=101, package_name=None, allowed=0, used=0, total_allowed=0),
            CapacityPackage(user_id=101, package_name="AG", allowed=1, used=0, total_allowed=1),
            CapacityPackage(user_id=101, package_name="SCL", allowed=1, used=0, total_allowed=1),
            CapacityPackage(user_id=101, package_name="PSY_ANX", allowed=1, used=0, total_allowed=1),
            CapacityPackage(user_id=101, package_name="PSY_NEO", allowed=1, used=0, total_allowed=1),
        ]
    )
    session.commit()
    with pytest.raises(IntegrityError):
        session.add(CapacityPackage(user_id=101, package_name="AG", allowed=1, used=0, total_allowed=1))
        session.flush()
    session.rollback()
    rows = session.execute(select(CapacityPackage).where(CapacityPackage.user_id == 101)).scalars().all()
    assert sum(row.package_name is None for row in rows) == 2
    assert {row.package_name for row in rows if row.package_name is not None} == {
        "AG",
        "SCL",
        "PSY_ANX",
        "PSY_NEO",
    }


def test_order_ignores_client_submitted_prices_and_totals(session):
    order = purchase_orders.create_purchase_order(
        session,
        purchaser(),
        [
            {
                "category": "PSY",
                "product_id": "PSY_ANX",
                "quantity": 10,
                "unit_price_toman": 1,
                "line_total_toman": 10,
                "total_amount_toman": 10,
            }
        ],
        "no-client-money",
    )
    line = (
        session.execute(select(PurchaseOrderItem).where(PurchaseOrderItem.order_id == order.order_id)).scalars().one()
    )
    assert line.unit_price_toman == 250_000
    assert line.line_total_toman == 2_500_000
    assert order.total_amount_toman == 2_500_000


def test_payment_initialization_is_owner_scoped_idempotent_and_not_paid(session):
    order = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "AG", "product_id": "AG", "quantity": 10}], "init-contract"
    )
    attempt = purchase_orders.create_payment_attempt(session, order.order_id, purchaser(), "init-retry")
    initialization = purchase_orders.PaymentInitialization(
        provider="mock",
        provider_payment_id="external-1",
        redirect_url="https://pay.example.test/session?token=secret-value",
    )
    with pytest.raises(PermissionError):
        purchase_orders.record_payment_initialization(
            session,
            order.order_id,
            attempt.attempt_id,
            purchaser(202, "sch"),
            initialization,
            provider_redirect_hosts=MOCK_PROVIDER_REDIRECT_HOSTS,
        )
    with pytest.raises(ValueError):
        purchase_orders.record_payment_initialization(
            session,
            order.order_id,
            attempt.attempt_id,
            purchaser(),
            purchase_orders.PaymentInitialization("mock", "external-1", "http://pay.example.test/session"),
            provider_redirect_hosts=MOCK_PROVIDER_REDIRECT_HOSTS,
        )
    initialized = purchase_orders.record_payment_initialization(
        session,
        order.order_id,
        attempt.attempt_id,
        purchaser(),
        initialization,
        provider_redirect_hosts=MOCK_PROVIDER_REDIRECT_HOSTS,
    )
    assert initialized.attempt.state == "initialized"
    assert initialized.redirect_url == initialization.redirect_url
    assert initialized.attempt.redirect_url_sha256
    assert not hasattr(initialized.attempt, "redirect_url")
    assert "secret-value" not in repr(initialized.attempt)
    assert (
        purchase_orders.record_payment_initialization(
            session,
            order.order_id,
            attempt.attempt_id,
            purchaser(),
            initialization,
            provider_redirect_hosts=MOCK_PROVIDER_REDIRECT_HOSTS,
        ).attempt.attempt_id
        == attempt.attempt_id
    )
    assert order.state == OrderState.PENDING.value
    assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 0


def test_provider_payment_reference_cannot_be_reused_for_another_attempt(session):
    order = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "AG", "product_id": "AG", "quantity": 10}], "unique-provider-ref"
    )
    first = purchase_orders.create_payment_attempt(session, order.order_id, purchaser(), "provider-ref-1")
    purchase_orders.record_payment_initialization(
        session,
        order.order_id,
        first.attempt_id,
        purchaser(),
        purchase_orders.PaymentInitialization("mock", "shared-reference", "https://pay.example.test/1"),
        provider_redirect_hosts=MOCK_PROVIDER_REDIRECT_HOSTS,
    )
    purchase_orders.record_verified_payment_failure(
        session,
        purchase_orders.VerifiedPaymentFailure(
            provider="mock",
            provider_reference="shared-reference",
            order_id=order.order_id,
            payment_attempt_id=first.attempt_id,
            amount_toman=order.total_amount_toman,
            currency=order.currency,
            outcome="failed",
            provider_response_verified=True,
            verified_at=datetime(2026, 1, 2),
        ),
    )
    retry = purchase_orders.create_payment_attempt(session, order.order_id, purchaser(), "provider-ref-2")
    with pytest.raises(IntegrityError):
        purchase_orders.record_payment_initialization(
            session,
            order.order_id,
            retry.attempt_id,
            purchaser(),
            purchase_orders.PaymentInitialization("mock", "shared-reference", "https://pay.example.test/2"),
            provider_redirect_hosts=MOCK_PROVIDER_REDIRECT_HOSTS,
        )
    session.rollback()
    assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 0


def test_sqlserver_retry_classifier_is_scoped_to_allocation_races():
    deadlock = DBAPIError("UPDATE", {}, Exception("[SQL Server] (1205) deadlock victim"))
    capacity_duplicate = DBAPIError("INSERT", {}, Exception("[SQL Server] (2627) uq_capacity_package_user_package"))
    unrelated_duplicate = DBAPIError("INSERT", {}, Exception("[SQL Server] (2627) users_phone_unique"))
    assert purchase_orders._is_retryable_sqlserver_allocation_error(deadlock, "mssql")
    assert purchase_orders._is_retryable_sqlserver_allocation_error(capacity_duplicate, "mssql")
    assert not purchase_orders._is_retryable_sqlserver_allocation_error(unrelated_duplicate, "mssql")
    assert not purchase_orders._is_retryable_sqlserver_allocation_error(deadlock, "sqlite")


@pytest.mark.parametrize(
    "sqlserver_error",
    [
        "[SQL Server] (1205) deadlock victim",
        "[SQL Server] (2627) uq_capacity_package_user_package duplicate key",
    ],
)
def test_sqlserver_retry_wrapper_uses_bounded_fresh_transactions(monkeypatch, sqlserver_error):
    class FakeTransaction:
        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    class FakeSession:
        def __init__(self):
            self.bind = SimpleNamespace(dialect=SimpleNamespace(name="mssql"))

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def get_bind(self):
            return self.bind

        def begin(self):
            return FakeTransaction()

    calls = []
    delays = []
    sessions = []

    def make_session():
        session = FakeSession()
        sessions.append(session)
        return session

    def finalize(_session, _evidence):
        calls.append(True)
        if len(calls) < 3:
            raise DBAPIError("UPDATE", {}, Exception(sqlserver_error))
        return SimpleNamespace(order_id="order-123")

    monkeypatch.setattr(purchase_orders, "finalize_verified_payment", finalize)
    result = purchase_orders.finalize_verified_payment_with_retry(
        make_session,
        object(),
        retry_delay_seconds=0.01,
        sleep=delays.append,
    )
    assert result == "order-123"
    assert len(calls) == 3
    assert len({id(session) for session in sessions}) == 3
    assert delays == [0.01, 0.02]


@pytest.mark.parametrize(
    "url",
    [
        "not a url",
        "https://untrusted.example.test/checkout",
        "https://checkout.pay.example.test.evil/checkout",
        "https://user:password@pay.example.test/checkout",
        "https://pay.example.test:444/checkout",
        "https://pay.example.test/checkout#secret",
        "https://pay.example.test/checkout\n.evil.test",
    ],
)
def test_payment_initialization_rejects_malformed_or_untrusted_redirects(session, url):
    order = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "AG", "product_id": "AG", "quantity": 10}], f"bad-url-{url[:8]}"
    )
    attempt = purchase_orders.create_payment_attempt(session, order.order_id, purchaser(), "bad-url-attempt")
    with pytest.raises(ValueError):
        purchase_orders.record_payment_initialization(
            session,
            order.order_id,
            attempt.attempt_id,
            purchaser(),
            purchase_orders.PaymentInitialization("mock", "reference", url),
            provider_redirect_hosts=MOCK_PROVIDER_REDIRECT_HOSTS,
        )
    assert attempt.state == "created"
    assert attempt.provider_payment_id is None
    assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 0


def test_payment_initialization_cannot_initialize_canceled_or_paid_attempt(session):
    canceled_order = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "AG", "product_id": "AG", "quantity": 10}], "init-canceled"
    )
    canceled_attempt = start_attempt(session, canceled_order)
    purchase_orders.record_verified_payment_failure(
        session, failed_evidence(canceled_order, canceled_attempt, outcome="canceled")
    )
    purchase_orders.transition_unpaid_order(session, canceled_order.order_id, purchaser(), OrderState.CANCELED)
    initialization = purchase_orders.PaymentInitialization("mock", "new-reference", "https://pay.example.test/checkout")
    with pytest.raises(purchase_orders.OrderConflictError):
        purchase_orders.record_payment_initialization(
            session,
            canceled_order.order_id,
            canceled_attempt.attempt_id,
            purchaser(),
            initialization,
            provider_redirect_hosts=MOCK_PROVIDER_REDIRECT_HOSTS,
        )

    paid_order = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "PSY", "product_id": "PSY_ANX", "quantity": 10}], "init-paid"
    )
    paid_attempt = start_attempt(session, paid_order)
    purchase_orders.finalize_verified_payment(session, evidence(paid_order, paid_attempt))
    with pytest.raises(purchase_orders.OrderConflictError):
        purchase_orders.record_payment_initialization(
            session,
            paid_order.order_id,
            paid_attempt.attempt_id,
            purchaser(),
            initialization,
            provider_redirect_hosts=MOCK_PROVIDER_REDIRECT_HOSTS,
        )


def test_unauthorized_role_and_cross_purchaser_access_are_rejected(session):
    order = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "PSY", "product_id": "PSY_ANX", "quantity": 10}], "owner-check"
    )
    for outsider in (purchaser(202, "sch"), purchaser(101, "con"), purchaser(303, "ocon")):
        with pytest.raises(PermissionError):
            purchase_orders.get_purchase_order(session, order.order_id, outsider)
    assert purchase_orders.get_purchase_order(session, order.order_id, purchaser())["order_id"] == order.order_id


@pytest.mark.parametrize(
    ("user_id", "role", "profile_id"),
    [(101, "ins", 1001), (202, "sch", 2002), (303, "ocon", 3003)],
)
def test_each_purchaser_role_can_create_owned_order_with_db_resolved_profile(session, user_id, role, profile_id):
    order = purchase_orders.create_purchase_order(
        session,
        purchaser(user_id, role),
        [{"category": "PSY", "product_id": "PSY_ANX", "quantity": 10}],
        f"role-{role}",
    )
    assert order.purchaser_user_id == user_id
    assert order.purchaser_role == role
    assert order.purchaser_profile_id == profile_id


@pytest.mark.parametrize(
    "items",
    [
        [],
        [{"category": "PSY", "product_id": "PSY_ANX", "quantity": 11}],
        [{"category": "PSY", "product_id": "PSY_PARENT_RELATIONSHIP", "quantity": 10}],
        [
            {"category": "AG", "product_id": "AG", "quantity": 10},
            {"category": "AG", "product_id": "AG", "quantity": 20},
        ],
    ],
)
def test_invalid_unavailable_or_duplicate_products_are_rejected(session, items):
    with pytest.raises(ValueError):
        purchase_orders.create_purchase_order(session, purchaser(), items, "invalid")


def test_order_expiry_and_payment_attempt_are_guarded(session):
    order = purchase_orders.create_purchase_order(
        session,
        purchaser(),
        [{"category": "PSY", "product_id": "PSY_ANX", "quantity": 10}],
        "expired",
        expires_in=timedelta(days=1),
        now=datetime(2026, 1, 1),
    )
    with pytest.raises(purchase_orders.OrderConflictError):
        purchase_orders.create_payment_attempt(
            session, order.order_id, purchaser(), "expired-attempt", now=datetime(2026, 1, 3)
        )
    with pytest.raises(purchase_orders.OrderConflictError):
        purchase_orders.transition_unpaid_order(
            session, order.order_id, purchaser(), OrderState.EXPIRED, now=datetime(2026, 1, 1)
        )
    purchase_orders.transition_unpaid_order(
        session, order.order_id, purchaser(), OrderState.EXPIRED, now=datetime(2026, 1, 2)
    )
    assert order.state == OrderState.EXPIRED.value
    assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 0


def test_canceled_unpaid_order_cannot_allocate(session):
    order = purchase_orders.create_purchase_order(
        session,
        purchaser(),
        [{"category": "AG", "product_id": "AG", "quantity": 10}],
        "cancel-no-credit",
    )
    attempt = start_attempt(session, order)
    with pytest.raises(purchase_orders.OrderConflictError, match="تلاش پرداخت فعال"):
        purchase_orders.transition_unpaid_order(session, order.order_id, purchaser(), OrderState.CANCELED)
    purchase_orders.record_verified_payment_failure(session, failed_evidence(order, attempt, outcome="canceled"))
    purchase_orders.transition_unpaid_order(session, order.order_id, purchaser(), OrderState.CANCELED)
    assert order.state == OrderState.CANCELED.value
    assert session.execute(select(func.count()).select_from(CapacityPackage)).scalar_one() == 0


def test_unverified_or_mismatched_payment_never_allocates(session):
    order = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "PSY", "product_id": "PSY_ANX", "quantity": 10}], "verify"
    )
    attempt = start_attempt(session, order)
    with pytest.raises(ValueError):
        purchase_orders.finalize_verified_payment(session, evidence(order, attempt, verified=False))
    with pytest.raises(ValueError):
        purchase_orders.finalize_verified_payment(session, evidence(order, attempt, amount=1))
    assert order.state == OrderState.PENDING.value
    assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 0


@pytest.mark.parametrize("outcome", ["failed", "canceled", "expired"])
def test_verified_non_success_payment_is_recorded_retryable_and_never_allocated(session, outcome):
    order = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "PSY", "product_id": "PSY_MBTI", "quantity": 10}], f"{outcome}-attempt"
    )
    attempt = start_attempt(session, order)
    result = purchase_orders.record_verified_payment_failure(session, failed_evidence(order, attempt, outcome=outcome))
    assert result.state == outcome
    assert order.state == OrderState.PENDING.value
    verification = session.execute(select(PaymentVerification)).scalars().one()
    assert verification.outcome == outcome
    assert verification.verified is True
    assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 0
    assert session.execute(select(func.count()).select_from(CapacityPackage)).scalar_one() == 0
    assert (
        purchase_orders.record_verified_payment_failure(
            session, failed_evidence(order, attempt, outcome=outcome)
        ).attempt_id
        == attempt.attempt_id
    )

    retry = purchase_orders.create_payment_attempt(session, order.order_id, purchaser(), f"retry-{outcome}")
    assert retry.attempt_number == 2


def test_unverified_failure_is_not_persisted(session):
    order = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "AG", "product_id": "AG", "quantity": 10}], "unverified-failure"
    )
    attempt = start_attempt(session, order)
    assert (
        purchase_orders.get_purchase_order(session, order.order_id, purchaser())["items"][0]["allocation_state"]
        == "not_allocated"
    )
    with pytest.raises(ValueError):
        purchase_orders.record_verified_payment_failure(session, failed_evidence(order, attempt, verified=False))
    assert attempt.state == "initialized"
    assert session.execute(select(func.count()).select_from(PaymentVerification)).scalar_one() == 0


def test_verified_payment_predicate_compiles_for_sqlserver_bit():
    statement = select(PaymentVerification.id).where(purchase_orders.verified_payment_predicate())
    sql = str(statement.compile(dialect=mssql.dialect(), compile_kwargs={"literal_binds": True}))
    assert "payment_verification.verified = 1" in sql
    assert " IS 1" not in sql.upper()


def test_duplicate_verified_callback_is_idempotent_and_cannot_double_allocate(session):
    order = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "PSY", "product_id": "PSY_NEO", "quantity": 10}], "duplicate-callback"
    )
    attempt = start_attempt(session, order)
    assert (
        purchase_orders.create_payment_attempt(
            session, order.order_id, purchaser(), "payment-retry", now=datetime(2026, 1, 1)
        ).attempt_id
        == attempt.attempt_id
    )
    # Another tab continues the one payment there is.
    assert (
        purchase_orders.create_payment_attempt(
            session, order.order_id, purchaser(), "second-active-attempt", now=datetime(2026, 1, 1)
        )
        is attempt
    )
    proof = evidence(order, attempt)
    purchase_orders.finalize_verified_payment(session, proof)
    purchase_orders.finalize_verified_payment(session, proof)
    assert (
        purchase_orders.get_purchase_order(session, order.order_id, purchaser())["items"][0]["allocation_state"]
        == "allocated"
    )
    entitlement = (
        session.execute(
            select(CapacityPackage).where(CapacityPackage.user_id == 101, CapacityPackage.package_name == "PSY_NEO")
        )
        .scalars()
        .one()
    )
    assert entitlement.allowed == 10
    assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 1
    with pytest.raises(purchase_orders.OrderConflictError):
        purchase_orders.transition_unpaid_order(session, order.order_id, purchaser(), OrderState.CANCELED)


def test_mid_allocation_error_rolls_back_order_verification_and_all_credits(session, monkeypatch):
    order = purchase_orders.create_purchase_order(session, purchaser(), mixed_items(), "atomicity")
    attempt = start_attempt(session, order)
    order_id = order.order_id
    order_pk = order.id
    session.commit()
    real_lock = purchase_orders._locked_capacity
    calls = 0

    def fail_second(session_arg, user_id, product_id):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated allocation failure")
        return real_lock(session_arg, user_id, product_id)

    monkeypatch.setattr(purchase_orders, "_locked_capacity", fail_second)
    with pytest.raises(RuntimeError):
        purchase_orders.finalize_verified_payment(session, evidence(order, attempt))
    session.rollback()
    session.expire_all()
    assert session.get(PurchaseOrder, order_pk).state == OrderState.PENDING.value
    assert session.execute(select(func.count()).select_from(PaymentVerification)).scalar_one() == 0
    assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 0
    assert session.execute(select(func.count()).select_from(CapacityLog)).scalar_one() == 0
    assert session.execute(select(func.count()).select_from(CapacityPackage)).scalar_one() == 0
    assert (
        session.execute(select(PurchaseOrder).where(PurchaseOrder.order_id == order_id)).scalar_one().state
        == OrderState.PENDING.value
    )


def test_duplicate_capacity_rows_are_rejected_before_allocation(session, monkeypatch):
    order = purchase_orders.create_purchase_order(
        session,
        purchaser(),
        [{"category": "PSY", "product_id": "PSY_NEEDS", "quantity": 10}],
        "duplicate-capacity",
    )
    attempt = start_attempt(session, order)

    def reject_duplicate_rows(*_args):
        raise purchase_orders.OrderConflictError("ظرفیت این محصول نیازمند یکسان‌سازی داده است.")

    monkeypatch.setattr(purchase_orders, "_locked_capacity", reject_duplicate_rows)
    with pytest.raises(purchase_orders.OrderConflictError, match="یکسان‌سازی"):
        purchase_orders.finalize_verified_payment(session, evidence(order, attempt))
    session.rollback()
    assert session.execute(select(func.count()).select_from(CapacityAllocation)).scalar_one() == 0


def test_order_listing_is_scoped_to_authenticated_purchaser(session):
    own = purchase_orders.create_purchase_order(
        session, purchaser(), [{"category": "AG", "product_id": "AG", "quantity": 10}], "list-a"
    )
    other = purchase_orders.create_purchase_order(
        session, purchaser(202, "sch"), [{"category": "SCL", "product_id": "SCL", "quantity": 10}], "list-b"
    )
    assert [item.order_id for item in purchase_orders.list_purchase_orders(session, purchaser())] == [own.order_id]
    assert [item.order_id for item in purchase_orders.list_purchase_orders(session, purchaser(202, "sch"))] == [
        other.order_id
    ]
