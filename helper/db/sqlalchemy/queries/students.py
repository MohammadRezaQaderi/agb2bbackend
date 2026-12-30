from __future__ import annotations

from datetime import datetime
from typing import Literal

from sqlalchemy import Select, and_, case, exists, func, not_, or_, select
from sqlalchemy.orm import Session, aliased

from helper.db.sqlalchemy.filters import StudentFilters
from helper.db.sqlalchemy.models import (
    Capacity,
    CapacityPackage,
    Consultant,
    Institute,
    NamaAssignment,
    NamaEntitlement,
    NamaPackageAttempt,
    Notification,
    NotificationRead,
    OwnerConsultant,
    RedisLog,
    ResultState,
    School,
    SclScore,
    Score,
    Setting,
    Student,
    StudentPackageAccess,
    User,
)
from helper.db.sqlalchemy.pagination import Page, paginate_mappings
from helper.student_education import validate_registration_education

StudentScope = Literal["owner", "consultant"]


def student_list_statement(
    scope: StudentScope,
    user_id: int,
    filters: StudentFilters | None = None,
    sort_by: str | None = None,
    sort_direction: str | None = None,
) -> Select:
    consultant = aliased(Consultant)
    filters = filters or StudentFilters()

    statement = (
        select(
            Student.stu_id.label("stu_id"),
            Student.user_id.label("user_id"),
            User.phone.label("phone"),
            User.password.label("password"),
            Student.first_name.label("first_name"),
            Student.last_name.label("last_name"),
            Student.sex.label("sex"),
            Student.city.label("city"),
            Student.birth_date.label("birth_date"),
            Student.education_level.label("education_level"),
            Student.education_field.label("education_field"),
            Student.is_archived.label("is_archived"),
            Student.archived_at.label("archived_at"),
            Student.archived_by.label("archived_by"),
            Student.access.label("access"),
            Student.comment.label("comment"),
            Student.owner_user_id.label("owner_user_id"),
            Student.consultant_user_id.label("consultant_user_id"),
            Student.consultant_user_id.label("con_id"),
            consultant.first_name.label("consultant_first_name"),
            consultant.last_name.label("consultant_last_name"),
        )
        .join(User, User.user_id == Student.user_id)
        .outerjoin(consultant, consultant.user_id == Student.consultant_user_id)
    )
    if filters.archive_state != "all":
        statement = statement.where(Student.is_archived == filters.archived)
    if filters.nama_state:
        assigned = select(NamaAssignment.id).where(NamaAssignment.stu_user_id == Student.user_id).exists()
        statement = statement.where(assigned if filters.nama_state == "assigned" else ~assigned)

    if scope == "owner":
        statement = statement.where(Student.owner_user_id == user_id)
    elif scope == "consultant":
        statement = statement.where(Student.consultant_user_id == user_id)
    else:
        raise ValueError(f"Unsupported student scope: {scope}")

    if filters.search:
        statement = statement.where(
            _student_search_condition(
                filters.search,
                Student.first_name,
                Student.last_name,
                User.phone,
                consultant.first_name,
                consultant.last_name,
                Student.education_level,
                Student.education_field,
            )
        )

    if filters.name:
        statement = statement.where(_word_search_condition(filters.name, Student.first_name, Student.last_name))

    if filters.phone:
        statement = statement.where(User.phone.ilike(f"%{filters.phone}%"))

    if filters.consultant_name:
        statement = statement.where(
            _word_search_condition(
                filters.consultant_name,
                consultant.first_name,
                consultant.last_name,
            )
        )

    if filters.education:
        statement = statement.where(_education_condition(filters.education))

    if filters.sex is not None:
        statement = statement.where(Student.sex == filters.sex)

    if filters.city:
        statement = statement.where(Student.city == filters.city)

    if filters.package_name and (filters.package_access or filters.package_progress):
        statement = statement.where(*_nama_package_conditions(filters))
    elif filters.package_name:
        access_conditions = [
            StudentPackageAccess.stu_user_id == Student.user_id,
            StudentPackageAccess.package_name == filters.package_name.upper(),
        ]
        if filters.access_permission is not None:
            access_conditions.append(StudentPackageAccess.permission == filters.access_permission)

        statement = statement.where(select(StudentPackageAccess.id).where(and_(*access_conditions)).exists())

    if filters.archived and not sort_by:
        return statement.order_by(Student.archived_at.desc(), Student.user_id.desc())

    return _apply_student_sorting(
        statement,
        consultant=consultant,
        sort_by=sort_by,
        sort_direction=sort_direction,
    )


