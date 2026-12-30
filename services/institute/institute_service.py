import config
from helper.constants import PACKAGES_DATA
from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.listing import (
    fetch_consultants_for_request,
    fetch_students_for_request,
    with_page_metadata,
)
from helper.db.sqlalchemy.queries.consultants import update_consultant_profile_for_owner
from helper.db.sqlalchemy.queries.dashboard import (
    count_consultants_for_owner,
    count_student_packages_for_scope,
    count_students_for_scope,
    list_capacity_packages_for_user,
    list_notifications_for_user,
    list_quiz_attempts_for_scope,
)
from helper.db.sqlalchemy.queries.institutes import (
    get_institute_profile,
    update_institute_profile,
    verify_institute,
)
from helper.db.sqlalchemy.queries.reports import list_quiz_attempts_for_users
from helper.db.sqlalchemy.queries.settings import upsert_setting
from helper.db.sqlalchemy.queries.students import list_students_without_package_access, update_student_profile_for_owner
from helper.image_storage import save_base64_image
from helper.quiz_metadata import get_quiz_name
from helper.response import (
    build_consultant_list_response,
    build_dashboard_info_response,
    build_student_list_response,
    build_student_management_report_response,
    build_student_report_response,
)
from helper.service_errors import service_exception_error_logging
from helper.student_access import update_student_access_and_capacity
from helper.student_lifecycle import StudentLifecycleError, edit_education, lock_student_for_profile_edit
from helper.tracking import get_tracking_code


def get_info(user_id):
    try:
        with session_scope() as session:
            res = get_institute_profile(session=session, user_id=user_id)
        if not res:
            raise ValueError("institute not found")
        token = get_tracking_code()
        info_response = {
            "phone": res.get("phone"),
            "user_id": user_id,
            "id": res.get("ins_id"),
            "name": res.get("name"),
            "role": "ins",
            "pic": res.get("logo"),
        }
        return token, info_response, ""
    except Exception as e:
        service_exception_error_logging("ag_api/ins", "get_info", str(e), {}, {"user_id": user_id})
        return None, None, "اطلاعات کاربر یافت نشد."


def get_dashboard(request_data, user_info):
    """
    Fetches dashboard data for institute users, including per-package capacity,
    student/consultant counts, quiz statistics, and notifications.
    """
    try:
        user_id = user_info["user_id"]
        with session_scope() as session:
            capacity_packages = list_capacity_packages_for_user(session=session, user_id=user_id)
            student_count = count_students_for_scope(session=session, scope="owner", user_id=user_id)
            consultant_count = count_consultants_for_owner(session=session, owner_user_id=user_id)
            package_counts = count_student_packages_for_scope(session=session, scope="owner", user_id=user_id)
            quiz_attempts = list_quiz_attempts_for_scope(session=session, scope="owner", user_id=user_id)
            notifications = list_notifications_for_user(
                session=session,
                user_id=user_id,
                role_terms=["institute"],
            )

        cons_info = build_dashboard_info_response(
            capacity_packages=capacity_packages,
            student_count=student_count,
            consultant_count=consultant_count,
            package_counts=package_counts,
            quiz_attempts=quiz_attempts,
            packages_data=PACKAGES_DATA,
        )

        token = get_tracking_code()
        return token, {"dashboard_info": cons_info, "notifications": notifications}, ""

    except Exception as e:
        service_exception_error_logging("ag_api/ins", "get_dashboard", str(e), request_data, user_info)
        return None, None, "اطلاعات داشبورد دریافت نشد."


def get_capacity(package_names, user_info):
    request_data = {"package_names": package_names}
    try:
        with session_scope() as session:
            packages = list_capacity_packages_for_user(
                session=session,
                user_id=user_info["user_id"],
                package_names=package_names,
            )
        capacity = {
            package["package_name"]: {
                "allowed": package.get("allowed"),
                "used": package.get("used"),
            }
            for package in packages
        }
        return get_tracking_code(), {"capacity": capacity}, ""
    except Exception as e:
        service_exception_error_logging("ag_api/ins", "get_capacity", str(e), request_data, user_info)
        return None, None, "ظرفیت محصول دریافت نشد."


