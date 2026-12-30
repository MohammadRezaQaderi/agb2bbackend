"""What staff may see and do (games/access.py holds the rules). Ownership is checked on every call."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from games import analytics, safety
from games.access import COUNSELORS, staff_scope
from games.catalog import GAMES, WORLDS
from games.models import Approval, Assignment, PrivateNote, Progress, Round, utcnow
from games.service import GameError, _iso, game_of, progress_view, transactional

MAX_ASSIGNED = 3
CHAPTER_NOTES = {
    "a4": "قدم‌های واقعی دشوارتر؛ مثل ارائه یا آزمون آزمایشی. دانش‌آموز پیش‌بینی و نتیجه واقعی را ثبت می‌کند.",
    "e3": "چالش‌های جسارت در جمع؛ مثل داوطلب شدن یا ارائه کوتاه. هیچ قدمی پرخطر یا پرهزینه نیست.",
    "o1": "ماندن طولانی‌تر کنار یک صحنه نامرتب بدون مرتب کردن آن. برای تمرین با همراهی مشاور.",
    "d2": "هفته‌های پیشرفته فعالیت روزانه با کارهای بلندتر.",
}


def _student(session: Session, user_info: dict, student_id):
    from helper.db.sqlalchemy.models import Student

    if isinstance(student_id, str) and student_id.isdigit():
        student_id = int(student_id)
    if isinstance(student_id, bool) or not isinstance(student_id, int):
        raise GameError("دانش‌آموز پیدا نشد.", "unknown_student")
    row = session.execute(select(Student.user_id, Student.first_name, Student.last_name, Student.education_level,
                                 Student.education_field)
                          .where(Student.user_id == student_id, staff_scope(user_info))).first()
    if row is None:  # same answer for "not yours" and "does not exist"
        raise GameError("دانش‌آموز پیدا نشد.", "unknown_student")
    return row


def _pending(user_ids):
    return (Approval.user_id.in_(user_ids), Approval.approved_at.is_(None), Approval.revoked_at.is_(None))


@transactional
def student_summary(session: Session, user_info: dict, data: dict) -> dict:
    from helper.db.sqlalchemy.models import Student

    try:
        page = max(1, int(data.get("page") or 1))
        size = max(5, min(50, int(data.get("page_size") or 20)))
    except (TypeError, ValueError):
        page, size = 1, 20
    where = [staff_scope(user_info)]
    search = " ".join(str(data.get("search") or "").split())[:60]
    for word in search.split():
        literal = word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_").replace("[", "\\[")
        where.append(or_(Student.first_name.ilike(f"%{literal}%", escape="\\"),
                         Student.last_name.ilike(f"%{literal}%", escape="\\")))
    total = session.scalar(select(func.count()).select_from(Student).where(*where))
    since = utcnow() - timedelta(days=7)
    waiting = (select(Approval.user_id, func.count().label("n"))
               .where(Approval.approved_at.is_(None), Approval.revoked_at.is_(None)).group_by(Approval.user_id).subquery())
    recent = (select(Progress.user_id, func.max(Progress.last_played_at).label("last")).group_by(Progress.user_id).subquery())
    rows = session.execute(
        select(Student.user_id, Student.first_name, Student.last_name, Student.education_level, Student.education_field,
               waiting.c.n, recent.c.last)
        .outerjoin(waiting, waiting.c.user_id == Student.user_id)
        .outerjoin(recent, recent.c.user_id == Student.user_id)
        .where(*where)
        .order_by(*([func.coalesce(waiting.c.n, 0).desc()] if user_info.get("role") in COUNSELORS else []),
                  func.coalesce(recent.c.last, utcnow() - timedelta(days=36500)).desc(),
                  Student.last_name, Student.user_id)
        .offset((page - 1) * size).limit(size)).all()
    ids = [row.user_id for row in rows]
    week: dict[int, dict] = {i: {"days": set(), "ms": 0, "games": set()} for i in ids}
    if ids:
        for user_id, game_id, finished, ms in session.execute(
                select(Round.user_id, Round.game_id, Round.finished_at, Round.duration_ms).where(
                    Round.user_id.in_(ids), Round.status == "finished", Round.outcome != "invalid",
                    Round.finished_at >= since)):
            week[user_id]["days"].add((finished + timedelta(hours=3, minutes=30)).date())
            week[user_id]["ms"] += min(ms or 0, 900000)
            week[user_id]["games"].add(game_id)
    counsels = user_info.get("role") in COUNSELORS
    return {
        "page": page, "page_size": size, "total": total, "can_counsel": counsels,
        "pending_total": 0 if not counsels else session.scalar(select(func.count()).select_from(Approval).where(
            *_pending(select(Student.user_id).where(staff_scope(user_info))))),
        "students": [{
            "id": r.user_id, "name": f"{r.first_name or ''} {r.last_name or ''}".strip() or "بدون نام",
            "level": r.education_level, "field": r.education_field, "active_days": len(week[r.user_id]["days"]),
            "minutes": round(week[r.user_id]["ms"] / 60000), "games": sorted(week[r.user_id]["games"]),
            "pending": (r.n or 0) if counsels else 0, "last": _iso(r.last)} for r in rows],
    }


@transactional
def student_detail(session: Session, user_info: dict, data: dict) -> dict:
    student = _student(session, user_info, data.get("student_id"))
    user_id = student.user_id
    rows = {r.game_id: r for r in session.scalars(select(Progress).where(Progress.user_id == user_id))}
    since = utcnow() - timedelta(days=28)
    rounds = session.execute(
        select(Round.game_id, Round.stage, Round.accuracy, Round.outcome, Round.duration_ms, Round.finished_at)
        .where(Round.user_id == user_id, Round.status == "finished", Round.finished_at >= since)
        .order_by(Round.finished_at)).all()
    days, trend, invalid = {}, {}, 0
    for item in rounds:
        if item.outcome == "invalid":
            invalid += 1
            continue
        key = (item.finished_at + timedelta(hours=3, minutes=30)).date().isoformat()
        days[key] = days.get(key, 0) + min(item.duration_ms or 0, 900000) / 60000
        if not GAMES[item.game_id].calm:  # accuracy means nothing in the wellbeing worlds
            trend.setdefault(item.game_id, []).append(round(float(item.accuracy or 0), 3))
    detail = {
        "student": {"id": user_id, "name": f"{student.first_name or ''} {student.last_name or ''}".strip() or "بدون نام",
                    "level": student.education_level, "field": student.education_field},
        "can_counsel": user_info.get("role") in COUNSELORS,
        "games": [{"id": g.id, "name": g.name, "world": g.world, "skill": g.skill, "calm": g.calm,
                   "progress": progress_view(g, rows[g.id]), "trend": trend.get(g.id, [])[-14:]}
                  for g in GAMES.values() if g.id in rows and rows[g.id].rounds_count],
        "days": [{"day": key, "minutes": round(value, 1)} for key, value in sorted(days.items())],
        "invalid_rounds": invalid,
    }
    if detail["can_counsel"]:
        detail |= _counselor_part(session, int(user_info["user_id"]), user_id)
    return detail


def _counselor_part(session: Session, counselor_id: int, user_id: int) -> dict:
    """Only for the student's own counselor. A note is here only when the student shared it with this very person."""
    shared = session.scalars(select(PrivateNote).where(
        PrivateNote.user_id == user_id, PrivateNote.shared_with_user_id == counselor_id, PrivateNote.deleted_at.is_(None))
        .order_by(PrivateNote.created_time.desc()).limit(50)).all()
    return {
        "needs_talk": safety.lock_state(safety.read_signals(session, user_id)) == safety.LOCKED,
        "assigned": list(session.scalars(select(Assignment.game_id).where(Assignment.user_id == user_id,
                                                                          Assignment.removed_at.is_(None)))),
        "approvals": [_approval_view(a) for a in session.scalars(select(Approval).where(Approval.user_id == user_id))],
        "notes": [{"id": n.id, "game": GAMES[n.game_id].name if n.game_id in GAMES else "", "body": n.body,
                   "at": _iso(n.created_time)} for n in shared],
        "catalog": [{"id": g.id, "name": g.name, "world": WORLDS[g.world]["name"], "skill": g.skill} for g in GAMES.values()],
    }


