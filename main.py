from fastapi import FastAPI

import helper.api_metrics as api_metrics
from helper import mellat_test_mode
from routers.actions import router as actions_router
from routers.files import router as files_router
from routers.games import router as games_router
from routers.health import router as health_router
from routers.reports import router as reports_router
from routers.payments import router as payments_router
from routers.static_data import router as static_data_router
from routers.student_imports import router as student_imports_router
from routers.uploads import router as uploads_router

app = FastAPI()


@app.on_event("startup")
def _nama_readiness_gate() -> None:
    # With AG_NAMA_ENABLED=1 the API refuses to start on a database whose legacy
    # conversion is not verified (docs/nama/NAMA-04-migration.md, cutover gate).
    from helper import nama_attempts
    from helper.db.sqlalchemy import session as db_session

    nama_attempts.require_ready(db_session.get_engine)


@app.on_event("startup")
def _mellat_test_mode_status() -> None:
    mellat_test_mode.log_status()


app.middleware("http")(api_metrics.prometheus_http_middleware)
app.include_router(actions_router)
app.include_router(files_router)
app.include_router(games_router)
app.include_router(health_router)
app.include_router(reports_router)
app.include_router(payments_router)
app.include_router(static_data_router)
app.include_router(student_imports_router)
app.include_router(uploads_router)
