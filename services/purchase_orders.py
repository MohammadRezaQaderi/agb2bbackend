"""Persistent purchase-order primitives. Intentionally not exposed as API actions."""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit
from uuid import uuid4

from sqlalchemy import select, true
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

import config
from helper.assessment_pricing import (
    NAMA_PRICE_SOURCE,
    NAMA_PRODUCT,
    PRICE_CURRENCY,
    PRICE_SCHEDULE_VERSION,
    PURCHASER_ROLES,
    nama_price_schedule_version,
    quote_purchase_cart,
)
from helper.db.sqlalchemy.models import (
    CapacityAllocation,
    CapacityLog,
    CapacityPackage,
    Institute,
    OwnerConsultant,
    PaymentAttempt,
    PaymentVerification,
    PurchaseOrder,
    PurchaseOrderItem,
    School,
)
from services.payment_foundation import OrderState, VerifiedPayment


def verified_payment_predicate():
    """Use equality for SQL Server BIT (IS TRUE compiles to invalid IS 1)."""
    return PaymentVerification.verified == true()


class OrderConflictError(ValueError):
    """The request conflicts with an existing order or invalid state."""


@dataclass(frozen=True)
class VerifiedPaymentEvidence:
    payment: VerifiedPayment
    provider: str
    order_id: str
    payment_attempt_id: str
    verified_at: datetime
    verification_payload_hash: str | None = None
    provider_payment_id: str | None = None


@dataclass(frozen=True)
class VerifiedPaymentFailure:
    provider: str
    provider_reference: str
    order_id: str
    payment_attempt_id: str
    amount_toman: int
    currency: str
    outcome: str
    provider_response_verified: bool
    verified_at: datetime
    verification_payload_hash: str | None = None


@dataclass(frozen=True)
class PaymentInitialization:
    provider: str
    provider_payment_id: str
    redirect_url: str
    expires_at: datetime | None = None


