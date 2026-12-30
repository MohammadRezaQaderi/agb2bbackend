import os
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

import config
import helper.auth_context as auth_context
import helper.file_helper as file_helper
from helper.ag_report_plan import REPORT2_OTHER
from helper.api_responses import api_error
from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.queries.report_downloads import get_report_download_status, get_student_user_id_by_phone
from helper.quiz.quiz_data_extractor import get_package_quiz_counts
from helper.report_catalog import REPORT_STATUS_MESSAGES
from helper.report_output import open_report_file, phone_directory
from helper.service_errors import exception_error_logging
from services.other.other_gateway import check_student_access

router = APIRouter()

# Private documents: never stored by browsers or shared caches.
PRIVATE_HEADERS = {
    "Cache-Control": "no-store, private, max-age=0",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
}
_ATTEMPT_STATUS = {"pending": "queued", "queued": "queued", "generating": "generating"}
PHONE_PATTERN = re.compile(r"[0-9]{1,20}")  # digits only: no separators, dots or traversal
MANAGEMENT_ROLES = {"ins", "sch", "con", "ocon"}


def _pdf_response(handle, filename: str) -> StreamingResponse:
    size = os.fstat(handle.fileno()).st_size

    def chunks():
        with handle:
            while chunk := handle.read(64 * 1024):
                yield chunk

    return StreamingResponse(
        chunks(),
        media_type="application/pdf",
        headers={
            **PRIVATE_HEADERS,
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(size),
        },
    )


def _report_error(status_code: int, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=api_error(status_code, "GET", message),
        headers=PRIVATE_HEADERS,
    )


async def _credentials(request: Request) -> dict:
    """token and user_id from the JSON body, as every other API call sends them; never from the URL."""
    try:
        body = await request.json()
    except Exception:
        return {}
    if not isinstance(body, dict):
        return {}
    data = body.get("request_data") if isinstance(body.get("request_data"), dict) else body
    return {"token": data.get("token"), "user_id": data.get("user_id"), "attempt_no": data.get("attempt_no")}


def _may_download(user_info: dict, phone: str, student_api: bool) -> bool:
    """Object-level check from the authenticated identity; the URL phone is only the thing asked for."""
    if student_api:
        return user_info.get("role") == "stu" and str(user_info.get("phone") or "") == phone
    if user_info.get("role") not in MANAGEMENT_ROLES:
        return False
    with session_scope() as session:
        student_user_id = get_student_user_id_by_phone(session=session, phone=phone)
    # The same owner / consultant relation the report catalog enforces.
    return student_user_id is not None and check_student_access(student_user_id=student_user_id, user_info=user_info)


