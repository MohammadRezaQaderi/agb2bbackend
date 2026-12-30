"""Everything a student does in the games section. One request, one transaction."""

from __future__ import annotations

import json
import logging
import random
import re
import secrets
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from functools import wraps

from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from games import content, criteria, economy, engine, recommend, safety, settings
from games.access import counselor_of, games_switches, is_active_student
from games.catalog import (
    BENCHMARK_GAMES, CHALLENGE_GAMES, GAMES, STARTER_GAMES, WORLDS, Game, main_path_end, public_game,
)
from games.models import (
    Access, Approval, Assignment, Badge, Challenge, ChallengeEntry, ContentItem, DailyPlan, Inventory, PrivateNote,
    Profile, Progress, Reward, Round, utcnow,
)
from helper import service_errors
from helper.log_sanitizer import exception_text

logger = logging.getLogger(__name__)

SESSION_GAP = timedelta(hours=48)     # a dropped round may still arrive from an offline phone


class GameError(Exception):
    """A message the student may see."""

    def __init__(self, message: str, code: str = "error", data: dict | None = None):
        super().__init__(message)
        self.message, self.code, self.data = message, code, data or {}


@contextmanager
def _session():
    from helper.db.sqlalchemy.session import session_scope

    with session_scope() as session:
        yield session


def _retryable(error: Exception) -> bool:
    if isinstance(error, IntegrityError):
        return True
    text = str(getattr(error, "orig", error)).lower()
    return "deadlock" in text or "40001" in text or "database is locked" in text


def transactional(func_):
    """Run in one transaction; retry when two requests of the same student collide."""

    @wraps(func_)
    def wrapper(*args, **kwargs):
        for attempt in range(4):
            try:
                with _session() as session:
                    return func_(session, *args, **kwargs)
            except DBAPIError as error:
                if attempt == 3 or not _retryable(error):
                    raise
                time.sleep(0.03 * (attempt + 1) + random.random() * 0.03)
        return None

    return wrapper


@transactional
def require_active(session: Session, user_id: int) -> None:
    if not is_active_student(session, user_id):
        raise GameError("بازی‌ها فقط برای حساب فعال دانش‌آموز باز است.", "inactive")
    if not games_switches(session, [user_id]).get(user_id, True):
        # Checked on every request of the student. Nothing is deleted: progress is there again when it is on.
        raise GameError("مشاورت فعلاً بازی‌ها را برایت بسته است. پیشرفتت سر جایش می‌ماند.", "inactive")


# ---------------------------------------------------------------- helpers

def local_day(now: datetime | None = None) -> date:
    moment = (now or utcnow()).replace(tzinfo=timezone.utc)
    return moment.astimezone(settings.TIMEZONE).date()


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") + "Z" if value else None


def _dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _obj(raw: str | None) -> dict:
    return json.loads(raw) if raw else {}


def game_of(game_id) -> Game:
    game = GAMES.get(str(game_id or ""))
    if game is None:
        raise GameError("این بازی پیدا نشد.", "unknown_game")
    return game


def _lock(statement, model):
    """Row lock. On SQL Server with_for_update() is a no-op, so the table hint does the work."""
    return statement.with_hint(model, "WITH (UPDLOCK, HOLDLOCK)", dialect_name="mssql")


def locked_profile(session: Session, user_id: int) -> Profile:
    """Every write of a student starts by locking this row, so writes of one student never interleave."""
    profile = session.scalars(_lock(select(Profile).where(Profile.user_id == user_id), Profile)).first()
    if profile is None:
        profile = Profile(user_id=user_id)
        session.add(profile)
        session.flush()
    return profile


def get_progress(session: Session, user_id: int, game_id: str, *, create: bool = False) -> Progress | None:
    row = session.scalars(select(Progress).where(Progress.user_id == user_id, Progress.game_id == game_id)).first()
    if row is None and create:
        row = Progress(user_id=user_id, game_id=game_id)
        session.add(row)
        session.flush()
    return row


def _settings(profile: Profile | None) -> dict:
    return _obj(profile.settings_json) if profile else {}


def _student(session: Session, user_id: int) -> dict:
    from helper.db.sqlalchemy.models import Student

    row = session.execute(
        select(Student.first_name, Student.education_field)
        .where(Student.user_id == user_id)).first()
    if not row:
        return {"first_name": "", "field": None}
    return {"first_name": row.first_name or "", "field": row.education_field}


# ---------------------------------------------------------------- locks

def _approved(session: Session, user_id: int) -> set[tuple[str, int]]:
    rows = session.execute(select(Approval.game_id, Approval.chapter).where(
        Approval.user_id == user_id, Approval.approved_at.is_not(None), Approval.revoked_at.is_(None)))
    return {(row.game_id, row.chapter) for row in rows}


def _plan(session: Session, user_id: int) -> str:
    if not settings.PAYWALL:
        return "plus"
    row = session.get(Access, user_id)
    if row and row.plan_code != "free" and (row.valid_until is None or row.valid_until > utcnow()):
        return row.plan_code
    return "free"


FREE_CHAPTERS = 3


def chapter_lock(game: Game, chapter: int, *, lock: str, approved: set, plan: str, max_stage: int = 1) -> str | None:
    """None when open, otherwise: 'counsel' (start with the consultant) · 'special' · 'plan'."""
    limit = safety.chapter_limit(game, lock)
    is_approved = (game.id, chapter) in approved
    if chapter > limit and (lock == safety.LOCKED or not is_approved):
        return "counsel" if limit == 0 or lock == safety.LOCKED else "special"
    if game.counsel_from and chapter >= game.counsel_from and not is_approved:
        return "special"
    if plan == "free" and not game.calm:
        reached = engine.position(max_stage, game.per_ch).chapter
        if chapter > max(FREE_CHAPTERS, reached):
            return "plan"
    return None


LOCK_MESSAGES = {
    "counsel": "این سیاره را بهتر است با مشاورت شروع کنی.",
    "special": "این فصل، مسیر ویژه با مشاور است. درخواستش را بفرست تا برایت باز کند.",
    "plan": "این فصل با اشتراک پلاس باز می‌شود. هر چه تا امروز جلو رفته‌ای سر جایش است.",
}


def lock_payload(kind: str | None) -> dict | None:
    if not kind:
        return None
    payload = {"kind": kind, "message": LOCK_MESSAGES[kind]}
    if kind == "counsel":
        payload["contacts"] = settings.help_contacts()
        payload["hint"] = "با یک بزرگ‌تر مورد اعتماد حرف بزن."
    return payload


# ---------------------------------------------------------------- views

def progress_view(game: Game, row: Progress | None) -> dict:
    state = {"stage": 1, "max_stage": 1, "streak": 0, "stars": 0, "best": None, "rounds": 0, "last": None}
    if row:
        state.update(stage=row.stage, max_stage=row.max_stage, streak=row.streak, stars=row.stars_total,
                     best=float(row.best_score) if row.best_score is not None else None, rounds=row.rounds_count,
                     last=_iso(row.last_played_at))
    p = engine.position(state["stage"], game.per_ch)
    state.update(chapter=p.chapter, sub=p.sub, endless=p.endless, started=bool(row and row.rounds_count),
                 done_share=round(min(1.0, (state["max_stage"] - 1) / game.total), 4))
    state["resume"] = _has_resume(row)
    return state


