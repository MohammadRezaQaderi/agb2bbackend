"""NAMA package attempts: start/resume, answers, completion, report jobs and history.

One package attempt is one pass through every questionnaire of a package (PSY_ANX has
five questionnaires, all in the same attempt). Quota is reserved when an attempt starts,
in the same transaction that creates it (``nama.reserve_attempt``); resuming, completing
and report generation never reserve again and never touch NAMA inventory.

Counters (one source each, so they cannot drift):
* allowed   = nama_entitlement.attempts_allowed
* reserved  = nama_entitlement.attempts_used  (= number of attempt rows)
* completed = attempt rows with state 'completed'
* remaining = allowed - reserved

Integrity: UNIQUE (student, package, attempt_no), UNIQUE (student, storage_kind) and a
filtered UNIQUE index allowing one 'in_progress' attempt per student and package. On SQL
Server the entitlement row is read with UPDLOCK/HOLDLOCK, serialising starts.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any

from sqlalchemy import inspect, select, update
from sqlalchemy.orm import Session

import config
from helper import nama, nama_quality
from helper.db.sqlalchemy.models import (
    NamaEntitlement,
    NamaPackageAttempt,
    QuizAttempt,
    QuizLabel,
    Student,
    StudentPackageAccess,
    User,
)
from helper.db.sqlalchemy.queries.quiz import (
    get_attempt_for_user_kind_quiz,
    mark_attempt_finished,
    save_attempt,
    save_question_answer,
)
from helper.quiz.answer_store import encode_answer_value, normalize_answer_value
from helper.quiz.attempt_kind import storage_kind as make_storage_kind
from helper.quiz.quiz_data_extractor import (
    get_definition_version,
    get_quiz_info,
    get_quiz_table_info,
    get_scoring_version,
    is_acceptable_answer,
    opening_question_ids,
    real_question_ids,
    timeout_question_ids,
)

logger = logging.getLogger(__name__)

nama.MESSAGES.update(
    {
        "schema_missing": "ساختار پایگاه داده نما کامل نیست؛ با پشتیبانی تماس بگیرید.",
        "start_disabled": "اجازه شروع این آزمون برای شما فعال نیست.",
        "attempt_required": "لطفاً ابتدا آزمون را از فهرست آزمون‌ها شروع یا ادامه دهید.",
        "attempt_not_active": "این نوبت آزمون دیگر فعال نیست؛ صفحه را دوباره بارگذاری کنید.",
        "attempt_not_found": "نوبت آزمون موردنظر یافت نشد.",
        "invalid_quiz": "این پرسشنامه در این آزمون وجود ندارد؛ صفحه را دوباره بارگذاری کنید.",
        "invalid_question": "این سؤال متعلق به این پرسشنامه نیست؛ صفحه را دوباره بارگذاری کنید.",
        "timeout_not_allowed": "پایان زمان فقط برای آخرین بخش زمان‌دار پرسشنامه پذیرفته می‌شود.",
        "question_order": "پاسخ‌گویی به این پرسشنامه باید از اولین سؤال آن شروع شود؛ صفحه را دوباره بارگذاری کنید.",
        "quiz_completed": "این پرسشنامه قبلاً به پایان رسیده و قابل تغییر نیست.",
        "quiz_order": "ابتدا باید پرسشنامه قبلی را به پایان برسانید.",
        "not_converted": "انتقال داده‌های قبلی به نما هنوز تأیید نشده است؛ با پشتیبانی تماس بگیرید.",
    }
)

# Completed once in total per student. Every other assessment may be repeated within its quota, but
# each next attempt needs the counselor's permission (NamaEntitlement.restart_after_attempt).
SINGLE_COMPLETION = frozenset({"PSY_MBTI", "PSY_NEO", "PSY_EQ_IQ", "PSY_NEEDS", "PSY_GARDNER"})

REPORT_WAITING = ("pending", "queued")
STALE_PENDING_SECONDS = 120


# --------------------------------------------------------------------------- schema guard

_schema_ok = False


def schema_ready(engine) -> bool:
    """True when every NAMA table and later column exists; NAMA refuses to act on an incomplete schema."""
    global _schema_ok
    if _schema_ok:
        return True
    from helper.db.nama_migration import REQUIRED_TABLES

    inspector = inspect(engine)
    _schema_ok = (
        all(inspector.has_table(name) for name in REQUIRED_TABLES)
        and inspector.has_table("student_games_access")
        and any(column["name"] == "restart_after_attempt" for column in inspector.get_columns("nama_entitlement"))
    )
    return _schema_ok


_ready = False


def readiness(engine) -> str | None:
    """None when NAMA may run here, else the blocking reason.

    Ready means: every NAMA table exists **and** the legacy conversion of this database was
    applied and verified (``nama_conversion_run.state = 'verified'``, NAMA-04). Schema alone
    is not enough, so NAMA can't start on a half-migrated database.
    """
    global _ready
    if _ready:
        return None
    if not schema_ready(engine):
        return "schema_missing"
    from sqlalchemy.orm import Session as OrmSession

    from helper.db.sqlalchemy.models import NamaConversionRun

    with OrmSession(engine) as session:
        verified = session.execute(
            select(NamaConversionRun.id).where(NamaConversionRun.state == "verified")
        ).first()
    if verified is None:
        return "not_converted"
    _ready = True
    return None


def require_ready(engine_factory) -> None:
    """Startup gate for the API and the scheduler: refuse to run NAMA on an unready database."""
    if not config.NAMA_ENABLED:
        return
    reason = readiness(engine_factory())
    if reason is not None:
        raise RuntimeError(f"AG_NAMA_ENABLED is set but this database is not NAMA-ready: {reason}")


# --------------------------------------------------------------------------- definitions


def package_quiz_ids(package_name: str) -> list[int]:
    return sorted(int(item["id"]) for item in (get_quiz_table_info(kind=package_name) or []))


def quiz_question_ids(package_name: str, quiz_id: int) -> list[int]:
    info = get_quiz_info(quiz_id=quiz_id, kind=package_name) or {}
    return sorted(
        int(question["question_id"])
        for section in info.get("sections", [])
        for question in section.get("questions", [])
        if question.get("question_id") is not None
    )


def _package(value: Any) -> str:
    package_name = str(value or "").strip().upper()
    if package_name not in nama.registry_packages():
        raise nama.NamaError("invalid", "unknown package")
    return package_name


# --------------------------------------------------------------------------- reads


def view(attempt: NamaPackageAttempt) -> dict[str, Any]:
    return {
        "attempt_id": attempt.id,
        "package": attempt.package_name,
        "attempt_no": attempt.attempt_no,
        "state": attempt.state,
        "started_at": attempt.started_at,
        "completed_at": attempt.completed_at,
        "report_status": attempt.report_status,
    }


def attempts_of(session: Session, stu_user_id: int, package_name: str | None = None) -> list[NamaPackageAttempt]:
    statement = select(NamaPackageAttempt).where(NamaPackageAttempt.stu_user_id == stu_user_id)
    if package_name:
        statement = statement.where(NamaPackageAttempt.package_name == package_name)
    return list(
        session.execute(statement.order_by(NamaPackageAttempt.package_name, NamaPackageAttempt.attempt_no)).scalars()
    )


def _open_attempt(session: Session, stu_user_id: int, package_name: str) -> NamaPackageAttempt | None:
    return (
        session.execute(
            select(NamaPackageAttempt).where(
                NamaPackageAttempt.stu_user_id == stu_user_id,
                NamaPackageAttempt.package_name == package_name,
                NamaPackageAttempt.state == "in_progress",
            )
        )
        .scalars()
        .first()
    )


def _owned_attempt(session: Session, stu_user_id: int, package_name: str, attempt_id: Any) -> NamaPackageAttempt:
    try:
        attempt_id = int(attempt_id)
    except (TypeError, ValueError):
        raise nama.NamaError("invalid", "attempt_id must be an integer") from None
    attempt = session.get(NamaPackageAttempt, attempt_id)
    # Same answer for another student's attempt as for a missing one.
    if attempt is None or attempt.stu_user_id != stu_user_id or attempt.package_name != package_name:
        raise nama.NamaError("attempt_not_found")
    return attempt


def _start_flag(session: Session, stu_user_id: int, package_name: str) -> int:
    value = session.execute(
        select(StudentPackageAccess.permission).where(
            StudentPackageAccess.stu_user_id == stu_user_id,
            StudentPackageAccess.package_name == package_name,
        )
    ).scalar_one_or_none()
    return int(value or 0)


def _report_flag(session: Session, stu_user_id: int, package_name: str) -> int:
    value = session.execute(
        select(StudentPackageAccess.limit).where(
            StudentPackageAccess.stu_user_id == stu_user_id,
            StudentPackageAccess.package_name == package_name,
        )
    ).scalar_one_or_none()
    return int(value or 0)


def _locked_entitlement(session: Session, stu_user_id: int, package_name: str) -> NamaEntitlement:
    statement = select(NamaEntitlement).where(
        NamaEntitlement.stu_user_id == stu_user_id, NamaEntitlement.package_name == package_name
    )
    row = session.execute(nama._locked(statement, NamaEntitlement)).scalars().first()
    if row is None or row.attempts_allowed <= 0:
        raise nama.NamaError("not_entitled")
    return row


def last_completed_no(attempts: list[NamaPackageAttempt]) -> int | None:
    return max((attempt.attempt_no for attempt in attempts if attempt.state == "completed"), default=None)


def start_state(entitlement: NamaEntitlement, attempts: list[NamaPackageAttempt]) -> str:
    """What starting this package means now, apart from the start flag.

    in_progress        resume the unfinished attempt; always allowed, its quota is already reserved
    single_completion  completed, and this package is completed only once
    quota_exhausted    no attempt left
    restart_required   completed, and the counselor has not enabled the next attempt
    available          a new attempt may start
    """
    if any(attempt.state == "in_progress" for attempt in attempts):
        return "in_progress"
    done = last_completed_no(attempts)
    if done is not None and entitlement.package_name in SINGLE_COMPLETION:
        return "single_completion"
    if entitlement.attempts_used >= entitlement.attempts_allowed:
        return "quota_exhausted"
    if done is not None and entitlement.restart_after_attempt != done:
        return "restart_required"
    return "available"


def usable_attempts(entitlement: NamaEntitlement) -> int:
    """Attempts that can still be started one day. The stored quota is not changed."""
    allowed = entitlement.attempts_allowed
    if entitlement.package_name in SINGLE_COMPLETION:
        allowed = min(allowed, 1)
    return max(allowed - entitlement.attempts_used, 0)


# --------------------------------------------------------------------------- legacy adoption


def adopt_legacy_attempt(session: Session, entitlement: NamaEntitlement) -> NamaPackageAttempt | None:
    """Represent quiz rows that predate NAMA attempts as attempt 1 (deterministic backfill).

    Applies only when the student has no attempt rows for the package but has quiz rows under
    the plain package key (e.g. a migrated AG/SCL student). The attempt keeps the old state;
    a completed one is never reopened. Quota counts it once.
    """
    stu_user_id, package_name = entitlement.stu_user_id, entitlement.package_name
    if attempts_of(session, stu_user_id, package_name):
        return None
    rows = session.execute(
        select(QuizAttempt.quiz_id, QuizAttempt.state, QuizAttempt.created_time, QuizAttempt.edited_time).where(
            QuizAttempt.user_id == stu_user_id, QuizAttempt.quiz_kind == package_name
        )
    ).all()
    if not rows:
        return None
    done = {int(row.quiz_id) for row in rows if int(row.state or 0) == 2}
    completed = set(package_quiz_ids(package_name)) <= done
    if entitlement.attempts_used < 1:
        nama.reserve_attempt(session, stu_user_id, package_name)
    attempt = NamaPackageAttempt(
        stu_user_id=stu_user_id,
        package_name=package_name,
        attempt_no=1,
        storage_kind=package_name,
        entitlement_id=entitlement.id,
        origin="legacy_adopted",
        state="completed" if completed else "in_progress",
        started_at=min((row.created_time for row in rows if row.created_time), default=None),
        completed_at=max((row.edited_time for row in rows if row.edited_time), default=None) if completed else None,
        report_status="none",  # historical reports keep their existing status sources
    )
    session.add(attempt)
    session.flush()
    return attempt


# --------------------------------------------------------------------------- start / resume


def start_attempt(session: Session, stu_user_id: int, package_name: Any) -> dict[str, Any]:
    """Resume the unfinished attempt, or reserve quota and create the next one."""
    package_name = _package(package_name)
    entitlement = _locked_entitlement(session, stu_user_id, package_name)
    if _start_flag(session, stu_user_id, package_name) != 1:
        raise nama.NamaError("start_disabled")
    adopt_legacy_attempt(session, entitlement)
    current = _open_attempt(session, stu_user_id, package_name)
    if current is not None:
        return {**view(current), "resumed": True}
    # The entitlement row is locked above, so two starts can never pass this check together.
    state = start_state(entitlement, attempts_of(session, stu_user_id, package_name))
    if state != "available":
        raise nama.NamaError(state)
    attempt_no = nama.reserve_attempt(session, stu_user_id, package_name)  # raises quota_exhausted
    attempt = NamaPackageAttempt(
        stu_user_id=stu_user_id,
        package_name=package_name,
        attempt_no=attempt_no,
        storage_kind=make_storage_kind(package_name, attempt_no),
        entitlement_id=entitlement.id,
        origin="nama",
        state="in_progress",
        started_at=datetime.now(),
        report_status="none",
    )
    session.add(attempt)
    session.flush()  # the unique indexes stop a concurrent duplicate here; everything rolls back
    return {**view(attempt), "resumed": False}


def attempt_for_read(
    session: Session, stu_user_id: int, package_name: str, attempt_id: Any = None
) -> NamaPackageAttempt | None:
    """The attempt a quiz page shows: the requested one, else the unfinished one, else the latest."""
    if attempt_id not in (None, ""):
        return _owned_attempt(session, stu_user_id, package_name, attempt_id)
    entitlement = (
        session.execute(
            select(NamaEntitlement).where(
                NamaEntitlement.stu_user_id == stu_user_id, NamaEntitlement.package_name == package_name
            )
        )
        .scalars()
        .first()
    )
    if entitlement is not None:
        adopt_legacy_attempt(session, entitlement)
    attempts = attempts_of(session, stu_user_id, package_name)
    current = next((attempt for attempt in attempts if attempt.state == "in_progress"), None)
    return current or (attempts[-1] if attempts else None)


# --------------------------------------------------------------------------- answers and completion


def submit_answer(session: Session, user_info: dict, request_data: dict) -> dict[str, Any]:
    """Store one answer in the student's active attempt. Returns the attempt and completion."""
    stu_user_id = int(user_info["user_id"])
    package_name = _package(request_data.get("quiz_kind"))
    if _start_flag(session, stu_user_id, package_name) != 1:
        raise nama.NamaError("start_disabled")
    try:
        quiz_id = int(request_data["quiz_id"])
        question_id = int(request_data["question_Number"])
    except (KeyError, TypeError, ValueError):
        raise nama.NamaError("invalid", "quiz_id and question_Number are required") from None

    attempt_id = request_data.get("attempt_id")
    if attempt_id not in (None, ""):
        attempt = _owned_attempt(session, stu_user_id, package_name, attempt_id)
        if attempt.state != "in_progress":
            raise nama.NamaError("attempt_not_active")
    else:
        attempt = attempt_for_read(session, stu_user_id, package_name)
        if attempt is None:
            # First attempt of a package: an older client may start it implicitly.
            started = start_attempt(session, stu_user_id, package_name)
            attempt = session.get(NamaPackageAttempt, started["attempt_id"])
        elif attempt.state != "in_progress":
            raise nama.NamaError("attempt_required")
        elif attempt.attempt_no > 1:
            # Later attempts must be named, so a stale page of an earlier attempt can't write here.
            raise nama.NamaError("attempt_required")

    quiz_ids = package_quiz_ids(package_name)
    if quiz_id not in quiz_ids:
        raise nama.NamaError("invalid_quiz")
    definition = get_quiz_info(quiz_id=quiz_id, kind=package_name)
    questions = quiz_question_ids(package_name, quiz_id)
    timed_out = bool(request_data.get("state"))
    if question_id not in questions:
        raise nama.NamaError("invalid_question")
    if timed_out and question_id not in timeout_question_ids(definition):
        raise nama.NamaError("timeout_not_allowed")

    kind = attempt.storage_kind
    row = get_attempt_for_user_kind_quiz(session=session, user_id=stu_user_id, quiz_kind=kind, quiz_id=quiz_id)
    if row is not None and int(row["state"] or 0) == 2:
        if timed_out:  # a retry of a timeout whose reply was lost: already finished, nothing to write
            return {**view(attempt), "completed_now": False, "timed_out": True}
        raise nama.NamaError("quiz_completed")
    if row is None:
        earlier = [item for item in quiz_ids if item < quiz_id]
        if earlier:
            previous = get_attempt_for_user_kind_quiz(
                session=session, user_id=stu_user_id, quiz_kind=kind, quiz_id=earlier[-1]
            )
            if previous is None or int(previous["state"] or 0) != 2:
                raise nama.NamaError("quiz_order")
        if not timed_out and question_id not in opening_question_ids(definition):
            raise nama.NamaError("question_order")
        student = session.get(Student, stu_user_id)
        row = save_attempt(
            session=session,
            user_id=stu_user_id,
            quiz_kind=kind,
            quiz_id=quiz_id,
            definition_version=get_definition_version(package_name),
            scoring_version=get_scoring_version(package_name),
            state=1,
            owner_user_id=student.owner_user_id if student else None,
            consultant_user_id=student.consultant_user_id if student else None,
        )

    answer = normalize_answer_value(request_data.get("question_Answer"))
    # On a timeout the client sends the selection the student had not submitted yet: keep it when
    # it is a complete answer, and never let an empty or invalid one replace a stored answer.
    if not timed_out or is_acceptable_answer(definition, question_id, answer):
        save_question_answer(
            session=session, attempt=row, question_id=question_id, answer_value=encode_answer_value(answer)
        )
    if timed_out or question_id == real_question_ids(definition)[-1]:
        mark_attempt_finished(session=session, user_id=stu_user_id, quiz_kind=kind, quiz_id=quiz_id)

    completed_now = complete_if_done(session, attempt)
    return {**view(attempt), "completed_now": completed_now, "timed_out": timed_out}