async def _get_report_pdf(
    request: Request,
    phone: str,
    kind: str,
    expected_kind: str,
    expected_quiz_count: int,
    report_filename: str,
    log_endpoint: str,
    log_func_name: str,
    attempt_aware: bool = False,
):
    try:
        credentials = await _credentials(request)
        authenticated, _, user_info = await auth_context.authorizer(
            request_data={"token": credentials.get("token"), "user_id": credentials.get("user_id")}
        )
        if not authenticated:
            return _report_error(401, "نشست شما به پایان رسیده لطفا یکبار خروج کرده و سپس ورود شوید.")
        student_api = request.url.path.startswith("/ags_api/")
        # Same answer for an unknown phone and someone else's student, before any status or file is looked at.
        if not PHONE_PATTERN.fullmatch(phone) or not _may_download(user_info, phone, student_api):
            return _report_error(403, "شما دسترسی لازم برای دریافت این کارنامه را ندارید.")

        kind = kind.upper()
        if kind != expected_kind:
            return _report_error(321, "درخواست برای دریافت کارنامه نامعتبر است.")

        with session_scope() as session:
            report_status = get_report_download_status(
                session=session,
                phone=phone,
                kind=kind,
                expected_quiz_count=expected_quiz_count,
                require_report_permission=student_api,
            )

        status = report_status["status"]
        storage_kind = kind
        job_failed = bool(report_status.get("job_failed"))
        if attempt_aware and config.NAMA_ENABLED and status not in ("student_not_found", "access_denied"):
            # The attempt is resolved on the server from the authorised student; the client's
            # number only selects among that student's own completed attempts.
            from helper import nama, nama_attempts

            try:
                with session_scope() as session:
                    attempt = nama_attempts.download_attempt(
                        session, report_status["user_id"], kind, credentials.get("attempt_no")
                    )
                    if attempt is not None:
                        storage_kind = attempt.storage_kind
                        status = _ATTEMPT_STATUS.get(attempt.report_status, "ready")
                        job_failed = attempt.report_status == "failed"
            except nama.NamaError:
                return _report_error(404, "نوبت آزمون موردنظر یافت نشد.")
        if status == "student_not_found":
            return _report_error(404, "دانش‌آموزی با این شماره تلفن یافت نشد.")
        if status == "access_denied":
            return _report_error(403, "دانش‌آموز دسترسی لازم برای دریافت این کارنامه را ندارد.")
        if status == "quiz_incomplete":
            return _report_error(321, "در حال حاضر آزمون‌های دانش‌آموز به پایان نرسیده است.")
        if status == "generating":
            return _report_error(323, "کارنامه در حال تولید است.")
        if status == "queued":
            return _report_error(324, "کارنامه در صف تولید است.")

        try:
            folder_check = phone_directory(phone)
        except file_helper.FileValidationError:
            return _report_error(404, "File not found")

        # The published set of this report kind, or the historical flat copy, opened
        # outside any publication so the bytes always belong to one complete set.
        opened = open_report_file(phone, storage_kind, report_filename)
        if opened is not None:
            return _pdf_response(opened[0], report_filename)
        if job_failed:
            return _report_error(325, REPORT_STATUS_MESSAGES["failed"])
        if os.path.isdir(folder_check):
            return _report_error(322, "کارنامه‌ها درحال آماده سازی می‌باشد.")
        return _report_error(404, "File not found")
    except Exception as e:
        await exception_error_logging(log_endpoint, log_func_name, str(e), "GET")
        return _report_error(404, "File not found")


_ZIP_REFUSALS = {"access_denied": 403, "quiz_incomplete": 321, "preparing": 322, "generating": 323, "queued": 324, "failed": 325}


@router.post("/ag_api/get_reports_zip/{phone}/{product}")
async def get_reports_zip(request: Request, phone: str, product: str):
    """Every available report of one student's قطب‌نما, خودنما or one راه‌نما package. Managers only."""
    from starlette.concurrency import run_in_threadpool

    from services.report_archive_service import build_archive

    try:
        credentials = await _credentials(request)
        authenticated, _, user_info = await auth_context.authorizer(
            request_data={"token": credentials.get("token"), "user_id": credentials.get("user_id")}
        )
        if not authenticated:
            return _report_error(401, "نشست شما به پایان رسیده لطفا یکبار خروج کرده و سپس ورود شوید.")
        if not PHONE_PATTERN.fullmatch(phone) or not _may_download(user_info, phone, student_api=False):
            return _report_error(403, "شما دسترسی لازم برای دریافت این کارنامه را ندارید.")
        result = await run_in_threadpool(build_archive, phone, product, credentials.get("attempt_no"))
        if result.content is None:
            return _report_error(_ZIP_REFUSALS.get(result.reason, 404), result.message)
        return Response(
            content=result.content,
            media_type="application/zip",
            headers={**PRIVATE_HEADERS, "Content-Disposition": 'attachment; filename="reports.zip"'},
        )
    except Exception as e:
        await exception_error_logging("ag_api/get_reports_zip", "get_reports_zip", str(e), "GET")
        return _report_error(404, "File not found")


@router.post("/ags_api/get_ag_first_pdf/{phone}/{kind}")
@router.post("/ag_api/get_ag_first_pdf/{phone}/{kind}")
async def get_ag_first_pdf(request: Request, phone: str, kind: str):
    return await _get_report_pdf(
        request,
        phone,
        kind,
        "AG",
        get_package_quiz_counts(["AG"])["AG"],
        "Report1.pdf",
        "ag_api/get_report1",
        "get_report1",
    )