def _has_resume(row: Progress | None) -> bool:
    return bool(row and row.resume_round_id and row.resume_json
                and (row.resume_expires_at is None or row.resume_expires_at > utcnow()))


def profile_view(profile: Profile | None, user_id: int) -> dict:
    xp = profile.xp if profile else 0
    week, days, weeks = economy.roll_week(profile.week_key if profile else None,
                                          profile.week_active_days if profile else 0,
                                          profile.streak_weeks if profile else 0, local_day())
    return {
        "nickname": profile.nickname if profile else None, "xp": xp, **economy.level_state(xp),
        "coins": profile.coins if profile else 0, "week_days": days, "week_goal": settings.WEEK_GOAL_DAYS,
        "streak_weeks": weeks, "avatar": _obj(profile.avatar_json) if profile else {},
        "settings": _settings(profile), "onboarded": bool(profile and profile.onboarded_at),
    }


def _pieces(badges: set[str]) -> list[int]:
    return sorted(int(code.split("_")[1]) for code in badges if code.startswith("compass_") and code != "compass_full")


def _skill_needs(rows: list[Progress]) -> dict[str, str]:
    """Weak spots seen in play itself during the first two weeks (calculation has no test in Hedayat)."""
    needs = {}
    for row in rows:
        if row.game_id in {"m1", "m3", "m4"} and row.rounds_count >= 3 and row.stage <= 3:
            needs[row.game_id] = "سرعت و دقت محاسبه"
    return needs


SHORT_CALM = ("a2", "d2", "o2", "e1")


def _build_quests(session, user_id, rows, suggestions, lock, day) -> list[dict]:
    chosen: list[dict] = []

    def add(kind, game_id):
        if game_id and all(q["game_id"] != game_id for q in chosen):
            chosen.append({"kind": kind, "game_id": game_id, "done": False})
            return True
        return False

    due = next((r for r in rows if r.game_id == "l1" and _due_review(_obj(r.extra_json), day)), None)
    if due:
        add("review", "l1")
    recent = sorted((r for r in rows if r.last_played_at), key=lambda r: r.last_played_at, reverse=True)
    for row in recent:
        if add("continue", row.game_id):
            break
    for item in suggestions:
        if len(chosen) >= 2:
            break
        add("suggested", item["game_id"])
    for game_id in STARTER_GAMES:
        if len(chosen) >= 2:
            break
        add("suggested", game_id)
    start = day.toordinal() % len(SHORT_CALM)
    for game_id in SHORT_CALM[start:] + SHORT_CALM[:start] + STARTER_GAMES + ("f2", "r2"):
        if len(chosen) >= 3:
            break
        if safety.chapter_limit(GAMES[game_id], lock) > 0:
            add("calm", game_id)
    return chosen[:3]


def _due_review(extra: dict, day: date) -> dict | None:
    return next((r for r in extra.get("reviews", []) if r["due"] <= day.isoformat()), None)


def daily_plan(session, user_id, rows, suggestions, lock) -> DailyPlan:
    day = local_day()
    plan = session.scalars(select(DailyPlan).where(DailyPlan.user_id == user_id, DailyPlan.local_day == day)).first()
    if plan is None:
        quests = _build_quests(session, user_id, rows, suggestions, lock, day)
        plan = DailyPlan(user_id=user_id, local_day=day, quests_json=_dump(quests), active_seconds=0)
        session.add(plan)
        session.flush()
    return plan


def plan_view(plan: DailyPlan) -> dict:
    quests = json.loads(plan.quests_json)
    seconds = sum(min(GAMES[q["game_id"]].seconds, 240) * (2 if GAMES[q["game_id"]].seconds < 90 else 1) for q in quests)
    return {"quests": quests, "minutes": max(8, min(12, round(seconds / 60) + 2)),
            "active_seconds": plan.active_seconds, "done": plan.completed_at is not None}


@transactional
def hub(session: Session, user_id: int) -> dict:
    if not content.is_ready(session):
        return {"state": "preparing"}
    profile = locked_profile(session, user_id)
    student = _student(session, user_id)
    signals = safety.read_signals(session, user_id)
    lock = safety.lock_state(signals)
    rows = list(session.scalars(select(Progress).where(Progress.user_id == user_id)))
    by_game = {row.game_id: row for row in rows}
    approved, plan_code = _approved(session, user_id), _plan(session, user_id)
    suggestions = recommend.suggest(
        signals, lock, last_played={r.game_id: r.last_played_at for r in rows if r.last_played_at}, now=utcnow(),
        field=student["field"], needs=_skill_needs(rows))
    assigned = [row for row in session.scalars(select(Assignment.game_id).where(
        Assignment.user_id == user_id, Assignment.removed_at.is_(None)).order_by(Assignment.assigned_at))]
    badges = set(session.scalars(select(Badge.badge_code).where(Badge.user_id == user_id)))
    plan = daily_plan(session, user_id, rows, suggestions, lock)

    games = []
    for game in GAMES.values():
        row = by_game.get(game.id)
        view = progress_view(game, row)
        games.append({**public_game(game), "progress": view, "suits": recommend.suits(game.id, student["field"]),
                      "lock": lock_payload(chapter_lock(game, 1, lock=lock, approved=approved, plan=plan_code)),
                      "next_lock": lock_payload(chapter_lock(game, view["chapter"], lock=lock, approved=approved,
                                                             plan=plan_code, max_stage=view["max_stage"]))})
    playable = {g["id"] for g in games if not g["lock"]}
    recent = [r.game_id for r in sorted((r for r in rows if r.last_played_at), key=lambda r: r.last_played_at,
                                        reverse=True) if r.game_id in playable]
    first = next((item["game_id"] for item in suggestions if item["game_id"] in playable), "m1")
    return {
        "state": "ready", "first_name": student["first_name"], "profile": profile_view(profile, user_id),
        "games": games, "worlds": [{"id": key, **value} for key, value in WORLDS.items()],
        "continue": {"game_id": recent[0] if recent else first, "fresh": not recent},
        "today": plan_view(plan), "suggestions": suggestions,
        "assigned": [game_id for game_id in assigned if game_id in playable],
        "invite_tests": not recommend.has_tests(signals),
        "invite_retest": recommend.has_tests(signals) and sum(r.rounds_count for r in rows) >= 60,
        "compass": _pieces(badges), "season": settings.season(), "contacts": settings.help_contacts(),
        "paywall": settings.PAYWALL, "plan": plan_code if settings.PAYWALL else None, "test_mode": settings.TEST_MODE,
        "server_day": local_day().isoformat(),
    }