def complete_if_done(session: Session, attempt: NamaPackageAttempt) -> bool:
    """Mark the attempt completed once every questionnaire is done. Exactly one caller wins."""
    done = {
        int(quiz_id)
        for quiz_id in session.execute(
            select(QuizAttempt.quiz_id).where(
                QuizAttempt.user_id == attempt.stu_user_id,
                QuizAttempt.quiz_kind == attempt.storage_kind,
                QuizAttempt.state == 2,
            )
        ).scalars()
    }
    if not set(package_quiz_ids(attempt.package_name)) <= done:
        return False
    now = datetime.now()
    result = session.execute(
        update(NamaPackageAttempt)
        .where(NamaPackageAttempt.id == attempt.id, NamaPackageAttempt.state == "in_progress")
        .values(
            state="completed",
            completed_at=now,
            report_status="pending",  # the outbox: the job is owed until it is queued
            report_requested_at=now,
            report_updated_at=now,
        )
    )
    session.flush()
    session.refresh(attempt)
    return result.rowcount == 1


# --------------------------------------------------------------------------- report jobs


def _redis_client():
    import redis

    return redis.Redis(
        host=config.REDIS_HOST,
        port=config.REDIS_PORT,
        password=config.REDIS_PASSWORD or None,
        db=config.REDIS_DB,
        decode_responses=True,
    )


