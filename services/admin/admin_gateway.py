from helper.request_validation import validate_request_data_fields
import services.admin.admin_service as admin_service
from services.gateway_helpers import service_response


def _audited(admin_context, action_type, request_data, work):
    """Run ``work(audit)`` and leave exactly one ``admin_logs`` row with its outcome.

    An unexpected error is recorded as a failure and raised again: the endpoint stores it in
    ``api_logs`` and answers with the generic error."""
    audit = admin_service.AdminAudit(admin_context, action_type, request_data)
    try:
        response = work(audit)
    except Exception as exc:
        audit.fail(exc)
        raise
    return audit.finish(response)


def _legacy_action(method_type, required_fields, service):
    """The pre-NAMA-07 operator actions: validate, call the service, wrap its result."""

    def work(request_data, audit):
        is_valid, error_response = validate_request_data_fields(
            request_data=request_data,
            required_fields=required_fields,
            method_type=method_type,
        )
        if not is_valid:
            return error_response
        tracking_token, response_data, response_message = service(request_data, audit)
        return service_response(method_type, tracking_token, response_data, response_message)

    return work


_change_capacity = _legacy_action(
    "UPDATE",
    ["phone", "kind", "count"],
    lambda request_data, audit: admin_service.change_capacity(request_data=request_data, audit=audit),
)
_get_user_info = _legacy_action(
    "SELECT", ["phone"], lambda request_data, _audit: admin_service.get_user_info(request_data=request_data)
)
_check_student_quiz_answer = _legacy_action(
    "SELECT", ["phone"], lambda request_data, _audit: admin_service.check_student_quiz_answer(request_data=request_data)
)


def admin_change_capacity(request_data, admin_context=None, action_type="ag_change_capacity"):
    return _audited(admin_context, action_type, request_data, lambda audit: _change_capacity(request_data, audit))


def admin_get_user_info(request_data, admin_context=None, action_type="ag_get_user_info"):
    return _audited(admin_context, action_type, request_data, lambda audit: _get_user_info(request_data, audit))


def admin_check_student_quiz_answer(request_data, admin_context=None, action_type="ag_check_student_quiz_answer"):
    return _audited(
        admin_context, action_type, request_data, lambda audit: _check_student_quiz_answer(request_data, audit)
    )


def _nama_admin_action(handler, action_type, changes=False):
    def run(request_data, admin_context=None, action_type=action_type):
        import services.nama_service as nama_service

        def work(audit):
            extra = {"audit": audit} if changes else {}
            return getattr(nama_service, handler)(request_data=request_data, admin_context=admin_context, **extra)

        return _audited(admin_context, action_type, request_data, work)

    return run


admin_nama_charge = _nama_admin_action("admin_charge", "ag_nama_charge", changes=True)
admin_nama_get_balance = _nama_admin_action("admin_get_balance", "ag_nama_get_balance")
admin_nama_get_policy = _nama_admin_action("admin_get_policy", "ag_nama_get_policy")
admin_nama_set_policy = _nama_admin_action("admin_set_policy", "ag_nama_set_policy", changes=True)
admin_nama_get_history = _nama_admin_action("admin_get_history", "ag_nama_get_capacity_history")


# --------------------------------------------------------------------------- admin panel (NAMA-07)


def _panel_read(handler_name):
    """Read-only panel actions; not written to admin_logs (they change nothing)."""

    def run(request_data, admin_context=None, action_type=None):
        from services.admin import admin_panel

        return getattr(admin_panel, handler_name)(request_data=request_data, admin_context=admin_context)

    return run


admin_panel_dashboard = _panel_read("dashboard")
admin_panel_list_accounts = _panel_read("list_accounts")
admin_panel_get_account = _panel_read("get_account")
admin_panel_list_transactions = _panel_read("list_transactions")
admin_panel_list_audit = _panel_read("list_audit")
admin_panel_get_pricing = _panel_read("get_pricing")
admin_panel_validate_pricing = _panel_read("validate_pricing")


def _panel_write(handler_name):
    """Panel mutations: recorded in admin_logs with the acting admin (session only)."""

    def run(request_data, admin_context=None, action_type=None):
        from services.admin import admin_panel

        return _audited(
            admin_context,
            action_type,
            request_data,
            lambda audit: getattr(admin_panel, handler_name)(
                request_data=request_data, admin_context=admin_context, audit=audit
            ),
        )

    return run


admin_panel_save_pricing_draft = _panel_write("save_pricing_draft")
admin_panel_activate_pricing = _panel_write("activate_pricing")


def admin_signout(request_data, admin_context=None, action_type="ag_admin_signout"):
    from services.admin import admin_auth

    return admin_auth.sign_out(request_data, admin_context=admin_context, action_type=action_type)


def admin_me(request_data, admin_context=None, action_type="ag_admin_me"):
    from services.admin import admin_auth

    return admin_auth.me(request_data, admin_context=admin_context, action_type=action_type)
