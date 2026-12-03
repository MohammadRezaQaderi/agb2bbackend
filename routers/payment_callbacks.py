from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from services.mellat_payments import handle_mellat_callback
from services.payment_providers.mellat import MellatSettings

router = APIRouter()


@router.post("/ag_api/payment/mellat/callback", response_class=PlainTextResponse)
async def mellat_callback(request: Request):
    try:
        form = await request.form()
        fields = {key: value for key, value in form.items() if isinstance(value, str)}
        message = handle_mellat_callback(fields, settings=MellatSettings.from_env())
    except Exception:
        message = "امکان پردازش نتیجه پرداخت وجود ندارد."
    return PlainTextResponse(message)