@transactional
def home(session: Session, user_id: int, game_id: str) -> dict:
    game = game_of(game_id)
    profile = locked_profile(session, user_id)
    row = get_progress(session, user_id, game.id)
    lock = safety.lock_state(safety.read_signals(session, user_id))
    approved, plan_code = _approved(session, user_id), _plan(session, user_id)
    view = progress_view(game, row)
    stage_stars = _obj(row.stage_stars_json) if row else {}
    per_chapter = 2 if game.id == "m5" else game.per_ch
    requested = set(session.scalars(select(Approval.chapter).where(
        Approval.user_id == user_id, Approval.game_id == game.id, Approval.approved_at.is_(None))))
    chapters = []
    for number in range(1, 11):
        stages = range((number - 1) * per_chapter + 1, number * per_chapter + 1)
        chapters.append({
            "n": number, "stages": len(stages), "stars": sum(stage_stars.get(str(s), 0) for s in stages),
            "done": view["max_stage"] > stages[-1] if game.id != "m5" else all(str(s) in stage_stars for s in stages),
            "current": number == view["chapter"], "piece": number == main_path_end(game),
            "requested": number in requested,
            "lock": lock_payload(chapter_lock(game, number, lock=lock, approved=approved, plan=plan_code,
                                              max_stage=view["max_stage"])),
        })
    trend = session.execute(
        select(Round.stage, Round.accuracy, Round.score, Round.outcome, Round.stars, Round.finished_at)
        .where(Round.user_id == user_id, Round.game_id == game.id, Round.status == "finished",
               Round.outcome != "invalid").order_by(Round.finished_at.desc(), Round.id.desc()).limit(14)).all()
    extra = _obj(row.extra_json) if row else {}
    data = {
        "game": public_game(game), "progress": view, "chapters": chapters, "stage_stars": stage_stars,
        "trend": [{"stage": t.stage, "accuracy": float(t.accuracy or 0), "score": float(t.score or 0),
                   "stars": t.stars or 0, "at": _iso(t.finished_at)} for t in reversed(trend)],
        "profile": profile_view(profile, user_id), "contacts": settings.help_contacts(),
    }
    if game.id == "m5":
        data["sets"] = extra.get("sets", {})
    if game.id == "l1":
        due = _due_review(extra, local_day())
        data["review_due"] = bool(due)
        data["reviews"] = len(extra.get("reviews", []))
    if game.id in {"a4", "e3", "d2"} and _has_resume(row):
        data["real"] = _obj(row.resume_json)
    if game.id in {"a4", "e3"}:
        data["history"] = extra.get("history", [])[-12:]
    return data


# ---------------------------------------------------------------- round start

RESUME_LONG = {"m5": 60, "y3": 2, "l1": 7, "l3": 7, "r1": 1, "a4": 8, "e3": 8, "d2": 21}


def _ghost(session, user_id, game: Game, stage: int) -> float | None:
    if game.calm:
        return None
    scores = session.scalars(
        select(Round.score).where(Round.user_id == user_id, Round.game_id == game.id, Round.status == "finished",
                                  Round.outcome != "invalid", Round.stage.between(stage - 1, stage + 1))
        .order_by(Round.id.desc()).limit(6)).all()
    return round(float(max(scores)) * 1.05, 2) if scores else None