def job_payload(attempt: NamaPackageAttempt) -> str:
    return json.dumps(
        {
            "user_id": str(attempt.stu_user_id),
            "kind": attempt.package_name,
            "attempt_id": attempt.id,
            "attempt_no": attempt.attempt_no,
        }
    )


def enqueue_report(attempt_id: int, session_factory: Callable, redis_factory: Callable | None = None) -> bool:
    """Publish the job of a completed attempt after its transaction committed.

    If Redis fails the attempt stays 'pending' and ``requeue_pending`` publishes it later;
    a job delivered twice just regenerates the same attempt's set.
    """
    with session_factory() as session:
        attempt = session.get(NamaPackageAttempt, attempt_id)
        if attempt is None or attempt.report_status not in REPORT_WAITING:
            return False
        payload = job_payload(attempt)
        phone = session.execute(select(User.phone).where(User.user_id == attempt.stu_user_id)).scalar_one_or_none()
    try:
        (redis_factory or _redis_client)().rpush(config.REDIS_QUEUE_NAME, payload)
    except Exception:
        logger.exception("Report job for attempt %s stays pending until requeued", attempt_id)
        return False
    with session_factory() as session:
        now = datetime.now()
        session.execute(
            update(NamaPackageAttempt)
            .where(NamaPackageAttempt.id == attempt_id, NamaPackageAttempt.report_status.in_(REPORT_WAITING))
            .values(report_status="queued", report_enqueued_at=now, report_updated_at=now)
        )
        from helper.db.sqlalchemy.queries.students import create_redis_log

        attempt = session.get(NamaPackageAttempt, attempt_id)
        create_redis_log(
            session=session,
            user_id=attempt.stu_user_id,
            kind=attempt.package_name,
            result=f"attempt {attempt.attempt_no} added to queue",
            phone=phone,
        )
    return True