def _nama_package_conditions(filters: StudentFilters) -> list:
    """One package's access and progress. The current state is the unfinished attempt, else the
    completed ones; a package outside the student's NAMA has no progress at all."""
    package = str(filters.package_name).strip().upper()
    entitled = (
        select(NamaEntitlement.id)
        .where(
            NamaEntitlement.stu_user_id == Student.user_id,
            NamaEntitlement.package_name == package,
            NamaEntitlement.attempts_allowed > 0,
        )
        .exists()
    )

    def attempt(*conditions):
        return (
            select(NamaPackageAttempt.id)
            .where(
                NamaPackageAttempt.stu_user_id == Student.user_id,
                NamaPackageAttempt.package_name == package,
                *conditions,
            )
            .exists()
        )

    result = []
    if filters.package_access:
        granted = and_(
            entitled,
            select(StudentPackageAccess.id)
            .where(
                StudentPackageAccess.stu_user_id == Student.user_id,
                StudentPackageAccess.package_name == package,
                StudentPackageAccess.permission == 1,
            )
            .exists(),
        )
        result.append(granted if filters.package_access == "granted" else not_(granted))
    if filters.package_progress:
        is_open = attempt(NamaPackageAttempt.state == "in_progress")
        result.append(entitled)
        if filters.package_progress == "in_progress":
            result.append(is_open)
        elif filters.package_progress == "completed":
            result += [not_(is_open), attempt(NamaPackageAttempt.state == "completed")]
        else:
            result.append(not_(attempt()))
    return result


def _word_search_condition(value: str, *columns):
    words = value.split()
    return and_(*(or_(*(column.ilike(f"%{word}%") for column in columns)) for word in words))


def _student_search_condition(value: str, *columns):
    words = value.split()
    return and_(
        *(
            or_(
                *(column.ilike(f"%{word}%") for column in columns),
                _education_condition(word),
            )
            for word in words
        )
    )


def _education_condition(value: str):
    normalized = value.replace("‌", " ").strip().lower()
    if "ثبت نشده" in normalized or normalized in {"ثبت", "نشده"}:
        return Student.education_level.is_(None)

    conditions = []
    label_values = {
        "اول": (Student.education_level, "first"),
        "دوم": (Student.education_level, "second"),
        "تجربی": (Student.education_field, "experimental"),
        "ریاضی": (Student.education_field, "mathematics"),
        "انسانی": (Student.education_field, "humanities"),
        "فنی": (Student.education_field, "technical_vocational_work_knowledge"),
        "کاردانش": (Student.education_field, "technical_vocational_work_knowledge"),
    }
    for label, (column, stored_value) in label_values.items():
        if label in normalized:
            conditions.append(column == stored_value)

    if conditions:
        return and_(*conditions)

    if normalized == "دوره":
        return Student.education_level.is_not(None)

    pattern = f"%{normalized}%"
    return or_(Student.education_level.ilike(pattern), Student.education_field.ilike(pattern))


def _apply_student_sorting(
    statement: Select,
    consultant,
    sort_by: str | None,
    sort_direction: str | None,
) -> Select:
    sort_columns = {
        "full_name": (Student.first_name, Student.last_name),
        "phone": (User.phone,),
        "con_name": (consultant.first_name, consultant.last_name),
        "education": (Student.education_level, Student.education_field),
        "created_time": (Student.created_time,),
    }
    columns = sort_columns.get(str(sort_by or ""))
    if not columns:
        return statement.order_by(Student.created_time.desc(), Student.user_id.desc())

    descending = str(sort_direction or "asc").lower() == "desc"
    ordering = [column.desc() if descending else column.asc() for column in columns]
    return statement.order_by(*ordering, Student.user_id.desc())


