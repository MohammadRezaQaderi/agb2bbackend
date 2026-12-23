import config
import hashlib
import json
import logging

from sqlalchemy import event

from helper.constants import PACKAGES_DATA, get_kind_name
from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.queries.admin import (
    add_capacity_to_user,
    create_admin_log,
    get_active_admin_by_token_hash,
    get_admin_user_info_by_phone,
    get_student_quiz_answer_info_by_phone,
    get_user_role_by_phone,
)
from helper.log_sanitizer import exception_text, sanitize_log_data, sanitize_log_text
from helper.tracking import get_tracking_code


logger = logging.getLogger(__name__)


def _admin_token_hash(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def authenticate_admin_token(token: str | None) -> dict | None:
    """Resolve an admin token. Returns the admin context with ``auth`` = ``"session"`` (panel
    session, expiring and revocable) or ``"static"`` (legacy personal token), else None."""
    if not token or not isinstance(token, str) or len(token) > 500:
        return None

    from services.admin import admin_auth

    if token.startswith(admin_auth.SESSION_TOKEN_PREFIX):
        try:
            # Admin panel session token (NAMA-07); expires and is revoked on sign-out.
            context = admin_auth.session_context(token)
        except Exception as exc:
            logger.error("Admin session lookup failed: %s", exception_text(exc))
            return None
        return {**context, "auth": "session"} if context is not None else None
    if not config.ADMIN_LEGACY_TOKENS:
        return None
    token_hash = _admin_token_hash(token)
    try:
        with session_scope() as session:
            admin = get_active_admin_by_token_hash(session=session, token_hash=token_hash)
    except Exception as exc:
        logger.error("Admin authentication failed: %s", exception_text(exc))
        return None
    return {**admin, "auth": "static"} if admin else None


def _json_value(value):
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, default=str)


def _response_message(response: dict) -> str:
    if response.get("error"):
        return str(response.get("error"))
    response_body = response.get("response")
    if isinstance(response_body, dict):
        return str(response_body.get("message") or "")
    return ""


def _target_user_id_from_response(response: dict) -> int | None:
    response_body = response.get("response")
    if not isinstance(response_body, dict):
        return None
    data = response_body.get("data")
    if not isinstance(data, dict):
        return None
    value = data.get("user_id") or data.get("student_id")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


class AdminAudit:
    """The ``admin_logs`` record of one admin action.

    A mutation calls ``record`` inside its own transaction: the change and its audit row are
    committed together or not at all, so a change is never reported without its audit. Any
    other outcome (a refusal, a replay, a read, a crash) changes nothing and is written by
    ``finish`` afterwards, in a separate transaction.
    """

    def __init__(self, admin_context: dict | None, action_type: str, request_data) -> None:
        self.admin_context = admin_context
        self.action_type = action_type
        self.request_data = request_data
        self.tracking_code = get_tracking_code()
        self.committed = False

    def _write(self, session, *, status: str, message: str, tracking_code: str | None, target_user_id: int | None) -> None:
        create_admin_log(
            session=session,
            admin_id=self.admin_context.get("id"),
            admin_name=self.admin_context.get("admin_name"),
            action_type=self.action_type,
            target_phone=self.request_data.get("phone") if isinstance(self.request_data, dict) else None,
            target_user_id=target_user_id,
            request_data=_json_value(sanitize_log_data(self.request_data)),
            response_status=status,
            response_message=message,
            tracking_code=tracking_code,
        )

    def record(self, session, *, target_user_id: int | None = None, message: str = "") -> None:
        """Add the success row to the mutation's transaction; an error here rolls the change back."""
        if not self.admin_context:
            return
        self._write(
            session, status="200", message=message, tracking_code=self.tracking_code, target_user_id=target_user_id
        )
        event.listen(session, "after_commit", self._mark_committed, once=True)

    def _mark_committed(self, _session) -> None:
        self.committed = True

    def finish(self, response: dict) -> dict:
        """The response to return; writes the audit row unless the mutation already did."""
        if self.committed:
            return {**response, "tracking_code": self.tracking_code}
        self._write_separately(
            status=str(response.get("status") or ""),
            message=_response_message(response),
            tracking_code=response.get("tracking_code"),
            target_user_id=_target_user_id_from_response(response),
        )
        return response

    def fail(self, error: BaseException) -> None:
        """Record an unexpected failure. The details are in ``api_logs``; only the type is kept here."""
        message = f"خطای پیش‌بینی‌نشده ({type(error).__name__})"
        if self.committed:
            message += "؛ تغییر پیش از خطا ثبت شده است."
        self._write_separately(status="500", message=message, tracking_code=None, target_user_id=None)

    def _write_separately(self, **outcome) -> None:
        if not self.admin_context:
            return
        try:
            with session_scope() as session:
                self._write(session, **outcome)
        except Exception as failure:
            # The caller already has its real outcome; keep the lost row in the process log.
            logger.error(
                "Admin audit write failed (%s: %s); action=%s admin_id=%s status=%s message=%s",
                type(failure).__name__,
                sanitize_log_text(failure),
                self.action_type,
                self.admin_context.get("id"),
                outcome["status"],
                sanitize_log_text(outcome["message"]),
            )


