import config
import services.nama_service as nama_service
from helper.account_passwords import update_user_and_role_password
from helper.constants import PACKAGES_DATA
from helper.db.sqlalchemy.filters import PACKAGE_ACCESS_STATES, PACKAGE_PROGRESS_STATES
from helper.request_validation import validate_request_data_fields
from helper.psy_catalog import build_psy_catalog
from helper.service_errors import not_method_access_return
from helper.student_access import update_student_accesses_and_capacity
from helper.validators import password_format_check
import services.consultant.consultant_service as consultant_service
import services.institute.institute_service as institute_service
import services.owner_consultant.owner_consultant_service as owner_consultant_service
import services.school.school_service as school_service
import services.student_management_service as student_management_service
from services.gateway_helpers import ACCESS_DENIED_MESSAGE, error_response, role_handler, service_response


def change_user_info(request_data, user_info):
    method_type = "UPDATE"
    result = role_handler(user_info, {
        "ins": lambda: institute_service.change_user_info(request_data=request_data, user_info=user_info),
        "sch": lambda: school_service.change_user_info(request_data=request_data, user_info=user_info),
        "con": lambda: consultant_service.change_user_info(request_data=request_data, user_info=user_info),
        "ocon": lambda: owner_consultant_service.change_user_info(request_data=request_data, user_info=user_info),
    })
    if result is None:
        return not_method_access_return()

    tracking_token, response_data, response_message = result
    return service_response(method_type, tracking_token, response_data, response_message)


def change_password(request_data, user_info):
    method_type = "UPDATE"
    is_valid, validation_error = validate_request_data_fields(
        request_data=request_data,
        required_fields=["password", "re_password"],
        method_type=method_type,
    )
    if not is_valid:
        return validation_error

    password = request_data["password"]
    re_password = request_data["re_password"]
    val, message = password_format_check(password=password)
    if password != re_password:
        return error_response(method_type, "رمز عبور و تکرار رمز عبور باهم تطابق ندارد.")
    if not val:
        return error_response(method_type, message)

    role_table_map = {
        "ins": "ins",
        "sch": "sch",
        "ocon": "ocon",
        "con": "con",
    }
    role_table = role_table_map.get(user_info.get("role"))
    if not role_table:
        return not_method_access_return()

    tracking_token = update_user_and_role_password(
        request_data=request_data,
        user_info=user_info,
        role_table=role_table,
    )
    return service_response(method_type, tracking_token, None, "رمز عبور شما با موفقیت تغییر کرد.")


def change_setting(request_data, user_info):
    method_type = "UPDATE"
    if user_info["role"] == "con":
        return error_response(method_type, ACCESS_DENIED_MESSAGE)

    package_name = str(
        request_data.get("package_name")
        or request_data.get("quiz_kind")
        or request_data.get("kind")
        or "AG"
    ).strip().upper()
    if package_name not in PACKAGES_DATA:
        return error_response(method_type, "A valid package_name is required.")
    request_data = {**request_data, "package_name": package_name}

    result = role_handler(user_info, {
        "ins": lambda: institute_service.change_setting(request_data=request_data, user_info=user_info),
        "sch": lambda: school_service.change_setting(request_data=request_data, user_info=user_info),
        "ocon": lambda: owner_consultant_service.change_setting(request_data=request_data, user_info=user_info),
    })
    if result is None:
        return not_method_access_return()

    tracking_token, response_data, response_message = result
    return service_response(method_type, tracking_token, response_data, response_message)


def change_student_access(request_data, user_info):
    method_type = "UPDATE"
    is_valid, validation_error = validate_request_data_fields(
        request_data=request_data,
        required_fields=["stu_id", "limit", "permission", "kind"],
        method_type=method_type,
    )
    if not is_valid:
        return validation_error
    if config.NAMA_ENABLED:
        return nama_service.set_permissions_legacy_shape(request_data, user_info)
    if user_info["role"] == "con":
        return error_response(method_type, ACCESS_DENIED_MESSAGE)

    result = role_handler(user_info, {
        "ins": lambda: institute_service.change_student_access(request_data=request_data, user_info=user_info),
        "sch": lambda: school_service.change_student_access(request_data=request_data, user_info=user_info),
        "ocon": lambda: owner_consultant_service.change_student_access(request_data=request_data, user_info=user_info),
    })
    if result is None:
        return not_method_access_return()

    tracking_token, response_data, response_message = result
    return service_response(method_type, tracking_token, response_data, response_message)


