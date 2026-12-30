"""Authenticated purchase-order actions and the Bank Mellat callback boundary."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select

import config
from helper.assessment_pricing import PURCHASER_ROLES, nama_price_tiers
from helper.db.sqlalchemy.models import PaymentAttempt, PaymentVerification, PurchaseOrder
from helper.db.sqlalchemy.session import create_session, session_scope
from helper.service_errors import service_exception_error_logging
from helper.tracking import get_tracking_code
from services.gateway_helpers import error_response, service_response
from services.mellat_gateway import (
    MellatGatewayError,
    build_redirect_url,
    create_payment_initialization,
    loggable_code,
    settle_payment,
    verify_payment,
)
from services.payment_foundation import VerifiedPayment
from services.purchase_orders import (
    PAYMENT_LOG_ENDPOINT,
    OrderConflictError,
    PaymentInitialization,
    VerifiedPaymentEvidence,
    claimed_reference,
    confirmed_payment,
    create_payment_attempt,
    create_purchase_order,
    finalize_verified_payment_with_retry,
    get_purchase_order,
    payment_transaction_with_retry,
    purchase_order_summaries,
    record_canceled_return,
    record_payment_claim,
    record_payment_initialization,
    record_payment_progress,
    require_current_products,
    uncertain_payment,
    verified_payment_predicate,
)

logger = logging.getLogger(__name__)

MAX_ORDER_PAGE = 10_000
MAX_ORDER_PAGE_SIZE = 50
# The only return that lets the account pay for another order. Every other code leaves the bank
# page open: the same order can be continued, or an operator decides.
CANCELED_RETURN_CODES = frozenset({"17"})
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
    except MellatGatewayError as exc:
        # The attempt was rolled back; the purchaser was never sent to the bank.
        _log_payment_event(order_id.strip(), None, user_info.get("user_id"), "bank_start", bank_code=exc.bank_code)
        return error_response("INSERT", str(exc))
    except (PermissionError, ValueError) as exc:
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


def list_purchase_orders_action(request_data, user_info):
    """The purchaser's own recent orders, so an open payment can be found after its tab is closed."""
    page = request_data.get("page", 1)
    page_size = request_data.get("page_size", 20)
    open_only = request_data.get("open_only", False)
    if (
        type(page) is not int
        or type(page_size) is not int
        or type(open_only) is not bool
        or not 1 <= page <= MAX_ORDER_PAGE
        or not 1 <= page_size <= MAX_ORDER_PAGE_SIZE
    ):
        return error_response("SELECT", "بازه فهرست سفارش معتبر نیست.")
    try:
        with session_scope() as session:
            data = purchase_order_summaries(
                session, user_info, page=page, page_size=page_size, open_only=open_only
            )
        return service_response("SELECT", get_tracking_code(), data, "")
    except PermissionError as exc:
        return error_response("SELECT", str(exc))


def resume_purchase_payment_action(request_data, user_info):
    """Finish a confirmed order of this purchaser, or ask the bank again about an uncertain one.

    Never starts a payment.
    """
    order_id = request_data.get("order_id")
    if not isinstance(order_id, str) or not order_id.strip():
        return error_response("INSERT", "شناسه سفارش معتبر نیست.")
    order_id = order_id.strip()
    try:
        with session_scope() as session:
            get_purchase_order(session, order_id, user_info)  # ownership
        payment_status = resume_payment(order_id)
        with session_scope() as session:
            data = get_purchase_order(session, order_id, user_info)
        return service_response("INSERT", get_tracking_code(), {**data, "payment_status": payment_status}, "")
    except (PermissionError, ValueError) as exc:
        return error_response("INSERT", str(exc))


def resume_payment(order_id: str) -> str:
    """Continue from the last recorded step; returns ``paid`` or a pending status.

    Uses only what is recorded. For an uncertain payment the bank is asked to confirm it again,
    and only its "0" counts; an order nobody returned from the bank with cannot be resumed.
    """
    with session_scope() as session:
        order = session.execute(select(PurchaseOrder).where(PurchaseOrder.order_id == order_id)).scalars().first()
        verification = (
            confirmed_payment(session, order_id) or uncertain_payment(session, order) if order is not None else None
        )
        if order is not None and order.state == "paid":
            return "paid"
        if order is None or order.state != "pending" or verification is None:
            raise OrderConflictError("پرداختی برای پیگیری یا تکمیل این سفارش ثبت نشده است.")
        payment = _payment_in_progress(
            session,
            order,
            session.get(PaymentAttempt, verification.payment_attempt_id),
            claimed_reference(verification),
            verification.verification_payload_hash,
        )
    return _complete_payment(payment)


@dataclass(frozen=True)
class _PaymentInProgress:
    attempt_pk: int
    purchaser_user_id: int
    evidence: VerifiedPaymentEvidence
    confirmed: bool
    settled: bool
    closed_reason: str | None


def _payment_in_progress(session, order, attempt, sale_reference_id, payload_hash) -> _PaymentInProgress:
    try:
        require_current_products(session, order.order_id)
        closed_reason = None
    except OrderConflictError as exc:
        closed_reason = str(exc)
    return _PaymentInProgress(
        attempt_pk=attempt.id,
        purchaser_user_id=order.purchaser_user_id,
        evidence=VerifiedPaymentEvidence(
            payment=VerifiedPayment(
                verified=True,
                amount_toman=attempt.amount_toman,
                currency=attempt.currency,
                provider_reference=sale_reference_id,
            ),
            provider="mellat",
            order_id=order.order_id,
            payment_attempt_id=attempt.attempt_id,
            verified_at=datetime.now(timezone.utc).replace(tzinfo=None),
            verification_payload_hash=payload_hash,
            provider_payment_id=attempt.provider_payment_id,
        ),
        confirmed=confirmed_payment(session, order.order_id) is not None,
        settled=attempt.state == "verified",
        closed_reason=closed_reason,
    )