def list_students(
    session: Session,
    scope: StudentScope,
    user_id: int,
    filters: StudentFilters | None = None,
    sort_by: str | None = None,
    sort_direction: str | None = None,
) -> list[dict]:
    statement = student_list_statement(
        scope=scope,
        user_id=user_id,
        filters=filters,
        sort_by=sort_by,
        sort_direction=sort_direction,
    )
    return [dict(row) for row in session.execute(statement).mappings().all()]


def paginate_students(
    session: Session,
    scope: StudentScope,
    user_id: int,
    filters: StudentFilters | None = None,
    page: int | str | None = None,
    page_size: int | str | None = None,
    sort_by: str | None = None,
    sort_direction: str | None = None,
) -> Page:
    statement = student_list_statement(
        scope=scope,
        user_id=user_id,
        filters=filters,
        sort_by=sort_by,
        sort_direction=sort_direction,
    )
    return paginate_mappings(session, statement, page=page, page_size=page_size)


def list_students_for_owner(
    session: Session,
    owner_user_id: int,
    filters: StudentFilters | None = None,
) -> list[dict]:
    return list_students(session, scope="owner", user_id=owner_user_id, filters=filters)


def list_students_for_consultant(
    session: Session,
    consultant_user_id: int,
    filters: StudentFilters | None = None,
) -> list[dict]:
    return list_students(session, scope="consultant", user_id=consultant_user_id, filters=filters)


def list_student_options(
    session: Session,
    scope: StudentScope,
    user_id: int,
) -> list[dict]:
    if scope == "owner":
        scope_column = Student.owner_user_id
    elif scope == "consultant":
        scope_column = Student.consultant_user_id
    else:
        raise ValueError(f"Unsupported student scope: {scope}")

    statement = (
        select(
            Student.user_id.label("user_id"),
            Student.first_name.label("first_name"),
            Student.last_name.label("last_name"),
            User.phone.label("phone"),
        )
        .join(User, User.user_id == Student.user_id)
        .where(scope_column == user_id, Student.is_archived == 0)
        .order_by(Student.first_name.asc(), Student.last_name.asc(), Student.user_id.asc())
    )
    return [dict(row) for row in session.execute(statement).mappings().all()]


def list_students_without_package_access(
    session: Session,
    scope: StudentScope,
    user_id: int,
    package_name: str,
) -> list[dict]:
    if scope == "owner":
        scope_column = Student.owner_user_id
    elif scope == "consultant":
        scope_column = Student.consultant_user_id
    else:
        raise ValueError(f"Unsupported student scope: {scope}")

    has_package_access = (
        select(StudentPackageAccess.id)
        .where(StudentPackageAccess.stu_user_id == Student.user_id)
        .where(StudentPackageAccess.package_name == package_name.upper())
        .where(StudentPackageAccess.permission == 1)
        .exists()
    )
    statement = (
        select(
            Student.user_id.label("stu_id"),
            Student.first_name.label("first_name"),
            Student.last_name.label("last_name"),
            User.phone.label("phone"),
        )
        .join(User, User.user_id == Student.user_id)
        .where(scope_column == user_id)
        .where(Student.is_archived == 0)
        .where(~has_package_access)
        .order_by(Student.created_time.desc(), Student.user_id.desc())
    )
    rows = session.execute(statement).mappings().all()
    return [
        {
            "stu_id": row["stu_id"],
            "full_name": f"{row['first_name'] or ''} {row['last_name'] or ''}".strip(),
            "phone": row["phone"],
        }
        for row in rows
    ]


