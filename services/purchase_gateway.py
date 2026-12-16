"""Authenticated purchase-order actions and the Bank Mellat callback boundary."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from sqlalchemy import select

import config
from helper.assessment_pricing import PURCHASER_ROLES, nama_price_tiers
from helper.db.sqlalchemy.models import PaymentAttempt, PaymentVerification, PurchaseOrder
from helper.db.sqlalchemy.session import create_session, session_scope
from helper.tracking import get_tracking_code
from services.gateway_helpers import error_response, service_response
from services.mellat_gateway import (
    MellatGatewayError,
    build_redirect_url,
    create_payment_initialization,
    verify_and_settle,
)
from services.payment_foundation import VerifiedPayment
from services.purchase_orders import (
    OrderConflictError,
    PaymentInitialization,
    VerifiedPaymentEvidence,
    create_payment_attempt,
    create_purchase_order,
    finalize_verified_payment_with_retry,
    get_purchase_order,
    record_payment_initialization,
    verified_payment_predicate,
)

MELLAT_REDIRECT_HOSTS = {"mellat": {"bpm.shaparak.ir"}}


def create_purchase_order_action(request_data, user_info):
    if user_info.get("role") not in PURCHASER_ROLES:
        return error_response("INSERT", "خریدار مجاز نیست.")
    if config.NAMA_ENABLED and nama_price_tiers() is None:
        # Old AG/SCL/PSY products are closed at the NAMA cutover; NAMA checkout opens only
        # once the owner configures valid NAMA price tiers (the quote enforces NAMA-only).
        return error_response("INSERT", "قیمت نما هنوز تعیین نشده است؛ خرید نما فعلاً ممکن نیست.")
    try:
        with session_scope() as session:
            order = create_purchase_order(
                session,
                user_info,
                request_data.get("items"),
                request_data.get("idempotency_key"),
            )
            data = get_purchase_order(session, order.order_id, user_info)
        return service_response("INSERT", get_tracking_code(), data, "")
    except (PermissionError, ValueError) as exc:
        return error_response("INSERT", str(exc))


def start_mellat_payment_action(request_data, user_info):
    if user_info.get("role") not in PURCHASER_ROLES:
        return error_response("INSERT", "خریدار مجاز نیست.")
    if not config.MELLAT_ENABLED:
        return error_response("INSERT", "درگاه پرداخت بانک ملت در این محیط فعال نشده است.")

    order_id = request_data.get("order_id")
    idempotency_key = request_data.get("idempotency_key")
    if not isinstance(order_id, str) or not order_id.strip():
        return error_response("INSERT", "شناسه سفارش معتبر نیست.")
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        return error_response("INSERT", "کلید تکرارپذیری پرداخت معتبر نیست.")

    try:
        with session_scope() as session:
            attempt = create_payment_attempt(
                session,
                order_id.strip(),
                user_info,
                idempotency_key.strip(),
            )
            if attempt.state == "initialized":
                if attempt.provider != "mellat" or not attempt.provider_payment_id:
                    raise OrderConflictError("این تلاش پرداخت قبلاً با درگاه دیگری آغاز شده است.")
                initialization = PaymentInitialization(
                    provider="mellat",
                    provider_payment_id=attempt.provider_payment_id,
                    redirect_url=build_redirect_url(attempt.provider_payment_id),
                )
            elif attempt.state == "created":
                initialization = create_payment_initialization(
                    attempt.id,
                    attempt.amount_toman,
                )
            else:
                raise OrderConflictError("این تلاش پرداخت قبلاً نهایی شده یا قابل استفاده نیست.")

            initialized = record_payment_initialization(
                session,
                order_id.strip(),
                attempt.attempt_id,
                user_info,
                initialization,
                provider_redirect_hosts=MELLAT_REDIRECT_HOSTS,
            )
            response_data = {
                "order_id": order_id.strip(),
                "payment_attempt_id": attempt.attempt_id,
                "provider": "mellat",
                "amount_toman": attempt.amount_toman,
                "amount_rial": attempt.amount_toman * 10,
                "currency": attempt.currency,
                "redirect_url": initialized.redirect_url,
                "payment_enabled": True,
            }
        return service_response("INSERT", get_tracking_code(), response_data, "")
    except (PermissionError, ValueError, MellatGatewayError) as exc:
        return error_response("INSERT", str(exc))


def get_purchase_order_action(request_data, user_info):
    if user_info.get("role") not in PURCHASER_ROLES:
        return error_response("SELECT", "خریدار مجاز نیست.")
    order_id = request_data.get("order_id")
    if not isinstance(order_id, str) or not order_id.strip():
        return error_response("SELECT", "شناسه سفارش معتبر نیست.")
    try:
        with session_scope() as session:
            data = get_purchase_order(session, order_id.strip(), user_info)
        return service_response("SELECT", get_tracking_code(), data, "")
    except (PermissionError, ValueError) as exc:
        return error_response("SELECT", str(exc))


def process_mellat_callback(
    *,
    ref_id: str | None,
    res_code: str | None,
    sale_order_id: str | None,
    sale_reference_id: str | None,
) -> dict:
    """Validate callback correlation, verify/settle at Mellat, then atomically allocate."""
    if not config.MELLAT_ENABLED:
        return {"status": "unavailable", "order_id": None}
    if (
        not isinstance(ref_id, str)
        or not ref_id
        or len(ref_id) > 150
        or not isinstance(sale_order_id, str)
        or not sale_order_id.isdecimal()
        or len(sale_order_id) > 10
    ):
        return {"status": "invalid_callback", "order_id": None}

    attempt_pk = int(sale_order_id)
    with session_scope() as session:
        attempt = session.get(PaymentAttempt, attempt_pk)
        if (
            attempt is None
            or attempt.provider != "mellat"
            or attempt.provider_payment_id != ref_id
        ):
            return {"status": "invalid_callback", "order_id": None}

        order = session.execute(
            select(PurchaseOrder).where(PurchaseOrder.order_id == attempt.order_id)
        ).scalars().first()
        if order is None:
            return {"status": "invalid_callback", "order_id": None}

        if order.state == "paid":
            prior = session.execute(
                select(PaymentVerification).where(
                    PaymentVerification.payment_attempt_id == attempt.id,
                    PaymentVerification.provider == "mellat",
                    PaymentVerification.provider_reference == str(sale_reference_id or ""),
                    PaymentVerification.outcome == "succeeded",
                    verified_payment_predicate(),
                )
            ).scalars().first()
            return {
                "status": "paid" if prior is not None else "conflict",
                "order_id": order.order_id,
            }

        if order.state != "pending" or attempt.state != "initialized":
            return {"status": "conflict", "order_id": order.order_id}
        if (
            attempt.amount_toman != order.total_amount_toman
            or attempt.currency != order.currency
            or not sale_reference_id
            or not str(sale_reference_id).isdecimal()
            or str(res_code or "") != "0"
        ):
            return {"status": "not_paid", "order_id": order.order_id}

        order_id = order.order_id
        payment_attempt_id = attempt.attempt_id
        amount_toman = attempt.amount_toman
        currency = attempt.currency

    settlement = verify_and_settle(attempt_pk, str(sale_reference_id))
    if settlement.status != "settled":
        return {"status": settlement.status, "order_id": order_id}

    verified_at = datetime.now(timezone.utc).replace(tzinfo=None)
    callback_fingerprint = "|".join(
        (ref_id, str(res_code or ""), sale_order_id, str(sale_reference_id))
    )
    evidence = VerifiedPaymentEvidence(
        payment=VerifiedPayment(
            verified=True,
            amount_toman=amount_toman,
            currency=currency,
            provider_reference=str(sale_reference_id),
        ),
        provider="mellat",
        order_id=order_id,
        payment_attempt_id=payment_attempt_id,
        verified_at=verified_at,
        verification_payload_hash=hashlib.sha256(callback_fingerprint.encode("utf-8")).hexdigest(),
        provider_payment_id=ref_id,
    )
    finalized_order_id = finalize_verified_payment_with_retry(create_session, evidence)
    return {"status": "paid", "order_id": finalized_order_id}
