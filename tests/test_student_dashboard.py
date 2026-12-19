import json
from contextlib import nullcontext
from unittest.mock import Mock

import services.student.student_service as student_service
import services.student_management_service as management_service


def test_student_dashboard_includes_scl_scores(monkeypatch):
    monkeypatch.setattr(
        student_service,
        "_load_student_access",
        lambda _user_id: {
            "AG": {"permission": 1, "limit": 1},
            "SCL": {"permission": 1, "limit": 1},
        },
    )
    monkeypatch.setattr(
        student_service,
        "get_package_quiz_counts",
        lambda _packages: {"AG": 7, "SCL": 4},
    )
    monkeypatch.setattr(
        student_service,
        "list_quiz_attempts_for_users",
        lambda **_kwargs: [
            {"user_id": 9324, "quiz_kind": "SCL", "quiz_id": quiz_id, "state": 2} for quiz_id in range(1, 5)
        ],
    )
    monkeypatch.setattr(
        student_service,
        "get_latest_ag_score_summary",
        lambda **_kwargs: None,
    )
    monkeypatch.setattr(
        student_service,
        "get_latest_scl_score_summary",
        lambda **_kwargs: {
            "scl_date": json.dumps(
                {
                    "adhd": {
                        "name": "بیش فعالی و عدم تمرکز",
                        "value": 0.5,
                    }
                }
            )
        },
    )
    monkeypatch.setattr(student_service, "get_result_state", lambda **_kwargs: None)
    monkeypatch.setattr(
        student_service,
        "session_scope",
        lambda: nullcontext(Mock()),
    )

    dashboard = student_service.load_student_dashboard_data(
        9324,
        include_notifications=False,
    )

    assert dashboard["scores"]["scl_date"]["adhd"]["value"] == 0.5
    assert dashboard["scores"]["SCL"]["scl_date"]["adhd"]["name"] == "بیش فعالی و عدم تمرکز"
    assert dashboard["quiz"]["SCL"] == {
        "completed": 4,
        "remaining": 0,
        "total": 4,
    }
    assert dashboard["access_state"]["SCL"]["state"] == "completed"


def test_management_student_options_use_role_scope(monkeypatch):
    options = [
        {
            "user_id": 9324,
            "first_name": "پوریا",
            "last_name": "شریفی",
            "phone": "09123456789",
        }
    ]
    list_options = Mock(return_value=options)
    monkeypatch.setattr(management_service, "list_student_options", list_options)
    monkeypatch.setattr(
        management_service,
        "session_scope",
        lambda: nullcontext(Mock()),
    )

    tracking_code, data, message = management_service.get_student_options(
        {},
        {"user_id": 1147, "role": "ins"},
    )

    assert tracking_code
    assert data == options
    assert message == ""
    assert list_options.call_args.kwargs["scope"] == "owner"
    assert list_options.call_args.kwargs["user_id"] == 1147


def test_management_student_detail_checks_relation(monkeypatch):
    monkeypatch.setattr(
        management_service,
        "session_scope",
        lambda: nullcontext(Mock()),
    )
    monkeypatch.setattr(
        management_service,
        "get_student_access_for_relation",
        lambda **_kwargs: {"owner_user_id": 1147, "consultant_user_id": 1155},
    )
    load_dashboard = Mock(return_value={"student_info": {"user_id": 9324}})
    monkeypatch.setattr(
        management_service,
        "load_student_dashboard_data",
        load_dashboard,
    )

    tracking_code, data, message = management_service.get_student_management(
        {"student_id": 9324},
        {"user_id": 1147, "role": "ins"},
    )

    assert tracking_code
    assert data["student_info"]["user_id"] == 9324
    assert message == ""
    load_dashboard.assert_called_once_with(
        9324,
        include_notifications=False,
        include_student_info=True,
    )


def _dashboard_with_access(monkeypatch, access, *, nama_enabled=False, entitled=()):
    monkeypatch.setattr(student_service, "_load_student_access", lambda _user_id: access)
    monkeypatch.setattr(student_service, "get_package_quiz_counts", lambda _packages: {"AG": 7, "SCL": 4})
    monkeypatch.setattr(student_service, "list_quiz_attempts_for_users", lambda **_kwargs: [])
    monkeypatch.setattr(
        student_service,
        "get_latest_ag_score_summary",
        lambda **_kwargs: {"brain_categories": json.dumps({"c": 1}), "brain_branches": json.dumps({"b": 2})},
    )
    monkeypatch.setattr(
        student_service,
        "get_latest_scl_score_summary",
        lambda **_kwargs: {"scl_date": json.dumps({"adhd": {"name": "x", "value": 0.5}})},
    )
    monkeypatch.setattr(student_service, "get_result_state", lambda **_kwargs: {"edited_time": None})
    monkeypatch.setattr(student_service, "session_scope", lambda: nullcontext(Mock()))
    monkeypatch.setattr(student_service.config, "NAMA_ENABLED", nama_enabled)
    monkeypatch.setattr(student_service.nama, "entitled_packages", lambda _session, _uid: set(entitled))


def test_student_dashboard_hides_results_without_report_permission(monkeypatch):
    _dashboard_with_access(
        monkeypatch,
        {"AG": {"permission": 1, "limit": 0}, "SCL": {"permission": 1, "limit": 0}},
    )
    dashboard = student_service.load_student_dashboard_data(
        9324, include_notifications=False, require_report_permission=True
    )
    assert dashboard["scores"] is None
    assert dashboard["result_state"] is None
    # The start flag still drives assessment progress.
    assert dashboard["access_state"]["AG"]["permission"] == 1


