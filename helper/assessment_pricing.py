"""Owner-provided assessment pricing, kept separate from legacy packages."""

from __future__ import annotations

from dataclasses import dataclass

from helper.constants import PACKAGES_DATA, PACKAGE_DISPLAY_NAMES

PRICE_SCHEDULE_VERSION = "assessment-prices-phase1-2026"
PRICE_CURRENCY = "IRT"
PRICE_QUANTITIES = (10, 20, 50, 100)
PURCHASER_ROLES = frozenset({"ins", "sch", "ocon"})


@dataclass(frozen=True)
class AssessmentPrice:
    name: str
    product_id: str | None
    prices_toman: tuple[tuple[int, int], ...]
    mapping_note: str = ""
    available: bool = True
    description: str = ""

    def price_for(self, quantity: int) -> int:
        if type(quantity) is not int or quantity not in PRICE_QUANTITIES:
            raise ValueError("تعداد انتخاب‌شده پشتیبانی نمی‌شود.")
        return dict(self.prices_toman)[quantity]


# Prices are owner-published metadata, independent of whether the product can
# currently be selected or quoted.
ASSESSMENT_PRICES = (
    AssessmentPrice(
        "نمای هوش", "PSY_EQ_IQ",
        ((10, 260000), (20, 220000), (50, 180000), (100, 160000)),
        description="شامل ارزیابی هوش هیجانی (EQ) و آزمون هوش ریون است.",
    ),
    AssessmentPrice("نمای اضطراب", "PSY_ANX", ((10, 250000), (20, 210000), (50, 170000), (100, 140000))),
    AssessmentPrice("نمای افسردگی", "PSY_DEP", ((10, 250000), (20, 210000), (50, 170000), (100, 140000))),
    AssessmentPrice("نمای وسواس", "PSY_OCD", ((10, 250000), (20, 210000), (50, 170000), (100, 140000))),
    AssessmentPrice("نمای شخصیت (MBTI)", "PSY_MBTI", ((10, 230000), (20, 190000), (50, 150000), (100, 120000))),
    AssessmentPrice("نمای هوش‌های چندگانه (گاردنر)", "PSY_GARDNER", ((10, 280000), (20, 240000), (50, 200000), (100, 180000))),
    AssessmentPrice(
        "نمای رابطه با والدین", "PSY_PARENTS",
        ((10, 265000), (20, 225000), (50, 185000), (100, 155000)),
        mapping_note="فروش این محصول هنوز آغاز نشده است.",
        available=False,
    ),
    AssessmentPrice("نمای راهبردهای مواجهه با تنش", "PSY_COPING_STRATEGIES", ((10, 250000), (20, 210000), (50, 170000), (100, 140000))),
    AssessmentPrice("نمای آسیب روانی (SCL90)", "PSY_SCL90", ((10, 280000), (20, 240000), (50, 200000), (100, 180000))),
    AssessmentPrice("نمای نیازهای اساسی (گلسر)", "PSY_NEEDS", ((10, 250000), (20, 210000), (50, 170000), (100, 140000))),
    AssessmentPrice("نمای صفات (نئو)", "PSY_NEO", ((10, 250000), (20, 210000), (50, 170000), (100, 140000))),
    AssessmentPrice("نمای انگیزه تحصیلی", "PSY_MOTIVATION", ((10, 250000), (20, 210000), (50, 170000), (100, 140000))),
    AssessmentPrice("نمای مهارت‌های مطالعاتی", "PSY_STUDY_SKILLS", ((10, 250000), (20, 210000), (50, 170000), (100, 140000))),
    AssessmentPrice("نمای وابستگی به بازی و اینترنت", "PSY_INTERNET", ((10, 250000), (20, 210000), (50, 170000), (100, 140000))),
    AssessmentPrice("نمای مهارت‌های اجتماعی", "PSY_SOCIAL", ((10, 250000), (20, 210000), (50, 170000), (100, 140000))),
)

_PRICES_BY_PRODUCT_ID = {
    item.product_id: item for item in ASSESSMENT_PRICES if item.product_id is not None
}
_PRICES_BY_NAME = {item.name: item for item in ASSESSMENT_PRICES}


def calculate_draft_total(assessment_name: str, quantity: int) -> tuple[int, int]:
    """Return the schedule unit price and total in integer Tomans."""
    item = _PRICES_BY_NAME.get(assessment_name)
    if item is None:
        raise ValueError("ارزیابی انتخاب‌شده معتبر نیست.")
    if not item.available:
        raise ProductUnavailableError("این ارزیابی فعلاً موجود نیست.")
    unit_price = item.price_for(quantity)
    return unit_price, unit_price * quantity