def requeue_pending(
    session_factory: Callable, redis_factory: Callable | None = None, *, older_than: int = STALE_PENDING_SECONDS
) -> int:
    """Publish completed attempts whose job was never queued (crash or Redis outage)."""
    cutoff = datetime.now() - timedelta(seconds=older_than)
    with session_factory() as session:
        ids = list(
            session.execute(
                select(NamaPackageAttempt.id).where(
                    NamaPackageAttempt.report_status == "pending",
                    NamaPackageAttempt.report_requested_at <= cutoff,
                )
            ).scalars()
        )
    return sum(1 for attempt_id in ids if enqueue_report(attempt_id, session_factory, redis_factory))


def job_attempt(session: Session, user_id: Any, package_name: str, attempt_id: Any) -> NamaPackageAttempt:
    """The attempt a queued job refers to, checked against the job's student and package."""
    attempt = session.get(NamaPackageAttempt, int(attempt_id))
    if attempt is None or attempt.stu_user_id != int(user_id) or attempt.package_name != package_name.upper():
        raise ValueError("report job does not match its attempt")
    if attempt.state != "completed":
        raise ValueError("report job for an attempt that is not completed")
    return attempt


def legacy_job_attempt(session: Session, user_id: Any, package_name: str) -> NamaPackageAttempt | None:
    """A payload without attempt id is attempt 1 (its plain package key)."""
    return (
        session.execute(
            select(NamaPackageAttempt).where(
                NamaPackageAttempt.stu_user_id == int(user_id),
                NamaPackageAttempt.package_name == package_name.upper(),
                NamaPackageAttempt.attempt_no == 1,
            )
        )
        .scalars()
        .first()
    )


