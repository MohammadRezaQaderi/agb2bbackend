from helper.request_validation import validate_request_data_fields
import services.admin.admin_service as admin_service
from services.gateway_helpers import service_response


def _log_admin_response(admin_context, action_type, request_data, response):
    admin_service.log_admin_action(
        admin_context=admin_context,
        action_type=action_type,
        request_data=request_data,
        response=response,
    )
    return response


def admin_change_capacity(request_data, admin_context=None, action_type="ag_change_capacity"):
    method_type = "UPDATE"
    is_valid, error_response = validate_request_data_fields(
        request_data=request_data,
        required_fields=["phone", "kind", "count"],
        method_type=method_type,
    )
    if not is_valid:
        return _log_admin_response(admin_context, action_type, request_data, error_response)

    tracking_token, response_data, response_message = admin_service.change_capacity(request_data=request_data)
    response = service_response(method_type, tracking_token, response_data, response_message)
    return _log_admin_response(admin_context, action_type, request_data, response)


def admin_get_user_info(request_data, admin_context=None, action_type="ag_get_user_info"):
    method_type = "SELECT"
    is_valid, error_response = validate_request_data_fields(
        request_data=request_data,
        required_fields=["phone"],
        method_type=method_type,
    )
    if not is_valid:
        return _log_admin_response(admin_context, action_type, request_data, error_response)

    tracking_token, response_data, response_message = admin_service.get_user_info(request_data=request_data)
    response = service_response(method_type, tracking_token, response_data, response_message)
    return _log_admin_response(admin_context, action_type, request_data, response)


def admin_check_student_quiz_answer(request_data, admin_context=None, action_type="ag_check_student_quiz_answer"):
    method_type = "SELECT"
    is_valid, error_response = validate_request_data_fields(
        request_data=request_data,
        required_fields=["phone"],
        method_type=method_type,
    )
    if not is_valid:
        return _log_admin_response(admin_context, action_type, request_data, error_response)

    tracking_token, response_data, response_message = admin_service.check_student_quiz_answer(
        request_data=request_data
    )
    response = service_response(method_type, tracking_token, response_data, response_message)
    return _log_admin_response(admin_context, action_type, request_data, response)


def _nama_admin_action(handler, action_type):
    def run(request_data, admin_context=None, action_type=action_type):
        import services.nama_service as nama_service

        response = getattr(nama_service, handler)(request_data=request_data, admin_context=admin_context)
        return _log_admin_response(admin_context, action_type, request_data, response)

    return run


admin_nama_charge = _nama_admin_action("admin_charge", "ag_nama_charge")
admin_nama_get_balance = _nama_admin_action("admin_get_balance", "ag_nama_get_balance")
admin_nama_get_policy = _nama_admin_action("admin_get_policy", "ag_nama_get_policy")
admin_nama_set_policy = _nama_admin_action("admin_set_policy", "ag_nama_set_policy")
admin_nama_get_history = _nama_admin_action("admin_get_history", "ag_nama_get_capacity_history")
