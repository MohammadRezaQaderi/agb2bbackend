"""Admin panel sessions (NAMA-07).

An admin signs in with their admin name and their personal admin token (created with
``helper/db/create_admin.py``; there is no admin registration API). The backend answers with a
random session token that expires after ``config.ADMIN_SESSION_HOURS`` and is revoked on
sign-out. Only SHA-256 hashes of both tokens are stored. The personal token keeps working on
``/ag_api/admin_request`` for existing operator tools; the panel only ever holds a session token.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
from collections import deque
from datetime import datetime, timedelta

from sqlalchemy import func, select, update

import config
from helper.api_responses import api_error, api_success
from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.models import Admin, AdminLog, AdminSession
from helper.log_sanitizer import exception_text
from helper.tracking import get_tracking_code

logger = logging.getLogger(__name__)

SIGNIN_FAILED = "نام کاربری یا کلید ورود مدیر نادرست است."
SIGNIN_THROTTLED = "تلاش‌های ناموفق ورود زیاد بوده است؛ چند دقیقه بعد دوباره تلاش کنید."
SESSION_TOKEN_PREFIX = "adm_"
# Compared against when the admin name is unknown, so a miss costs the same as a wrong key.
_DUMMY_HASH = hashlib.sha256(b"agb2b-admin-signin-dummy").hexdigest()

_client_failures: dict[str, deque] = {}
_client_lock = threading.Lock()


def token_hash(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now()


def session_context(token: str | None) -> dict | None:
    """The admin behind a valid (unexpired, unrevoked) session token, or None."""
    if not token or not str(token).startswith(SESSION_TOKEN_PREFIX):
        return None
    now = _now()
    with session_scope() as session:
        row = session.execute(
            select(AdminSession, Admin.admin_name)
            .join(Admin, Admin.id == AdminSession.admin_id)
            .where(
                AdminSession.token_hash == token_hash(token),
                AdminSession.revoked_at.is_(None),
                AdminSession.expires_at > now,
                Admin.status == "active",
            )
            .limit(1)
        ).first()
        if row is None:
            return None
        admin_session, admin_name = row
        admin_session.last_seen_at = now
        return {
            "id": admin_session.admin_id,
            "admin_name": admin_name,
            "session_id": admin_session.id,
            "expires_at": admin_session.expires_at,
        }


def _client_throttled(client: str | None, record: bool = False) -> bool:
    """Per-process failure counter per client address (a first line; the per-name limit below
    is shared by every process through the audit log)."""
    if not client:
        return False
    window = timedelta(minutes=config.ADMIN_SIGNIN_WINDOW_MINUTES)
    now = _now()
    with _client_lock:
        failures = _client_failures.setdefault(client, deque())
        while failures and now - failures[0] > window:
            failures.popleft()
        if record:
            failures.append(now)
        if not failures:
            _client_failures.pop(client, None)
        return len(failures) >= config.ADMIN_SIGNIN_CLIENT_MAX_FAILURES


def _name_throttled(session, name: str) -> bool:
    """Failed sign-ins for this admin name (existing or not) since the window start or its
    last successful sign-in, whichever is later, counted from the audit log."""
    since = _now() - timedelta(minutes=config.ADMIN_SIGNIN_WINDOW_MINUTES)
    last_ok = session.execute(
        select(func.max(AdminLog.created_time)).where(
            AdminLog.action_type == "ag_admin_signin",
            AdminLog.admin_name == name,
            AdminLog.response_status == "200",
            AdminLog.created_time >= since,
        )
    ).scalar()
    failures = session.execute(
        select(func.count(AdminLog.id)).where(
            AdminLog.action_type == "ag_admin_signin",
            AdminLog.admin_name == name,
            AdminLog.response_status == "404",
            AdminLog.created_time >= (last_ok if last_ok and last_ok > since else since),
        )
    ).scalar_one()
    return failures >= config.ADMIN_SIGNIN_MAX_FAILURES


def sign_in(request_data: dict, client: str | None = None) -> dict:
    """Exchange (admin_name, personal token) for a session token. Same answer for every failure;
    repeated failures for one name or one client are throttled."""
    method_type = "AUTH"
    data = request_data if isinstance(request_data, dict) else {}
    name = str(data.get("admin_name") or "").strip()
    raw_token = str(data.get("token") or "")
    if not name or not raw_token or len(name) > 100 or len(raw_token) > 500:
        return api_error(404, method_type, SIGNIN_FAILED)
    if _client_throttled(client):
        _audit(None, name, "ag_admin_signin", "429", "throttled")
        return api_error(429, method_type, SIGNIN_THROTTLED)
    with session_scope() as session:
        if _name_throttled(session, name):
            throttled = True
        else:
            throttled = False
            admin = session.execute(
                select(Admin).where(Admin.admin_name == name, Admin.status == "active").limit(1)
            ).scalars().first()
            matches = hmac.compare_digest(admin.token_hash if admin else _DUMMY_HASH, token_hash(raw_token))
            if admin is not None and matches:
                session_token = SESSION_TOKEN_PREFIX + secrets.token_urlsafe(32)
                expires_at = _now() + timedelta(hours=config.ADMIN_SESSION_HOURS)
                session.add(AdminSession(admin_id=admin.id, token_hash=token_hash(session_token), expires_at=expires_at))
                admin_id, admin_name = admin.id, admin.admin_name
            else:
                admin_id = None
    if throttled:
        _audit(None, name, "ag_admin_signin", "429", "throttled")
        return api_error(429, method_type, SIGNIN_THROTTLED)
    if admin_id is None:
        _client_throttled(client, record=True)
        _audit(None, name, "ag_admin_signin", "404", "failed")
        return api_error(404, method_type, SIGNIN_FAILED)
    _audit(admin_id, admin_name, "ag_admin_signin", "200", "ok")
    return api_success(
        method_type,
        get_tracking_code(),
        {"session_token": session_token, "admin_name": admin_name, "expires_at": expires_at},
        "",
    )


def revoke_sessions(session, admin_id: int) -> int:
    """Revoke every open session of an admin (key rotation, disabling)."""
    result = session.execute(
        update(AdminSession)
        .where(AdminSession.admin_id == admin_id, AdminSession.revoked_at.is_(None))
        .values(revoked_at=_now())
    )
    return result.rowcount or 0


def sign_out(request_data, admin_context=None, action_type="ag_admin_signout") -> dict:
    session_id = (admin_context or {}).get("session_id")
    if session_id:
        with session_scope() as session:
            session.execute(
                update(AdminSession)
                .where(AdminSession.id == session_id, AdminSession.revoked_at.is_(None))
                .values(revoked_at=_now())
            )
    _audit((admin_context or {}).get("id"), (admin_context or {}).get("admin_name"), action_type, "200", "ok")
    return api_success("AUTH", get_tracking_code(), {"signed_out": bool(session_id)}, "")


def me(request_data, admin_context=None, action_type="ag_admin_me") -> dict:
    context = admin_context or {}
    return api_success(
        "SELECT",
        get_tracking_code(),
        {
            "admin_id": context.get("id"),
            "admin_name": context.get("admin_name"),
            "expires_at": context.get("expires_at"),
            "session": bool(context.get("session_id")),
            "nama_enabled": bool(config.NAMA_ENABLED),
        },
        "",
    )


def _audit(admin_id, admin_name, action_type, status, message) -> None:
    from helper.db.sqlalchemy.queries.admin import create_admin_log

    try:
        with session_scope() as session:
            create_admin_log(
                session=session,
                admin_id=admin_id,
                admin_name=(admin_name or "")[:100] or None,
                action_type=action_type,
                target_phone=None,
                target_user_id=None,
                request_data=None,
                response_status=status,
                response_message=message,
                tracking_code=None,
            )
    except Exception as exc:
        logger.error("Admin sign-in audit failed: %s", exception_text(exc))