def _client_id(value) -> str:
    text = str(value or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", text):
        raise GameError("شناسه دور درست نیست.", "bad_request")
    return text


def _round_pack(row: Round, game: Game, resume: dict | None = None, **extra) -> dict:
    body = json.loads(row.params_json)
    return {"round_id": row.id, "client_round_id": row.client_round_id, "game_id": game.id, "seed": row.seed,
            "stage": row.stage, "chapter": row.chapter, "mode": body["mode"], "params": body["params"],
            "content": body["content"], "ghost": body.get("ghost"), "resume": resume, **extra}


@transactional
def round_start(session: Session, user_id: int, data: dict) -> dict:
    game = game_of(data.get("game_id"))
    client_id = _client_id(data.get("client_round_id"))
    mode = str(data.get("mode") or "normal")
    if mode not in {"normal", "challenge", "benchmark", "review", "calm60"}:
        raise GameError("این حالت بازی را نمی‌شناسم.", "bad_request")
    prefetch = bool(data.get("prefetch"))

    profile = locked_profile(session, user_id)
    known = session.scalars(select(Round).where(Round.user_id == user_id, Round.client_round_id == client_id)).first()
    if known:
        if known.game_id != game.id or known.status == "finished":
            raise GameError("این دور قبلاً تمام شده است.", "finished")
        row = get_progress(session, user_id, game.id, create=True)
        resume = _obj(row.resume_json) if row.resume_round_id == known.id else None
        return _round_pack(known, game, resume)

    row = get_progress(session, user_id, game.id, create=True)
    now = utcnow()
    if data.get("resume") and _has_resume(row):
        held = session.get(Round, row.resume_round_id)
        if held and held.user_id == user_id and held.status == "open" and not _day_over(game, held, now):
            return _round_pack(held, game, _obj(row.resume_json), resumed=True)

    seed = secrets.randbelow(2 ** 31 - 1) + 1
    stage, content_pack, challenge = row.stage, None, None
    if mode == "challenge":
        challenge = _open_challenge(session, data.get("code"))
        if challenge.game_id != game.id:
            raise GameError("این کد برای بازی دیگری است.", "bad_code")
        stage, seed = challenge.stage, int(challenge.seed)
    elif mode == "benchmark":
        if game.id not in BENCHMARK_GAMES:
            raise GameError("سنجش پیشرفت برای این بازی نیست.", "bad_request")
        stage, seed = 25, 424242
    elif mode == "calm60":
        if game.id != "a2":
            raise GameError("این میان‌بر فقط برای قایق نفس است.", "bad_request")
        stage = 1
    elif data.get("stage") is not None:
        try:
            stage = int(data["stage"])
        except (TypeError, ValueError):
            raise GameError("شماره مرحله درست نیست.", "bad_request") from None
        top = game.total if game.id == "m5" else row.max_stage
        if settings.TEST_MODE:
            top = max(top, game.total + 20)
        if not 1 <= stage <= top:
            raise GameError("هنوز به این مرحله نرسیده‌ای.", "stage_locked")

    position = engine.position(stage, game.per_ch)
    lock = safety.lock_state(safety.read_signals(session, user_id))
    if mode != "calm60":
        blocked = chapter_lock(game, position.chapter, lock=lock, approved=_approved(session, user_id),
                               plan=_plan(session, user_id), max_stage=row.max_stage)
        if blocked and not (mode in {"challenge", "benchmark"} and blocked == "plan"):
            raise GameError(LOCK_MESSAGES[blocked], "locked", {"lock": lock_payload(blocked)})

    own = _settings(profile)
    same_stage = stage == row.stage and mode == "normal"
    params = criteria.params_for(game, stage, float(row.micro) if same_stage else 0.0,
                                 adapt=float(_obj(row.extra_json).get("adapt", 1.0)) if mode == "normal" else 1.0,
                                 more_time=bool(own.get("more_time")) and mode == "normal")
    if mode == "calm60":
        params.update(seconds=60, pattern=[4, 0, 6], storms=False)
    if game.id == "a2" and own.get("easy_breath"):
        params["pattern"] = params["alternative"]
    if mode == "review":
        due = _due_review(_obj(row.extra_json), local_day())
        if game.id != "l1" or not due:
            raise GameError("مروری برای امروز نداری.", "no_review")
        item = session.get(ContentItem, due["id"])
        content_pack = {"sections": [{"id": item.id, **json.loads(item.payload_json)}]}
    if content_pack is None:
        try:
            content_pack = content.round_content(session, user_id, game.id, position.chapter,
                                                 endless=position.endless, seed=seed, stage=stage)
        except content.NotEnoughContent:
            logger.error("games: not enough approved content for %s chapter %s", game.id, position.chapter)
            raise GameError("این فصل در حال آماده‌سازی است.", "no_content") from None
    content.mark_seen(session, user_id, content.content_ids(content_pack))

    dropped = False
    if not prefetch:
        dropped = _drop_open_rounds(session, user_id, game, row)
    body = {"mode": mode, "prefetch": prefetch, "params": params, "content": content_pack,
            "ghost": _ghost(session, user_id, game, stage) if mode == "normal" else None}
    if challenge:
        body["challenge_id"] = challenge.id
    fresh = Round(user_id=user_id, game_id=game.id, client_round_id=client_id, stage=stage, chapter=position.chapter,
                  seed=seed, params_json=_dump(body), status="open", is_test=settings.TEST_MODE, started_at=now)
    session.add(fresh)
    session.flush()
    if game.id == "d2" and not prefetch:
        # The week lives on the server from its first moment.
        _save_resume(row, fresh, {"lamps": [], "start": local_day().isoformat()}, game, now)
    elif not prefetch:
        row.resume_round_id, row.resume_json, row.resume_expires_at = fresh.id, None, None
    return _round_pack(fresh, game, _obj(row.resume_json) if game.id == "d2" else None, dropped=dropped)


def _day_over(game: Game, held: Round, now: datetime) -> bool:
    return game.id == "r1" and now - held.started_at > timedelta(days=1)


def _drop_open_rounds(session, user_id, game, row) -> bool:
    """A new round quietly replaces a half-played short one. No failure, no penalty."""
    dropped = False
    for old in session.scalars(select(Round).where(Round.user_id == user_id, Round.game_id == game.id,
                                                   Round.status == "open")):
        if json.loads(old.params_json).get("prefetch"):
            if utcnow() - old.started_at > SESSION_GAP:
                old.status = "abandoned"
            continue
        old.status = "abandoned"
        dropped = True
    row.resume_round_id = row.resume_json = row.resume_expires_at = None
    return dropped


# ---------------------------------------------------------------- checkpoint

MAX_CHECKPOINT = 20000


def _own_round(session, user_id, data) -> Round:
    round_id = data.get("round_id")
    if isinstance(round_id, bool) or not isinstance(round_id, int):
        raise GameError("این دور پیدا نشد.", "unknown_round")
    row = session.scalars(select(Round).where(Round.id == round_id, Round.user_id == user_id)).first()
    if row is None:
        raise GameError("این دور پیدا نشد.", "unknown_round")
    return row


def _save_resume(progress: Progress, row: Round, state: dict, game: Game, now: datetime) -> None:
    progress.last_played_at = now               # a half-finished game is the one to continue
    progress.resume_round_id = row.id
    progress.resume_json = _dump(state)
    progress.resume_expires_at = now + timedelta(days=RESUME_LONG[game.id])


@transactional
def round_checkpoint(session: Session, user_id: int, data: dict) -> dict:
    locked_profile(session, user_id)
    row = _own_round(session, user_id, data)
    game = GAMES[row.game_id]
    if row.status != "open" or game.id not in RESUME_LONG:
        return {"saved": False}
    progress = get_progress(session, user_id, game.id, create=True)
    if progress.resume_round_id not in (None, row.id):
        return {"saved": False}
    now = utcnow()
    incoming = data.get("state")
    if not isinstance(incoming, dict) or len(_dump(incoming)) > MAX_CHECKPOINT:
        raise GameError("ذخیره نشد؛ دوباره امتحان کن.", "bad_request")
    if game.id in {"a4", "e3"}:
        state = _real_step(progress, incoming, row, now)
    elif game.id == "d2":
        state = _lamp_step(progress, incoming)
    else:
        state = incoming
    if state is None:
        progress.resume_json = progress.resume_expires_at = None
        return {"saved": True, "state": None}
    _save_resume(progress, row, state, game, now)
    return {"saved": True, "state": state}


def _scale(value) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 10:
        raise GameError("یک عدد از ۰ تا ۱۰ انتخاب کن.", "bad_request")
    return value


def _real_step(progress: Progress, incoming: dict, row: Round, now: datetime) -> dict | None:
    if incoming.get("cancel"):  # «امروز نشد»
        return None
    state = _obj(progress.resume_json) if progress.resume_round_id == row.id and progress.resume_json else {}
    if "predicted_at" not in state:
        ids = {item["id"]: item["text"] for items in json.loads(row.params_json)["content"].values() for item in items}
        if incoming.get("step_id") not in ids:
            raise GameError("اول یک قدم انتخاب کن.", "bad_request")
        ready = now + timedelta(seconds=settings.REAL_WORLD_MIN_SECONDS)
        state = {"step_id": incoming["step_id"], "step": ids[incoming["step_id"]], "predict": _scale(incoming.get("predict")),
                 "predicted_at": _iso(now), "ready_at": _iso(ready),
                 "until": _iso(now + timedelta(days=settings.REAL_WORLD_MAX_DAYS))}
    return state


LAMP_KINDS = {"body", "people", "mastery", "joy"}


def _lamp_step(progress: Progress, incoming: dict) -> dict:
    state = _obj(progress.resume_json) or {"lamps": [], "start": local_day().isoformat()}
    lamp = incoming.get("lamp")
    if not isinstance(lamp, dict):
        return state
    day = local_day()
    start = date.fromisoformat(state["start"])
    lamps = state["lamps"]
    number = (day - start).days + 1                 # day of this week, by Tehran time on the server
    if len(lamps) >= 7:
        raise GameError("هر هفت چراغ روشن است!", "lamps_full")
    if len(lamps) >= number and not settings.TEST_MODE:
        raise GameError("چراغ امروز روشن است. فردا می‌بینمت.", "lamp_today")
    today = sum(1 for item in lamps if item["day"] == day.isoformat())
    if today >= 2 and not settings.TEST_MODE:       # today's lamp plus one missed day
        raise GameError("امروز دو چراغ روشن کردی؛ بقیه بماند برای فردا.", "lamp_today")
    kind = lamp.get("kind")
    if kind not in LAMP_KINDS:
        raise GameError("اول یک کارت انتخاب کن.", "bad_request")
    lamps.append({"day": day.isoformat(), "kind": kind, "card": int(lamp.get("card") or 0),
                  "before": _scale(lamp.get("before")), "after": _scale(lamp.get("after"))})
    return state


# ---------------------------------------------------------------- finish

def _reaction_times(value) -> list[float]:
    if not isinstance(value, list):
        return []
    return [float(v) for v in value[:400] if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v < 600000]


def _metrics(value) -> dict:
    """Only small numbers and flags are kept; free text never enters the round record."""
    if not isinstance(value, dict):
        return {}
    return {str(k)[:40]: v for k, v in list(value.items())[:30] if isinstance(v, (int, float, bool))}


def _real_counts(progress: Progress, row: Round, game: Game, data: dict, now: datetime) -> dict:
    """a4, e3 and d2 are judged by what the server itself has seen."""
    state = _obj(progress.resume_json) if progress.resume_round_id == row.id else {}
    if game.id == "d2":
        lamps = len(state.get("lamps", []))
        started = date.fromisoformat(state.get("start") or local_day().isoformat())
        if lamps < 4 and (local_day() - started).days < 7:
            raise GameError("این هفته هنوز ادامه دارد. هر چراغ یک قدم است.", "week_open")
        return {"lamps": lamps}
    if "predicted_at" not in state:
        raise GameError("اول حدست را ثبت کن.", "no_prediction")
    start = datetime.fromisoformat(state["predicted_at"].rstrip("Z"))
    if now < start + timedelta(seconds=settings.REAL_WORLD_MIN_SECONDS):
        raise GameError("کمی صبر کن؛ بعد از انجام کار برگرد و نتیجه را ثبت کن.", "too_early")
    if now > start + timedelta(days=settings.REAL_WORLD_MAX_DAYS, hours=12):
        raise GameError("از این قدم چند روز گذشته. یکی تازه انتخاب کن.", "too_late")
    actual = _scale((data.get("counts") or {}).get("actual"))
    extra = _obj(progress.extra_json)
    history = extra.get("history", [])
    history.append({"stage": row.stage, "predict": state["predict"], "actual": actual, "day": local_day().isoformat()})
    extra["history"] = history[-40:]
    progress.extra_json = _dump(extra)
    return {"done": 1}


@transactional
def round_finish(session: Session, user_id: int, data: dict) -> dict:
    return _finish(session, user_id, data)


def _finish(session: Session, user_id: int, data: dict) -> dict:
    profile = locked_profile(session, user_id)
    row = _own_round(session, user_id, data)
    if row.status == "finished":
        return {**json.loads(row.response_json), "repeated": True}
    game = GAMES[row.game_id]
    now = utcnow()
    body = json.loads(row.params_json)
    params, mode = body["params"], body["mode"]
    progress = get_progress(session, user_id, game.id, create=True)

    duration = data.get("duration_ms")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)) or not 0 <= duration < 10 ** 9:
        duration = 0
    duration = int(duration)
    reactions = _reaction_times(data.get("reaction_times"))
    counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}
    real = game.id in {"a4", "e3", "d2"}
    if real:
        counts = _real_counts(progress, row, game, data, now)

    valid, verdict = True, None
    waited_ms = (now - row.started_at).total_seconds() * 1000
    try:
        if not real and duration > waited_ms + 5000 and not settings.TEST_MODE:
            raise criteria.BadCounts("clock")
        verdict = criteria.judge(game.id, counts, params, duration)
        if game.id not in {"a2", "o1", "o2"} and engine.too_fast(reactions):
            raise criteria.BadCounts("reactions")
    except criteria.BadCounts as error:
        logger.info("games: round %s not counted (%s)", row.id, error)
        valid = False

    state = engine.State(progress.stage, progress.max_stage, progress.streak, progress.fails, float(progress.micro))
    free_play = mode in {"challenge", "benchmark", "review", "calm60"}
    if game.id == "m5" and valid:
        step = _finish_set(progress, row.stage, verdict)
    else:
        step = engine.apply_round(
            state, played_stage=row.stage, passed=bool(verdict and verdict.passed),
            accuracy=verdict.accuracy if verdict else 0.0, valid=valid, per_ch=game.per_ch, pass_need=game.pass_need,
            practice=free_play)
    if game.id == "d2" and verdict and not verdict.passed:
        step = engine.Step(state, "near")
    new = step.state
    progress.stage, progress.max_stage = new.stage, max(new.max_stage, progress.max_stage)
    progress.streak, progress.fails, progress.micro = new.streak, new.fails, new.micro
    if progress.resume_round_id == row.id:
        progress.resume_round_id = progress.resume_json = progress.resume_expires_at = None

    row.status, row.finished_at, row.outcome = "finished", now, step.outcome
    row.duration_ms = min(duration, 10 ** 9)
    row.metrics_json = _dump({"counts": {k: v for k, v in counts.items() if isinstance(v, (int, float))},
                              **_metrics(data.get("metrics"))})
    row.reaction_json = _dump(reactions) if reactions else None

    result = {"round_id": row.id, "game_id": game.id, "mode": mode, "outcome": step.outcome, "valid": valid,
              "played_stage": row.stage}
    if not valid:
        result.update(message="این دور حساب نشد. یک دور تازه بزن؛ چیزی از دست نرفته.", stars=0, accuracy=0, score=0,
                      highlights=[], reward={"xp": 0, "coins": 0}, badges=[])
    else:
        result.update(_book(session, user_id, profile, progress, row, game, step, verdict, params, mode, body, now))
    result["progress"] = progress_view(game, progress)
    result["profile"] = profile_view(profile, user_id)
    result["next_lock"] = lock_payload(_next_lock(session, user_id, game, progress))
    result["next"] = _next_game(session, user_id, game)
    row.response_json = _dump(result)
    return result