def get_student_birth_date(session: Session, user_id: int) -> str | None:
    statement = select(Student.birth_date).where(Student.user_id == user_id)
    return session.execute(statement).scalar_one_or_none()


def list_student_package_access(session: Session, user_id: int) -> list[dict]:
    statement = (
        select(
            StudentPackageAccess.package_name.label("package_name"),
            StudentPackageAccess.permission.label("permission"),
            StudentPackageAccess.limit.label("limit"),
        )
        .where(StudentPackageAccess.stu_user_id == user_id)
        .order_by(StudentPackageAccess.package_name.asc())
    )
    return [dict(row) for row in session.execute(statement).mappings().all()]


def list_student_package_access_for_users(
    session: Session,
    user_ids: list[int],
) -> dict[int, dict[str, dict[str, int]]]:
    if not user_ids:
        return {}

    statement = (
        select(
            StudentPackageAccess.stu_user_id.label("stu_user_id"),
            StudentPackageAccess.package_name.label("package_name"),
            StudentPackageAccess.permission.label("permission"),
            StudentPackageAccess.limit.label("limit"),
        )
        .where(StudentPackageAccess.stu_user_id.in_(user_ids))
        .order_by(StudentPackageAccess.stu_user_id, StudentPackageAccess.package_name)
    )
    access_by_user: dict[int, dict[str, dict[str, int]]] = {}
    for row in session.execute(statement).mappings().all():
        stu_user_id = int(row["stu_user_id"])
        package_name = str(row["package_name"] or "").upper()
        if not package_name:
            continue
        access_by_user.setdefault(stu_user_id, {})[package_name] = {
            "permission": int(row["permission"] or 0),
            "limit": int(row["limit"] or 0),
        }
    return access_by_user


def get_student_legacy_access(session: Session, user_id: int) -> str | None:
    statement = select(Student.access).where(Student.user_id == user_id)
    return session.execute(statement).scalar_one_or_none()


def get_student_access_comment(session: Session, user_id: int) -> dict | None:
    statement = (
        select(
            Student.access.label("access"),
            Student.comment.label("comment"),
        )
        .where(Student.user_id == user_id)
        .limit(1)
    )
    row = session.execute(statement).mappings().first()
    return dict(row) if row else None


def get_student_owner_consultant_ids(session: Session, user_id: int) -> tuple[int | None, int | None] | None:
    statement = (
        select(
            Student.owner_user_id.label("owner_user_id"),
            Student.consultant_user_id.label("consultant_user_id"),
        )
        .where(Student.user_id == user_id)
        .limit(1)
    )
    row = session.execute(statement).mappings().first()
    if not row:
        return None
    if row["owner_user_id"] is None:
        return row["consultant_user_id"], row["consultant_user_id"]
    return row["owner_user_id"], row["consultant_user_id"]


def get_student_owner_user_id(session: Session, user_id: int) -> int | None:
    statement = select(Student.owner_user_id).where(Student.user_id == user_id)
    return session.execute(statement).scalar_one_or_none()


def get_student_profile(session: Session, user_id: int) -> dict | None:
    owner = aliased(User)
    statement = (
        select(
            Student.stu_id.label("stu_id"),
            Student.user_id.label("user_id"),
            User.phone.label("phone"),
            Student.first_name.label("first_name"),
            Student.last_name.label("last_name"),
            Student.sex.label("sex"),
            Student.city.label("city"),
            Student.access.label("access"),
            Student.owner_user_id.label("owner_user_id"),
            Student.consultant_user_id.label("consultant_user_id"),
            Student.birth_date.label("birth_date"),
            Student.education_level.label("education_level"),
            Student.education_field.label("education_field"),
            owner.role.label("owner_role"),
            Institute.name.label("institute_name"),
            Institute.logo.label("institute_logo"),
            Institute.user_id.label("institute_user_id"),
            School.name.label("school_name"),
            School.logo.label("school_logo"),
            School.user_id.label("school_user_id"),
            Consultant.first_name.label("consultant_first_name"),
            Consultant.last_name.label("consultant_last_name"),
            OwnerConsultant.first_name.label("ocon_first_name"),
            OwnerConsultant.last_name.label("ocon_last_name"),
        )
        .join(User, User.user_id == Student.user_id)
        .outerjoin(owner, owner.user_id == Student.owner_user_id)
        .outerjoin(Institute, Institute.user_id == Student.owner_user_id)
        .outerjoin(School, School.user_id == Student.owner_user_id)
        .outerjoin(Consultant, Consultant.user_id == Student.consultant_user_id)
        .outerjoin(OwnerConsultant, OwnerConsultant.user_id == Student.consultant_user_id)
        .where(Student.user_id == user_id)
        .limit(1)
    )
    row = session.execute(statement).mappings().first()
    return dict(row) if row else None