def _approval_view(row: Approval) -> dict:
    game = GAMES[row.game_id]
    state = "revoked" if row.revoked_at else "open" if row.approved_at else "waiting"
    return {"game_id": game.id, "game": game.name, "chapter": row.chapter, "state": state,
            "about": CHAPTER_NOTES.get(game.id, f"فصل {row.chapter} از بازی «{game.name}»؛ تمرین {game.skill}."),
            "requested_at": _iso(row.requested_at), "approved_at": _iso(row.approved_at)}


@transactional
def approval_list(session: Session, user_info: dict, data: dict) -> dict:
    from helper.db.sqlalchemy.models import Student

    rows = session.execute(
        select(Approval, Student.first_name, Student.last_name).join(Student, Student.user_id == Approval.user_id)
        .where(staff_scope(user_info)).order_by(Approval.approved_at, Approval.requested_at.desc()).limit(200)).all()
    items = [{**_approval_view(a), "student_id": a.user_id, "name": f"{first or ''} {last or ''}".strip() or "بدون نام"}
             for a, first, last in rows if a.game_id in GAMES]
    order = {"waiting": 0, "open": 1, "revoked": 2}
    return {"items": sorted(items, key=lambda i: order[i["state"]])}


@transactional
def approval_set(session: Session, user_info: dict, data: dict) -> dict:
    student = _student(session, user_info, data.get("student_id"))
    game = game_of(data.get("game_id"))
    chapter = data.get("chapter")
    if isinstance(chapter, bool) or not isinstance(chapter, int) or not 1 <= chapter <= 10 or not game.guarded:
        raise GameError("این فصل پیدا نشد.", "bad_request")
    if not isinstance(data.get("open"), bool):
        raise GameError("باز یا بسته بودن فصل مشخص نیست.", "bad_request")
    row = session.scalars(select(Approval).where(Approval.user_id == student.user_id, Approval.game_id == game.id,
                                                 Approval.chapter == chapter)).first()
    if row is None:
        row = Approval(user_id=student.user_id, game_id=game.id, chapter=chapter, requested_at=utcnow())
        session.add(row)
    if data["open"]:
        row.approved_at, row.approved_by, row.revoked_at = utcnow(), int(user_info["user_id"]), None
    else:
        row.revoked_at = utcnow()
    session.flush()
    return _approval_view(row)