def get_students_without_product_access(package_name, user_info):
    request_data = {"package_name": package_name}
    try:
        with session_scope() as session:
            students = list_students_without_package_access(
                session=session,
                scope="owner",
                user_id=user_info["user_id"],
                package_name=package_name,
            )
        return get_tracking_code(), students, ""
    except Exception as e:
        service_exception_error_logging(
            "ag_api/ins", "get_students_without_product_access", str(e), request_data, user_info
        )
        return None, [], "اطلاعات دانش‌آموزان دریافت نشد."


def get_report(request_data, user_info):
    try:
        with session_scope() as session:
            students, page = fetch_students_for_request(
                session=session,
                scope="owner",
                user_id=user_info["user_id"],
                request_data=request_data,
            )
        report_info = build_student_report_response(
            students,
            include_consultant_name=True,
            package_name=request_data.get("package_name"),
        )
        report_info = with_page_metadata(page, report_info)
        token = get_tracking_code()
        return token, report_info, ""
    except Exception as e:
        service_exception_error_logging("ag_api/ins", "get_report", str(e), request_data, user_info)
        return None, [], "مشکل در دریافت گزارش رخ داده است."


def get_management_report(request_data, user_info):
    try:
        with session_scope() as session:
            students, page = fetch_students_for_request(
                session=session,
                scope="owner",
                user_id=user_info["user_id"],
                request_data=request_data,
            )
            quiz_attempts = list_quiz_attempts_for_users(
                session=session,
                user_ids=[student["user_id"] for student in students],
            )
        report_info = build_student_management_report_response(
            students,
            quiz_attempts,
            packages_data=PACKAGES_DATA,
            get_quiz_name=get_quiz_name,
            include_consultant_name=True,
        )
        report_info = with_page_metadata(page, report_info)
        token = get_tracking_code()
        return token, report_info, ""
    except Exception as e:
        service_exception_error_logging("ag_api/ins", "get_management_report", str(e), request_data, user_info)
        return None, None, "مشکل در دریافت گزارش مدیریتی رخ داده است."


# this function is for update the information of consultant
def change_consultant(request_data, user_info):
    try:
        with session_scope() as session:
            update_consultant_profile_for_owner(
                session=session,
                user_id=int(request_data["consultant_id"]),
                editor_id=request_data["user_id"],
                first_name=request_data["first_name"],
                last_name=request_data["last_name"],
                sex=request_data["sex"],
            )
        token = get_tracking_code()
        return token, None, "اطلاعات مشاور شما با موفقیت تغییر کرد."
    except Exception as e:
        service_exception_error_logging("ag_api/ins", "change_consultant", str(e), request_data, user_info)
        return None, None, "مشکلی در ثبت نهایی اطلاعات مشاور رخ داده است لطفا با پیشیبانی در ارتباط باشید."


# this function use for get consultant of ins for list of consultants and add students cons pick filed
def get_consultants(request_data, user_info):
    try:
        with session_scope() as session:
            consultants, page = fetch_consultants_for_request(
                session=session,
                owner_user_id=user_info["user_id"],
                request_data=request_data,
            )
        cons_info = build_consultant_list_response(consultants)
        cons_info = with_page_metadata(page, cons_info)
        token = get_tracking_code()
        return token, cons_info, ""
    except Exception as e:
        service_exception_error_logging("ag_api/ins", "get_consultants", str(e), request_data, user_info)
        return None, [], "اطلاعات مشاورین دریافت نشد."


# this function is for update the information of consultant
def change_student(request_data, user_info):
    try:
        with session_scope() as session:
            student = lock_student_for_profile_edit(
                session,
                request_data["student_id"],
                role=user_info.get("role"),
                actor_user_id=user_info["user_id"],
            )
            edit_education(session, student, request_data)
            update_student_profile_for_owner(
                session=session,
                student_user_id=int(request_data["student_id"]),
                editor_id=user_info["user_id"],
                first_name=request_data["first_name"],
                last_name=request_data["last_name"],
                sex=request_data["sex"],
                city=request_data["city"],
                consultant_user_id=request_data["con_id"],
                birth_date=request_data["birth_date"],
            )
        token = get_tracking_code()
        return token, None, "اطلاعات دانش‌آموز شما با موفقیت تغییر کرد."
    except StudentLifecycleError as e:
        return None, None, e.message
    except Exception as e:
        service_exception_error_logging("ag_api/ins", "change_student", str(e), request_data, user_info)
        return None, None, "مشکلی در تغییر اطلاعات دانش‌آموز رخ داده است."


