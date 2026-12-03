"""Bank Mellat SOAP adapter for persistent AGB2B purchase orders."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from suds.client import Client

import config
from services.purchase_orders import PaymentInitialization


PROVIDER = "mellat"
PAYMENT_HOST = "bpm.shaparak.ir"
WSDL_URL = "https://bpm.shaparak.ir/pgwchannel/services/pgw?wsdl"


class MellatGatewayError(RuntimeError):
    """A safe, non-secret Bank Mellat integration error."""


@dataclass(frozen=True)
class MellatSettlementResult:
    status: str
    verify_code: str
    settle_code: str | None = None


def _require_configuration() -> None:
    if not config.MELLAT_ENABLED:
        raise MellatGatewayError("درگاه بانک ملت در این محیط فعال نشده است.")
    required = (
        config.MELLAT_USERNAME,
        config.MELLAT_PASSWORD,
        config.MELLAT_TERMINAL_ID,
        config.MELLAT_CALLBACK_URL,
    )
    if not all(isinstance(value, str) and value.strip() for value in required):
        raise MellatGatewayError("تنظیمات درگاه بانک ملت کامل نیست.")
    try:
        terminal_id = int(config.MELLAT_TERMINAL_ID)
    except (TypeError, ValueError) as exc:
        raise MellatGatewayError("شناسه ترمینال بانک ملت معتبر نیست.") from exc
    if terminal_id <= 0:
        raise MellatGatewayError("شناسه ترمینال بانک ملت معتبر نیست.")

    callback = urlsplit(config.MELLAT_CALLBACK_URL)
    if (
        callback.scheme != "https"
        or not callback.hostname
        or callback.username
        or callback.password
        or callback.path != "/ag_api/payment/mellat/callback"
    ):
        raise MellatGatewayError("نشانی بازگشت بانک ملت باید HTTPS معتبر باشد.")

    wsdl = urlsplit(config.MELLAT_WSDL_URL or WSDL_URL)
    if wsdl.scheme != "https" or wsdl.hostname != PAYMENT_HOST:
        raise MellatGatewayError("نشانی سرویس بانک ملت معتبر نیست.")

    return_url = urlsplit(config.MELLAT_RETURN_URL) if config.MELLAT_RETURN_URL else None
    if return_url and (return_url.scheme != "https" or not return_url.hostname or return_url.username or return_url.password):
        raise MellatGatewayError("نشانی بازگشت کاربر باید HTTPS معتبر باشد.")

    payment_url = urlsplit(config.MELLAT_PAYMENT_URL)
    if (
        payment_url.scheme != "https"
        or payment_url.hostname != PAYMENT_HOST
        or payment_url.username
        or payment_url.password
        or not payment_url.path.endswith("/result.mellat")
        or not payment_url.query.startswith("RefId=")
    ):
        raise MellatGatewayError("نشانی انتقال به درگاه بانک ملت معتبر نیست.")


def _credentials() -> dict:
    _require_configuration()
    return {
        "terminalId": int(config.MELLAT_TERMINAL_ID),
        "userName": config.MELLAT_USERNAME,
        "userPassword": config.MELLAT_PASSWORD,
    }


def _client():
    _require_configuration()
    try:
        return Client(config.MELLAT_WSDL_URL or WSDL_URL)
    except Exception as exc:
        raise MellatGatewayError("ارتباط با سرویس بانک ملت برقرار نشد.") from exc


def build_redirect_url(ref_id: str) -> str:
    _require_configuration()
    if (
        not isinstance(ref_id, str)
        or not ref_id
        or len(ref_id) > 150
        or any(ord(character) < 33 or ord(character) == 127 for character in ref_id)
    ):
        raise MellatGatewayError("شناسه انتقال بانک ملت معتبر نیست.")
    return f"{config.MELLAT_PAYMENT_URL}{quote(ref_id, safe='')}"


def create_payment_initialization(
    attempt_id: int,
    amount_toman: int,
    *,
    now: datetime | None = None,
    client_factory=None,
) -> PaymentInitialization:
    """Create a Mellat payment request; all amounts entering this function are Tomans."""
    if type(attempt_id) is not int or attempt_id <= 0:
        raise ValueError("شناسه تلاش پرداخت معتبر نیست.")
    if type(amount_toman) is not int or amount_toman <= 0:
        raise ValueError("مبلغ سفارش معتبر نیست.")
    amount_rial = amount_toman * 10
    if amount_rial > 2_147_483_647:
        raise ValueError("مبلغ سفارش از محدوده قابل ارسال به بانک بیشتر است.")

    credentials = _credentials()
    timestamp = now or datetime.now(ZoneInfo("Asia/Tehran"))
    client = (client_factory or _client)()
    try:
        raw_result = client.service.bpPayRequest(
            **credentials,
            orderId=attempt_id,
            amount=amount_rial,
            localDate=timestamp.strftime("%Y%m%d"),
            localTime=timestamp.strftime("%H%M%S"),
            additionalData="AGB2B purchase order",
            callBackUrl=config.MELLAT_CALLBACK_URL,
            payerId=attempt_id,
        )
    except Exception as exc:
        raise MellatGatewayError("درخواست ایجاد پرداخت در بانک ملت ناموفق بود.") from exc

    raw_text = str(raw_result).strip()
    response_code, separator, ref_id = raw_text.partition(",")
    ref_id = ref_id.strip()
    if response_code.strip() != "0" or not separator or not ref_id or "," in ref_id:
        safe_code = response_code.strip()[:20] or "empty"
        raise MellatGatewayError(f"بانک ملت درخواست پرداخت را نپذیرفت (کد {safe_code}).")
    redirect_url = build_redirect_url(ref_id)
    return PaymentInitialization(
        provider=PROVIDER,
        provider_payment_id=ref_id,
        redirect_url=redirect_url,
    )


def verify_and_settle(
    attempt_id: int,
    sale_reference_id: str,
    *,
    client_factory=None,
) -> MellatSettlementResult:
    """Verify and settle a callback server-to-server; never trusts callback success alone."""
    if type(attempt_id) is not int or attempt_id <= 0:
        raise ValueError("شناسه تلاش پرداخت معتبر نیست.")
    if (
        not isinstance(sale_reference_id, str)
        or not sale_reference_id.isdecimal()
        or len(sale_reference_id) > 50
    ):
        raise ValueError("شناسه تراکنش بانک ملت معتبر نیست.")

    credentials = _credentials()
    params = {
        **credentials,
        "orderId": attempt_id,
        "saleOrderId": attempt_id,
        "saleReferenceId": int(sale_reference_id),
    }
    client = (client_factory or _client)()
    try:
        verify_code = str(client.service.bpVerifyRequest(**params)).strip()
    except Exception as exc:
        raise MellatGatewayError("استعلام تأیید پرداخت از بانک ملت ناموفق بود.") from exc
    if verify_code != "0":
        return MellatSettlementResult("verification_pending", verify_code)

    try:
        settle_code = str(client.service.bpSettleRequest(**params)).strip()
    except Exception as exc:
        raise MellatGatewayError("تسویه پرداخت در بانک ملت قابل تأیید نیست.") from exc
    if settle_code != "0":
        return MellatSettlementResult("settlement_pending", verify_code, settle_code)
    return MellatSettlementResult("settled", verify_code, settle_code)
