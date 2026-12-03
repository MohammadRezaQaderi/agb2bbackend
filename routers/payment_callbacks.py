from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from services.mellat_payments import handle_mellat_callback
from services.payment_providers.mellat import MellatSettings, _https_url

router = APIRouter()


@router.post("/ag_api/payment/mellat/callback", response_class=PlainTextResponse)
async def mellat_callback(request: Request):
    settings = MellatSettings.from_env()
    try:
        form = await request.form()
        fields = {key: value for key, value in form.items() if isinstance(value, str)}
        result = handle_mellat_callback(fields, settings=settings)
    except Exception:
        result = None
    # Keep the feature-gated callback's existing safe response when no frontend
    # route is configured. An enabled configuration is rejected before use.
    if not settings.return_url:
        message = getattr(result, "message", result) if result is not None else "امکان پردازش نتیجه پرداخت وجود ندارد."
        return PlainTextResponse(message)
    _https_url(settings.return_url, "return")
    parts = urlsplit(settings.return_url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != "order_id"]
    if result is not None and result.order_id:
        query.append(("order_id", result.order_id))
    target = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))
    return RedirectResponse(target, status_code=303)
