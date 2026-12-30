"""action_type -> handler, in the response format of the rest of Hedayat."""

from __future__ import annotations

import time
from functools import partial

from sqlalchemy.exc import DBAPIError
from starlette.concurrency import run_in_threadpool

from games import access, analytics, consultant, safety, service, settings
from helper import service_errors
from helper.api_responses import ACCESS_DENIED_MESSAGE, api_success, business_error

PREPARING = {"state": "preparing"}


def tables_missing(error: Exception) -> bool:
    text = str(getattr(error, "orig", error))
    return "42S02" in text or "Invalid object name" in text or "no such table: game_" in text


class _Limiter:
    """Per-minute limit in Redis. When Redis is away the games simply go on."""

    def __init__(self):
        self._client = None
        self._retry_at = 0.0

    def _connect(self):
        if self._client is None:
            import redis
            from redis.backoff import NoBackoff
            from redis.retry import Retry

            from config import REDIS_DB, REDIS_HOST, REDIS_PASSWORD, REDIS_PORT

            self._client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, db=REDIS_DB, password=REDIS_PASSWORD or None,
                                       socket_connect_timeout=0.3, socket_timeout=0.3,
                                       retry=Retry(NoBackoff(), 0))  # the library alone would hold a student for seconds
        return self._client

    def allows(self, name: str, user_id: int, limit: int) -> bool:
        if time.monotonic() < self._retry_at:
            return True
        key = f"games:rate:{name}:{user_id}:{int(time.time() // 60)}"
        try:
            pipe = self._connect().pipeline()
            pipe.incr(key)
            pipe.expire(key, 90)
            return pipe.execute()[0] <= limit
        except Exception:
            self._retry_at = time.monotonic() + 30
            return True


limiter = _Limiter()
STUDENTS = frozenset({"stu"})


def _run(method_type: str, action: str, work, user_id: int) -> dict:
    try:
        return api_success(method_type, f"games-{user_id}-{int(time.time() * 1000)}", work())
    except service.GameError as error:
        # The text goes in "error" as everywhere else; the code lets the game pick the right screen.
        return {**business_error(method_type, error.message), "code": error.code, "details": error.data}
    except DBAPIError as error:
        if tables_missing(error):
            return api_success(method_type, "games-preparing", dict(PREPARING))
        service_errors.attach_error_context(error, action_type=action, user_id=user_id)
        raise
    except Exception as error:
        # run_endpoint stores it, sanitized, in api_logs and answers with the generic 500. A KeyError
        # would be reported there as a field missing from the request, which is not what happened.
        failure = RuntimeError("Unexpected error in the games") if isinstance(error, KeyError) else error
        service_errors.attach_error_context(failure, action_type=action, user_id=user_id)
        raise failure from (error if failure is not error else error.__cause__)


def _action(method_type: str, roles, call, limit: tuple[str, int] | None = None, unlimited=None):
    """Handlers run in a worker thread, so a slow query never blocks the other endpoints."""

    def handler(request_data, user_info):
        async def run():
            if user_info.get("role") not in roles:
                return business_error(method_type, ACCESS_DENIED_MESSAGE)
            user_id = int(user_info["user_id"])  # always from the token, never from the body

            def work():
                data = request_data if isinstance(request_data, dict) else {}
                if roles == STUDENTS:
                    service.require_active(user_id)
                if limit and not (unlimited and unlimited(data)) and not limiter.allows(limit[0], user_id, limit[1]):
                    raise service.GameError("کمی آهسته‌تر! چند ثانیه دیگر ادامه بده.", "rate")
                return call(user_info, data)

            return await run_in_threadpool(partial(_run, method_type, handler.action, work, user_id))

        return run()

    handler.action = ""
    return handler


def _student(method_type, call, limit=None, unlimited=None):
    return _action(method_type, STUDENTS, lambda user, data: call(int(user["user_id"]), data), limit, unlimited)


def _staff(method_type, call):
    return _action(method_type, access.STAFF, call)


def _counselor(method_type, call):
    """The student is told "your counselor" at each of these places; an institute or school is not that person."""
    return _action(method_type, access.COUNSELORS, call)


@service.transactional
def _events(session, user_id, data):
    return {"saved": analytics.store_events(session, user_id, data.get("events"))}


ROUND_LIMIT = ("start", settings.ROUND_STARTS_PER_MINUTE)

STUDENT_SELECT = {
    "game_hub": _student("SELECT", lambda uid, data: service.hub(uid)),
    "game_home": _student("SELECT", lambda uid, data: service.home(uid, data.get("game_id"))),
    "game_me": _student("SELECT", lambda uid, data: service.me(uid)),
    "game_shop": _student("SELECT", lambda uid, data: service.shop(uid)),
    "game_notes": _student("SELECT", service.notes),
}
STUDENT_INSERT = {
    "game_round_start": _student("INSERT", service.round_start, ROUND_LIMIT),
    # A worrying note is answered with the help card even when the student writes quickly.
    "game_note_save": _student("INSERT", service.note_save, ("note", settings.NOTES_PER_MINUTE),
                               lambda data: safety.text_needs_help(data.get("body"))),
    "game_challenge_create": _student("INSERT", service.challenge_create),
    "game_approval_request": _student("INSERT", service.approval_request),
    "game_event_batch": _student("INSERT", _events, ("event", settings.EVENT_BATCHES_PER_MINUTE)),
}
STUDENT_UPDATE = {
    "game_round_checkpoint": _student("UPDATE", service.round_checkpoint),
    "game_round_finish": _student("UPDATE", service.round_finish),
    "game_sync": _student("UPDATE", service.sync),
    "game_profile_update": _student("UPDATE", service.profile_update),
    "game_shop_buy": _student("UPDATE", service.shop_buy),
    "game_challenge_join": _student("UPDATE", service.challenge_join),
    "game_note_update": _student("UPDATE", service.note_update),
}
STAFF_SELECT = {
    "game_student_summary": _staff("SELECT", consultant.student_summary),
    "game_student_detail": _staff("SELECT", consultant.student_detail),
    "game_approval_list": _counselor("SELECT", consultant.approval_list),
    "game_group_report": _staff("SELECT", consultant.group_report),
}
STAFF_UPDATE = {
    "game_approval_set": _counselor("UPDATE", consultant.approval_set),
    "game_assign_set": _counselor("UPDATE", consultant.assign_set),
    "game_access_set": _counselor("UPDATE", consultant.access_set),
}

for _actions in (STUDENT_SELECT, STUDENT_INSERT, STUDENT_UPDATE, STAFF_SELECT, STAFF_UPDATE):
    for _name, _handler in _actions.items():
        _handler.action = _name  # the name an error is logged under
