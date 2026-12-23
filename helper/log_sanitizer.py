from __future__ import annotations

import re
import traceback
from collections.abc import Mapping
from pathlib import Path
from typing import Any


SENSITIVE_LOG_KEYS = {
    "access_token",
    "admin_token",
    "api_key",
    "authorization",
    "check",
    "code",
    "cookie",
    "new_password",
    "old_password",
    "otp",
    "password",
    "re_password",
    "refresh_token",
    "secret",
    "security_code",
    "session_token",
    "token",
    "token_hash",
}

REDACTED_VALUE = "***REDACTED***"

_ROOT = Path(__file__).resolve().parents[1]
_MAX_FRAMES = 25
_MAX_CHAIN = 5

# Values that drivers and libraries copy into their messages. The surrounding text stays, so the
# error number, table, column and constraint are still readable.
_TEXT_RULES = (
    # SQLAlchemy's bound values (the application engine already hides them).
    (re.compile(r"\[parameters: .*?\](?=\s*(?:\n|\(Background|$))", re.DOTALL), "[parameters: ***REDACTED***]"),
    # SQL Server 2601/2627: "The duplicate key value is (0912..., NAMA)."
    (re.compile(r"(duplicate key value is )\(.*?\)(?=\.|\s*$)", re.IGNORECASE | re.DOTALL), r"\1(***REDACTED***)"),
    # SQL Server 2628: "Truncated value: '...'."
    (re.compile(r"(Truncated value: )'.*?'(?=\.|\s*$)", re.IGNORECASE | re.DOTALL), r"\1'***REDACTED***'"),
    # SQL Server 245/248: "converting the nvarchar value '...' to data type int".
    (re.compile(r"(\bvalue )'.*?'(?= (?:to|overflowed)\b)", re.IGNORECASE | re.DOTALL), r"\1'***REDACTED***'"),
    # Python: "invalid literal for int() with base 10: '...'", "could not convert string to float: '...'".
    (
        re.compile(r"((?:invalid literal for int\(\) with base \d+|could not convert string to float): ).+", re.DOTALL),
        r"\1***REDACTED***",
    ),
    (re.compile(r"\b(PWD|UID|Password|User ID)\s*=\s*(?:\{[^}]*\}|(?![?:@])[^;\s\"']+)", re.IGNORECASE), r"\1=***REDACTED***"),
    (re.compile(r"\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{8,}"), r"\1 ***REDACTED***"),
    (
        re.compile(
            r"""(["']?\b(?:access_token|admin_token|api_key|authorization|new_password|old_password|otp|password"""
            r"""|re_password|refresh_token|secret|session_token|token|token_hash)\b["']?\s*[:=]\s*)"""
            r"""(?:"[^"]*"|'[^']*'|(?![?:@*])[^\s,;)}\]]+)""",
            re.IGNORECASE,
        ),
        r"\1***REDACTED***",
    ),
    (re.compile(r"\badm_[A-Za-z0-9_-]{8,}"), REDACTED_VALUE),  # admin session tokens
    (re.compile(r"\b[0-9a-fA-F]{64}\b"), REDACTED_VALUE),  # SHA-256 token hashes
    (re.compile(r"(?<!\d)(?:\+?98|0098|0|۰)?[9۹][0-9۰-۹]{9}(?!\d)"), REDACTED_VALUE),  # mobile numbers
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), REDACTED_VALUE),  # e-mail addresses
)


def sanitize_log_data(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            key: REDACTED_VALUE if str(key).lower() in SENSITIVE_LOG_KEYS else sanitize_log_data(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [sanitize_log_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(sanitize_log_data(item) for item in value)
    return value


def sanitize_log_text(value: Any) -> str:
    """An error message without the values that drivers copy into it."""
    text = str(value)
    for pattern, replacement in _TEXT_RULES:
        text = pattern.sub(replacement, text)
    return text


def _location(frame: traceback.FrameSummary) -> str:
    path = Path(frame.filename)
    try:
        name = path.relative_to(_ROOT).as_posix()
    except ValueError:
        name = path.name
    return f"{name}:{frame.lineno} in {frame.name}"


def describe_exception(error: BaseException) -> list[dict[str, Any]]:
    """The exception and its causes, outermost first: type, sanitized message and code locations.
    No local variables or source lines are included."""
    chain: list[dict[str, Any]] = []
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen and len(chain) < _MAX_CHAIN:
        seen.add(id(current))
        chain.append(
            {
                "type": type(current).__name__,
                "message": sanitize_log_text(current),
                "trace": [_location(frame) for frame in traceback.extract_tb(current.__traceback__)[-_MAX_FRAMES:]],
            }
        )
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return chain


def exception_text(error: BaseException) -> str:
    """``describe_exception`` on one line, for the process log in place of a raw traceback."""
    return " <- ".join(
        f"{item['type']}: {item['message']} [{' > '.join(item['trace'])}]" for item in describe_exception(error)
    )


def clip(value: Any, limit: int) -> str | None:
    """``value`` as text that fits an NVARCHAR(limit) column (counted in UTF-16 units, as SQL
    Server does); a shortened value ends with an ellipsis."""
    if value is None:
        return None
    text = str(value)
    if len(text.encode("utf-16-le", "surrogatepass")) // 2 <= limit:
        return text
    encoded = text.encode("utf-16-le", "surrogatepass")[: (limit - 1) * 2]
    return encoded.decode("utf-16-le", "ignore") + "…"