def change_student_access_batch(request_data, user_info):
    method_type = "UPDATE"
    if config.NAMA_ENABLED:
        return nama_service.set_permissions_legacy_batch(request_data, user_info)
    if user_info["role"] == "con":
        return error_response(method_type, ACCESS_DENIED_MESSAGE)

    role_config = {
        "ins": ("ins", "owner_user_id", "ag_api/ins"),
        "sch": ("sch", "owner_user_id", "ag_api/sch"),
        "ocon": ("ocon", "consultant_user_id", "ag_api/ocon"),
    }
    relation = role_config.get(user_info.get("role"))
    if relation is None:
        return not_method_access_return()

    role_type, id_field, end_point = relation
    tracking_token, response_data, response_message = update_student_accesses_and_capacity(
        request_data=request_data,
        user_info=user_info,
        role_type=role_type,
        id_field=id_field,
        end_point=end_point,
    )
    return service_response(method_type, tracking_token, response_data, response_message)


def change_user_quiz_setting(request_data, user_info):
    return change_setting(request_data=request_data, user_info=user_info)


def get_dashboard(request_data, user_info):
    method_type = "SELECT"
    result = role_handler(user_info, {
        "ins": lambda: institute_service.get_dashboard(request_data=request_data, user_info=user_info),
        "sch": lambda: school_service.get_dashboard(request_data=request_data, user_info=user_info),
        "ocon": lambda: owner_consultant_service.get_dashboard(request_data=request_data, user_info=user_info),
        "con": lambda: consultant_service.get_dashboard(request_data=request_data, user_info=user_info),
    })
    if result is None:
        return not_method_access_return()

    tracking_token, response_data, response_message = result
    return service_response(method_type, tracking_token, response_data, response_message)


def get_psy_catalog(request_data, user_info):
    method_type = "SELECT"
    result = role_handler(user_info, {
        "ins": lambda: institute_service.get_dashboard(request_data=request_data, user_info=user_info),
        "sch": lambda: school_service.get_dashboard(request_data=request_data, user_info=user_info),
        "ocon": lambda: owner_consultant_service.get_dashboard(request_data=request_data, user_info=user_info),
        "con": lambda: consultant_service.get_dashboard(request_data=request_data, user_info=user_info),
    })
    if result is None:
        return not_method_access_return()

    tracking_token, response_data, response_message = result
    dashboard_info = (response_data or {}).get("dashboard_info") or {}
    return service_response(
        method_type,
        tracking_token,
        build_psy_catalog(dashboard_info),
        response_message,
    )


def get_capacity(request_data, user_info):
    method_type = "SELECT"
    raw_package_names = request_data.get("package_names")
    if not isinstance(raw_package_names, list) or not raw_package_names:
        return error_response(method_type, "package_names must be a non-empty list.")

    package_names = list(dict.fromkeys(str(name).strip().upper() for name in raw_package_names))
    if any(not name or name not in PACKAGES_DATA for name in package_names):
        return error_response(method_type, "One or more package names are invalid.")

    result = role_handler(user_info, {
        "ins": lambda: institute_service.get_capacity(package_names, user_info),
        "sch": lambda: school_service.get_capacity(package_names, user_info),
        "ocon": lambda: owner_consultant_service.get_capacity(package_names, user_info),
        "con": lambda: consultant_service.get_capacity(package_names, user_info),
    })
    if result is None:
        return not_method_access_return()

    tracking_token, response_data, response_message = result
    return service_response(method_type, tracking_token, response_data, response_message)


def get_students_without_product_access(request_data, user_info):
    method_type = "SELECT"
    package_name = str(request_data.get("package_name") or "").strip().upper()
    if not package_name or package_name not in PACKAGES_DATA:
        return error_response(method_type, "A valid package_name is required.")

    result = role_handler(user_info, {
        "ins": lambda: institute_service.get_students_without_product_access(package_name, user_info),
        "sch": lambda: school_service.get_students_without_product_access(package_name, user_info),
        "ocon": lambda: owner_consultant_service.get_students_without_product_access(package_name, user_info),
        "con": lambda: consultant_service.get_students_without_product_access(package_name, user_info),
    })
    if result is None:
        return not_method_access_return()

    tracking_token, response_data, response_message = result
    return service_response(method_type, tracking_token, response_data, response_message)


