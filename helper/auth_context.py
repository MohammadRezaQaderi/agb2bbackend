from typing import Any, Mapping

from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.queries.auth import get_user_identity_by_token


async def authorizer(request_data: Mapping[str, Any]):
    """Return (accepted, message, user). A refusal means the session was looked up and not accepted.

    A failure to look it up (for example, the database is down) is raised, not reported as a
    refusal: the endpoint logs it and answers with its generic error. Clients drop the session on
    a refusal, and a sign-out must not read "could not check" as "the token is gone".
    """
    token = request_data.get("token")
    if not token:
        return False, "اطلاعات دریافتی شما دچار مشکل شده لطفا یکبار خروج کرده و سپس ورود شوید.", None

    with session_scope() as session:
        res = get_user_identity_by_token(session=session, token=token)

    if res is None:
        return False, "نشست شما به پایان رسیده  لطفا یکبار خروج کرده و سپس ورود شوید.", None

    request_user_id = request_data.get("user_id")
    if request_user_id is None or str(request_user_id) != str(res["user_id"]):
        return False, "اطلاعات دریافتی شما دچار مشکل شده لطفا یکبار خروج کرده و سپس ورود شوید.", None

    return True, "", {"user_id": res["user_id"], "phone": res["phone"], "role": res["role"]}
