from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

MELLAT_PROVIDER = "mellat"
MELLAT_WSDL = "https://bpm.shaparak.ir/pgwchannel/services/pgw?wsdl"
MELLAT_PAYMENT_URL = "https://bpm.shaparak.ir/pgwchannel/result.mellat"


class MellatError(RuntimeError):
    """Safe provider failure without SOAP payload or credential details."""


class MellatInitializationRejected(MellatError):
    """Bank returned a definite non-success initialization code."""


class MellatConfigurationError(MellatError):
    pass


@dataclass(frozen=True)
class MellatSettings:
    enabled: bool
    terminal_id: str
    username: str
    password: str
    callback_url: str
    wsdl_url: str = MELLAT_WSDL
    payment_url: str = MELLAT_PAYMENT_URL
    return_url: str = ""
    timeout_seconds: int = 12

    @classmethod
    def from_env(cls) -> "MellatSettings":
        enabled = os.getenv("AG_MELLAT_ENABLED", "false").strip().lower() in {"1", "true", "yes"}
        settings = cls(
            enabled=enabled,
            terminal_id=os.getenv("AG_MELLAT_TERMINAL_ID", "").strip(),
            username=os.getenv("AG_MELLAT_USERNAME", "").strip(),
            password=os.getenv("AG_MELLAT_PASSWORD", ""),
            callback_url=os.getenv("AG_MELLAT_CALLBACK_URL", "").strip(),
            wsdl_url=os.getenv("AG_MELLAT_WSDL_URL", "").strip(),
            payment_url=os.getenv("AG_MELLAT_PAYMENT_URL", "").strip(),
            return_url=os.getenv("AG_MELLAT_RETURN_URL", "").strip(),
            timeout_seconds=_safe_timeout(os.getenv("AG_MELLAT_TIMEOUT_SECONDS", "12")),
        )
        if enabled:
            settings.validate()
        return settings

    def validate(self) -> None:
        if not all((self.terminal_id, self.username, self.password)):
            raise MellatConfigurationError("Mellat credentials are not configured.")
        if not re.fullmatch(r"[0-9]{1,20}", self.terminal_id):
            raise MellatConfigurationError("Mellat terminal identifier is invalid.")
        _https_url(self.callback_url, "callback")
        _https_url(self.wsdl_url, "WSDL")
        payment_parts = _https_url(self.payment_url, "payment")
        if payment_parts.hostname != "bpm.shaparak.ir":
            raise MellatConfigurationError("Mellat payment host is not trusted.")
        _https_url(self.return_url, "return")

    @property
    def redirect_hosts(self) -> set[str]:
        self.validate()
        return {urlsplit(self.payment_url).hostname or ""}


@dataclass(frozen=True)
class MellatCallback:
    ref_id: str
    response_code: str
    sale_order_id: int
    sale_reference_id: str


def _safe_timeout(value: str) -> int:
    try:
        timeout = int(value)
    except (TypeError, ValueError):
        return 12
    return min(max(timeout, 2), 30)


def _https_url(value: str, label: str):
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError as exc:
        raise MellatConfigurationError(f"Invalid Mellat {label} URL.") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or port not in (None, 443)
    ):
        raise MellatConfigurationError(f"Invalid Mellat {label} URL.")
    return parsed


def toman_to_rial(amount_toman: int) -> int:
    if type(amount_toman) is not int or amount_toman <= 0:
        raise ValueError("Payment amount must be a positive integer number of Tomans.")
    return amount_toman * 10