def get_latest_ag_score_summary(session: Session, user_id: int) -> dict | None:
    statement = (
        select(
            Score.brain_categories.label("brain_categories"),
            Score.brain_branches.label("brain_branches"),
        )
        .where(Score.user_id == user_id)
        .order_by(Score.edited_time.desc())
        .limit(1)
    )
    row = session.execute(statement).mappings().first()
    return dict(row) if row else None


def get_latest_scl_score_summary(session: Session, user_id: int) -> dict | None:
    statement = (
        select(SclScore.scl_date.label("scl_date"))
        .where(SclScore.user_id == user_id)
        .order_by(SclScore.edited_time.desc())
        .limit(1)
    )
    row = session.execute(statement).mappings().first()
    return dict(row) if row else None


def get_result_state(session: Session, user_id: int) -> dict | None:
    statement = (
        select(
            ResultState.t_state.label("t_state"),
            ResultState.r_state.label("r_state"),
            ResultState.e_state.label("e_state"),
            ResultState.a_state.label("a_state"),
            ResultState.m_state.label("m_state"),
            ResultState.f_state.label("f_state"),
            ResultState.i_state.label("i_state"),
            ResultState.edited_time.label("edited_time"),
        )
        .where(ResultState.user_id == user_id)
        .limit(1)
    )
    row = session.execute(statement).mappings().first()
    return dict(row) if row else None


def list_student_notifications(session: Session, user_id: int, role: str, limit: int = 10) -> list[dict]:
    read_exists = exists().where(
        NotificationRead.notification_id == Notification.id,
        NotificationRead.user_id == user_id,
    )
    role_terms = {
        "stu": ["stu", "student"],
    }.get(role, [role])
    role_conditions = [
        Notification.roles.like(f"%{role_term}%")
        for role_term in role_terms
        if role_term
    ]

    statement = (
        select(
            Notification.id.label("id"),
            Notification.title.label("title"),
            Notification.description.label("description"),
            Notification.added_by.label("added_by"),
            Notification.priority.label("priority"),
            Notification.persian_date.label("persian_date"),
            Notification.full_text.label("fullText"),
            Notification.created_time.label("created_time"),
            case((read_exists, 1), else_=0).label("is_read"),
        )
        .where(
            or_(
                Notification.user_id == user_id,
                Notification.roles.like("%all%"),
                *role_conditions,
            )
        )
        .order_by(Notification.created_time.desc())
        .limit(limit)
    )
    return [
        {**dict(row), "is_read": int(row["is_read"] or 0)}
        for row in session.execute(statement).mappings().all()
    ]


def get_quiz_setting(
    session: Session,
    owner_user_id: int | None,
    package_name: str,
    quiz_id: int,
) -> dict | None:
    if owner_user_id is None:
        return None
    statement = (
        select(
            Setting.description.label("description"),
            Setting.voice.label("voice"),
        )
        .where(
            Setting.user_id == owner_user_id,
            Setting.package_name == package_name,
            Setting.quiz_id == quiz_id,
        )
        .limit(1)
    )
    row = session.execute(statement).mappings().first()
    return dict(row) if row else None


