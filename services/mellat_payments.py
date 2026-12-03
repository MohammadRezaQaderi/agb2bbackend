from __future__ import annotations

import hashlib
import json
import logging
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Mapping

from sqlalchemy import select

from helper.db.sqlalchemy.models import PaymentAttempt, PaymentVerification, PurchaseOrder
from helper.db.sqlalchemy.session import create_session
from services.payment_foundation import VerifiedPayment
from services.payment_providers.mellat import (
    MELLAT_PROVIDER,
    MellatCallback,
    MellatError,
    MellatGateway,
    MellatInitializationRejected,
    MellatSettings,
    parse_callback,
)
from services.purchase_orders import (
    OrderConflictError,
    PaymentInitialization,
    VerifiedPaymentEvidence,
    create_payment_attempt,
    create_purchase_order,
    finalize_verified_payment_with_retry,
    get_purchase_order,
    record_payment_initialization,
)

logger = logging.getLogger(__name__)


class MellatPaymentUnavailable(RuntimeError):
    pass


class MellatPaymentPending(RuntimeError):
    """The provider outcome is uncertain; the attempt must not be reinitialized."""


@dataclass(frozen=True)
class MellatCallbackResult:
    order_id: str | None
    outcome: str
    status_category: str
    message: str


@contextmanager
def _transaction(session_factory):
    session = session_factory()
    try:
        with session.begin():
            yield session
    finally:
        session.close()


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def start_mellat_purchase(
    user_info: Mapping,
    items: list[dict],
    order_idempotency_key: str,
    attempt_idempotency_key: str,
    *,
    settings: MellatSettings,
    session_factory: Callable = create_session,
    gateway_factory: Callable = MellatGateway,
) -> dict:
    if not settings.enabled:
        raise MellatPaymentUnavailable("پرداخت آنلاین در حال حاضر فعال نیست.")
    settings.validate()
    if not isinstance(attempt_idempotency_key, str) or not attempt_idempotency_key.strip():
        raise ValueError("کلید تکرارپذیری پرداخت معتبر نیست.")

    with _transaction(session_factory) as session:
        order = create_purchase_order(session, user_info, items, order_idempotency_key)
        attempt = create_payment_attempt(session, order.order_id, user_info, attempt_idempotency_key)
        if attempt.provider == MELLAT_PROVIDER and attempt.state == "initialized" and attempt.provider_payment_id:
            ref_id = attempt.provider_payment_id
            payment_url = settings.payment_url
            separator = "&" if "?" in payment_url else "?"
            return {
                "order_id": order.order_id,
                "payment_attempt_id": attempt.attempt_id,
                "redirect_url": f"{payment_url}{separator}RefId={ref_id}",
                "state": "initialized",
                "currency": order.currency,
                "total_amount_toman": order.total_amount_toman,
            }
        if attempt.state != "created":
            raise OrderConflictError("وضعیت تلاش پرداخت برای آغاز درگاه معتبر نیست.")
        if attempt.initialization_started_at is not None:
            raise MellatPaymentPending("درخواست پرداخت در حال بررسی است؛ دوباره‌سازی تلاش پرداخت مجاز نیست.")
        attempt.provider = MELLAT_PROVIDER
        attempt.initialization_started_at = _now()
        attempt.edited_time = attempt.initialization_started_at
        session.flush()
        order_id, attempt_id, attempt_row_id = order.order_id, attempt.attempt_id, attempt.id
        amount_toman, order_total, currency = attempt.amount_toman, order.total_amount_toman, order.currency

    if amount_toman != order_total or currency != "IRT":
        raise ValueError("مبلغ سفارش با تلاش پرداخت مطابقت ندارد.")
    try:
        gateway = gateway_factory(settings)
        ref_id, redirect_url = gateway.initialize(sale_order_id=attempt_row_id, amount_toman=amount_toman)
    except MellatInitializationRejected:
        with _transaction(session_factory) as session:
            attempt = (
                session.execute(select(PaymentAttempt).where(PaymentAttempt.attempt_id == attempt_id)).scalars().first()
            )
            if attempt and attempt.state == "created" and attempt.initialization_started_at:
                attempt.state = "failed"
                attempt.completed_at = _now()
                attempt.edited_time = attempt.completed_at
        raise
    except MellatError as exc:
        raise MellatPaymentPending(
            "نتیجه درخواست به درگاه مشخص نیست؛ برای جلوگیری از پرداخت تکراری تلاش دیگری نسازید."
        ) from exc
    except Exception as exc:
        raise MellatPaymentPending(
            "نتیجه درخواست به درگاه مشخص نیست؛ برای جلوگیری از پرداخت تکراری تلاش دیگری نسازید."
        ) from exc

    with _transaction(session_factory) as session:
        initialized = record_payment_initialization(
            session,
            order_id,
            attempt_id,
            user_info,
            PaymentInitialization(
                provider=MELLAT_PROVIDER,
                provider_payment_id=ref_id,
                redirect_url=redirect_url,
            ),
            provider_redirect_hosts={MELLAT_PROVIDER: settings.redirect_hosts},
        )
        order = session.execute(select(PurchaseOrder).where(PurchaseOrder.order_id == order_id)).scalars().one()
        return {
            "order_id": order_id,
            "payment_attempt_id": attempt_id,
            "redirect_url": initialized.redirect_url,
            "state": initialized.attempt.state,
            "currency": order.currency,
            "total_amount_toman": order.total_amount_toman,
        }