def set_report_status(session: Session, attempt_id: int, status: str) -> None:
    session.execute(
        update(NamaPackageAttempt)
        .where(NamaPackageAttempt.id == attempt_id)
        .values(report_status=status, report_updated_at=datetime.now())
    )
    session.flush()


def bind_runtime(provider, attempt: NamaPackageAttempt | None):
    """Runtime provider scoring only the given attempt's answers (PSY) and carrying it."""
    if attempt is None:
        return provider
    from quiz_packages.psy import provider as psy_provider

    if attempt.attempt_no == 1:
        return replace(provider, attempt=attempt)
    scorer = provider.scorer
    if getattr(scorer, "func", None) is not psy_provider._score_user:
        raise ValueError("only PSY packages have more than one attempt")
    return replace(
        provider,
        scorer=partial(psy_provider._score_user, provider.package_name, storage_kind=attempt.storage_kind),
        attempt=attempt,
    )


def earlier_results(session: Session, attempt: NamaPackageAttempt) -> list[dict[str, Any]]:
    """Completed earlier attempts of the same package, oldest first (never later ones)."""
    rows = session.execute(
        select(NamaPackageAttempt, QuizLabel)
        .join(
            QuizLabel,
            (QuizLabel.user_id == NamaPackageAttempt.stu_user_id)
            & (QuizLabel.quiz_kind == NamaPackageAttempt.storage_kind),
        )
        .where(
            NamaPackageAttempt.stu_user_id == attempt.stu_user_id,
            NamaPackageAttempt.package_name == attempt.package_name,
            NamaPackageAttempt.attempt_no < attempt.attempt_no,
            NamaPackageAttempt.state == "completed",
        )
        .order_by(NamaPackageAttempt.attempt_no)
    ).all()
    results = []
    for earlier, label in rows:
        metadata = json.loads(label.metadata_json or "{}")
        results.append(
            {
                "attempt_no": earlier.attempt_no,
                "date": earlier.completed_at,
                "labels": json.loads(label.labels_json or "{}"),
                "answers": metadata.get("answers"),
                "legacy_history": metadata.get("history") or [] if earlier.attempt_no == 1 else [],
            }
        )
    return results