def quote_assessment(
    product_id: str | None,
    quantity: int,
    assessment_name: str | None = None,
) -> dict:
    if assessment_name:
        named_item = _PRICES_BY_NAME.get(assessment_name)
        if named_item is not None and not named_item.available:
            raise ProductUnavailableError("این ارزیابی فعلاً موجود نیست.")
    if not isinstance(product_id, str) or product_id not in _PRICES_BY_PRODUCT_ID:
        raise ValueError("این ارزیابی هنوز شناسه تأییدشده برای قیمت‌گذاری ندارد.")
    item = _PRICES_BY_PRODUCT_ID[product_id]
    if not item.available:
        raise ProductUnavailableError("این ارزیابی فعلاً موجود نیست.")
    unit_price, total = calculate_draft_total(item.name, quantity)
    return {
        "product_id": product_id,
        "assessment_name": item.name,
        "quantity": quantity,
        "unit_price_toman": unit_price,
        "total_amount_toman": total,
        "currency": PRICE_CURRENCY,
        "price_schedule_version": PRICE_SCHEDULE_VERSION,
        "payment_enabled": False,
        "available": item.available,
        "description": item.description,
    }


def public_price_catalog() -> dict:
    return {
        "currency": PRICE_CURRENCY,
        "price_schedule_version": PRICE_SCHEDULE_VERSION,
        "payment_enabled": False,
        "quantities": list(PRICE_QUANTITIES),
        "legacy_packages": {
            kind: {
                "display_name": PACKAGE_DISPLAY_NAMES[kind],
                "currency": PRICE_CURRENCY,
                "prices_toman": {
                    quantity: amount
                    for quantity, amount in PACKAGES_DATA[kind].items()
                    if quantity in PRICE_QUANTITIES
                },
            }
            for kind in ("AG", "SCL")
        },
        "items": [
            {
                "assessment_name": item.name,
                "product_id": item.product_id,
                "mapping_status": "mapped" if item.product_id else "unresolved",
                "available": item.available,
                "availability_status": "available" if item.available else "unavailable",
                "description": item.description,
                "mapping_note": item.mapping_note,
                "unit_prices_toman": dict(item.prices_toman),
            }
            for item in ASSESSMENT_PRICES
        ],
    }


NAMA_PRODUCT = "NAMA"
NAMA_PRICE_SOURCE = "nama_price_config"


def nama_price_tiers() -> tuple[tuple[int, int], ...] | None:
    """Server-authoritative ``((min_quantity, unit_price_toman), ...)`` or ``None`` (closed).
    Admin-published prices when pricing is database-managed, else the environment
    (see helper/nama_pricing.py for the precedence rule)."""
    from helper import nama_pricing

    return nama_pricing.snapshot().tiers


def nama_unit_price(quantity: int, tiers: tuple[tuple[int, int], ...]) -> tuple[int, int]:
    """``(tier_min_quantity, unit_price)`` of the highest tier whose minimum is <= quantity."""
    chosen = tiers[0]
    for tier in tiers:
        if tier[0] <= quantity:
            chosen = tier
    return chosen


def quote_nama_cart(items: list[dict], session=None) -> dict:
    """Under NAMA the only product is NAMA, priced by the configured quantity tiers
    (AG_NAMA_PRICE_TIERS, or the single AG_NAMA_UNIT_PRICE_TOMAN)."""
    import config

    if not isinstance(items, list) or not items:
        raise ValueError("سبد خرید خالی است.")
    if len(items) != 1 or not isinstance(items[0], dict):
        raise ValueError("سبد خرید نما فقط یک قلم دارد.")
    item = items[0]
    if item.get("category") != NAMA_PRODUCT or item.get("product_id") != NAMA_PRODUCT:
        raise ProductUnavailableError("خرید بسته‌های قبلی متوقف شده است؛ تنها محصول قابل خرید نما است.")
    quantity = item.get("quantity")
    if type(quantity) is not int or not 1 <= quantity <= config.NAMA_MAX_PURCHASE_QUANTITY:
        raise ValueError("تعداد نما معتبر نیست.")
    from helper import nama_pricing

    pricing = nama_pricing.snapshot(session)  # one read: prices and their version always match
    tiers = pricing.tiers
    if tiers is None:
        raise ProductUnavailableError("قیمت نما هنوز تعیین نشده است؛ خرید نما فعلاً ممکن نیست.")
    tier_min, unit = nama_unit_price(quantity, tiers)
    line = {
        "key": NAMA_PRODUCT,
        "category": NAMA_PRODUCT,
        "product_id": NAMA_PRODUCT,
        "product_name": "نما",
        "quantity": quantity,
        "unit_price_toman": unit,
        "line_total_toman": unit * quantity,
        "currency": PRICE_CURRENCY,
        "available": True,
        "price_source": NAMA_PRICE_SOURCE,
        "price_schedule_version": pricing.version,
        "tier_min_quantity": tier_min,
    }
    return {
        "items": [line],
        "total_amount_toman": line["line_total_toman"],
        "currency": PRICE_CURRENCY,
        "payment_enabled": True,
        "tiers": [{"min_quantity": minimum, "unit_price_toman": price} for minimum, price in tiers],
        "max_quantity": config.NAMA_MAX_PURCHASE_QUANTITY,
    }


