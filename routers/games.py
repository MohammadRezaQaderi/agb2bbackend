"""The five endpoints of the student games. They answer "not available" until AG_GAMES_ENABLED=1."""

import inspect

from fastapi import APIRouter, Request

import helper.api_metrics as api_metrics
import helper.service_errors as service_errors
from games import actions, settings
from routers.action_helpers import dispatch_authenticated_action, run_endpoint

router = APIRouter()


def _endpoint(path: str, method_type: str, action_map: dict) -> None:
    @router.post(f"/{path}")
    @api_metrics.monitor_endpoint(path)
    async def endpoint(request: Request):
        async def handle():
            if not settings.ENABLED:
                return service_errors.not_method_access_return()
            # The shared dispatcher returns whatever the handler returned; the games' are coroutines.
            answer = await dispatch_authenticated_action(request, method_type, action_map)
            return await answer if inspect.isawaitable(answer) else answer

        return await run_endpoint(
            endpoint=path, func_name=path.replace("/", "_"), method_type=method_type, handler=handle
        )


_endpoint("ags_api/games/select_request", "SELECT", actions.STUDENT_SELECT)
_endpoint("ags_api/games/insert_request", "INSERT", actions.STUDENT_INSERT)
_endpoint("ags_api/games/update_request", "UPDATE", actions.STUDENT_UPDATE)
_endpoint("ag_api/games/select_request", "SELECT", actions.STAFF_SELECT)
_endpoint("ag_api/games/update_request", "UPDATE", actions.STAFF_UPDATE)