def test_student_dashboard_start_off_hides_everything_even_with_report_on(monkeypatch):
    _dashboard_with_access(
        monkeypatch,
        {"AG": {"permission": 0, "limit": 1}, "SCL": {"permission": 0, "limit": 1}},
        nama_enabled=True,
        entitled={"AG", "SCL"},
    )
    dashboard = student_service.load_student_dashboard_data(
        9324, include_notifications=False, require_report_permission=True
    )
    assert dashboard["scores"] is None
    assert dashboard["result_state"] is None
    assert dashboard["access_state"] == {} and dashboard["quiz"] == {}


def test_student_dashboard_matrix_per_package(monkeypatch):
    _dashboard_with_access(
        monkeypatch,
        {
            "AG": {"permission": 1, "limit": 1},
            "SCL": {"permission": 1, "limit": 0},
            "PSY_ANX": {"permission": 1, "limit": 1},
            "PSY_OCD": {"permission": 0, "limit": 1},
            "PSY_DEP": {"permission": 1, "limit": 1},  # flags on but not entitled
        },
        nama_enabled=True,
        entitled={"AG", "SCL", "PSY_ANX", "PSY_OCD"},
    )
    dashboard = student_service.load_student_dashboard_data(
        9324, include_notifications=False, require_report_permission=True
    )
    assert set(dashboard["access_state"]) == {"AG", "SCL", "PSY_ANX"}
    assert "AG" in dashboard["scores"] and "SCL" not in dashboard["scores"]


def test_student_visible_packages_requires_entitlement_under_nama(monkeypatch):
    monkeypatch.setattr(student_service, "session_scope", lambda: nullcontext(Mock()))
    monkeypatch.setattr(student_service.config, "NAMA_ENABLED", True)
    monkeypatch.setattr(student_service.nama, "entitled_packages", lambda _s, _u: {"AG", "PSY_ANX"})
    visible, with_reports = student_service.student_visible_packages(
        1,
        {
            "AG": {"permission": 1, "limit": 0},
            "SCL": {"permission": 1, "limit": 1},
            "PSY_ANX": {"permission": 1, "limit": 1},
        },
    )
    assert visible == ["AG", "PSY_ANX"] and with_reports == {"PSY_ANX"}
    monkeypatch.setattr(student_service.config, "NAMA_ENABLED", False)
    visible, with_reports = student_service.student_visible_packages(1, {"SCL": {"permission": 1, "limit": 1}})
    assert visible == ["SCL"] and with_reports == {"SCL"}


def test_student_dashboard_legacy_requires_both_flags(monkeypatch):
    _dashboard_with_access(
        monkeypatch,
        {"AG": {"permission": 0, "limit": 1}, "SCL": {"permission": 1, "limit": 1}},
        nama_enabled=False,
        entitled={"AG"},
    )
    dashboard = student_service.load_student_dashboard_data(
        9324, include_notifications=False, require_report_permission=True
    )
    assert "AG" not in dashboard["scores"]
    assert dashboard["scores"]["SCL"]["scl_date"]["adhd"]["value"] == 0.5


def test_management_dashboard_keeps_start_permission_rule(monkeypatch):
    _dashboard_with_access(monkeypatch, {"AG": {"permission": 1, "limit": 0}})
    dashboard = student_service.load_student_dashboard_data(9324, include_notifications=False)
    assert dashboard["scores"]["AG"]["brain_categories"] == {"c": 1}


def test_student_dashboard_action_requests_report_rule(monkeypatch):
    loader = Mock(return_value={"quiz": {}})
    monkeypatch.setattr(student_service, "load_student_dashboard_data", loader)
    student_service.select_stu_dashboard({}, {"user_id": 9324, "role": "stu"})
    assert loader.call_args.kwargs["require_report_permission"] is True


def test_student_report_catalog_lists_only_visible_products_with_report_flag(monkeypatch):
    monkeypatch.setattr(
        student_service, "student_visible_packages", lambda _uid, *_a: (["AG", "SCL", "PSY_ANX"], {"SCL", "PSY_ANX"})
    )
    monkeypatch.setattr(student_service, "get_quiz_table_info", lambda name: [{"id": 1}])
    monkeypatch.setattr(student_service.answer_store, "get_attempts", lambda _u, _k: [{"state": 2}])
    monkeypatch.setattr(student_service, "get_latest_report_queue_status", lambda **_kw: None)
    monkeypatch.setattr(student_service, "get_student_access_comment", lambda **_kw: None)
    monkeypatch.setattr(student_service, "get_student_education", lambda *_a: ("first", None))
    monkeypatch.setattr(student_service, "resolve_report_file", lambda *_a: "x.pdf")
    monkeypatch.setattr(student_service, "session_scope", lambda: nullcontext(Mock()))

    _, catalog, _ = student_service.select_student_report_catalog({}, {"user_id": 5, "phone": "00912000005"})

    codes = [product["code"] for product in catalog["products"]]
    assert codes == ["SCL", "PSY"]  # AG is visible but its report flag is off
    assert {report["package_name"] for report in catalog["products"][1]["reports"]} == {"PSY_ANX"}
    assert all(report["report_key"] == "report" for report in catalog["products"][1]["reports"])
