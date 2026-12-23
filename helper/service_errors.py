import json
import logging
from datetime import date, datetime
from typing import Any, Mapping

from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.queries.other import create_api_log
from helper.api_responses import api_error, business_error
from helper.log_sanitizer import clip, describe_exception, sanitize_log_data, sanitize_log_text


logger = logging.getLogger(__name__)


def not_method_access_return():
    return api_error(405, None, "سرویس مورد نظر در دسترس نیست.")


def not_data_return(method_type):
    return business_error(method_type, "اطلاعات از سمت شما ارسال نشده است.")


def not_auth_return(message, method_type="AUTH"):
    return api_error(404, method_type, message)


def key_error_message_return(error_message, method_type):
    return api_error(401, method_type, "%s با اطلاعات شما ارسال نشده است." % str(error_message))


def exception_error_message_return(error_message, method_type):
    return api_error(500, method_type, "مشکلی در ارتباط با سرویس‌ها پیش آمده است. درحال بررسی هستیم.")


def attach_error_context(error: BaseException, **context: Any) -> None:
    """Remember who was doing what when ``error`` was raised; stored with it by the endpoint log."""
    try:
        error._log_context = {**context, **getattr(error, "_log_context", {})}
    except Exception:  # an exception type without attributes: log it without the context
        logger.debug("Could not attach the error context to %s", type(error).__name__)


def _json_default(value: Any) -> str:
    return value.isoformat() if isinstance(value, (date, datetime)) else f"<{type(value).__name__}>"


def _store_error(
    end_point: str,
    func_name: str,
    message: str,
    *,
    error: BaseException | None = None,
    data: Any = None,
    user_info: Mapping[str, Any] | None = None,
) -> None:
    """Write one ``api_logs`` row in its own transaction.

    Never raises and never logs through the database again: if the row cannot be written, the
    original error goes to the process log, sanitized like the row itself.
    """
    details: Any = None
    try:
        message = sanitize_log_text(message)
        if error is not None:
            details = {**getattr(error, "_log_context", {}), "exceptions": describe_exception(error)}
        elif data is not None:
            details = sanitize_log_data(data)
        user_info = user_info or {}
        with session_scope() as session:
            create_api_log(
                session=session,
                user_id=user_info.get("user_id"),
                phone=clip(user_info.get("phone"), 12),
                end_point=clip(end_point, 100),
                func_name=clip(func_name, 100),
                data=None if details is None else json.dumps(details, ensure_ascii=False, default=_json_default),
                error_p=message,
            )
    except Exception as failure:
        # No exc_info: a raw traceback would repeat unsanitized driver messages. Request data is
        # left out because the process log has no access control of its own.
        logger.error(
            "api_logs write failed (%s: %s); original error at %s (%s): %s | context: %s",
            type(failure).__name__,
            sanitize_log_text(failure),
            end_point,
            func_name,
            sanitize_log_text(message),
            json.dumps(details, ensure_ascii=False, default=_json_default) if error is not None else None,
        )


async def key_error_logging(
        end_point: str,
        func_name: str,
        error_message: str,
        method_type: str,
        error: BaseException | None = None,
) -> dict:
    """Log missing-key errors to the database and return a standard response."""
    _store_error(end_point, func_name, f"{error_message} با اطلاعات شما ارسال نشده است.", error=error)
    return key_error_message_return(error_message, method_type)


async def exception_error_logging(
        end_point: str,
        func_name: str,
        error_message: str,
        method_type: str,
        error: BaseException | None = None,
) -> dict:
    """Log unexpected errors to the database and return a generic error response."""
    _store_error(end_point, func_name, str(error_message), error=error)
    return exception_error_message_return(error_message, method_type)


def service_exception_error_logging(
        end_point: str,
        func_name: str,
        error_message: str,
        data: Any,
        user_info: Mapping[str, Any] | None,
) -> None:
    """Log service-level exceptions."""
    _store_error(end_point, func_name, str(error_message), data=data if data is not None else {}, user_info=user_info)