def _complete_payment(payment: _PaymentInProgress) -> str:
    """Record the claim, confirm, settle and allocate, committing each before the next step.

    No database lock is held while waiting for the bank. Only the bank's "0" counts as success:
    any other answer, or none, leaves the recorded state as it is for a retry or an operator.
    """
    evidence = payment.evidence
    pending = "settlement_pending" if payment.confirmed else "verification_pending"
    step = "record_claim"
    try:
        if not payment.settled:
            # First of all, so that no failure below can hide that the purchaser may have paid.
            payment_transaction_with_retry(create_session, lambda session: record_payment_claim(session, evidence))
        step = "check_products"
        if payment.closed_reason:
            # Before any bank request: never complete a sale that can't be delivered.
            _report_payment(payment, step, reason=payment.closed_reason)
            return pending
        if not payment.confirmed:
            step = "bank_verify"
            code = verify_payment(payment.attempt_pk, evidence.payment.provider_reference)
            if code != "0":
                _report_payment(payment, step, bank_code=code)
                return pending
            step = "record_verification"
            payment_transaction_with_retry(
                create_session, lambda session: record_payment_progress(session, evidence, settled=False)
            )
            pending = "settlement_pending"
        if not payment.settled:
            step = "bank_settle"
            code = settle_payment(payment.attempt_pk, evidence.payment.provider_reference)
            if code != "0":
                _report_payment(payment, step, bank_code=code)
                return pending
            step = "record_settlement"
            payment_transaction_with_retry(
                create_session, lambda session: record_payment_progress(session, evidence, settled=True)
            )
        step = "allocate"
        finalize_verified_payment_with_retry(create_session, evidence)
        return "paid"
    except Exception as exc:
        _report_payment(payment, step, reason=f"{type(exc).__name__}: {exc}")
        return pending


def _report_payment(
    payment: _PaymentInProgress, step: str, *, bank_code: str | None = None, reason: str | None = None
) -> None:
    _log_payment_event(
        payment.evidence.order_id,
        payment.attempt_pk,
        payment.purchaser_user_id,
        step,
        bank_code=None if bank_code is None else loggable_code(bank_code),
        reason=reason,
    )


def _log_payment_event(
    order_id: str,
    attempt_pk: int | None,
    user_id: int | None,
    step: str,
    *,
    bank_code: str | None = None,
    reason: str | None = None,
) -> None:
    """Record for investigation which step did not finish, and the bank's code if it answered.

    ``bank_order_id`` is the number sent to the bank for this attempt, so the payment can be found
    in the merchant panel. The bank's own references, credentials and raw answers are left out.
    Never raises; the process log keeps the essentials when the database can't be written.
    """
    logger.error(
        "Payment stopped at %s: order %s, bank order %s, bank code %s", step, order_id, attempt_pk, bank_code
    )
    service_exception_error_logging(
        PAYMENT_LOG_ENDPOINT,
        step,
        f"Bank Mellat answered {bank_code}" if bank_code else reason or "No answer from Bank Mellat",
        {"order_id": order_id, "bank_order_id": attempt_pk, "bank_code": bank_code},
        {"user_id": user_id},
    )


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

        reference = str(sale_reference_id or "")
        claims_payment = (
            str(res_code or "") == "0" and reference.isascii() and reference.isdecimal() and len(reference) <= 50
        )
        payload_hash = hashlib.sha256(
            "|".join((ref_id, str(res_code or ""), sale_order_id, reference)).encode("utf-8")
        ).hexdigest()
        payment = _payment_in_progress(session, order, attempt, reference, payload_hash)
        recorded = confirmed_payment(session, order.order_id)
        if recorded is not None and order.state == "pending" and not claims_payment:
            return {"status": "settlement_pending", "order_id": order.order_id}
        if (
            order.state != "pending"
            or attempt.state not in {"initialized", "verified"}
            or (
                recorded is not None
                and (recorded.payment_attempt_id, recorded.provider_reference) != (attempt.id, reference)
            )
        ):
            conflict = f"order {order.state}, attempt {attempt.state}"
            unpaid = False
        elif (
            attempt.amount_toman != order.total_amount_toman
            or attempt.currency != order.currency
            or not claims_payment
        ):
            conflict = None
            unpaid = True
        else:
            conflict = None
            unpaid = False

    order_id = payment.evidence.order_id
    if conflict:
        if claims_payment:  # the purchaser may have been charged for an order we can't complete
            _report_payment(payment, "callback_conflict", reason=conflict)
        return {"status": "conflict", "order_id": order_id}
    if unpaid:
        # Reported by the purchaser's browser, so it never ends the attempt.
        _report_payment(payment, "callback_not_paid", bank_code=res_code)
        if res_code in CANCELED_RETURN_CODES:
            try:
                payment_transaction_with_retry(
                    create_session, lambda session: record_canceled_return(session, order_id, payment.attempt_pk)
                )
            except Exception as exc:  # stays open, which is the safe side
                _report_payment(payment, "record_return", reason=f"{type(exc).__name__}: {exc}")
        return {"status": "not_paid", "order_id": order_id}
    return {"status": _complete_payment(payment), "order_id": order_id}