def nama_price_schedule_version() -> str:
    from helper import nama_pricing

    return nama_pricing.snapshot().version or "nama-unpriced"


def quote_purchase_cart(items: list[dict], session=None) -> dict:
    """Quote legacy AG/SCL tiers and PSY assessments with existing server rules."""
    import config

    if config.NAMA_ENABLED:
        return quote_nama_cart(items, session)
    if not isinstance(items, list) or not items:
        raise ValueError("سبد خرید خالی است.")

    line_quotes = []
    seen_products = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("یکی از اقلام سبد خرید معتبر نیست.")

        category = item.get("category")
        product_id = item.get("product_id")
        quantity = item.get("quantity")
        if category == NAMA_PRODUCT or product_id == NAMA_PRODUCT:
            raise ProductUnavailableError("نما پیش از راه‌اندازی قابل خرید نیست.")
        if not isinstance(category, str):
            raise ValueError("دسته‌بندی محصول معتبر نیست.")
        if product_id is not None and not isinstance(product_id, str):
            raise ValueError("شناسه محصول معتبر نیست.")
        if item.get("assessment_name") is not None and not isinstance(item.get("assessment_name"), str):
            raise ValueError("نام ارزیابی معتبر نیست.")
        identity = (category, product_id)
        if identity in seen_products:
            raise ValueError("محصول تکراری در سبد خرید وجود دارد.")
        seen_products.add(identity)

        if category in ("AG", "SCL"):
            if product_id != category:
                raise ValueError("شناسه بسته معتبر نیست.")
            if type(quantity) is not int or quantity not in PRICE_QUANTITIES:
                raise ValueError("تعداد این بسته پشتیبانی نمی‌شود.")
            total = PACKAGES_DATA[category].get(quantity)
            if type(total) is not int or total <= 0:
                raise ValueError("قیمت این بسته در دسترس نیست.")
            unit = total // quantity
            if unit * quantity != total:
                raise ValueError("قیمت این بسته قابل محاسبه نیست.")
            line_quotes.append({
                "key": category,
                "category": category,
                "product_id": category,
                "product_name": PACKAGE_DISPLAY_NAMES[category],
                "quantity": quantity,
                "unit_price_toman": unit,
                "line_total_toman": total,
                "currency": PRICE_CURRENCY,
                "available": True,
                "price_source": "legacy_package_catalog",
            })
            continue

        if category != "PSY":
            raise ValueError("دسته‌بندی محصول معتبر نیست.")
        if product_id is None and item.get("assessment_name") == "نمای رابطه با والدین":
            raise ProductUnavailableError("این ارزیابی فعلاً موجود نیست.")
        quote = quote_assessment(product_id, quantity, item.get("assessment_name"))
        line_quotes.append({
            "key": f"PSY:{quote['product_id']}",
            "category": "PSY",
            "product_id": quote["product_id"],
            "product_name": quote["assessment_name"],
            "quantity": quote["quantity"],
            "unit_price_toman": quote["unit_price_toman"],
            "line_total_toman": quote["total_amount_toman"],
            "currency": quote["currency"],
            "available": quote["available"],
            "price_source": "assessment_price_schedule",
        })

    currencies = {line["currency"] for line in line_quotes}
    if len(currencies) != 1:
        raise ValueError("ترکیب واحدهای پولی در سبد خرید پشتیبانی نمی‌شود.")
    return {
        "items": line_quotes,
        "total_amount_toman": sum(line["line_total_toman"] for line in line_quotes),
        "currency": currencies.pop(),
        "payment_enabled": False,
    }


class ProductUnavailableError(ValueError):
    """A known catalog product that is not currently offered for purchase."""
