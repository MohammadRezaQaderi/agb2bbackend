"""Restricted real-payment test on the test site: named accounts, one product, one fixed total.

Opt-in (``AG_MELLAT_TEST_MODE=1``) and closed for every account unless all settings are valid.
On the test database Mellat never opens without it, so a forgotten or misspelled setting can't
offer real payments at normal prices there. Elsewhere, switching it on closes purchases.

It decides only who may get a quote, an order or a bank link, and at what price. Bank callbacks,
resuming and operator findings never ask it: money that was paid is always followed up.
Phone numbers come from the environment only and must not be logged, printed or returned.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urlsplit

from sqlalchemy import select

import config
from helper.db.sqlalchemy.models import PurchaseOrder

logger = logging.getLogger(__name__)

TEST_DATABASE = "AGB2B_COPY"
TEST_HOST = "testproject1.baazmoon.com"
TOTAL_TOMAN = 10_000  # 100,000 rials at the bank
MAX_ACCOUNTS = 3
PRICE_SOURCE = "mellat_test_price"
VERSION_PREFIX = "mellat-test-"

_OFF = {"", "0", "false", "no", "off"}
_ON = {"1", "true", "yes", "on"}
_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


class TestPaymentRefused(PermissionError):
    """Not available to this account, or not for this purchase. The message is for the purchaser."""

    __test__ = False  # not a pytest class

    def __init__(self, message: str, code: str = "TEST_PAYMENT_UNAVAILABLE", **details):
        super().__init__(message)
        self.code = code
        self.details = details


def normalize_phone(value: object) -> str | None:
    """``09xxxxxxxxx``, or None for anything that is not one Iranian mobile number."""
    phone = re.sub(r"[\s\-()]", "", str(value or "").translate(_DIGITS))
    match = re.fullmatch(r"(?:\+98|0098|98|0)?(9[0-9]{9})", phone)
    return f"0{match[1]}" if match else None


def _requested() -> bool:
    return config.MELLAT_TEST_MODE.strip().lower() not in _OFF


def _on_test_database() -> bool:
    return config.DB_DATABASE.strip().casefold() == TEST_DATABASE.casefold()


def applies() -> bool:
    """Whether purchases follow the test rules, which includes being closed by them."""
    return _requested() or (config.MELLAT_ENABLED and _on_test_database())


def allowed_phones() -> frozenset[str]:
    """The allowed accounts; empty when the list is missing, malformed or too long."""
    phones = [normalize_phone(part) for part in config.MELLAT_TEST_PHONES.split(",")]
    if None in phones or len(phones) > MAX_ACCOUNTS:
        return frozenset()
    return frozenset(phones)


def quantity() -> int | None:
    """The approved number of NAMA. There is no default; the fixed total must divide evenly by it."""
    raw = config.MELLAT_TEST_QUANTITY.strip()
    value = int(raw) if re.fullmatch(r"[0-9]{1,5}", raw) else 0
    return value if value > 0 and TOTAL_TOMAN % value == 0 else None


def _is_test_site(url: str) -> bool:
    try:
        return (urlsplit(url.strip()).hostname or "").lower() == TEST_HOST
    except ValueError:
        return False


def problems() -> list[str]:
    """Names of the settings that keep the test closed. Never their values."""
    checks = {
        "AG_MELLAT_TEST_MODE": config.MELLAT_TEST_MODE.strip().lower() in _ON,
        "AG_ENV": config.ENV_IS_EXPLICIT and not config.IS_PRODUCTION,
        "AG_DB_DATABASE": _on_test_database(),
        "AGB2B_MELLAT_CALLBACK_URL": _is_test_site(config.MELLAT_CALLBACK_URL),
        "AGB2B_MELLAT_RETURN_URL": _is_test_site(config.MELLAT_RETURN_URL),
        "AG_NAMA_ENABLED": config.NAMA_ENABLED,
        "AG_MELLAT_TEST_PHONES": bool(allowed_phones()),
        "AG_MELLAT_TEST_QUANTITY": quantity() is not None,
    }
    return [name for name, valid in checks.items() if not valid]


def log_status() -> None:
    """At startup: why the test is closed, by setting name only."""
    if applies():
        found = problems()
        logger.warning("Mellat test mode: %s", f"closed, check {', '.join(found)}" if found else "open")


def require_account(user_info) -> None:
    """``user_info`` must come from the session lookup, never from the request."""
    if applies() and (problems() or normalize_phone(user_info.get("phone")) not in allowed_phones()):
        raise TestPaymentRefused("پرداخت آزمایشی برای این حساب در دسترس نیست.")


def require_unused(session, user_id: int, order_id: str | None = None) -> None:
    """Each account buys once. Ask after the check for unfinished payments: an order leaves that
    state only by being paid, so one that is completed in between is still seen here."""
    if not applies():
        return
    paid = session.execute(
        select(PurchaseOrder.order_id)
        .where(
            PurchaseOrder.purchaser_user_id == user_id,
            PurchaseOrder.state == "paid",
            PurchaseOrder.price_schedule_version.startswith(VERSION_PREFIX, autoescape=True),
        )
        .limit(2)
    ).scalars()
    if set(paid) - {order_id}:
        raise TestPaymentRefused("خرید آزمایشی این حساب قبلاً انجام شده است.", "TEST_PAYMENT_USED")


def _version() -> str:
    return f"{VERSION_PREFIX}{TOTAL_TOMAN}x{quantity()}"


def require_payable(order: PurchaseOrder) -> None:
    """Orders are never repriced: the test pays only for its own, and nothing else pays for those."""
    is_test_order = order.price_schedule_version.startswith(VERSION_PREFIX)
    if applies():
        if order.price_schedule_version != _version() or order.total_amount_toman != TOTAL_TOMAN:
            raise TestPaymentRefused("این سفارش با شرایط پرداخت آزمایشی ثبت نشده است و قابل پرداخت نیست.")
    elif is_test_order:
        raise TestPaymentRefused("این سفارش آزمایشی است و قابل پرداخت نیست.")


def quote(items) -> dict:
    """The one approved purchase. Only product and quantity are read from the request."""
    approved = quantity()
    if problems() or approved is None:
        raise TestPaymentRefused("پرداخت آزمایشی برای این حساب در دسترس نیست.")
    item = items[0] if isinstance(items, list) and len(items) == 1 and isinstance(items[0], dict) else {}
    if (
        item.get("category") != "NAMA"
        or item.get("product_id") != "NAMA"
        or type(item.get("quantity")) is not int
        or item["quantity"] != approved
    ):
        raise TestPaymentRefused(
            f"در پرداخت آزمایشی فقط خرید {approved} نما ممکن است.", "TEST_PAYMENT_QUANTITY", test_quantity=approved
        )
    unit = TOTAL_TOMAN // approved
    line = {
        "key": "NAMA",
        "category": "NAMA",
        "product_id": "NAMA",
        "product_name": "نما",
        "quantity": approved,
        "unit_price_toman": unit,
        "line_total_toman": TOTAL_TOMAN,
        "currency": "IRT",
        "available": True,
        "price_source": PRICE_SOURCE,
        "price_schedule_version": _version(),
        "tier_min_quantity": approved,
    }
    return {
        "items": [line],
        "total_amount_toman": TOTAL_TOMAN,
        "currency": "IRT",
        "payment_enabled": True,
        "tiers": [],
        "max_quantity": approved,
        "test_quantity": approved,
    }