@transactional
def assign_set(session: Session, user_info: dict, data: dict) -> dict:
    student = _student(session, user_info, data.get("student_id"))
    wanted = data.get("games")
    if not isinstance(wanted, list) or len(set(map(str, wanted))) > MAX_ASSIGNED:
        raise GameError("حداکثر ۳ بازی می‌شود پیشنهاد داد.", "too_many")
    wanted = {game_of(item).id for item in wanted}
    now = utcnow()
    known = {a.game_id: a for a in session.scalars(select(Assignment).where(Assignment.user_id == student.user_id))}
    for game_id, row in known.items():
        if game_id not in wanted and row.removed_at is None:
            row.removed_at = now
    for game_id in wanted:
        row = known.get(game_id)
        if row is None:
            session.add(Assignment(user_id=student.user_id, game_id=game_id, assigned_by=int(user_info["user_id"])))
        elif row.removed_at is not None:
            row.removed_at, row.assigned_at, row.assigned_by = None, now, int(user_info["user_id"])
    return {"assigned": sorted(wanted)}


@transactional
def access_set(session: Session, user_info: dict, data: dict) -> dict:
    """Open or close the games for one student. Progress, coins and notes are never touched."""
    from helper.db.sqlalchemy.models import StudentGamesAccess

    student = _student(session, user_info, data.get("student_id"))
    enabled = data.get("enabled")
    if not isinstance(enabled, bool):
        raise GameError("روشن یا خاموش بودن بازی‌ها مشخص نیست.", "bad_request")
    row = session.get(StudentGamesAccess, student.user_id)
    if row is None:
        # Two first clicks at once: the primary key lets one win and @transactional repeats the other.
        row = StudentGamesAccess(stu_user_id=student.user_id)
        session.add(row)
    row.enabled, row.changed_by = enabled, int(user_info["user_id"])
    session.flush()
    return {"student_id": student.user_id, "enabled": enabled}


@transactional
def group_report(session: Session, user_info: dict, data: dict) -> dict:
    from helper.db.sqlalchemy.models import Student

    days = data.get("days") if data.get("days") in (7, 28, 90) else 28
    return analytics.group_report(session, select(Student.user_id).where(staff_scope(user_info)), days)