def get_consultants(request_data, user_info):
    method_type = "SELECT"
    result = role_handler(user_info, {
        "ins": lambda: institute_service.get_consultants(request_data=request_data, user_info=user_info),
        "sch": lambda: school_service.get_consultants(request_data=request_data, user_info=user_info),
    })
    if result is None:
        return error_response(method_type, ACCESS_DENIED_MESSAGE)

    tracking_token, response_data, response_message = result
    return service_response(
        method_type,
        tracking_token,
        response_data,
        response_message,
        error_message="اطلاعات مشاورین مشکل دارد، با پشتیبانی در ارتباط باشید.",
    )


def change_consultant(request_data, user_info):
    method_type = "UPDATE"
    result = role_handler(user_info, {
        "ins": lambda: institute_service.change_consultant(request_data=request_data, user_info=user_info),
        "sch": lambda: school_service.change_consultant(request_data=request_data, user_info=user_info),
    })
    if result is None:
        return error_response(method_type, ACCESS_DENIED_MESSAGE)

    tracking_token, response_data, response_message = result
    return service_response(method_type, tracking_token, response_data, response_message)


# Accounts that own a student list may archive/restore within their stored relation.
ARCHIVE_ROLES = frozenset({"ins", "sch", "ocon"})


def _package_filter_error(request_data, column_filters):
    """Access and progress filters always belong to one chosen package; never ignore them silently."""

    def value(key):
        return request_data.get(key, column_filters.get(key))

    access, progress = value("package_access"), value("package_progress")
    if not access and not progress:
        return None
    if not config.NAMA_ENABLED:
        return "فیلتر نما هنوز فعال نشده است."
    if str(value("package_name") or "").strip().upper() not in PACKAGES_DATA:
        return "ابتدا یک آزمون را انتخاب کنید."
    if (access and access not in PACKAGE_ACCESS_STATES) or (progress and progress not in PACKAGE_PROGRESS_STATES):
        return "فیلتر انتخاب‌شده معتبر نیست."
    return None


def get_students(request_data, user_info):
    method_type = "SELECT"
    column_filters = request_data.get("filters")
    column_filters = column_filters if isinstance(column_filters, dict) else {}
    archived_value = next(
        (
            source[key]
            for key in ("archived", "is_archived")
            for source in (request_data, column_filters)
            if key in source
        ),
        None,
    )
    archived_requested = archived_value is True or str(archived_value).strip().lower() in {
        "1",
        "true",
        "yes",
    }
    archive_state = request_data.get("archive_state", column_filters.get("archive_state"))
    if archive_state in {"archived", "all"}:
        archived_requested = True
    if archived_requested and user_info.get("role") not in ARCHIVE_ROLES:
        return error_response(method_type, ACCESS_DENIED_MESSAGE)
    if request_data.get("nama_state") and not config.NAMA_ENABLED:
        return error_response(method_type, "فیلتر نما هنوز فعال نشده است.")
    filter_error = _package_filter_error(request_data, column_filters)
    if filter_error:
        return error_response(method_type, filter_error)

    result = role_handler(user_info, {
        "ins": lambda: institute_service.get_students(request_data=request_data, user_info=user_info),
        "sch": lambda: school_service.get_students(request_data=request_data, user_info=user_info),
        "con": lambda: consultant_service.get_students(request_data=request_data, user_info=user_info),
        "ocon": lambda: owner_consultant_service.get_students(request_data=request_data, user_info=user_info),
    })
    if result is None:
        return not_method_access_return()

    tracking_token, response_data, response_message = result
    return service_response(method_type, tracking_token, response_data, response_message)


def _change_student_archive_state(request_data, user_info, restore=False):
    method_type = "UPDATE"
    is_valid, validation_error = validate_request_data_fields(
        request_data=request_data,
        required_fields=["student_id"],
        method_type=method_type,
    )
    if not is_valid:
        return validation_error
    if user_info.get("role") not in ARCHIVE_ROLES:
        return error_response(method_type, ACCESS_DENIED_MESSAGE)

    handler = (
        student_management_service.restore_student
        if restore
        else student_management_service.archive_student
    )
    tracking_token, response_data, response_message = handler(
        request_data=request_data,
        user_info=user_info,
    )
    return service_response(
        method_type,
        tracking_token,
        response_data,
        response_message,
    )