# this function use for get students of ins for list of students
def get_students(request_data, user_info):
    try:
        with session_scope() as session:
            students, page = fetch_students_for_request(
                session=session,
                scope="owner",
                user_id=user_info["user_id"],
                request_data=request_data,
            )

        stu_info = build_student_list_response(students)
        stu_info = with_page_metadata(page, stu_info)
        token = get_tracking_code()
        return token, stu_info, ""
    except Exception as e:
        service_exception_error_logging("ag_api/ins", "get_students", str(e), request_data, user_info)
        return None, [], "اطلاعات دانش‌آموزان دریافت نشد."


def change_user_info(request_data, user_info):
    try:
        pic = save_base64_image(
            request_data.get("pic"),
            request_data.get("last_pic"),
            config.INS_PIC_DIR,
        )
        with session_scope() as session:
            update_institute_profile(
                session=session,
                user_id=user_info["user_id"],
                name=request_data["name"],
                logo=pic,
            )
        token = get_tracking_code()
        response = {"name": request_data["name"]}
        if pic is not None:
            response["pic"] = pic
        return token, response, "اطلاعات شما با موفقیت تغییر یافت."
    except Exception as e:
        service_exception_error_logging("ag_api/ins", "change_user_info", str(e), request_data, user_info)
        return None, None, "اطلاعات شما با موفقیت تغییر نیافت."


def change_user_image(request_data, user_info):
    try:
        with session_scope() as session:
            update_institute_profile(
                session=session,
                user_id=int(request_data["user_id"]),
                name=request_data["name"],
                logo=request_data["pic"],
            )
        token = get_tracking_code()
        return token, {"name": request_data["name"], "pic": request_data["pic"]}, "اطلاعات شما با موفقیت تغییر یافت."
    except Exception as e:
        service_exception_error_logging("ag_api/ins", "change_user_image", str(e), request_data, user_info)

        return None, None, "اطلاعات شما با موفقیت تغییر نیافت."


def change_user_voice(request_data, user_info):
    try:
        token = get_tracking_code()
        with session_scope() as session:
            upsert_setting(
                session=session,
                setting_id=request_data["setting_id"],
                user_id=request_data["user_id"],
                package_name=request_data.get("package_name", "AG"),
                description=request_data["description"],
                voice=request_data["voice"],
                quiz_id=request_data["quiz_id"],
            )
        return token, None, "اطلاعات شما با موفقیت تغییر یافت."
    except Exception as e:
        service_exception_error_logging("ag_api/ins", "change_user_voice", str(e), request_data, user_info)
        return None, None, "اطلاعات شما با موفقیت تغییر نیافت."


def change_setting(request_data, user_info):
    try:
        with session_scope() as session:
            upsert_setting(
                session=session,
                setting_id=request_data["setting_id"],
                user_id=request_data["user_id"],
                package_name=request_data.get("package_name", "AG"),
                description=request_data["description"],
                voice=request_data.get("voice"),
                quiz_id=request_data["quiz_id"],
            )
        token = get_tracking_code()
        return token, None, "پیش اطلاعات اولیه آزمون شما تغییر یافت."
    except Exception as e:
        service_exception_error_logging("ag_api/ins", "change_setting", str(e), request_data, user_info)
        return None, None, "پیش اطلاعات اولیه آزمون شما تغییر نیافت."


def verify_user(user_id):
    try:
        with session_scope() as session:
            verify_institute(session=session, user_id=user_id)
        token = get_tracking_code()
        with session_scope() as session:
            res = get_institute_profile(session=session, user_id=user_id)
        if not res:
            raise ValueError("institute not found")
        info_response = {
            "phone": res.get("phone"),
            "user_id": user_id,
            "id": res.get("ins_id"),
            "name": res.get("name"),
            "role": "ins",
            "pic": res.get("logo"),
        }
        return token, info_response, ""
    except Exception as e:
        service_exception_error_logging("ag_api/ins", "verify_user", str(e), None, {"user_id": user_id})
        return None, None, "اطلاعات کاربر یافت نشد."


def change_student_access(request_data, user_info):
    """
    Update student access permissions and manage capacity tracking for institute.

    Uses the reusable helper function update_student_access_and_capacity.
    """
    return update_student_access_and_capacity(
        request_data=request_data,
        user_info=user_info,
        role_type="ins",
        id_field="owner_user_id",
        end_point="ag_api/ins",
    )