@router.post("/ags_api/get_ag_second_pdf/{phone}/{kind}")
@router.post("/ag_api/get_ag_second_pdf/{phone}/{kind}")
async def get_ag_second_pdf(request: Request, phone: str, kind: str):
    return await _get_report_pdf(
        request,
        phone,
        kind,
        "AG",
        get_package_quiz_counts(["AG"])["AG"],
        "Report2.pdf",
        "ag_api/get_report2",
        "get_report2",
    )


@router.post("/ags_api/get_ag_third_pdf/{phone}/{kind}")
@router.post("/ag_api/get_ag_third_pdf/{phone}/{kind}")
async def get_ag_third_pdf(request: Request, phone: str, kind: str):
    """Comprehensive guidance report; generated for second-cycle students only."""
    return await _get_report_pdf(
        request,
        phone,
        kind,
        "AG",
        get_package_quiz_counts(["AG"])["AG"],
        REPORT2_OTHER,
        "ag_api/get_report2_other",
        "get_report2_other",
    )


@router.post("/ags_api/get_scl_first_pdf/{phone}/{kind}")
@router.post("/ag_api/get_scl_first_pdf/{phone}/{kind}")
async def get_scl_first_pdf(request: Request, phone: str, kind: str):
    return await _get_report_pdf(
        request,
        phone,
        kind,
        "SCL",
        get_package_quiz_counts(["SCL"])["SCL"],
        "Report3.pdf",
        "ag_api/get_report3",
        "get_report3",
    )


@router.post("/ags_api/get_scl_second_pdf/{phone}/{kind}")
@router.post("/ag_api/get_scl_second_pdf/{phone}/{kind}")
async def get_scl_second_pdf(request: Request, phone: str, kind: str):
    return await _get_report_pdf(
        request,
        phone,
        kind,
        "SCL",
        get_package_quiz_counts(["SCL"])["SCL"],
        "Report4.pdf",
        "ag_api/get_report4",
        "get_report4",
    )


@router.post("/ags_api/get_scl_third_pdf/{phone}/{kind}")
@router.post("/ag_api/get_scl_third_pdf/{phone}/{kind}")
async def get_scl_third_pdf(request: Request, phone: str, kind: str):
    return await _get_report_pdf(
        request,
        phone,
        kind,
        "SCL",
        get_package_quiz_counts(["SCL"])["SCL"],
        "Report5.pdf",
        "ag_api/get_report4",
        "get_report4",
    )


@router.post("/ags_api/get_scl_fourth_pdf/{phone}/{kind}")
@router.post("/ag_api/get_scl_fourth_pdf/{phone}/{kind}")
async def get_scl_fourth_pdf(request: Request, phone: str, kind: str):
    return await _get_report_pdf(
        request,
        phone,
        kind,
        "SCL",
        get_package_quiz_counts(["SCL"])["SCL"],
        "Report6.pdf",
        "ag_api/get_report4",
        "get_report4",
    )


@router.post("/ags_api/get_psy_pdf/{phone}/{kind}/{report}")
@router.post("/ag_api/get_psy_pdf/{phone}/{kind}/{report}")
async def get_psy_pdf(request: Request, phone: str, kind: str, report: str):
    from helper.psy_reports import REPORT_FILES
    from quiz_packages.psy.provider import load_packages

    from helper.report_catalog import PSY_REPORT_KINDS

    kind = kind.upper()
    report_filename = REPORT_FILES.get(kind, {}).get(report.lower())
    package = load_packages().PACKAGES.get(kind)
    # Advisor-only kinds are not offered to students by the catalog or attempt history; the
    # student route refuses them the same way as an unknown report (after authentication).
    advisor_only = PSY_REPORT_KINDS.get(report.lower(), {}).get("advisor", True)
    if request.url.path.startswith("/ags_api/") and advisor_only:
        report_filename = None
    if report_filename is None or package is None:
        # Unknown package or report: authentication still runs first, then this is refused as invalid.
        report_filename, expected_kind, quiz_count = "", None, 0
    else:
        expected_kind, quiz_count = kind, len(package["quizzes"])
    return await _get_report_pdf(
        request,
        phone,
        kind,
        expected_kind,
        quiz_count,
        report_filename,
        "ag_api/get_psy_pdf",
        "get_psy_pdf",
        attempt_aware=True,
    )