def parse_callback(fields: dict[str, str]) -> MellatCallback:
    required = ("RefId", "ResCode", "SaleOrderId", "SaleReferenceId")
    if any(not isinstance(fields.get(key), str) or not fields[key].strip() for key in required):
        raise ValueError("Invalid Mellat callback.")
    ref_id = fields["RefId"].strip()
    response_code = fields["ResCode"].strip()
    sale_order_id = fields["SaleOrderId"].strip()
    sale_reference_id = fields["SaleReferenceId"].strip()
    if (
        not re.fullmatch(r"[0-9]{1,30}", ref_id)
        or not re.fullmatch(r"-?[0-9]{1,6}", response_code)
        or not re.fullmatch(r"[0-9]{1,10}", sale_order_id)
        or not re.fullmatch(r"[0-9]{1,19}", sale_reference_id)
        or int(ref_id) <= 0
        or not 1 <= int(sale_order_id) <= 2_147_483_647
        or not 1 <= int(sale_reference_id) <= 9_223_372_036_854_775_807
    ):
        raise ValueError("Invalid Mellat callback.")
    return MellatCallback(ref_id, response_code, int(sale_order_id), sale_reference_id)


def _client_factory(wsdl_url: str, timeout_seconds: int):
    try:
        from suds.client import Client
        from suds.transport.http import HttpTransport
    except ImportError as exc:
        raise MellatConfigurationError("The SOAP client dependency is unavailable.") from exc

    class BoundedTransport(HttpTransport):
        def __init__(self):
            super().__init__(timeout=timeout_seconds)

    return Client(wsdl_url, transport=BoundedTransport())


class MellatGateway:
    def __init__(self, settings: MellatSettings, client_factory=_client_factory):
        settings.validate()
        self.settings = settings
        self._client_factory = client_factory

    def _service(self):
        return self._client_factory(self.settings.wsdl_url, self.settings.timeout_seconds).service

    def initialize(self, *, sale_order_id: int, amount_toman: int) -> tuple[str, str]:
        if type(sale_order_id) is not int or sale_order_id <= 0:
            raise ValueError("Invalid Mellat order reference.")
        now = datetime.now(ZoneInfo("Asia/Tehran"))
        try:
            result = str(
                self._service().bpPayRequest(
                    terminalId=int(self.settings.terminal_id),
                    userName=self.settings.username,
                    userPassword=self.settings.password,
                    orderId=sale_order_id,
                    amount=toman_to_rial(amount_toman),
                    localDate=now.strftime("%Y%m%d"),
                    localTime=now.strftime("%H%M%S"),
                    additionalData="",
                    callBackUrl=self.settings.callback_url,
                    payerId=sale_order_id,
                )
            ).strip()
        except Exception as exc:
            raise MellatError("Mellat payment initialization could not be completed.") from exc
        parts = result.split(",", 1)
        if len(parts) != 2 or parts[0].strip() != "0" or not re.fullmatch(r"[0-9]{1,30}", parts[1].strip()):
            raise MellatInitializationRejected("Mellat rejected payment initialization.")
        ref_id = parts[1].strip()
        separator = "&" if "?" in self.settings.payment_url else "?"
        return ref_id, f"{self.settings.payment_url}{separator}{urlencode({'RefId': ref_id})}"

    def verify_and_settle(self, *, attempt_id: int, sale_reference_id: str) -> bool:
        if type(attempt_id) is not int or attempt_id <= 0 or not re.fullmatch(r"[0-9]{1,30}", sale_reference_id):
            raise ValueError("Invalid Mellat transaction reference.")
        try:
            service = self._service()
            common = {
                "terminalId": int(self.settings.terminal_id),
                "userName": self.settings.username,
                "userPassword": self.settings.password,
                "orderId": attempt_id,
                "saleOrderId": attempt_id,
                "saleReferenceId": int(sale_reference_id),
            }
            verify_code = _response_code(service.bpVerifyRequest(**common))
            if verify_code not in {"0", "43"}:
                return False
            settle_code = _response_code(service.bpSettleRequest(**common))
            return settle_code in {"0", "45"}
        except MellatError:
            raise
        except Exception as exc:
            raise MellatError("Mellat payment verification could not be completed.") from exc


def _response_code(value) -> str:
    text = str(value).strip()
    if not re.fullmatch(r"-?[0-9]{1,6}", text):
        raise MellatError("Mellat returned an invalid transaction status.")
    return text