def handle_mellat_callback(
    fields: dict[str, str],
    *,
    settings: MellatSettings,
    session_factory: Callable = create_session,
    gateway_factory: Callable = MellatGateway,
) -> MellatCallbackResult:
    if not settings.enabled:
        return MellatCallbackResult(None, "disabled", "unavailable", "پرداخت آنلاین فعال نیست.")
    try:
        callback = parse_callback(fields)
    except ValueError:
        return MellatCallbackResult(None, "invalid_callback", "unknown", "اطلاعات بازگشتی پرداخت معتبر نیست.")
    with _transaction(session_factory) as session:
        attempt = (
            session.execute(select(PaymentAttempt).where(PaymentAttempt.id == callback.sale_order_id)).scalars().first()
        )
        if attempt is None or attempt.provider != MELLAT_PROVIDER or attempt.provider_payment_id != callback.ref_id:
            return MellatCallbackResult(None, "invalid_reference", "unknown", "مرجع پرداخت معتبر نیست.")
        order = (
            session.execute(select(PurchaseOrder).where(PurchaseOrder.order_id == attempt.order_id)).scalars().first()
        )
        if (
            order is None
            or order.currency != "IRT"
            or attempt.currency != "IRT"
            or order.total_amount_toman != attempt.amount_toman
        ):
            return MellatCallbackResult(None, "order_mismatch", "unknown", "اطلاعات سفارش با پرداخت مطابقت ندارد.")
        if callback.response_code != "0":
            # ResCode is browser submitted and does not prove a final unsuccessful
            # outcome. Resolve the saved order for the result page, but keep pending.
            return MellatCallbackResult(order.order_id, "provider_not_success", "pending", "نتیجه پرداخت از سمت درگاه نیازمند بررسی است.")
        if (attempt.expires_at and attempt.expires_at <= _now()) or (order.expires_at and order.expires_at <= _now()):
            return MellatCallbackResult(order.order_id, "expired_window", "pending", "مهلت پرداخت به پایان رسیده است.")
        if order.state == "paid":
            existing = (
                session.execute(
                    select(PaymentVerification).where(
                        PaymentVerification.payment_attempt_id == attempt.id,
                        PaymentVerification.provider == MELLAT_PROVIDER,
                        PaymentVerification.provider_payment_id == callback.ref_id,
                        PaymentVerification.provider_reference == callback.sale_reference_id,
                        PaymentVerification.outcome == "succeeded",
                        PaymentVerification.verified.is_(True),
                    )
                )
                .scalars()
                .first()
            )
            if existing:
                return MellatCallbackResult(order.order_id, "duplicate_success", "paid", "پرداخت با موفقیت ثبت شده است.")
            return MellatCallbackResult(order.order_id, "state_mismatch", "unknown", "وضعیت سفارش با این پرداخت مطابقت ندارد.")
        if order.state != "pending" or attempt.state != "initialized":
            return MellatCallbackResult(order.order_id, "state_mismatch", "unknown", "وضعیت سفارش برای تأیید پرداخت معتبر نیست.")
        if callback.sale_order_id != attempt.id:
            return MellatCallbackResult(None, "invalid_reference", "unknown", "شماره سفارش درگاه معتبر نیست.")
        order_id = order.order_id
        payment_attempt_id = attempt.attempt_id
        amount_toman = order.total_amount_toman
        provider_payment_id = attempt.provider_payment_id

    try:
        gateway = gateway_factory(settings)
        settled = gateway.verify_and_settle(
            attempt_id=callback.sale_order_id,
            sale_reference_id=callback.sale_reference_id,
        )
    except Exception:
        # A transport/protocol error is ambiguous; do not make a retryable failure.
        return MellatCallbackResult(order_id, "verification_uncertain", "pending", "نتیجه تأیید بانکی نامشخص است.")
    if not settled:
        # Mellat Verify/Settle negative codes do not establish a definitive canceled
        # or expired payment outcome, so retain the initialized state.
        return MellatCallbackResult(order_id, "verification_rejected", "pending", "پرداخت توسط بانک تأیید نشد.")

    payload_hash = hashlib.sha256(
        json.dumps(
            {
                "sale_order_id": callback.sale_order_id,
                "ref_id": callback.ref_id,
                "sale_reference_id": callback.sale_reference_id,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("ascii")
    ).hexdigest()
    evidence = VerifiedPaymentEvidence(
        payment=VerifiedPayment(
            verified=True,
            amount_toman=amount_toman,
            currency="IRT",
            provider_reference=callback.sale_reference_id,
        ),
        provider=MELLAT_PROVIDER,
        order_id=order_id,
        payment_attempt_id=payment_attempt_id,
        verified_at=_now(),
        verification_payload_hash=payload_hash,
        provider_payment_id=provider_payment_id,
    )
    try:
        finalize_verified_payment_with_retry(session_factory, evidence)
    except Exception as exc:
        logger.error("Mellat finalization failed (error_type=%s)", type(exc).__name__)
        return MellatCallbackResult(order_id, "verified_finalization_failed", "pending", "تأیید بانکی انجام شد، اما ثبت نهایی سفارش کامل نشد. لطفاً با پشتیبانی تماس بگیرید.")
    return MellatCallbackResult(order_id, "paid", "paid", "پرداخت با موفقیت انجام شد.")


def get_purchase_order_action(request_data: dict, user_info: dict):
    from services.gateway_helpers import error_response, service_response
    from helper.tracking import get_tracking_code

    order_id = request_data.get("order_id") if isinstance(request_data, dict) else None
    try:
        with create_session() as session:
            result = get_purchase_order(session, order_id, user_info)
        return service_response("SELECT", get_tracking_code(), result, "")
    except PermissionError as exc:
        return error_response("SELECT", str(exc))
    except ValueError as exc:
        return error_response("SELECT", str(exc))


def start_mellat_purchase_action(request_data: dict, user_info: dict):
    from services.gateway_helpers import error_response, service_response
    from helper.tracking import get_tracking_code

    try:
        result = start_mellat_purchase(
            user_info=user_info,
            items=request_data.get("items"),
            order_idempotency_key=request_data.get("order_idempotency_key"),
            attempt_idempotency_key=request_data.get("payment_idempotency_key"),
            settings=MellatSettings.from_env(),
        )
        return service_response("INSERT", get_tracking_code(), result, "")
    except (ValueError, PermissionError, OrderConflictError, MellatPaymentUnavailable, MellatPaymentPending) as exc:
        return error_response("INSERT", str(exc))
    except MellatError:
        return error_response("INSERT", "امکان آغاز پرداخت در حال حاضر وجود ندارد.")
