"""Public Bank Mellat callback endpoint; payment success is verified server-to-server."""

from __future__ import annotations

import logging
from urllib.parse import urlencode

from fastapi import APIRouter, Form
from fastapi.responses import PlainTextResponse, RedirectResponse

import config
import helper.api_metrics as api_metrics
from services.purchase_gateway import process_mellat_callback


logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/ag_api/payment/mellat/callback")
@api_metrics.monitor_endpoint("ag_api/payment/mellat/callback")
async def payment_mellat_callback(
    RefId: str | None = Form(None),
    ResCode: str | None = Form(None),
    SaleOrderId: str | None = Form(None),
    SaleReferenceId: str | None = Form(None),
):
    try:
        result = process_mellat_callback(
            ref_id=RefId,
            res_code=ResCode,
            sale_order_id=SaleOrderId,
            sale_reference_id=SaleReferenceId,
        )
    except Exception as exc:
        logger.error("Bank Mellat callback processing failed (%s)", type(exc).__name__)
        result = {"status": "verification_pending", "order_id": None}

    return_url = config.MELLAT_RETURN_URL
    if return_url:
        query = {"payment_status": result["status"]}
        if result.get("order_id"):
            query["order_id"] = result["order_id"]
        separator = "&" if "?" in return_url else "?"
        return RedirectResponse(
            f"{return_url}{separator}{urlencode(query)}",
            status_code=303,
        )
    return PlainTextResponse(
        "نتیجه پرداخت دریافت شد. برای مشاهده وضعیت، به پنل خود بازگردید.",
        status_code=200,
    )
