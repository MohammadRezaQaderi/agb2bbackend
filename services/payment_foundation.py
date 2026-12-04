"""Non-persistent order primitives; no gateway or capacity side effects."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from helper.assessment_pricing import PURCHASER_ROLES, quote_assessment


class OrderState(StrEnum):
    DRAFT = "draft"
    PENDING = "pending"
    PAID = "paid"
    FAILED = "failed"
    CANCELED = "canceled"
    EXPIRED = "expired"


@dataclass(frozen=True)
class OrderPriceSnapshot:
    purchaser_user_id: int
    purchaser_role: str
    product_id: str
    quantity: int
    unit_price_toman: int
    total_amount_toman: int
    currency: str
    price_schedule_version: str
    state: OrderState = OrderState.DRAFT


@dataclass(frozen=True)
class VerifiedPayment:
    verified: bool
    amount_toman: int
    currency: str
    provider_reference: str


def create_order_snapshot(user_info: dict, product_id: str, quantity: int) -> OrderPriceSnapshot:
    role = user_info.get("role")
    user_id = user_info.get("user_id")
    if role not in PURCHASER_ROLES or type(user_id) is not int or user_id <= 0:
        raise ValueError("خریدار مجاز نیست.")
    quote = quote_assessment(product_id, quantity)
    return OrderPriceSnapshot(
        purchaser_user_id=user_id,
        purchaser_role=role,
        product_id=quote["product_id"],
        quantity=quote["quantity"],
        unit_price_toman=quote["unit_price_toman"],
        total_amount_toman=quote["total_amount_toman"],
        currency=quote["currency"],
        price_schedule_version=quote["price_schedule_version"],
    )


def assert_order_owner(order: OrderPriceSnapshot, user_info: dict) -> None:
    if user_info.get("role") not in PURCHASER_ROLES or user_info.get("user_id") != order.purchaser_user_id:
        raise PermissionError("به این سفارش دسترسی ندارید.")


def transition_order(
    order: OrderPriceSnapshot,
    target: OrderState,
    verification: VerifiedPayment | None = None,
) -> OrderPriceSnapshot:
    if target == order.state:
        return order
    if order.state in {OrderState.PAID, OrderState.FAILED, OrderState.CANCELED, OrderState.EXPIRED}:
        raise ValueError("وضعیت نهایی سفارش قابل تغییر نیست.")
    if target == OrderState.PAID:
        if (
            order.state != OrderState.PENDING
            or verification is None
            or not verification.verified
            or verification.amount_toman != order.total_amount_toman
            or verification.currency != order.currency
            or not verification.provider_reference
        ):
            raise ValueError("تأیید پرداخت معتبر نیست.")
    elif target == OrderState.PENDING:
        if order.state != OrderState.DRAFT:
            raise ValueError("سفارش فقط از وضعیت پیش‌نویس قابل انتظار است.")
    elif target in {OrderState.CANCELED, OrderState.EXPIRED}:
        if order.state != OrderState.PENDING:
            raise ValueError("این وضعیت فقط پس از ایجاد تلاش پرداخت مجاز است.")
    elif target == OrderState.FAILED:
        raise ValueError("سیاست نهایی‌سازی سفارش ناموفق هنوز تعریف نشده است.")
    else:
        raise ValueError("تغییر وضعیت سفارش معتبر نیست.")
    return OrderPriceSnapshot(
        **{
            **order.__dict__,
            "state": target,
        }
    )
