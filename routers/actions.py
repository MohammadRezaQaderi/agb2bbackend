from fastapi import APIRouter, Request
from fastapi.responses import Response

import helper.api_metrics as api_metrics
import helper.service_errors as service_errors
from routers.action_helpers import (
    dispatch_authenticated_action,
    dispatch_redis_action,
    dispatch_single_action,
    run_endpoint,
)
import services.admin.admin_service as admin_service
import services.accounts_gateway as accounts_gateway
import services.admin.admin_gateway as admin_gateway
import services.auth.auth_gateway as auth_gateway
import services.management_gateway as management_gateway
import services.nama_service as nama_service
import services.other.other_gateway as other_gateway
import services.purchase_gateway as purchase_gateway
import services.quiz.quiz_gateway as quiz_gateway
import services.student.student_gateway as student_gateway
import helper.auth_context as auth_context
from helper.office.export_workbook import build_export_workbook

router = APIRouter()


@router.post("/ag_api/export")
@api_metrics.monitor_endpoint("ag_api/export")
async def export_api(request: Request):
    async def handler():
        payload = await request.json()
        request_data = payload.get("request_data") or {}
        state, message, user_info = await auth_context.authorizer(request_data=request_data)
        if not state:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=401, content=service_errors.not_auth_return(message=message))

        export_type = request_data.get("export_type")
        if export_type == "students":
            result = management_gateway.get_students(request_data, user_info)
            headers = [("نام کاربری", "phone"), ("نام", "first_name"), ("نام خانوادگی", "last_name"),
                       ("رمز عبور", "password"), ("مشاور", "con_name"), ("جنسیت", "sex"),
                       ("شهر", "city"), ("سال تولد", "birth_date"),
                       ("دوره تحصیلی", "education_level"), ("رشته تحصیلی", "education_field")]
            file_name = "students.xlsx"
        elif export_type == "consultants":
            result = management_gateway.get_consultants(request_data, user_info)
            headers = [("نام", "first_name"), ("نام خانوادگی", "last_name"), ("جنسیت", "sex"),
                       ("نام کاربری", "phone"), ("رمز عبور", "password")]
            file_name = "consultants.xlsx"
        elif export_type == "management":
            result = management_gateway.get_management_report(request_data, user_info)
            product_name = str(request_data.get("package_name") or "").upper()
            product_label = request_data.get("product_label") or product_name
            if product_name in {"AG", "SCL"}:
                headers = [("نام", "first_name"), ("نام خانوادگی", "last_name"),
                           ("مشاور", "con_name"), (product_label, "ag_state" if product_name == "AG" else "scl_state")]
            else:
                headers = None
            file_name = "management-report.xlsx"
        else:
            from fastapi.responses import JSONResponse
            return JSONResponse(status_code=400, content={"detail": "Invalid export_type"})

        tracking_code = result.get("tracking_code") if isinstance(result, dict) else None
        response_data = (result.get("response") or {}).get("data") if isinstance(result, dict) else None
        message = (result.get("response") or {}).get("message") if isinstance(result, dict) else None
        if not tracking_code:
            from fastapi.responses import JSONResponse
            status_code = result.get("status", 403) if isinstance(result, dict) else 500
            return JSONResponse(status_code=status_code, content=result if isinstance(result, dict) else {
                "detail": message or "Export unavailable"
            })
        rows = response_data or []
        if export_type == "students":
            rows = [{**row,
                     "education_level": {"first": "اول", "second": "دوم"}.get(row.get("education_level"), ""),
                     "education_field": {
                         "experimental": "تجربی", "mathematics": "ریاضی", "humanities": "انسانی",
                         "technical_vocational_work_knowledge": "فنی حرفه‌ای - کاردانش",
                         "technical_vocational": "فنی حرفه‌ای", "work_knowledge": "کاردانش",
                     }.get(row.get("education_field"), ""),
                     "sex": "مرد" if row.get("sex") == 0 else "زن",
                     "city": (row.get("city") or "").split(",")[0]} for row in rows]
        elif export_type == "consultants":
            rows = [{**row, "sex": "زن" if row.get("sex") == 1 else "مرد"} for row in rows]
        data = build_export_workbook(rows, headers=headers)
        return Response(data, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": f'attachment; filename="{file_name}"'})

    return await run_endpoint("ag_api/export", "export_api", "SELECT", handler)


STUDENT_SELECT_ACTIONS = {
    "ags_get_dashboard": student_gateway.student_get_dashboard,
    "ags_get_quiz_setting": quiz_gateway.student_get_quiz_setting,
    "ags_get_access_product": student_gateway.student_get_access_product,
    "ags_get_psy_catalog": student_gateway.student_get_psy_catalog,
    "ags_get_report_catalog": student_gateway.student_get_report_catalog,
    "ags_nama_get_entitlements": nama_service.student_get_entitlements,
    "ags_nama_get_history": nama_service.student_get_history,
    "ags_get_quiz_table_info": student_gateway.student_get_quiz_table_info,
    "ags_get_quiz_info": student_gateway.student_get_quiz_info,
}

STUDENT_INSERT_ACTIONS = {
    "ags_nama_start_attempt": nama_service.student_start_attempt,
    "ags_mark_notification_read": other_gateway.mark_notification_read,
}

STUDENT_UPDATE_ACTIONS = {
    "ags_change_user_info": student_gateway.student_change_user_info,
    "ags_change_password": student_gateway.student_change_password,
    "ags_change_quiz_answer": student_gateway.student_change_quiz_answer,
}

STUDENT_DELETE_ACTIONS = {
    "ags_sign_out": auth_gateway.sign_out,
    # Deprecated name of the same action. Student frontend builds up to 2026-12 send it, and
    # without it their logout leaves the token valid on the server. Remove once none is in use.
    "ags_remove_token": auth_gateway.sign_out,
}

MANAGEMENT_INSERT_ACTIONS = {
    "ag_add_payment_order": other_gateway.add_payment_order,
    "ag_create_purchase_order": purchase_gateway.create_purchase_order_action,
    "ag_start_purchase_payment": purchase_gateway.start_mellat_payment_action,
    "ag_resume_purchase_payment": purchase_gateway.resume_purchase_payment_action,
    "ag_add_consultant": accounts_gateway.add_consultant,
    "ag_add_student": accounts_gateway.add_student,
    "ag_mark_notification_read": other_gateway.mark_notification_read,
}

MANAGEMENT_SELECT_ACTIONS = {
    "ag_get_dashboard": management_gateway.get_dashboard,
    "ag_get_capacity": management_gateway.get_capacity,
    "ag_nama_get_balance": nama_service.get_balance,
    "ag_nama_get_dashboard": nama_service.get_dashboard,
    "ag_nama_get_capacity_history": nama_service.get_history,
    "ag_nama_get_student": nama_service.get_student,
    "ag_nama_get_student_history": nama_service.get_student_history,
    "ag_get_assessment_price_catalog": other_gateway.get_assessment_price_catalog,
    "ag_get_purchase_order": purchase_gateway.get_purchase_order_action,
    "ag_list_purchase_orders": purchase_gateway.list_purchase_orders_action,
    "ag_quote_assessment_price": other_gateway.quote_assessment_price,
    "ag_quote_purchase_cart": other_gateway.quote_purchase_cart_action,
    "ag_get_psy_catalog": management_gateway.get_psy_catalog,
    "ag_get_students_without_product_access": management_gateway.get_students_without_product_access,
    "ag_get_consultants": management_gateway.get_consultants,
    "ag_get_students": management_gateway.get_students,
    "ag_get_student_options": management_gateway.get_student_options,
    "ag_get_student_management": management_gateway.get_student_management,
    "ag_get_report": management_gateway.get_report,
    "ag_get_management_report": management_gateway.get_management_report,
    "ag_get_quiz_setting": quiz_gateway.get_quiz_setting,
    "ag_get_quiz_info": quiz_gateway.get_quiz_info,
    "ag_apply_discount": other_gateway.apply_discount,
    "ag_get_transactions": other_gateway.get_transactions,
    "ag_get_report_data": other_gateway.get_report_data,
    "ag_get_student_report_catalog": other_gateway.get_student_report_catalog,
}

MANAGEMENT_UPDATE_ACTIONS = {
    "ag_change_user_info": management_gateway.change_user_info,
    "ag_change_password": management_gateway.change_password,
    "ag_change_setting": management_gateway.change_setting,
    "ag_change_consultant": management_gateway.change_consultant,
    "ag_change_student": management_gateway.change_student,
    "ag_change_comment": management_gateway.change_comment,
    "ag_change_user_quiz_setting": management_gateway.change_user_quiz_setting,
    "ag_change_student_access": management_gateway.change_student_access,
    "ag_change_student_access_batch": management_gateway.change_student_access_batch,
    "ag_nama_allocate": nama_service.allocate,
    "ag_nama_set_student_permissions": nama_service.set_permissions,
    "ag_archive_student": management_gateway.archive_student,
    "ag_restore_student": management_gateway.restore_student,
}

MANAGEMENT_DELETE_ACTIONS = {
    "ag_sign_out": auth_gateway.sign_out,
    # Deprecated name of the same action, sent by management frontend builds up to 2026-12; see
    # ags_remove_token. One token per account: this ends the session of everyone sharing it.
    "ag_remove_token": auth_gateway.sign_out,
}

MANAGEMENT_INSERT_PRE_AUTH_ACTIONS = {
    "ag_sign_up": lambda request_data: dispatch_redis_action(auth_gateway.sign_up, request_data),
    "ag_send_otp": lambda request_data: dispatch_redis_action(auth_gateway.send_otp, request_data),
    "ag_add_comment": other_gateway.add_comment,
}

MANAGEMENT_SELECT_PRE_AUTH_ACTIONS = {
    "ag_check_otp": lambda request_data: dispatch_redis_action(auth_gateway.check_otp, request_data),
    "ag_get_comments": lambda _request_data: other_gateway.get_comments(),
}

ADMIN_ACTIONS = {
    "ag_change_capacity": admin_gateway.admin_change_capacity,
    "ag_nama_charge": admin_gateway.admin_nama_charge,
    "ag_nama_get_balance": admin_gateway.admin_nama_get_balance,
    "ag_nama_get_policy": admin_gateway.admin_nama_get_policy,
    "ag_nama_set_policy": admin_gateway.admin_nama_set_policy,
    "ag_nama_get_capacity_history": admin_gateway.admin_nama_get_history,
    "ag_get_user_info": admin_gateway.admin_get_user_info,
    "ag_check_student_quiz_answer": admin_gateway.admin_check_student_quiz_answer,
    # Admin panel (NAMA-07): session, read-only overviews and pricing validation.
    "ag_admin_me": admin_gateway.admin_me,
    "ag_admin_signout": admin_gateway.admin_signout,
    "ag_admin_dashboard": admin_gateway.admin_panel_dashboard,
    "ag_admin_list_accounts": admin_gateway.admin_panel_list_accounts,
    "ag_admin_get_account": admin_gateway.admin_panel_get_account,
    "ag_admin_list_transactions": admin_gateway.admin_panel_list_transactions,
    "ag_admin_list_audit": admin_gateway.admin_panel_list_audit,
    "ag_admin_get_pricing": admin_gateway.admin_panel_get_pricing,
    "ag_admin_validate_pricing": admin_gateway.admin_panel_validate_pricing,
    # NAMA-07.1: admin-managed pricing (session only; recorded in admin_logs).
    "ag_admin_save_pricing_draft": admin_gateway.admin_panel_save_pricing_draft,
    "ag_admin_activate_pricing": admin_gateway.admin_panel_activate_pricing,
}

# Actions a legacy static admin token may call (pre-NAMA-07 operator tools). Every other admin
# action, including all panel actions, needs a session from /ag_api/admin_signin.
ADMIN_STATIC_TOKEN_ACTIONS = frozenset(
    {
        "ag_change_capacity",
        "ag_get_user_info",
        "ag_check_student_quiz_answer",
        "ag_nama_charge",
        "ag_nama_get_balance",
        "ag_nama_get_policy",
        "ag_nama_set_policy",
        "ag_nama_get_capacity_history",
    }
)


@router.post("/ags_api/signin")
@api_metrics.monitor_endpoint("ags_api/signin")
async def student_signin_api(request: Request):
    return await run_endpoint(
        "ags_api/signin",
        "student_signin_api",
        "SIGNIN",
        lambda: dispatch_single_action(request, "SIGNIN", "ags_sign_in", auth_gateway.student_sign_in),
    )


@router.post("/ags_api/select_request")
@api_metrics.monitor_endpoint("ags_api/select_request")
async def student_select_api(request: Request):
    return await run_endpoint(
        "ags_api/select_request",
        "student_select_api",
        "SELECT",
        lambda: dispatch_authenticated_action(
            request,
            "SELECT",
            STUDENT_SELECT_ACTIONS,
        ),
    )


@router.post("/ags_api/update_request")
@api_metrics.monitor_endpoint("ags_api/update_request")
async def student_update_api(request: Request):
    return await run_endpoint(
        "ags_api/update_request",
        "student_update_api",
        "UPDATE",
        lambda: dispatch_authenticated_action(
            request,
            "UPDATE",
            STUDENT_UPDATE_ACTIONS,
        ),
    )


@router.post("/ags_api/insert_request")
@api_metrics.monitor_endpoint("ags_api/insert_request")
async def student_insert_api(request: Request):
    return await run_endpoint(
        "ags_api/insert_request",
        "student_insert_api",
        "INSERT",
        lambda: dispatch_authenticated_action(
            request,
            "INSERT",
            STUDENT_INSERT_ACTIONS,
        ),
    )


@router.post("/ags_api/delete_request")
@api_metrics.monitor_endpoint("ags_api/delete_request")
async def student_delete_api(request: Request):
    return await run_endpoint(
        "ags_api/delete_request",
        "student_delete_api",
        "DELETE",
        lambda: dispatch_authenticated_action(request, "DELETE", STUDENT_DELETE_ACTIONS),
    )


@router.post("/ag_api/signin")
@api_metrics.monitor_endpoint("ag_api/signin")
async def signin_api(request: Request):
    return await run_endpoint(
        "ag_api/signin",
        "signin_api",
        "SIGNIN",
        lambda: dispatch_single_action(request, "SIGNIN", "ag_sign_in", auth_gateway.sign_in),
    )


@router.post("/ag_api/insert_request")
@api_metrics.monitor_endpoint("ag_api/insert_request")
async def insert_api(request: Request):
    return await run_endpoint(
        "ag_api/insert_request",
        "insert_api",
        "INSERT",
        lambda: dispatch_authenticated_action(
            request,
            "INSERT",
            MANAGEMENT_INSERT_ACTIONS,
            pre_auth_actions=MANAGEMENT_INSERT_PRE_AUTH_ACTIONS,
        ),
    )


@router.post("/ag_api/select_request")
@api_metrics.monitor_endpoint("ag_api/select_request")
async def select_api(request: Request):
    return await run_endpoint(
        "ag_api/select_request",
        "select_api",
        "SELECT",
        lambda: dispatch_authenticated_action(
            request,
            "SELECT",
            MANAGEMENT_SELECT_ACTIONS,
            pre_auth_actions=MANAGEMENT_SELECT_PRE_AUTH_ACTIONS,
        ),
    )


@router.post("/ag_api/update_request")
@api_metrics.monitor_endpoint("ag_api/update_request")
async def update_api(request: Request):
    return await run_endpoint(
        "ag_api/update_request",
        "update_api",
        "UPDATE",
        lambda: dispatch_authenticated_action(
            request,
            "UPDATE",
            MANAGEMENT_UPDATE_ACTIONS,
        ),
    )


@router.post("/ag_api/delete_request")
@api_metrics.monitor_endpoint("ag_api/delete_request")
async def delete_api(request: Request):
    return await run_endpoint(
        "ag_api/delete_request",
        "delete_api",
        "DELETE",
        lambda: dispatch_authenticated_action(request, "DELETE", MANAGEMENT_DELETE_ACTIONS),
    )


@router.post("/ag_api/admin_signin")
@api_metrics.monitor_endpoint("ag_api/admin_signin")
async def admin_signin_api(request: Request):
    async def handler():
        from services.admin import admin_auth

        data = await request.json()
        client = request.client.host if request.client else None
        return admin_auth.sign_in(data.get("request_data") if isinstance(data, dict) else None, client=client)

    return await run_endpoint("ag_api/admin_signin", "admin_signin_api", "AUTH", handler)


@router.post("/ag_api/admin_request")
@api_metrics.monitor_endpoint("ag_api/admin_request")
async def admin_api(request: Request):
    return await run_endpoint(
        "ag_api/admin_request",
        "admin_api",
        "ADMIN",
        lambda: _dispatch_admin_action(request),
    )


async def _dispatch_admin_action(request: Request):
    method_type = "ADMIN"
    data = await request.json()

    token = data.get("token")
    admin_context = admin_service.authenticate_admin_token(token=token)
    if admin_context is None:
        return service_errors.not_auth_return(message="شما به این سرویس دسترسی ندارید.", method_type=method_type)

    action = data.get("action_type")
    if not action:
        return service_errors.not_method_access_return()

    request_data = data.get("request_data")
    if request_data is None:
        return service_errors.not_data_return(method_type=method_type)

    handler = ADMIN_ACTIONS.get(action)
    if handler is None:
        return service_errors.not_method_access_return()
    if admin_context.get("auth") != "session" and action not in ADMIN_STATIC_TOKEN_ACTIONS:
        return service_errors.not_auth_return(message="شما به این سرویس دسترسی ندارید.", method_type=method_type)

    try:
        return handler(request_data=request_data, admin_context=admin_context, action_type=action)
    except Exception as exc:
        # run_endpoint logs the error and answers; the log keeps who did what (never the token).
        service_errors.attach_error_context(
            exc,
            action_type=action,
            admin_id=admin_context.get("id"),
            admin_name=admin_context.get("admin_name"),
            admin_auth=admin_context.get("auth"),
        )
        raise