def change_capacity(request_data, audit: AdminAudit | None = None):
    """
    Update capacity with phone number of the user and log the changes.
    """
    phone = request_data.get("phone")
    kind = request_data.get("kind")
    count = request_data.get("count")

    if not phone:
        return None, None, "شماره تلفن الزامی است."

    if not kind:
        return None, None, "نوع بسته الزامی است."

    kind = kind.upper()
    if config.NAMA_ENABLED:
        # After the NAMA cutover only ordinary NAMA is charged (ag_nama_charge).
        return None, None, "پس از فعال شدن نما، ظرفیت فقط با عملیات ag_nama_charge افزوده می‌شود."
    if kind not in PACKAGES_DATA:
        valid_packages = "، ".join(f"{package} ({get_kind_name(package)})" for package in PACKAGES_DATA.keys())
        return None, None, f"نوع بسته معتبر نیست. بسته‌های معتبر: {valid_packages}"

    if not isinstance(count, int):
        return None, None, "تعداد باید یک عدد صحیح مثبت باشد."

    if count <= 0:
        return None, None, "تعداد باید یک عدد صحیح مثبت باشد."

    package_names = list(PACKAGES_DATA.keys())
    capacity_result = {package_name: 0 for package_name in package_names}
    with session_scope() as session:
        user_res = get_user_role_by_phone(session=session, phone=phone)
        if not user_res:
            return None, None, "کاربری با این شماره تلفن یافت نشد."

        user_id = user_res["user_id"]
        role = user_res["role"]
        if role not in ["ins", "sch", "ocon"]:
            return None, None, "نقش کاربر باید ins، sch یا ocon باشد."

        all_packages = add_capacity_to_user(session=session, user_id=user_id, package_name=kind, count=count)
        if audit is not None:
            audit.record(session, target_user_id=user_id)

    for pkg_name, allowed in all_packages.items():
        pkg_name = str(pkg_name or "").upper()
        if pkg_name in capacity_result:
            capacity_result[pkg_name] = allowed

    token = get_tracking_code()
    return token, {
        "phone": phone,
        "capacity": capacity_result
    }, ""


def get_user_info(request_data):
    """
    Get user user_info by phone number.
    
    Requirements:
    - Request data has phone
    - Get information from users and ins, sch, ocon, con, stu tables
    - For ocon, sch, ins return capacity
    - Return user user_info
    """
    phone = request_data.get("phone")

    if not phone:
        return None, None, "شماره تلفن الزامی است."

    with session_scope() as session:
        user_info = get_admin_user_info_by_phone(session=session, phone=phone)

    if not user_info:
        return None, None, "کاربری با این شماره تلفن یافت نشد."

    token = get_tracking_code()
    return token, user_info, ""


def check_student_quiz_answer(request_data):
    """
    Check student quiz answer and student state.
    
    Requirements:
    - With quiz_attempt and quiz_question_answer tables check student quiz answer
    - Check student state (in stu table with access field for permission and limits)
    - Return object of student quiz answer and student state
    """
    phone = request_data.get("phone")

    if not phone:
        return None, None, "شماره تلفن الزامی است."

    with session_scope() as session:
        stu_res = get_student_quiz_answer_info_by_phone(session=session, phone=phone)

    if not stu_res:
        return None, None, "دانش‌آموزی با این شماره تلفن یافت نشد."

    user_id = stu_res["user_id"]
    access_data = stu_res["access"]
    student_state = {}
    for package_name in ["AG", "SCL"]:
        package_info = access_data.get(package_name, {})
        permission = 0
        limit = 0

        if isinstance(package_info, dict):
            permission = int(package_info.get("permission") or 0)
            limit = int(package_info.get("limit") or 0)
        elif isinstance(package_info, bool):
            permission = 1 if package_info else 0
        elif isinstance(package_info, (int, float, str)):
            try:
                permission = int(package_info) if str(package_info).strip() != "" else 0
            except ValueError:
                permission = 0

        student_state[package_name] = {
            "permission": permission,
            "limit": limit
        }

    result = {
        "student_id": user_id,
        "phone": phone,
        "first_name": stu_res["first_name"],
        "last_name": stu_res["last_name"],
        "quiz_answers": stu_res["quiz_attempts"],
        "student_state": student_state,
        "access": access_data
    }

    token = get_tracking_code()
    return token, result, ""