# --------------------------------------------------------------------------- history and downloads

_FILE_STATUS = {
    "pending": "queued",
    "queued": "queued",
    "generating": "generating",
    "failed": "failed",
    "ready": "file_missing",  # only when the file is not there
    "none": "not_requested",
}


def report_files(
    attempt: NamaPackageAttempt, phone: str, file_exists: Callable[[str, str, str], bool]
) -> list[dict[str, Any]]:
    """Every PDF this PSY attempt should have, with its real state. For managers only.

    The state is the one the download route acts on: while a set is being made an older file is
    not offered, and a failed job with an older complete set still offers that set.
    """
    from helper.constants import PSY_PACKAGE_TITLES
    from helper.psy_reports import REPORT_FILES
    from helper.report_catalog import PSY_REPORT_KINDS, REPORT_STATUS_MESSAGES

    name = attempt.package_name
    title = PSY_PACKAGE_TITLES.get(name, name)
    entries = []
    for key, file_name in REPORT_FILES.get(name, {}).items():
        if attempt.state != "completed":
            status = "quiz_incomplete"
        elif attempt.report_status not in ("pending", "queued", "generating") and file_exists(
            attempt.storage_kind, file_name, phone
        ):
            status = "ready"
        else:
            status = _FILE_STATUS[attempt.report_status]
        kind = PSY_REPORT_KINDS[key]
        entries.append(
            {
                "report": key,
                "title": kind["title"].format(title=title),
                "file_name": file_name,
                "download_name": f"{kind['download'].format(title=title)}.pdf",
                "download_action": f"get_psy_pdf/{phone}/{name}/{key}",
                "attempt_no": attempt.attempt_no,
                "status": status,
                "status_message": REPORT_STATUS_MESSAGES[status],
                "can_download": status == "ready",
            }
        )
    return entries