def update_student_name(session: Session, user_id: int, first_name: str, last_name: str) -> int:
    student = session.get(Student, user_id)
    if not student:
        return 0
    student.first_name = first_name
    student.last_name = last_name
    student.edited_time = datetime.now()
    session.flush()
    return 1


def update_user_password(session: Session, user_id: int, encrypted_password: str) -> int:
    user = session.get(User, user_id)
    if not user:
        return 0
    user.password = encrypted_password
    user.edited_time = datetime.now()
    session.flush()
    return 1


def create_redis_log(session: Session, user_id: int, kind: str, result: str, phone: str | None) -> bool:
    session.add(RedisLog(user_id=user_id, kind=kind, result=result, status=0, phone=phone))
    session.flush()
    return True


def create_capacity_with_packages(
        session: Session,
        user_id: int,
        package_names: list[str],
        initial_allowed_packages: set[str] | None = None,
) -> int:
    capacity = Capacity(user_id=user_id)
    session.add(capacity)
    session.flush()

    if initial_allowed_packages is None:
        initial_allowed_packages = set(package_names)
    for package_name in package_names:
        initial_allowed = 1 if package_name in initial_allowed_packages else 0
        session.add(
            CapacityPackage(
                capacity_id=capacity.capacity_id,
                user_id=user_id,
                package_name=package_name,
                total_allowed=initial_allowed,
                allowed=initial_allowed,
                used=0,
            )
        )
    session.flush()
    return capacity.capacity_id


def get_student_access_for_relation(session: Session, stu_user_id: int) -> dict | None:
    statement = (
        select(
            Student.owner_user_id.label("owner_user_id"),
            Student.consultant_user_id.label("consultant_user_id"),
            Student.is_archived.label("is_archived"),
            Student.access.label("access"),
            User.phone.label("phone"),
        )
        .join(User, User.user_id == Student.user_id)
        .where(Student.user_id == stu_user_id)
        .limit(1)
    )
    row = session.execute(statement).mappings().first()
    return dict(row) if row else None


def get_capacity_package(session: Session, user_id: int, package_name: str) -> dict | None:
    statement = (
        select(
            CapacityPackage.allowed.label("allowed"),
            CapacityPackage.used.label("used"),
        )
        .where(
            CapacityPackage.user_id == user_id,
            CapacityPackage.package_name == package_name,
        )
        .limit(1)
    )
    row = session.execute(statement).mappings().first()
    return dict(row) if row else None


def consume_capacity_package(session: Session, user_id: int, package_name: str) -> int:
    statement = (
        select(CapacityPackage)
        .where(
            CapacityPackage.user_id == user_id,
            CapacityPackage.package_name == package_name,
        )
        .limit(1)
    )
    capacity_package = session.execute(statement).scalars().first()
    if not capacity_package:
        return 0

    allowed = capacity_package.allowed or 0
    used = capacity_package.used or 0
    if allowed <= 0:
        return -1

    capacity_package.used = used + 1
    capacity_package.allowed = allowed - 1
    capacity_package.edited_time = datetime.now()
    session.flush()
    return 1


def update_student_access(session: Session, stu_user_id: int, access_json: str) -> int:
    student = session.get(Student, stu_user_id)
    if not student:
        return 0
    student.access = access_json
    student.edited_time = datetime.now()
    session.flush()
    return 1


def save_student_package_access(
    session: Session,
    stu_user_id: int,
    owner_user_id: int | None,
    consultant_user_id: int | None,
    package_name: str,
    permission: int,
    limit: int,
) -> None:
    statement = (
        select(StudentPackageAccess)
        .where(
            StudentPackageAccess.stu_user_id == stu_user_id,
            StudentPackageAccess.package_name == package_name,
        )
        .limit(1)
    )
    access = session.execute(statement).scalars().first()
    if access:
        access.owner_user_id = owner_user_id
        access.consultant_user_id = consultant_user_id
        access.permission = permission
        access.limit = limit
        access.edited_time = datetime.now()
    else:
        session.add(
            StudentPackageAccess(
                stu_user_id=stu_user_id,
                owner_user_id=owner_user_id,
                consultant_user_id=consultant_user_id,
                package_name=package_name,
                permission=permission,
                limit=limit,
            )
        )
    session.flush()


