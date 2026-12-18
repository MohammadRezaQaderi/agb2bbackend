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
from datetime import datetime, timedelta

from sqlalchemy import select, update

import config
from helper.api_responses import api_error, api_success
from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.models import Admin, AdminSession
from helper.tracking import get_tracking_code

logger = logging.getLogger(__name__)

SIGNIN_FAILED = "نام کاربری یا کلید ورود مدیر نادرست است."
SESSION_TOKEN_PREFIX = "adm_"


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


def sign_in(request_data: dict) -> dict:
    """Exchange (admin_name, personal token) for a session token. Same answer for every failure."""
    method_type = "AUTH"
    data = request_data if isinstance(request_data, dict) else {}
    name = str(data.get("admin_name") or "").strip()
    raw_token = str(data.get("token") or "")
    if not name or not raw_token or len(name) > 100 or len(raw_token) > 500:
        return api_error(404, method_type, SIGNIN_FAILED)
    with session_scope() as session:
        admin = session.execute(
            select(Admin).where(Admin.admin_name == name, Admin.status == "active").limit(1)
        ).scalars().first()
        if admin is None or not hmac.compare_digest(admin.token_hash, token_hash(raw_token)):
            _audit(None, name, "ag_admin_signin", "404", "failed")
            return api_error(404, method_type, SIGNIN_FAILED)
        session_token = SESSION_TOKEN_PREFIX + secrets.token_urlsafe(32)
        expires_at = _now() + timedelta(hours=config.ADMIN_SESSION_HOURS)
        session.add(AdminSession(admin_id=admin.id, token_hash=token_hash(session_token), expires_at=expires_at))
        admin_id, admin_name = admin.id, admin.admin_name
    _audit(admin_id, admin_name, "ag_admin_signin", "200", "ok")
    return api_success(
        method_type,
        get_tracking_code(),
        {"session_token": session_token, "admin_name": admin_name, "expires_at": expires_at},
        "",
    )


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
    except Exception:
        logger.exception("Admin sign-in audit failed")