def history(
    session: Session,
    stu_user_id: int,
    *,
    package_name: str | None = None,
    phone: str,
    include_reports: bool,
    file_exists: Callable[[str, str, str], bool],
    student_api: bool,
) -> dict[str, Any]:
    """Per-package attempts with their report files; files only for authorised viewers.

    The student API lists only the student's own report kinds; advisor-only kinds (summary,
    protocols, family, teacher, parent) are for managers, as in the report catalog.
    """
    from helper.psy_reports import REPORT_FILES
    from helper.report_catalog import PSY_REPORT_KINDS

    entitlements = {
        row.package_name: row
        for row in session.execute(select(NamaEntitlement).where(NamaEntitlement.stu_user_id == stu_user_id)).scalars()
    }
    if package_name:
        package_name = _package(package_name)
        entitlements = {name: row for name, row in entitlements.items() if name == package_name}
    packages = []
    for name, entitlement in sorted(entitlements.items()):
        if student_api and _start_flag(session, stu_user_id, name) != 1:
            # Hidden from the student while the start flag is off; the history is kept as is.
            continue
        adopt_legacy_attempt(session, entitlement)
        attempts = attempts_of(session, stu_user_id, name)
        report_allowed = include_reports and (not student_api or _report_flag(session, stu_user_id, name) == 1)
        # NAMA-10: response-quality indicators are for authorised managers only, never students.
        quality = (
            {}
            if student_api
            else nama_quality.views_for(session, (item.id for item in attempts if item.state == "completed"))
        )
        items = []
        for attempt in attempts:
            item = view(attempt)
            if attempt.id in quality:
                item["quality"] = quality[attempt.id]
            reports = []
            if report_allowed and attempt.state == "completed" and name in REPORT_FILES:
                for report_key, file_name in REPORT_FILES[name].items():
                    if student_api and PSY_REPORT_KINDS.get(report_key, {}).get("advisor", True):
                        continue
                    if file_exists(attempt.storage_kind, file_name, phone):
                        reports.append(
                            {
                                "report": report_key,
                                "file_name": file_name,
                                "download_action": f"get_psy_pdf/{phone}/{name}/{report_key}",
                                "attempt_no": attempt.attempt_no,
                            }
                        )
            item["reports"] = reports
            if not student_api:
                item["report_files"] = report_files(attempt, phone, file_exists)
            items.append(item)
        completed = sum(1 for attempt in attempts if attempt.state == "completed")
        in_progress = sum(1 for attempt in attempts if attempt.state == "in_progress")
        state = start_state(entitlement, attempts)
        start = _start_flag(session, stu_user_id, name)
        if student_api and state == "restart_required":
            start = 0  # to the student this is the same as "waiting for the counselor"
        packages.append(
            {
                "package": name,
                "single_completion": name in SINGLE_COMPLETION,
                "start_state": state,
                "attempts_allowed": entitlement.attempts_allowed,
                "attempts_reserved": entitlement.attempts_used,
                "attempts_completed": completed,
                "attempts_in_progress": in_progress,
                "attempts_remaining": usable_attempts(entitlement),
                "start": start,
                "report": _report_flag(session, stu_user_id, name),
                "attempts": items,
            }
        )
    return {"stu_id": stu_user_id, "packages": packages}


def download_attempt(
    session: Session, stu_user_id: int, package_name: str, attempt_no: Any
) -> NamaPackageAttempt | None:
    """Server-side attempt for a download: the requested number, else the latest completed one.

    ``None`` means the package has no NAMA attempts (historical attempt-1 reports).
    """
    attempts = [attempt for attempt in attempts_of(session, stu_user_id, package_name) if attempt.state == "completed"]
    if attempt_no in (None, ""):
        return attempts[-1] if attempts else None
    try:
        number = int(attempt_no)
    except (TypeError, ValueError):
        raise nama.NamaError("attempt_not_found") from None
    for attempt in attempts:
        if attempt.attempt_no == number:
            return attempt
    if number == 1 and not attempts_of(session, stu_user_id, package_name):
        return None
    raise nama.NamaError("attempt_not_found")
