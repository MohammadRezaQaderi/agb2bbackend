"""One ZIP with the available reports of one student's product.

The caller has already been authorised for the student. Which files belong in the archive, and
whether each is ready, comes from the same catalog and attempt state the screens show. A report
that is not ready is never silently left out: the archive then holds a text file naming it and
the reason, and an archive with no ready report is refused with that reason.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from typing import Any

import config
from helper import nama, nama_attempts
from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.queries.report_downloads import get_student_user_id_by_phone
from helper.db.sqlalchemy.queries.students import get_student_legacy_access
from helper.report_catalog import REPORT_STATUS_MESSAGES, _product_status
from helper.report_output import open_report_file, resolve_report_file
from services.report_catalog_service import load_student_report_catalog

MISSING_NOTE = "کارنامه‌های آماده‌نشده.txt"


@dataclass(frozen=True)
class Archive:
    content: bytes | None = None
    reason: str = ""
    message: str = ""


def _refused(reason: str, message: str | None = None) -> Archive:
    return Archive(reason=reason, message=message or REPORT_STATUS_MESSAGES.get(reason, "کارنامه‌ای پیدا نشد."))


def _attempt_entries(phone: str, user_id: int, package: str, attempt_no: Any) -> tuple[str, list[dict]] | None:
    """Files of the requested راه‌نما attempt, else the latest completed one; None before NAMA attempts."""
    with session_scope() as session:
        attempt = nama_attempts.download_attempt(session, user_id, package, attempt_no)
        if attempt is None:
            return None
        entries = nama_attempts.report_files(
            attempt, phone, lambda kind, name, _phone: resolve_report_file(phone, kind, name) is not None
        )
        return attempt.storage_kind, entries


def build_archive(phone: str, product: str, attempt_no: Any = None) -> Archive:
    product = str(product or "").strip().upper()
    if product not in nama.registry_packages():
        return _refused("unknown", "محصول انتخاب‌شده معتبر نیست.")
    with session_scope() as session:
        user_id = get_student_user_id_by_phone(session, phone)
        if user_id is None:
            return _refused("unknown", "دانش‌آموزی با این شماره تلفن یافت نشد.")
        raw_access = get_student_legacy_access(session, user_id)

    storage_kind, entries = product, None
    if config.NAMA_ENABLED and product.startswith("PSY_"):
        try:
            found = _attempt_entries(phone, user_id, product, attempt_no)
        except nama.NamaError:
            return _refused("unknown", "نوبت آزمون موردنظر یافت نشد.")
        if found is not None:
            storage_kind, entries = found
    if entries is None:
        catalog = load_student_report_catalog(
            user_id, phone, raw_access, include_advisor_reports=True, package_name=product, require_report_permission=False
        )
        entries = [report for item in catalog["products"] for report in item["reports"]]

    ready, missing = [], []
    for entry in entries:
        opened = open_report_file(phone, storage_kind, entry["file_name"]) if entry["can_download"] else None
        if opened is None:
            status = "file_missing" if entry["can_download"] else entry["status"]
            missing.append((entry["title"], status))
            continue
        with opened[0] as handle:
            ready.append((entry["download_name"], handle.read()))
    if not ready:
        return _refused(_product_status([status for _, status in missing], "not_requested"))

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:  # PDFs are already compressed
        for name, content in ready:
            archive.writestr(name.replace("/", "-"), content)
        if missing:
            lines = [f"{title}: {REPORT_STATUS_MESSAGES[status]}" for title, status in missing]
            archive.writestr(MISSING_NOTE, "\ufeff" + "\r\n".join(lines) + "\r\n")
    return Archive(content=buffer.getvalue())