def _finish_set(progress: Progress, number: int, verdict) -> engine.Step:
    """m5 has twenty open sets instead of a ladder of stages."""
    extra = _obj(progress.extra_json)
    sets = extra.setdefault("sets", {})
    first_time = str(number) not in sets or sets[str(number)] < 40
    correct = round(verdict.accuracy * 50)
    sets[str(number)] = max(correct, sets.get(str(number), 0))
    progress.extra_json = _dump(extra)
    state = engine.State(progress.stage, progress.max_stage, 0, 0, 0.0)
    if not verdict.passed:
        return engine.Step(state, "near" if verdict.accuracy >= engine.NEAR_ACCURACY else "fail")
    following = min(20, max(progress.stage, number + 1))
    chapter = (number + 1) // 2
    pair = (2 * chapter - 1, 2 * chapter)
    done = chapter if first_time and all(sets.get(str(s), 0) >= 40 for s in pair) else None
    return engine.Step(engine.State(following, max(progress.max_stage, following), 0, 0, 0.0),
                       "badge" if done else "advance" if first_time else "practice", done)


def _add_reward(session, profile, user_id, key, reason, xp, coins, round_id=None) -> bool:
    exists = session.scalar(select(Reward.id).where(Reward.user_id == user_id, Reward.reward_key == key))
    if exists:
        return False
    session.add(Reward(user_id=user_id, reward_key=key, reason=reason, xp_delta=xp, coin_delta=coins, round_id=round_id))
    profile.xp += xp
    profile.coins += coins
    profile.level_no = economy.level_state(profile.xp)["level"]
    return True


def _add_badge(session, user_id, code, owned: set[str]) -> bool:
    if code in owned:
        return False
    session.add(Badge(user_id=user_id, badge_code=code))
    owned.add(code)
    return True


