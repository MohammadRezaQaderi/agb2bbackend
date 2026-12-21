from __future__ import annotations

import json

import config
from helper import nama
from typing import Any

from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.queries.report_downloads import (
    get_latest_report_queue_status,
)
from helper.db.sqlalchemy.queries.reports import list_quiz_attempts_for_users
from helper.db.sqlalchemy.queries.students import (
    get_student_education,
    list_student_package_access_for_users,
)
from helper.quiz.quiz_data_extractor import get_package_quiz_counts
from helper.report_catalog import build_student_report_catalog
from helper.report_output import resolve_report_file


def _parse_access(raw_access: Any) -> dict[str, Any]:
    if isinstance(raw_access, dict):
        return dict(raw_access)
    if isinstance(raw_access, str):
        try:
            parsed = json.loads(raw_access)
            return parsed if isinstance(parsed, dict) else {}
        except (TypeError, json.JSONDecodeError):
            return {}
    return {}


def load_student_report_catalog(
    user_id: int,
    phone: str,
    raw_access: Any,
    *,
    include_advisor_reports: bool = False,
    package_name: str | None = None,
    require_report_permission: bool = True,
    include_quality: bool = False,
) -> dict[str, Any]:
    """``include_quality`` is for authorised non-student viewers only (NAMA-10)."""
    access = _parse_access(raw_access)
    requested_package = str(package_name or "").strip().upper()

    with session_scope() as session:
        normalized_access = list_student_package_access_for_users(
            session=session,
            user_ids=[user_id],
        ).get(user_id, {})
        access.update(normalized_access)
        if config.NAMA_ENABLED:
            access = nama.report_access(session, user_id, access)

        psy_package_names = [
            package_name
            for package_name, package_access in access.items()
            if package_name.startswith("PSY_")
            and isinstance(package_access, dict)
            and int(package_access.get("permission") or 0) == 1
        ]
        if requested_package in {"AG", "SCL"}:
            package_names = [requested_package]
        elif requested_package == "PSY":
            package_names = psy_package_names
        elif requested_package.startswith("PSY_"):
            package_names = [requested_package]
        elif requested_package:
            package_names = []
        else:
            package_names = ["AG", "SCL", *psy_package_names]
        package_names = list(dict.fromkeys(package_names))
        attempts = list_quiz_attempts_for_users(
            session=session,
            user_ids=[user_id],
            package_names=package_names,
        )
        education = get_student_education(session, user_id) or (None, None)
        queue_statuses = {}
        for package_name in package_names:
            queue_info = get_latest_report_queue_status(
                session=session,
                user_id=user_id,
                kind=package_name,
            )
            queue_statuses[package_name] = queue_info.get("status") if queue_info else None
        quality_by_package = None
        if include_quality and config.NAMA_ENABLED:
            quality_by_package = _quality_by_package(session, user_id, package_names)

    attempts_by_package = {package_name: [] for package_name in package_names}
    for attempt in attempts:
        package_name = str(attempt.get("quiz_kind") or "").upper()
        if package_name in attempts_by_package:
            attempts_by_package[package_name].append(attempt)

    quiz_counts = get_package_quiz_counts(package_names)

    def _file_available(package_name: str, file_name: str) -> bool:
        return resolve_report_file(phone, package_name, file_name) is not None

    return build_student_report_catalog(
        access=access,
        quiz_counts=quiz_counts,
        attempts_by_package=attempts_by_package,
        queue_statuses=queue_statuses,
        file_available=_file_available,
        include_advisor_reports=include_advisor_reports,
        product_filter=requested_package,
        require_report_permission=require_report_permission,
        education_level=education[0],
        quality_by_package=quality_by_package,
    )


def _quality_by_package(session, user_id: int, package_names: list[str]) -> dict[str, dict[str, Any] | None]:
    """Quality of the attempt a package's downloads resolve to (its latest completed one)."""
    from helper import nama_attempts, nama_quality

    resolved = {}
    for package_name in package_names:
        attempt = nama_attempts.download_attempt(session, user_id, package_name, None)
        resolved[package_name] = attempt
    views = nama_quality.views_for(session, (attempt.id for attempt in resolved.values() if attempt is not None))
    return {
        package_name: None if attempt is None else {"attempt_no": attempt.attempt_no, **views[attempt.id]}
        for package_name, attempt in resolved.items()
    }
