"""Student identity lifecycle under NAMA: who may edit a student's profile, and when.

Once a student has any NAMA assignment (ordinary, legacy credit or migrated) the student's
identity is fixed: the profile cannot be edited, the student cannot be deleted and the
assignment can never be removed or refunded. Archiving and restoring stay available, and so
do the independent assessment/report permission switches.

Profile edits and NAMA allocation both take the same row lock on ``stu`` (UPDLOCK, HOLDLOCK on
SQL Server), so an edit that started before an allocation commits first and an edit that
starts after it sees the assignment. Students outside the caller's stored relation are
reported as "not found", the same as unknown ids.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from helper.db.sqlalchemy.models import ApiLog, NamaAssignment, Student

SCOPE_COLUMN = {
    "ins": "owner_user_id",
    "sch": "owner_user_id",
    "ocon": "consultant_user_id",
    "con": "consultant_user_id",
}

MESSAGES = {
    "student_not_found": "دانش‌آموز یافت نشد یا به او دسترسی ندارید.",
    "nama_locked": "اطلاعات دانش‌آموز پس از فعال‌سازی نما قابل ویرایش نیست.",
    "delete_locked": "دانش‌آموزی که نما دارد قابل حذف نیست.",
}


class StudentLifecycleError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code

    @property
    def message(self) -> str:
        return MESSAGES[self.code]


def lock_row(session: Session, stu_user_id: int, *conditions) -> bool:
    """Take the student row's write lock as the transaction's first step on that row.

    A no-op UPDATE holds an exclusive row lock until commit on SQL Server and the database
    write lock on SQLite, so profile edits and NAMA allocation of the same student run one
    after the other on both engines (a read-hint lock alone is ignored by SQLite).
    Returns False when no row matches (unknown student or outside the caller's relation).
    """
    result = session.execute(
        update(Student)
        .where(Student.user_id == stu_user_id, *conditions)
        .values(edited_time=Student.edited_time)
        .execution_options(synchronize_session=False)
    )
    return bool(result.rowcount)


def has_nama_assignment(session: Session, stu_user_id: int) -> bool:
    return (
        session.execute(select(NamaAssignment.id).where(NamaAssignment.stu_user_id == stu_user_id).limit(1)).first()
        is not None
    )


def lock_student(session: Session, stu_user_id: Any, *, role: str | None, actor_user_id: Any) -> Student:
    """Lock and return a student the caller may manage (or the student themself for ``stu``)."""
    try:
        stu_user_id = int(stu_user_id)
        actor_user_id = int(actor_user_id)
    except (TypeError, ValueError):
        raise StudentLifecycleError("student_not_found") from None
    conditions = []
    if role == "stu":
        if stu_user_id != actor_user_id:
            raise StudentLifecycleError("student_not_found")
    else:
        column = SCOPE_COLUMN.get(role or "")
        if column is None:
            raise StudentLifecycleError("student_not_found")
        conditions.append(getattr(Student, column) == actor_user_id)
    if not lock_row(session, stu_user_id, *conditions):
        raise StudentLifecycleError("student_not_found")
    return session.execute(
        select(Student).where(Student.user_id == stu_user_id).execution_options(populate_existing=True)
    ).scalar_one()


def lock_student_for_profile_edit(
    session: Session, stu_user_id: Any, *, role: str | None, actor_user_id: Any
) -> Student:
    """The only entry point for changing a student's identity fields (name, sex, city, birth date,
    consultant, education). Rejects edits once a NAMA assignment exists."""
    student = lock_student(session, stu_user_id, role=role, actor_user_id=actor_user_id)
    if has_nama_assignment(session, student.user_id):
        raise StudentLifecycleError("nama_locked")
    return student


class EducationEditError(StudentLifecycleError):
    """An education edit that is not allowed or not valid; carries the message for the form."""

    def __init__(self, message: str):
        super().__init__("education")
        self._message = message

    @property
    def message(self) -> str:
        return self._message


def edit_education(session: Session, student: Student, requested: dict[str, Any]) -> None:
    """Change cycle and field of a student without NAMA; the caller holds the profile-edit lock.

    Allocation takes the same lock, so education can never change after NAMA was issued. Students
    with access or answers from before NAMA keep their education: their reports depend on it.
    """
    import config
    from helper import nama
    from helper.student_education import (
        EducationValidationError,
        canonical_education_field,
        reject_education_change,
        validate_registration_education,
    )

    level = requested.get("education_level") or None
    field = requested.get("education_field") or None
    if level is None and field is None:
        return
    stored = (student.education_level, student.education_field)
    try:
        if not config.NAMA_ENABLED or nama.has_legacy_entitlement(session, student.user_id):
            reject_education_change(*stored, level, field)
            return
        level = level or stored[0]
        if field is None and level == stored[0]:
            field = stored[1]
        new_level, new_field = validate_registration_education(level, field)
    except EducationValidationError as exc:
        raise EducationEditError(str(exc)) from None
    if (new_level, canonical_education_field(new_field)) != (stored[0], canonical_education_field(stored[1])):
        student.education_level, student.education_field = new_level, new_field
        session.flush()


def assert_student_deletable(session: Session, stu_user_id: int) -> None:
    """Guard for any future hard-delete path. ``nama_assignment`` also references ``stu`` with a
    non-cascading foreign key, so the database refuses the delete as a second boundary."""
    if has_nama_assignment(session, stu_user_id):
        raise StudentLifecycleError("delete_locked")


def audit(session: Session, *, actor_user_id: int, action: str, stu_user_id: int, detail: dict[str, Any]) -> None:
    """Lifecycle audit row in the existing ``api_logs`` table, written in the same transaction."""
    session.add(
        ApiLog(
            user_id=actor_user_id,
            end_point="ag_api/student_lifecycle",
            func_name=action,
            data=json.dumps({"student_id": stu_user_id, **detail}, ensure_ascii=False, default=str, sort_keys=True),
        )
    )