def count_student_packages_for_relation(session: Session, relation_column: str, user_id: int) -> dict[str, int]:
    relation_columns = {
        "owner_user_id": StudentPackageAccess.owner_user_id,
        "consultant_user_id": StudentPackageAccess.consultant_user_id,
    }
    column = relation_columns.get(relation_column)
    if column is None:
        return {"AG": 0, "SCL": 0}

    statement = (
        select(
            StudentPackageAccess.package_name.label("package_name"),
            func.count().label("total"),
        )
        .where(column == user_id, StudentPackageAccess.permission == 1)
        .group_by(StudentPackageAccess.package_name)
    )
    counts = {"AG": 0, "SCL": 0}
    for row in session.execute(statement).mappings().all():
        package_name = str(row.get("package_name", "")).upper()
        if package_name in counts:
            counts[package_name] = int(row.get("total") or 0)
    return counts


def create_student_profile(
    session: Session,
    user_id: int,
    owner_user_id: int,
    consultant_user_id: int,
    adder_id: int,
    first_name: str,
    last_name: str,
    sex: int,
    city: str,
    birth_date: str,
    education_level: str | None = None,
    education_field: str | None = None,
) -> None:
    # Every creation path is a registration; education is fixed from here on.
    education_level, education_field = validate_registration_education(education_level, education_field)
    session.add(
        Student(
            user_id=user_id,
            owner_user_id=owner_user_id,
            consultant_user_id=consultant_user_id,
            adder_id=adder_id,
            first_name=first_name,
            last_name=last_name,
            sex=sex,
            city=city,
            birth_date=birth_date,
            education_level=education_level,
            education_field=education_field,
        )
    )
    session.flush()


def get_student_education(session: Session, student_user_id: int) -> tuple[str | None, str | None] | None:
    row = session.execute(
        select(Student.education_level, Student.education_field).where(Student.user_id == student_user_id)
    ).first()
    return (row[0], row[1]) if row else None


def update_student_profile_for_owner(
    session: Session,
    student_user_id: int,
    editor_id: int,
    first_name: str,
    last_name: str,
    sex: int,
    city: str,
    consultant_user_id: int,
    birth_date: str,
) -> int:
    """Edit a student's details; education level and field are fixed at registration."""
    student = session.get(Student, student_user_id)
    if not student:
        return 0

    student.first_name = first_name
    student.last_name = last_name
    student.sex = sex
    student.city = city
    student.consultant_user_id = consultant_user_id
    student.birth_date = birth_date
    student.editor_id = editor_id
    student.edited_time = datetime.now()
    session.flush()
    return 1


def set_student_archive_state(
    session: Session,
    student_user_id: int,
    scope: StudentScope,
    actor_user_id: int,
    archived: bool,
) -> dict | None:
    if scope == "owner":
        scope_column = Student.owner_user_id
    elif scope == "consultant":
        scope_column = Student.consultant_user_id
    else:
        raise ValueError(f"Unsupported student scope: {scope}")

    statement = select(Student).where(
        Student.user_id == student_user_id,
        scope_column == actor_user_id,
    )
    student = session.execute(statement).scalar_one_or_none()
    if student is None:
        return None

    desired_state = bool(archived)
    changed = bool(student.is_archived) != desired_state
    if changed:
        student.is_archived = desired_state
        student.archived_at = datetime.now() if desired_state else None
        student.archived_by = actor_user_id if desired_state else None
        student.edited_time = datetime.now()
        session.flush()

    return {
        "student_id": student.user_id,
        "is_archived": bool(student.is_archived),
        "archived_at": student.archived_at,
        "archived_by": student.archived_by,
        "changed": changed,
    }
