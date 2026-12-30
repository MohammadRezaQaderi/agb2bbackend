"""Who may reach a student in the games section.

- The student: only their own data, and only while the student record is active and their school, institute or
  counselor has not switched the games off for them.
- ins / sch: progress, the group report and the games switch of the students they own. Never notes, chapter requests or the
  "needs a talk" sign.
- con: the students assigned to them, while both belong to the same institute or school.
- ocon: the students assigned to them.
"""

from __future__ import annotations

from sqlalchemy import and_, exists, false, or_, select
from sqlalchemy.orm import Session

STAFF = frozenset({"ins", "sch", "ocon", "con"})
COUNSELORS = frozenset({"ocon", "con"})


def _same_owner():
    """The assigned counselor and the student belong to the same institute or school.

    The student edit form does not check this, so a wrong assignment must not open another school's student.
    """
    from helper.db.sqlalchemy.models import Consultant, Student

    return exists().where(
        Consultant.user_id == Student.consultant_user_id, Consultant.owner_user_id == Student.owner_user_id
    ).correlate(Student)


def staff_scope(user_info: dict):
    """The active students of this staff member, as a condition on ``Student``."""
    from helper.db.sqlalchemy.models import Student

    role, user_id = user_info.get("role"), int(user_info["user_id"])
    if role in {"ins", "sch"}:
        mine = Student.owner_user_id == user_id
    elif role == "ocon":
        mine = Student.consultant_user_id == user_id
    elif role == "con":
        mine = and_(Student.consultant_user_id == user_id, _same_owner())
    else:
        mine = false()
    return and_(mine, Student.is_archived == false())


def is_active_student(session: Session, user_id: int) -> bool:
    from helper.db.sqlalchemy.models import Student

    return session.scalar(
        select(Student.user_id).where(Student.user_id == user_id, Student.is_archived == false())
    ) is not None


def games_switches(session: Session, user_ids: list[int]) -> dict[int, bool]:
    """The on/off switches of these students. A student without a row has the games."""
    from helper.db.sqlalchemy.models import StudentGamesAccess

    if not user_ids:
        return {}
    rows = session.execute(
        select(StudentGamesAccess.stu_user_id, StudentGamesAccess.enabled).where(
            StudentGamesAccess.stu_user_id.in_(user_ids)
        )
    )
    return {user_id: bool(enabled) for user_id, enabled in rows}


def counselor_of(session: Session, student_id: int) -> int | None:
    """The one counselor who can reach this student now, or None."""
    from helper.db.sqlalchemy.models import OwnerConsultant, Student

    independent = exists().where(OwnerConsultant.user_id == Student.consultant_user_id).correlate(Student)
    return session.scalar(
        select(Student.consultant_user_id).where(Student.user_id == student_id, or_(independent, _same_owner()))
    )