def archive_student(request_data, user_info):
    return _change_student_archive_state(request_data, user_info)


def restore_student(request_data, user_info):
    return _change_student_archive_state(request_data, user_info, restore=True)


def get_student_options(request_data, user_info):
    method_type = "SELECT"
    if user_info.get("role") not in {"ins", "sch", "con", "ocon"}:
        return not_method_access_return()

    tracking_token, response_data, response_message = (
        student_management_service.get_student_options(
            request_data=request_data,
            user_info=user_info,
        )
    )
    return service_response(
        method_type,
        tracking_token,
        response_data,
        response_message,
    )


def get_student_management(request_data, user_info):
    method_type = "SELECT"
    is_valid, validation_error = validate_request_data_fields(
        request_data=request_data,
        required_fields=["student_id"],
        method_type=method_type,
    )
    if not is_valid:
        return validation_error
    if user_info.get("role") not in {"ins", "sch", "con", "ocon"}:
        return not_method_access_return()

    tracking_token, response_data, response_message = (
        student_management_service.get_student_management(
            request_data=request_data,
            user_info=user_info,
        )
    )
    return service_response(
        method_type,
        tracking_token,
        response_data,
        response_message,
    )


def change_student(request_data, user_info):
    method_type = "UPDATE"
    required_fields = ["first_name", "last_name", "sex", "city", "birth_date", "student_id"]
    if user_info["role"] in ["ins", "sch"]:
        required_fields.append("con_id")
    is_valid, validation_error = validate_request_data_fields(
        request_data=request_data,
        required_fields=required_fields,
        method_type=method_type,
    )
    if not is_valid:
        return validation_error

    # Whether cycle and field may change is decided under the student's row lock in each service
    # (helper.student_lifecycle.edit_education).
    result = role_handler(user_info, {
        "ins": lambda: institute_service.change_student(request_data=request_data, user_info=user_info),
        "sch": lambda: school_service.change_student(request_data=request_data, user_info=user_info),
        "ocon": lambda: owner_consultant_service.change_student(request_data=request_data, user_info=user_info),
        "con": lambda: consultant_service.change_student(request_data=request_data, user_info=user_info),
    })
    if result is None:
        return not_method_access_return()

    tracking_token, response_data, response_message = result
    return service_response(method_type, tracking_token, response_data, response_message)


def change_comment(request_data, user_info):
    method_type = "UPDATE"
    result = role_handler(user_info, {
        "con": lambda: consultant_service.change_comment(request_data=request_data, user_info=user_info),
        "ocon": lambda: owner_consultant_service.change_comment(request_data=request_data, user_info=user_info),
    })
    if result is None:
        return error_response(method_type, "متاسفانه شما از این سامانه به این سرویس دسترسی ندارید.")

    tracking_token, response_data, response_message = result
    return service_response(method_type, tracking_token, response_data, response_message)


def get_report(request_data, user_info):
    method_type = "SELECT"
    result = role_handler(user_info, {
        "ins": lambda: institute_service.get_report(request_data=request_data, user_info=user_info),
        "sch": lambda: school_service.get_report(request_data=request_data, user_info=user_info),
        "ocon": lambda: owner_consultant_service.get_report(request_data=request_data, user_info=user_info),
        "con": lambda: consultant_service.get_report(request_data=request_data, user_info=user_info),
    })
    if result is None:
        return not_method_access_return()

    tracking_token, response_data, response_message = result
    return service_response(method_type, tracking_token, response_data, response_message)


def get_management_report(request_data, user_info):
    method_type = "SELECT"
    if user_info["role"] == "stu":
        return error_response(method_type, "متاسفانه شما از این سامانه به این سرویس دسترسی ندارید.")

    result = role_handler(user_info, {
        "ins": lambda: institute_service.get_management_report(request_data=request_data, user_info=user_info),
        "sch": lambda: school_service.get_management_report(request_data=request_data, user_info=user_info),
        "ocon": lambda: owner_consultant_service.get_management_report(request_data=request_data, user_info=user_info),
        "con": lambda: consultant_service.get_management_report(request_data=request_data, user_info=user_info),
    })
    if result is None:
        return not_method_access_return()

    tracking_token, response_data, response_message = result
    return service_response(method_type, tracking_token, response_data, response_message)