def _book(session, user_id, profile, progress, row, game, step, verdict, params, mode, body, now) -> dict:
    """Store grade, rewards, badges, daily plan and weekly days of one valid round."""
    previous_best = float(progress.best_score) if progress.best_score is not None else None
    row.accuracy, row.score, row.stars = round(verdict.accuracy, 4), verdict.score, verdict.stars
    progress.rounds_count += 1
    progress.points_total += max(0, round(verdict.score))
    progress.last_played_at = now
    record = mode in {"normal", "challenge"} and (previous_best is None or verdict.score > previous_best)
    if record:
        progress.best_score = verdict.score
    if mode == "normal":
        stars = _obj(progress.stage_stars_json)
        if verdict.stars > stars.get(str(row.stage), 0):
            stars[str(row.stage)] = verdict.stars
            progress.stage_stars_json = _dump(stars)
            progress.stars_total = sum(stars.values())
    if game.id == "m2" and mode == "normal":
        extra = _obj(progress.extra_json)
        wins = round(verdict.accuracy * 10)
        factor = extra.get("adapt", 1.0) * (0.9 if wins >= 8 else 1.1 if wins <= 5 else 1.0)
        extra["adapt"] = round(engine.clamp(factor, 0.7, 1.4), 4)
        progress.extra_json = _dump(extra)
    if game.id == "l1":
        _plan_reviews(progress, body, mode, verdict)

    # Daily plan and weekly activity
    day = local_day(now)
    plan = session.scalars(select(DailyPlan).where(DailyPlan.user_id == user_id, DailyPlan.local_day == day)).first()
    if plan is None:
        rows = list(session.scalars(select(Progress).where(Progress.user_id == user_id)))
        plan = daily_plan(session, user_id, rows, [], safety.lock_state(safety.read_signals(session, user_id)))
    before_seconds = plan.active_seconds
    first_today = before_seconds == 0
    plan.active_seconds = before_seconds + max(1, min(row.duration_ms // 1000, 900))
    quests, quest_done = json.loads(plan.quests_json), False
    for quest in quests:
        if quest["game_id"] == game.id and not quest["done"] and (quest["kind"] != "review" or mode == "review"):
            quest["done"] = quest_done = True
    plan.quests_json = _dump(quests)
    profile.week_key, profile.week_active_days, profile.streak_weeks = economy.roll_week(
        profile.week_key, profile.week_active_days, profile.streak_weeks, day)
    if first_today:
        profile.week_active_days += 1

    # Rewards
    capped = before_seconds >= settings.REWARD_CAP_SECONDS
    xp, coins = (0, 0) if capped else economy.round_reward(game, "practice" if step.outcome == "practice" and mode == "normal" else "round", verdict.stars)
    parts = []
    if _add_reward(session, profile, user_id, f"round:{row.id}", "round", xp, coins, row.id):
        parts.append([xp, coins])
    if step.outcome in {"advance", "badge"} and not capped:
        if _add_reward(session, profile, user_id, f"stage:{game.id}:{row.stage}", "stage", economy.STAGE_XP,
                       economy.STAGE_COINS, row.id):
            parts.append([economy.STAGE_XP, economy.STAGE_COINS])
    owned = set(session.scalars(select(Badge.badge_code).where(Badge.user_id == user_id)))
    fresh: list[str] = []
    piece = None
    if step.chapter_done:
        if _add_badge(session, user_id, f"ch_{game.id}_{step.chapter_done}", owned):
            fresh.append(f"ch_{game.id}_{step.chapter_done}")
        if not capped and _add_reward(session, profile, user_id, f"chapter:{game.id}:{step.chapter_done}", "chapter",
                                      economy.CHAPTER_XP, economy.CHAPTER_COINS, row.id):
            parts.append([economy.CHAPTER_XP, economy.CHAPTER_COINS])
        if step.chapter_done == main_path_end(game) and _add_badge(session, user_id, f"compass_{game.world}", owned):
            piece = game.world
    if quest_done and all(q["done"] for q in quests) and plan.completed_at is None:
        plan.completed_at = now
        if not capped and _add_reward(session, profile, user_id, f"day:{day.isoformat()}", "daily", 0, economy.QUEST_COINS, row.id):
            parts.append([0, economy.QUEST_COINS])
    if mode == "challenge":
        _enter_challenge(session, user_id, body["challenge_id"], row)

    session.flush()
    totals = session.execute(select(func.sum(Progress.rounds_count), func.sum(Progress.stars_total))
                             .where(Progress.user_id == user_id)).one()
    worlds = {GAMES[g].world for g in session.scalars(select(Progress.game_id).where(
        Progress.user_id == user_id, Progress.rounds_count > 0))}
    earned = economy.milestone_badges(
        rounds=int(totals[0] or 0), chapters=sum(code.startswith("ch_") for code in owned), stars=int(totals[1] or 0),
        worlds=len(worlds), week_days=profile.week_active_days, weeks=profile.streak_weeks,
        challenge=mode == "challenge", pieces=len(_pieces(owned)))
    season = settings.season()
    if season and profile.week_active_days >= settings.WEEK_GOAL_DAYS:
        earned.append(f"season_{season['code']}")
    fresh += [code for code in earned if _add_badge(session, user_id, code, owned)]

    return {
        "stars": verdict.stars, "accuracy": round(verdict.accuracy, 4), "passed": verdict.passed,
        "score": verdict.score, "best": previous_best, "record": bool(record and previous_best is not None),
        "highlights": verdict.highlights, "chapter_done": step.chapter_done, "piece": piece, "show_tip": step.show_tip,
        "reward": {"xp": sum(p[0] for p in parts), "coins": sum(p[1] for p in parts), "capped": capped},
        "badges": fresh, "quest_done": quest_done, "today": plan_view(plan),
        "happy_end": plan.active_seconds >= settings.HAPPY_END_SECONDS,
    }


REVIEW_DAYS = (1, 3, 7)


def _plan_reviews(progress, body, mode, verdict) -> None:
    extra = _obj(progress.extra_json)
    reviews = extra.get("reviews", [])
    section = body["content"]["sections"][0]["id"]
    today = local_day()
    current = next((r for r in reviews if r["id"] == section), None)
    step = 0
    if mode == "review" and current:
        step = current["step"] + 1 if verdict.passed else current["step"]
    if current:
        reviews.remove(current)
    if step < len(REVIEW_DAYS):
        reviews.append({"id": section, "step": step, "due": (today + timedelta(days=REVIEW_DAYS[step])).isoformat()})
    extra["reviews"] = reviews[-60:]
    progress.extra_json = _dump(extra)


def _next_lock(session, user_id, game, progress) -> str | None:
    lock = safety.lock_state(safety.read_signals(session, user_id))
    chapter = engine.position(progress.stage, game.per_ch).chapter
    return chapter_lock(game, chapter, lock=lock, approved=_approved(session, user_id), plan=_plan(session, user_id),
                        max_stage=progress.max_stage)


def _next_game(session, user_id, game) -> str | None:
    plan = session.scalars(select(DailyPlan).where(DailyPlan.user_id == user_id, DailyPlan.local_day == local_day())).first()
    if plan:
        for quest in json.loads(plan.quests_json):
            if not quest["done"] and quest["game_id"] != game.id:
                return quest["game_id"]
    return None


def sync(user_id: int, data: dict) -> dict:
    """Results that waited on the phone, oldest first; one bad item never blocks the rest.

    A result that could not be stored because of a server fault is answered with "busy": the phone
    keeps it and sends it again.
    """
    items = data.get("rounds")
    if not isinstance(items, list) or len(items) > 50:
        raise GameError("ارسال درست نبود.", "bad_request")
    results = []
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            results.append({"client_round_id": item.get("client_round_id"), "ok": True, "result": round_finish(user_id, item)})
        except GameError as error:
            results.append({"client_round_id": item.get("client_round_id"), "ok": False, "code": error.code})
        except Exception as error:
            if len(items) == 1:
                raise  # the endpoint logs it and answers with the generic error
            service_errors.service_exception_error_logging(
                "ags_api/games/update_request", "game_sync", exception_text(error), None, {"user_id": user_id})
            results.append({"client_round_id": item.get("client_round_id"), "ok": False, "code": "busy"})
            if isinstance(error, DBAPIError):
                break  # the database is not answering; the rest waits on the phone too
    return {"results": results}


# ---------------------------------------------------------------- profile, shop, notes

SETTING_KEYS = {"sound": bool, "music": bool, "vibrate": bool, "text_scale": float, "reduced_motion": bool,
                "color_blind": bool, "more_time": bool, "easy_breath": bool, "sound_asked": bool}
_NICK = re.compile(r"^[\w\u0600-\u06FF\u200c ]{2,20}$")


@transactional
def profile_update(session: Session, user_id: int, data: dict) -> dict:
    profile = locked_profile(session, user_id)
    if data.get("nickname") is not None:
        nickname = re.sub(r"\s+", " ", str(data["nickname"])).strip()
        if not _NICK.match(nickname) or re.search(r"[\d۰-۹]{5,}", nickname):
            raise GameError("یک نام مستعار ۲ تا ۲۰ حرفی بنویس؛ شماره تلفن ننویس.", "bad_nickname")
        profile.nickname = nickname
    if isinstance(data.get("settings"), dict):
        own = _settings(profile)
        for key, kind in SETTING_KEYS.items():
            value = data["settings"].get(key)
            if value is None:
                continue
            own[key] = max(1.0, min(1.2, float(value))) if kind is float and isinstance(value, (int, float)) else bool(value)
        profile.settings_json = _dump(own)
    if isinstance(data.get("avatar"), dict):
        owned = set(session.scalars(select(Inventory.item_code).where(Inventory.user_id == user_id)))
        avatar = _obj(profile.avatar_json)
        for slot in economy.SLOTS:
            if slot in data["avatar"]:
                code = data["avatar"][slot]
                if code is None:
                    avatar.pop(slot, None)
                elif code in owned and economy.SHOP.get(code, ("",))[0] == slot:
                    avatar[slot] = code
        if data["avatar"].get("hero") in GAMES:
            avatar["hero"] = data["avatar"]["hero"]
        elif data["avatar"].get("hero") == "tigho":
            avatar.pop("hero", None)
        profile.avatar_json = _dump(avatar)
    if data.get("onboarded") and profile.onboarded_at is None:
        profile.onboarded_at = utcnow()
    session.flush()
    return {"profile": profile_view(profile, user_id)}


@transactional
def me(session: Session, user_id: int) -> dict:
    """The «من» page: practice compass, badges, benchmark cards."""
    profile = locked_profile(session, user_id)
    rows = list(session.scalars(select(Progress).where(Progress.user_id == user_id)))
    practice = dict.fromkeys(WORLDS, 0.0)
    for row in rows:
        practice[GAMES[row.game_id].world] += row.rounds_count
    badges = session.execute(select(Badge.badge_code, Badge.earned_at).where(Badge.user_id == user_id)
                             .order_by(Badge.earned_at)).all()
    marks = {}
    finished = session.execute(
        select(Round.game_id, Round.score, Round.finished_at, Round.params_json)
        .where(Round.user_id == user_id, Round.game_id.in_(BENCHMARK_GAMES), Round.status == "finished",
               Round.outcome == "practice", Round.stage == 25).order_by(Round.id)).all()
    last_mark = None
    for item in finished:
        if json.loads(item.params_json).get("mode") != "benchmark":
            continue
        entry = marks.setdefault(item.game_id, {"first": float(item.score), "last": float(item.score), "count": 0})
        entry["last"], entry["count"] = float(item.score), entry["count"] + 1
        last_mark = item.finished_at
    # A full set of the three standard rounds opens every four weeks.
    todo = [g for g in BENCHMARK_GAMES if g not in marks]
    if not todo and last_mark and utcnow() - last_mark >= timedelta(days=28):
        todo = list(BENCHMARK_GAMES)
    elif not todo:
        counts = {g: marks[g]["count"] for g in BENCHMARK_GAMES}
        todo = [g for g in BENCHMARK_GAMES if counts[g] < max(counts.values())]
    return {
        "profile": profile_view(profile, user_id),
        "compass": [{"world": key, "practice": round(min(1.0, value / 40), 3)} for key, value in practice.items()],
        "badges": [{"code": b.badge_code, "at": _iso(b.earned_at)} for b in badges],
        "pieces": _pieces({b.badge_code for b in badges}), "totals": {
            "rounds": sum(r.rounds_count for r in rows), "stars": sum(r.stars_total for r in rows),
            "games": sum(1 for r in rows if r.rounds_count)},
        "benchmark": {"marks": marks, "todo": todo}, "contacts": settings.help_contacts(),
    }


@transactional
def shop(session: Session, user_id: int) -> dict:
    profile = locked_profile(session, user_id)
    owned = set(session.scalars(select(Inventory.item_code).where(Inventory.user_id == user_id)))
    plan_code = _plan(session, user_id)
    items = [{"code": code, "slot": slot, "title": title, "price": price, "owned": code in owned,
              "plus": settings.PAYWALL and code in economy.PLUS_ITEMS and plan_code == "free"}
             for code, (slot, title, price) in economy.SHOP.items()]
    return {"items": items, "coins": profile.coins, "avatar": _obj(profile.avatar_json)}


@transactional
def shop_buy(session: Session, user_id: int, data: dict) -> dict:
    code = str(data.get("code") or "")
    if code not in economy.SHOP:
        raise GameError("این آیتم پیدا نشد.", "unknown_item")
    slot, title, price = economy.SHOP[code]
    profile = locked_profile(session, user_id)
    if session.scalar(select(Inventory.id).where(Inventory.user_id == user_id, Inventory.item_code == code)):
        return {"owned": True, "coins": profile.coins}
    if settings.PAYWALL and code in economy.PLUS_ITEMS and _plan(session, user_id) == "free":
        raise GameError("این ظاهر ویژه اشتراک پلاس است.", "plan")
    if profile.coins < price:
        raise GameError("سکه‌ات هنوز کافی نیست. چند دور دیگر مانده!", "coins")
    session.add(Inventory(user_id=user_id, item_code=code))
    _add_reward(session, profile, user_id, f"buy:{code}", "shop", 0, -price)
    avatar = _obj(profile.avatar_json)
    avatar[slot] = code
    profile.avatar_json = _dump(avatar)
    return {"owned": True, "coins": profile.coins, "avatar": avatar}


NOTE_KINDS = {"strength", "sentence", "step", "delivery", "free"}


def note_save(user_id: int, data: dict) -> dict:
    text = data.get("body")
    if not isinstance(text, str) or not text.strip():
        raise GameError("چیزی ننوشته‌ای.", "empty")
    if safety.text_needs_help(text):
        # Nothing is stored or logged; the student sees the help card at once.
        return {"saved": False, "help": help_card()}
    return _note_save(user_id, data, text.strip()[:2000])


def help_card() -> dict:
    contacts = settings.help_contacts()
    call = " یا با این شماره‌ها تماس بگیر" if contacts else ""
    return {"title": "تنها نیستی", "contacts": contacts,
            "message": f"چیزی که نوشتی مهم است. همین حالا با یک بزرگ‌تر مورد اعتماد حرف بزن{call}. شنیده می‌شوی."}


@transactional
def _note_save(session: Session, user_id: int, data: dict, text: str) -> dict:
    game = game_of(data.get("game_id"))
    kind = data.get("kind") if data.get("kind") in NOTE_KINDS else "free"
    locked_profile(session, user_id)
    note = PrivateNote(user_id=user_id, game_id=game.id, note_kind=kind, body=text,
                       shared_with_user_id=counselor_of(session, user_id) if data.get("share") is True else None)
    session.add(note)
    session.flush()
    return {"saved": True, "id": note.id}


@transactional
def notes(session: Session, user_id: int, data: dict) -> dict:
    statement = select(PrivateNote).where(PrivateNote.user_id == user_id, PrivateNote.deleted_at.is_(None))
    if data.get("game_id"):
        statement = statement.where(PrivateNote.game_id == game_of(data["game_id"]).id)
    counselor = counselor_of(session, user_id)
    rows = session.scalars(statement.order_by(PrivateNote.created_time.desc()).limit(100)).all()
    return {"notes": [{"id": n.id, "game_id": n.game_id, "kind": n.note_kind, "body": n.body,
                       "shared": counselor is not None and n.shared_with_user_id == counselor, "at": _iso(n.created_time)} for n in rows]}


@transactional
def note_update(session: Session, user_id: int, data: dict) -> dict:
    """Share, unshare or delete one of the student's own notes."""
    note_id = data.get("id")
    note = session.scalars(select(PrivateNote).where(
        PrivateNote.id == (note_id if isinstance(note_id, int) else -1), PrivateNote.user_id == user_id,
        PrivateNote.deleted_at.is_(None))).first()
    if note is None:
        raise GameError("این نوشته پیدا نشد.", "unknown_note")
    if data.get("delete"):
        note.deleted_at, note.body = utcnow(), "-"  # the words themselves do not stay behind
    elif isinstance(data.get("share"), bool):
        # One person, not a role: a new counselor sees it only when the student shares it again.
        counselor = counselor_of(session, user_id) if data["share"] else None
        if data["share"] and counselor is None:
            raise GameError("هنوز مشاوری برایت مشخص نیست؛ نوشته‌ات خصوصی می‌ماند.", "no_counselor")
        note.shared_with_user_id = counselor
    return {"ok": True}


# ---------------------------------------------------------------- challenges and approvals

CODE_LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


@transactional
def challenge_create(session: Session, user_id: int, data: dict) -> dict:
    profile = locked_profile(session, user_id)
    row = _own_round(session, user_id, data)
    if row.game_id not in CHALLENGE_GAMES or row.status != "finished" or row.outcome == "invalid":
        raise GameError("با این دور نمی‌شود چالش ساخت.", "bad_request")
    if not profile.nickname:
        raise GameError("اول یک نام مستعار انتخاب کن.", "no_nickname")
    since = utcnow() - timedelta(days=1)
    if session.scalar(select(func.count()).select_from(Challenge).where(
            Challenge.owner_user_id == user_id, Challenge.created_time > since)) >= 10:
        raise GameError("امروز به اندازه کافی چالش ساختی. فردا ادامه بده.", "limit")
    code = "".join(secrets.choice(CODE_LETTERS) for _ in range(6))
    challenge = Challenge(code=code, owner_user_id=user_id, game_id=row.game_id, stage=row.stage, seed=row.seed,
                          expires_at=utcnow() + timedelta(days=7))
    session.add(challenge)
    session.flush()
    session.add(ChallengeEntry(challenge_id=challenge.id, user_id=user_id, round_id=row.id, score=row.score))
    return {"code": code, "expires_at": _iso(challenge.expires_at), "score": float(row.score)}


def _open_challenge(session: Session, code) -> Challenge:
    text = str(code or "").strip().upper()
    found = session.scalars(select(Challenge).where(Challenge.code == text)).first() if len(text) == 6 else None
    if found is None:
        raise GameError("این کد را پیدا نکردم. یک بار دیگر نگاهش کن.", "bad_code")
    if found.expires_at < utcnow():
        raise GameError("مهلت این چالش تمام شده است.", "expired")
    return found


@transactional
def challenge_join(session: Session, user_id: int, data: dict) -> dict:
    challenge = _open_challenge(session, data.get("code"))
    rows = session.execute(
        select(ChallengeEntry.user_id, ChallengeEntry.score, Profile.nickname)
        .join(Profile, Profile.user_id == ChallengeEntry.user_id)
        .where(ChallengeEntry.challenge_id == challenge.id).order_by(ChallengeEntry.score.desc()).limit(20)).all()
    return {"code": challenge.code, "game_id": challenge.game_id, "stage": challenge.stage,
            "expires_at": _iso(challenge.expires_at),
            "board": [{"nickname": r.nickname or "بازیکن", "score": float(r.score), "me": r.user_id == user_id} for r in rows]}


def _enter_challenge(session, user_id, challenge_id, row) -> None:
    entry = session.get(ChallengeEntry, (challenge_id, user_id))
    if entry is None:
        session.add(ChallengeEntry(challenge_id=challenge_id, user_id=user_id, round_id=row.id, score=row.score))
    elif float(entry.score) < float(row.score):
        entry.score, entry.round_id = row.score, row.id


@transactional
def approval_request(session: Session, user_id: int, data: dict) -> dict:
    game = game_of(data.get("game_id"))
    chapter = data.get("chapter")
    if isinstance(chapter, bool) or not isinstance(chapter, int) or not 1 <= chapter <= 10:
        raise GameError("این فصل پیدا نشد.", "bad_request")
    if not game.guarded:
        raise GameError("این فصل نیازی به درخواست ندارد.", "bad_request")
    locked_profile(session, user_id)
    row = session.scalars(select(Approval).where(Approval.user_id == user_id, Approval.game_id == game.id,
                                                 Approval.chapter == chapter)).first()
    if row is None:
        session.add(Approval(user_id=user_id, game_id=game.id, chapter=chapter))
    elif row.revoked_at is not None:
        row.requested_at, row.approved_at, row.approved_by, row.revoked_at = utcnow(), None, None, None
    return {"requested": True, "has_consultant": counselor_of(session, user_id) is not None}