@dataclass(frozen=True)
class PaymentInitializationResult:
    attempt: PaymentAttempt
    redirect_url: str


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _canonical_request(items: list[Mapping[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    canonical = []
    for item in items:
        canonical.append(
            {
                "category": item.get("category"),
                "product_id": item.get("product_id"),
                "quantity": item.get("quantity"),
            }
        )
    canonical.sort(key=lambda row: (str(row["category"]), str(row["product_id"])))
    raw = json.dumps(canonical, ensure_ascii=True, separators=(",", ":"))
    return canonical, hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _owned_order(session: Session, order_id: str, user_info: Mapping[str, Any]) -> PurchaseOrder:
    if user_info.get("role") not in PURCHASER_ROLES:
        raise PermissionError("به این سفارش دسترسی ندارید.")
    order = session.execute(select(PurchaseOrder).where(PurchaseOrder.order_id == order_id)).scalars().first()
    if order is None or order.purchaser_user_id != user_info.get("user_id"):
        raise PermissionError("به این سفارش دسترسی ندارید.")
    return order


def create_purchase_order(
    session: Session,
    user_info: Mapping[str, Any],
    items: list[Mapping[str, Any]],
    idempotency_key: str,
    *,
    expires_in: timedelta = timedelta(minutes=30),
    now: datetime | None = None,
) -> PurchaseOrder:
    """Create a draft from a fresh backend quote; caller owns transaction commit."""
    user_id = user_info.get("user_id")
    role = user_info.get("role")
    if role not in PURCHASER_ROLES or type(user_id) is not int or user_id <= 0:
        raise PermissionError("خریدار مجاز نیست.")
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 100:
        raise ValueError("کلید تکرارپذیری سفارش معتبر نیست.")
    if not isinstance(items, list) or not items:
        raise ValueError("سبد خرید خالی است.")
    if any(not isinstance(item, Mapping) for item in items):
        raise ValueError("یکی از اقلام سبد خرید معتبر نیست.")
    if expires_in <= timedelta(0):
        raise ValueError("مهلت سفارش معتبر نیست.")

    idempotency_key = idempotency_key.strip()
    canonical, fingerprint = _canonical_request(items)
    prior = (
        session.execute(
            select(PurchaseOrder).where(
                PurchaseOrder.purchaser_user_id == user_id,
                PurchaseOrder.idempotency_key == idempotency_key,
            )
        )
        .scalars()
        .first()
    )
    if prior:
        if prior.request_fingerprint != fingerprint:
            raise OrderConflictError("این کلید قبلاً برای سفارش دیگری استفاده شده است.")
        return prior

    quote_items = [
        {
            "category": row["category"],
            "product_id": row["product_id"],
            "quantity": row["quantity"],
        }
        for row in canonical
    ]
    quote = quote_purchase_cart(quote_items, session)  # priced inside the order's transaction
    if quote.get("currency") != PRICE_CURRENCY:
        raise ValueError("واحد پول قیمت‌گذاری برای ایجاد سفارش معتبر نیست.")

    timestamp = now or _utc_now()
    profile_model, profile_id_field = {
        "ins": (Institute, Institute.ins_id),
        "sch": (School, School.sch_id),
        "ocon": (OwnerConsultant, OwnerConsultant.ocon_id),
    }[role]
    purchaser_profile_id = session.execute(
        select(profile_id_field).where(profile_model.user_id == user_id)
    ).scalar_one_or_none()
    if type(purchaser_profile_id) is not int or purchaser_profile_id <= 0:
        raise ValueError("پروفایل خریدار یافت نشد.")
    line_versions = {_line_schedule_version(line) for line in quote["items"]}
    order = PurchaseOrder(
        order_id=str(uuid4()),
        purchaser_user_id=user_id,
        purchaser_role=role,
        purchaser_profile_id=purchaser_profile_id,
        idempotency_key=idempotency_key,
        request_fingerprint=fingerprint,
        currency=quote["currency"],
        total_amount_toman=quote["total_amount_toman"],
        price_schedule_version="+".join(sorted(line_versions)),
        state=OrderState.DRAFT.value,
        expires_at=timestamp + expires_in,
        created_time=timestamp,
        edited_time=timestamp,
    )
    session.add(order)
    session.flush()
    for line in quote["items"]:
        session.add(
            PurchaseOrderItem(
                order_id=order.order_id,
                category=line["category"],
                product_id=line["product_id"],
                product_name=line["product_name"],
                quantity=line["quantity"],
                unit_price_toman=line["unit_price_toman"],
                line_total_toman=line["line_total_toman"],
                currency=line["currency"],
                price_source=line["price_source"],
                price_schedule_version=_line_schedule_version(line),
                created_time=timestamp,
                edited_time=timestamp,
            )
        )
    session.flush()
    return order


def get_purchase_order(session: Session, order_id: str, user_info: Mapping[str, Any]) -> dict[str, Any]:
    order = _owned_order(session, order_id, user_info)
    lines = (
        session.execute(
            select(PurchaseOrderItem).where(PurchaseOrderItem.order_id == order.order_id).order_by(PurchaseOrderItem.id)
        )
        .scalars()
        .all()
    )
    allocated_item_ids = {
        row.order_item_id
        for row in session.execute(select(CapacityAllocation).where(CapacityAllocation.order_id == order.order_id))
        .scalars()
        .all()
    }
    return {
        "order_id": order.order_id,
        "state": order.state,
        "currency": order.currency,
        "total_amount_toman": order.total_amount_toman,
        "created_time": order.created_time,
        "expires_at": order.expires_at,
        "payment_confirmed": confirmed_payment(session, order.order_id) is not None,
        "items": [
            {
                "category": line.category,
                "product_id": line.product_id,
                "product_name": line.product_name,
                "quantity": line.quantity,
                "unit_price_toman": line.unit_price_toman,
                "line_total_toman": line.line_total_toman,
                "currency": line.currency,
                "allocation_state": "allocated" if line.id in allocated_item_ids else "not_allocated",
            }
            for line in lines
        ],
    }


def list_purchase_orders(
    session: Session,
    user_info: Mapping[str, Any],
    *,
    limit: int = 50,
    offset: int = 0,
    open_only: bool = False,
) -> list[PurchaseOrder]:
    if user_info.get("role") not in PURCHASER_ROLES or type(user_info.get("user_id")) is not int:
        raise PermissionError("خریدار مجاز نیست.")
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("بازه فهرست سفارش معتبر نیست.")
    return (
        session.execute(
            select(PurchaseOrder)
            .where(
                PurchaseOrder.purchaser_user_id == user_info["user_id"],
                *([PurchaseOrder.state.in_(("draft", "pending"))] if open_only else []),
            )
            .order_by(PurchaseOrder.created_time.desc(), PurchaseOrder.id.desc())
            .offset(offset)
            .limit(limit)
        )
        .scalars()
        .all()
    )


def purchase_order_summaries(
    session: Session, user_info: Mapping[str, Any], *, page: int, page_size: int, open_only: bool
) -> dict[str, Any]:
    """One page of the purchaser's own orders, newest first. No payment references or bank data."""
    offset = (page - 1) * page_size
    orders = list_purchase_orders(session, user_info, limit=page_size + 1, offset=offset, open_only=open_only)
    has_more = len(orders) > page_size
    orders = orders[:page_size]
    order_ids = [order.order_id for order in orders]
    items: dict[str, list[dict[str, Any]]] = {order_id: [] for order_id in order_ids}
    confirmed: set[str] = set()
    if order_ids:
        for line in session.execute(
            select(PurchaseOrderItem).where(PurchaseOrderItem.order_id.in_(order_ids)).order_by(PurchaseOrderItem.id)
        ).scalars():
            items[line.order_id].append(
                {
                    "category": line.category,
                    "product_id": line.product_id,
                    "product_name": line.product_name,
                    "quantity": line.quantity,
                }
            )
        confirmed = set(
            session.execute(
                select(PaymentVerification.order_id).where(
                    PaymentVerification.order_id.in_(order_ids),
                    PaymentVerification.outcome == "succeeded",
                    verified_payment_predicate(),
                )
            ).scalars()
        )
    return {
        "orders": [
            {
                "order_id": order.order_id,
                "state": order.state,
                "currency": order.currency,
                "total_amount_toman": order.total_amount_toman,
                "created_time": order.created_time,
                "expires_at": order.expires_at,
                "paid_at": order.paid_at,
                "payment_confirmed": order.order_id in confirmed,
                "items": items[order.order_id],
            }
            for order in orders
        ],
        "page": page,
        "page_size": page_size,
        "has_more": has_more,
    }


def _line_schedule_version(line: Mapping[str, Any]) -> str:
    if line["price_source"] == "assessment_price_schedule":
        return PRICE_SCHEDULE_VERSION
    if line["price_source"] == NAMA_PRICE_SOURCE:
        # Taken from the same pricing read as the line's unit price.
        return line.get("price_schedule_version") or nama_price_schedule_version()
    return "legacy-package-catalog"


def require_current_products(session: Session, order_id: str) -> None:
    """Products closed at the NAMA cutover can't be paid for or allocated, and NAMA
    can't be sold before it. Checked before payment starts, before the bank is asked to confirm
    or settle, and again before allocation."""
    products = set(
        session.execute(select(PurchaseOrderItem.product_id).where(PurchaseOrderItem.order_id == order_id)).scalars()
    )
    if config.NAMA_ENABLED:
        if products - {NAMA_PRODUCT}:
            raise OrderConflictError("این سفارش مربوط به بسته‌های قبلی است و پس از راه‌اندازی نما قابل پرداخت نیست.")
    elif NAMA_PRODUCT in products:
        raise OrderConflictError("نما پیش از راه‌اندازی قابل خرید نیست.")


def confirmed_payment(session: Session, order_id: str) -> PaymentVerification | None:
    """The payment the bank confirmed for this order, whether or not it has been allocated yet.

    While the order is still ``pending``, its attempt tells how far the payment got:
    ``initialized`` = confirmed, settlement not recorded; ``verified`` = settled, not allocated.
    """
    return (
        session.execute(
            select(PaymentVerification)
            .where(
                PaymentVerification.order_id == order_id,
                PaymentVerification.outcome == "succeeded",
                verified_payment_predicate(),
            )
            .limit(1)
        )
        .scalars()
        .first()
    )


def _require_no_confirmed_payment(session: Session, order: PurchaseOrder) -> None:
    if order.state == OrderState.PENDING.value and confirmed_payment(session, order.order_id) is not None:
        raise OrderConflictError("پرداخت این سفارش در بانک تأیید شده و در حال تکمیل است؛ دوباره پرداخت نکنید.")


def create_payment_attempt(
    session: Session,
    order_id: str,
    user_info: Mapping[str, Any],
    idempotency_key: str,
    *,
    now: datetime | None = None,
) -> PaymentAttempt:
    order = _locked_order(session, order_id)
    if (
        order is None
        or order.purchaser_user_id != user_info.get("user_id")
        or user_info.get("role") not in PURCHASER_ROLES
    ):
        raise PermissionError("به این سفارش دسترسی ندارید.")
    require_current_products(session, order.order_id)
    _require_no_confirmed_payment(session, order)
    timestamp = now or _utc_now()
    if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 100:
        raise ValueError("کلید تکرارپذیری پرداخت معتبر نیست.")
    idempotency_key = idempotency_key.strip()
    prior = (
        session.execute(
            select(PaymentAttempt).where(
                PaymentAttempt.order_id == order_id,
                PaymentAttempt.idempotency_key == idempotency_key,
            )
        )
        .scalars()
        .first()
    )
    if prior:
        return prior
    active_attempt = session.execute(
        select(PaymentAttempt.id)
        .where(
            PaymentAttempt.order_id == order_id,
            PaymentAttempt.state.in_(("created", "initialized")),
        )
        .limit(1)
    ).scalar_one_or_none()
    if active_attempt is not None:
        raise OrderConflictError("برای این سفارش یک تلاش پرداخت فعال وجود دارد.")
    if order.state not in {OrderState.DRAFT.value, OrderState.PENDING.value}:
        raise OrderConflictError("این سفارش امکان پرداخت مجدد ندارد.")
    if order.expires_at and order.expires_at <= timestamp:
        raise OrderConflictError("مهلت سفارش به پایان رسیده است.")
    attempt_number = (
        int(
            session.execute(
                select(PaymentAttempt.attempt_number)
                .where(PaymentAttempt.order_id == order_id)
                .order_by(PaymentAttempt.attempt_number.desc())
                .limit(1)
            ).scalar_one_or_none()
            or 0
        )
        + 1
    )
    attempt = PaymentAttempt(
        attempt_id=str(uuid4()),
        order_id=order_id,
        attempt_number=attempt_number,
        idempotency_key=idempotency_key,
        provider=None,
        provider_payment_id=None,
        amount_toman=order.total_amount_toman,
        currency=order.currency,
        state="created",
        expires_at=order.expires_at,
        created_time=timestamp,
        edited_time=timestamp,
    )
    order.state = OrderState.PENDING.value
    order.edited_time = timestamp
    session.add(attempt)
    session.flush()
    return attempt


def record_payment_initialization(
    session: Session,
    order_id: str,
    payment_attempt_id: str,
    user_info: Mapping[str, Any],
    initialization: PaymentInitialization,
    *,
    provider_redirect_hosts: Mapping[str, set[str]],
    now: datetime | None = None,
) -> PaymentInitializationResult:
    """Persist safe initialization metadata and return the redirect ephemerally.

    The provider host map must come from trusted server configuration, never the
    request. Raw redirect URLs are not persisted because providers may embed
    bearer credentials in them.
    """
    order = _locked_order(session, order_id)
    if order is None or order.purchaser_user_id != user_info.get("user_id") or user_info.get("role") not in PURCHASER_ROLES:
        raise PermissionError("به این سفارش دسترسی ندارید.")
    attempt = session.execute(
        select(PaymentAttempt).where(PaymentAttempt.attempt_id == payment_attempt_id)
    ).scalars().first()
    if attempt is None or attempt.order_id != order.order_id:
        raise ValueError("تلاش پرداخت یافت نشد.")
    provider = initialization.provider.strip() if isinstance(initialization.provider, str) else ""
    provider_payment_id = (
        initialization.provider_payment_id.strip()
        if isinstance(initialization.provider_payment_id, str)
        else ""
    )
    redirect_url = initialization.redirect_url.strip() if isinstance(initialization.redirect_url, str) else ""
    if any(ord(character) < 33 or ord(character) == 127 for character in redirect_url):
        raise ValueError("نشانی بازگشت پرداخت معتبر نیست.")
    try:
        parsed_url = urlsplit(redirect_url)
        redirect_host = parsed_url.hostname
        redirect_port = parsed_url.port
    except ValueError as exc:
        raise ValueError("نشانی بازگشت پرداخت معتبر نیست.") from exc
    configured_hosts = provider_redirect_hosts.get(provider, set())
    normalized_hosts = {host.strip().lower().rstrip(".") for host in configured_hosts if isinstance(host, str)}
    if (
        not provider
        or len(provider) > 50
        or not provider_payment_id
        or len(provider_payment_id) > 150
        or parsed_url.scheme != "https"
        or not parsed_url.netloc
        or not redirect_host
        or parsed_url.username is not None
        or parsed_url.password is not None
        or parsed_url.fragment
        or redirect_port not in (None, 443)
        or redirect_host.lower().rstrip(".") not in normalized_hosts
    ):
        raise ValueError("اطلاعات آغاز پرداخت معتبر نیست.")
    redirect_digest = hashlib.sha256(redirect_url.encode("utf-8")).hexdigest()
    timestamp = now or _utc_now()
    if order.state != OrderState.PENDING.value or attempt.state not in {"created", "initialized"}:
        raise OrderConflictError("وضعیت سفارش یا تلاش پرداخت معتبر نیست.")
    if order.expires_at and order.expires_at <= timestamp:
        raise OrderConflictError("مهلت سفارش به پایان رسیده است.")
    if attempt.state == "initialized":
        if (
            attempt.provider == provider
            and attempt.provider_payment_id == provider_payment_id
            and attempt.redirect_url_sha256 == redirect_digest
        ):
            return PaymentInitializationResult(attempt=attempt, redirect_url=redirect_url)
        raise OrderConflictError("این تلاش پرداخت قبلاً مقداردهی شده است.")
    if attempt.state != "created":
        raise OrderConflictError("وضعیت تلاش پرداخت معتبر نیست.")
    if initialization.expires_at and initialization.expires_at <= timestamp:
        raise ValueError("مهلت پرداخت معتبر نیست.")
    if order.expires_at and initialization.expires_at and initialization.expires_at > order.expires_at:
        raise ValueError("مهلت پرداخت نمی‌تواند از مهلت سفارش بیشتر باشد.")
    attempt.provider = provider
    attempt.provider_payment_id = provider_payment_id
    attempt.redirect_url_sha256 = redirect_digest
    attempt.expires_at = initialization.expires_at or order.expires_at
    attempt.state = "initialized"
    attempt.edited_time = timestamp
    session.flush()
    return PaymentInitializationResult(attempt=attempt, redirect_url=redirect_url)


def transition_unpaid_order(
    session: Session,
    order_id: str,
    user_info: Mapping[str, Any],
    target: OrderState,
    *,
    now: datetime | None = None,
) -> PurchaseOrder:
    if target not in {OrderState.CANCELED, OrderState.EXPIRED}:
        raise ValueError("فقط لغو یا انقضای سفارش در این عملیات مجاز است.")
    order = _owned_order(session, order_id, user_info)
    timestamp = now or _utc_now()
    if target == OrderState.EXPIRED and (order.expires_at is None or order.expires_at > timestamp):
        raise OrderConflictError("مهلت این سفارش هنوز به پایان نرسیده است.")
    if order.state == target.value:
        return order
    if order.state in {
        OrderState.PAID.value,
        OrderState.FAILED.value,
        OrderState.CANCELED.value,
        OrderState.EXPIRED.value,
    }:
        raise OrderConflictError("وضعیت نهایی سفارش قابل تغییر نیست.")
    active_attempt = session.execute(
        select(PaymentAttempt.id)
        .where(
            PaymentAttempt.order_id == order_id,
            PaymentAttempt.state.in_(("created", "initialized")),
        )
        .limit(1)
    ).scalar_one_or_none()
    if active_attempt is not None:
        raise OrderConflictError("تا تعیین نتیجه تلاش پرداخت فعال، لغو یا انقضای سفارش ممکن نیست.")
    _require_no_confirmed_payment(session, order)
    order.state = target.value
    order.canceled_at = timestamp if target == OrderState.CANCELED else order.canceled_at
    order.edited_time = timestamp
    return order


def _locked_order(session: Session, order_id: str) -> PurchaseOrder | None:
    statement = (
        select(PurchaseOrder).where(PurchaseOrder.order_id == order_id).execution_options(populate_existing=True)
    )
    statement = statement.with_hint(PurchaseOrder, "WITH (UPDLOCK, ROWLOCK)", dialect_name="mssql")
    return session.execute(statement).scalars().first()


def _locked_capacity(session: Session, user_id: int, product_id: str) -> CapacityPackage | None:
    statement = (
        select(CapacityPackage)
        .where(
            CapacityPackage.user_id == user_id,
            CapacityPackage.package_name == product_id,
        )
        .execution_options(populate_existing=True)
    )
    statement = statement.with_hint(
        CapacityPackage,
        "WITH (UPDLOCK, HOLDLOCK, INDEX(uq_capacity_package_user_package))",
        dialect_name="mssql",
    )
    rows = session.execute(statement).scalars().all()
    if len(rows) > 1:
        raise OrderConflictError("ظرفیت این محصول نیازمند یکسان‌سازی داده است.")
    return rows[0] if rows else None


def _add_verification(
    session: Session, attempt: PaymentAttempt, evidence: VerifiedPaymentEvidence
) -> PaymentVerification:
    verification = PaymentVerification(
        payment_attempt_id=attempt.id,
        order_id=attempt.order_id,
        provider=evidence.provider,
        provider_reference=evidence.payment.provider_reference,
        outcome="succeeded",
        amount_toman=evidence.payment.amount_toman,
        currency=evidence.payment.currency,
        verified=True,
        verification_payload_hash=evidence.verification_payload_hash,
        verified_at=evidence.verified_at,
        created_time=evidence.verified_at,
        edited_time=evidence.verified_at,
    )
    session.add(verification)
    session.flush()
    return verification


def _payable_attempt(
    session: Session, order: PurchaseOrder, attempt: PaymentAttempt, evidence: VerifiedPaymentEvidence
) -> PaymentVerification | None:
    """Check that ``evidence`` pays exactly this pending order; returns the confirmation already recorded."""
    payment = evidence.payment
    if (
        attempt.state not in {"created", "initialized", "verified"}
        or payment.amount_toman != order.total_amount_toman
        or payment.amount_toman != attempt.amount_toman
        or payment.currency != order.currency
        or payment.currency != attempt.currency
        or evidence.provider != attempt.provider
        or (
            attempt.provider_payment_id
            and attempt.provider_payment_id != (evidence.provider_payment_id or payment.provider_reference)
        )
    ):
        raise ValueError("مبلغ، واحد پول یا مرجع پرداخت با سفارش مطابقت ندارد.")
    recorded = confirmed_payment(session, order.order_id)
    if recorded is None:
        if attempt.state == "verified":
            raise OrderConflictError("تسویه این پرداخت بدون سابقه تأیید بانک ثبت شده است.")
    elif (
        recorded.payment_attempt_id != attempt.id
        or recorded.provider != evidence.provider
        or recorded.provider_reference != payment.provider_reference
        or recorded.amount_toman != payment.amount_toman
        or recorded.currency != payment.currency
    ):
        raise OrderConflictError("برای این سفارش پرداخت دیگری تأیید شده است.")
    return recorded


def record_payment_progress(session: Session, evidence: VerifiedPaymentEvidence, *, settled: bool) -> None:
    """Keep what the bank has just confirmed, before the next step can fail.

    Written in its own transaction after each successful bank answer, so a later crash or a failed
    allocation never hides that the purchaser has paid. Allocates nothing and is safe to repeat.
    """
    order = _locked_order(session, evidence.order_id)
    attempt = (
        session.execute(select(PaymentAttempt).where(PaymentAttempt.attempt_id == evidence.payment_attempt_id))
        .scalars()
        .first()
    )
    if order is None or attempt is None or attempt.order_id != order.order_id:
        raise ValueError("سفارش یا تلاش پرداخت یافت نشد.")
    if order.state == OrderState.PAID.value:
        return  # a concurrent callback finished; finalization checks that it was this payment
    if order.state != OrderState.PENDING.value:
        raise OrderConflictError("وضعیت سفارش برای ثبت پرداخت معتبر نیست.")
    if _payable_attempt(session, order, attempt, evidence) is None:
        _add_verification(session, attempt, evidence)
    if settled:
        attempt.state = "verified"
        attempt.edited_time = evidence.verified_at
        session.flush()


def finalize_verified_payment(session: Session, evidence: VerifiedPaymentEvidence) -> PurchaseOrder:
    """Atomically record verified payment, mark paid, and allocate every line.

    Caller must commit/rollback this transaction as a unit. The SQL Server row
    locks serialize callbacks; unique verification and allocation constraints
    remain the final duplicate-delivery guards.
    """
    payment = evidence.payment
    if not payment.verified or not payment.provider_reference or not evidence.provider:
        raise ValueError("تأیید پرداخت معتبر نیست.")
    order = _locked_order(session, evidence.order_id)
    attempt = (
        session.execute(select(PaymentAttempt).where(PaymentAttempt.attempt_id == evidence.payment_attempt_id))
        .scalars()
        .first()
    )
    if order is None or attempt is None or attempt.order_id != order.order_id:
        raise ValueError("سفارش یا تلاش پرداخت یافت نشد.")
    if order.state == OrderState.PAID.value:
        prior_verification = (
            session.execute(
                select(PaymentVerification).where(
                    PaymentVerification.payment_attempt_id == attempt.id,
                    PaymentVerification.provider == evidence.provider,
                    PaymentVerification.provider_reference == payment.provider_reference,
                    verified_payment_predicate(),
                )
            )
            .scalars()
            .first()
        )
        allocations = (
            session.execute(
                select(CapacityAllocation).where(CapacityAllocation.order_id == order.order_id)
            )
            .scalars()
            .all()
        )
        lines = (
            session.execute(
                select(PurchaseOrderItem).where(PurchaseOrderItem.order_id == order.order_id)
            )
            .scalars()
            .all()
        )
        allocation_by_line = {allocation.order_item_id: allocation for allocation in allocations}
        allocations_match_lines = len(allocations) == len(lines) and bool(lines) and all(
            (allocation := allocation_by_line.get(line.id)) is not None
            and allocation.product_id == line.product_id
            and allocation.quantity == line.quantity
            and allocation.purchaser_user_id == order.purchaser_user_id
            and prior_verification is not None
            and allocation.payment_verification_id == prior_verification.id
            for line in lines
        )
        same_verified_payment = (
            payment.amount_toman == order.total_amount_toman
            and payment.currency == order.currency
            and prior_verification is not None
            and prior_verification.amount_toman == payment.amount_toman
            and prior_verification.currency == payment.currency
            and prior_verification.outcome == "succeeded"
            and (evidence.provider_payment_id is None or attempt.provider_payment_id == evidence.provider_payment_id)
        )
        if same_verified_payment and allocations_match_lines:
            return order
        raise OrderConflictError("سفارش پرداخت‌شده فاقد ثبت تخصیص معتبر است.")
    if order.state != OrderState.PENDING.value:
        raise OrderConflictError("وضعیت سفارش برای نهایی‌سازی پرداخت معتبر نیست.")
    require_current_products(session, order.order_id)
    verification = _payable_attempt(session, order, attempt, evidence)

    lines = (
        session.execute(
            select(PurchaseOrderItem)
            .where(PurchaseOrderItem.order_id == order.order_id)
            .order_by(PurchaseOrderItem.product_id)
        )
        .scalars()
        .all()
    )
    if not lines or sum(line.line_total_toman for line in lines) != order.total_amount_toman:
        raise OrderConflictError("مجموع اقلام سفارش با مبلغ ثبت‌شده مطابقت ندارد.")

    if verification is None:
        verification = _add_verification(session, attempt, evidence)

    for line in lines:
        existing_allocation = session.execute(
            select(CapacityAllocation.id).where(CapacityAllocation.order_item_id == line.id).limit(1)
        ).scalar_one_or_none()
        if existing_allocation is not None:
            raise OrderConflictError("برای یکی از اقلام سفارش قبلاً ظرفیت تخصیص یافته است.")
        if line.product_id == NAMA_PRODUCT:
            # The ordinary NAMA row hangs off the account's capacity parent (as admin charges do).
            from helper import nama

            nama.nama_row(session, order.purchaser_user_id, create=True)
        capacity_package = _locked_capacity(session, order.purchaser_user_id, line.product_id)
        if capacity_package is None:
            capacity_package = CapacityPackage(
                capacity_id=None,
                user_id=order.purchaser_user_id,
                package_name=line.product_id,
                total_allowed=0,
                allowed=0,
                used=0,
            )
            session.add(capacity_package)
            session.flush()
        current_used = int(capacity_package.used or 0)
        current_allowed = int(capacity_package.allowed or 0)
        current_total = max(
            int(capacity_package.total_allowed or 0),
            current_allowed + current_used,
        )
        capacity_package.allowed = current_allowed + line.quantity
        capacity_package.total_allowed = current_total + line.quantity
        capacity_package.edited_time = evidence.verified_at
        session.flush()
        session.add(
            CapacityLog(
                user_id=order.purchaser_user_id,
                capacity_id=capacity_package.capacity_id,
                capacity_package_id=capacity_package.capacity_package_id,
                package_name=line.product_id,
                allowed=capacity_package.allowed,
                used=current_used,
                change=line.quantity,
                created_time=evidence.verified_at,
                edited_time=evidence.verified_at,
            )
        )
        session.add(
            CapacityAllocation(
                order_id=order.order_id,
                order_item_id=line.id,
                purchaser_user_id=order.purchaser_user_id,
                capacity_package_id=capacity_package.capacity_package_id,
                product_id=line.product_id,
                quantity=line.quantity,
                idempotency_key=f"{order.order_id}:{line.id}",
                payment_verification_id=verification.id,
                created_time=evidence.verified_at,
                edited_time=evidence.verified_at,
            )
        )

    order.state = OrderState.PAID.value
    order.paid_at = evidence.verified_at
    order.edited_time = evidence.verified_at
    attempt.state = "verified"
    attempt.provider = evidence.provider
    attempt.provider_payment_id = evidence.provider_payment_id or payment.provider_reference
    attempt.completed_at = evidence.verified_at
    attempt.edited_time = evidence.verified_at
    session.flush()
    return order


_RETRYABLE_SQLSERVER_DUPLICATE_OBJECTS = (
    "uq_capacity_package_user_package",
    "uq_capacity_allocation_order_item",
    "uq_capacity_allocation_idempotency",
    "uq_payment_verification_attempt",
    "uq_payment_verification_provider_reference",
)


def _is_retryable_sqlserver_allocation_error(error: DBAPIError, dialect_name: str) -> bool:
    if dialect_name != "mssql":
        return False
    original = error.orig
    args = getattr(original, "args", ())
    message = " ".join(str(arg) for arg in args).lower()
    error_numbers = {int(arg) for arg in args if isinstance(arg, int)}
    error_numbers.update(int(number) for number in re.findall(r"\b(1205|2601|2627)\b", message))
    if 1205 in error_numbers:
        return True
    return bool(error_numbers.intersection({2601, 2627})) and any(
        object_name in message for object_name in _RETRYABLE_SQLSERVER_DUPLICATE_OBJECTS
    )


def payment_transaction_with_retry(
    session_factory: Callable[[], Session],
    work: Callable[[Session], Any],
    *,
    max_attempts: int = 3,
    retry_delay_seconds: float = 0.05,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    """Run ``work`` in a transaction of its own and retry SQL Server deadlocks and duplicate races.

    Each retry uses a fresh Session after the previous transaction has rolled back, so ``work``
    must re-read what it depends on.
    """
    if type(max_attempts) is not int or not 1 <= max_attempts <= 3:
        raise ValueError("تعداد تلاش مجدد باید بین ۱ تا ۳ باشد.")
    if retry_delay_seconds < 0:
        raise ValueError("فاصله تلاش مجدد معتبر نیست.")

    for attempt_number in range(max_attempts):
        dialect_name = ""
        try:
            with session_factory() as session:
                dialect_name = session.get_bind().dialect.name
                with session.begin():
                    result = work(session)
            return result
        except DBAPIError as error:
            if (
                attempt_number + 1 >= max_attempts
                or not _is_retryable_sqlserver_allocation_error(error, dialect_name)
            ):
                raise
            sleep(retry_delay_seconds * (2**attempt_number))
    raise RuntimeError("Payment transaction retry loop exited unexpectedly.")


def finalize_verified_payment_with_retry(
    session_factory: Callable[[], Session],
    evidence: VerifiedPaymentEvidence,
    **retry_options: Any,
) -> str:
    """Own and retry the complete payment/allocation transaction.

    The locked-order path rechecks paid state and ledger rows before any capacity increment,
    making uncertain commit outcomes idempotent.
    """
    return payment_transaction_with_retry(
        session_factory,
        lambda session: finalize_verified_payment(session, evidence).order_id,
        **retry_options,
    )


def record_verified_payment_failure(session: Session, evidence: VerifiedPaymentFailure) -> PaymentAttempt:
    """Record an authenticated unsuccessful provider result; never allocates."""
    if (
        not evidence.provider_response_verified
        or not evidence.provider
        or not evidence.provider_reference
        or evidence.outcome not in {"failed", "canceled", "expired"}
    ):
        raise ValueError("نتیجه پرداخت از سمت درگاه تأیید نشده است.")
    order = _locked_order(session, evidence.order_id)
    attempt = (
        session.execute(select(PaymentAttempt).where(PaymentAttempt.attempt_id == evidence.payment_attempt_id))
        .scalars()
        .first()
    )
    if order is None or attempt is None or attempt.order_id != order.order_id:
        raise ValueError("سفارش یا تلاش پرداخت یافت نشد.")
    existing = (
        session.execute(
            select(PaymentVerification).where(
                PaymentVerification.payment_attempt_id == attempt.id,
                PaymentVerification.provider == evidence.provider,
                PaymentVerification.provider_reference == evidence.provider_reference,
            )
        )
        .scalars()
        .first()
    )
    if existing is not None:
        if (
            existing.outcome == evidence.outcome
            and existing.amount_toman == evidence.amount_toman
            and existing.currency == evidence.currency
            and order.state == OrderState.PENDING.value
        ):
            return attempt
        raise OrderConflictError("نتیجه تلاش پرداخت با ثبت قبلی مغایرت دارد.")
    if order.state != OrderState.PENDING.value or attempt.state not in {"created", "initialized"}:
        raise OrderConflictError("وضعیت سفارش یا تلاش پرداخت معتبر نیست.")
    if (
        attempt.provider != evidence.provider
        or (attempt.provider_payment_id and attempt.provider_payment_id != evidence.provider_reference)
        or evidence.amount_toman != attempt.amount_toman
        or evidence.amount_toman != order.total_amount_toman
        or evidence.currency != attempt.currency
        or evidence.currency != order.currency
    ):
        raise ValueError("نتیجه پرداخت با سفارش مطابقت ندارد.")

    session.add(
        PaymentVerification(
            payment_attempt_id=attempt.id,
            order_id=order.order_id,
            provider=evidence.provider,
            provider_reference=evidence.provider_reference,
            outcome=evidence.outcome,
            amount_toman=evidence.amount_toman,
            currency=evidence.currency,
            verified=True,
            verification_payload_hash=evidence.verification_payload_hash,
            verified_at=evidence.verified_at,
            created_time=evidence.verified_at,
            edited_time=evidence.verified_at,
        )
    )
    attempt.state = evidence.outcome
    attempt.completed_at = evidence.verified_at
    attempt.edited_time = evidence.verified_at
    session.flush()
    return attempt
