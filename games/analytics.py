"""Product events, the anonymous group report and manual clean-up."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from sqlalchemy import Date, case, cast, delete, func, select, update

from games import settings
from games.catalog import GAMES, WORLDS
from games.models import Event, Progress, Round, utcnow

EVENTS = frozenset({
    "hub_view", "onboarding_done", "game_open", "round_start", "round_finish", "round_quit", "resume_used", "stage_up",
    "share_tap", "challenge_join", "quest_done", "lock_view", "error",
})
PROP_KEYS = frozenset({"stage", "chapter", "outcome", "stars", "ms", "source", "code", "world", "quality", "mode"})


def _clean(props) -> str | None:
    """Known keys with numbers, flags or short codes only. Free text can not get in."""
    if not isinstance(props, dict):
        return None
    kept = {}
    for key in PROP_KEYS & props.keys():
        value = props[key]
        if isinstance(value, (int, float, bool)):
            kept[key] = value
        elif isinstance(value, str) and value.isascii() and len(value) <= 24 and value.replace("_", "").replace("-", "").isalnum():
            kept[key] = value
    return json.dumps(kept, separators=(",", ":")) if kept else None


def store_events(session, user_id: int, items) -> int:
    if not isinstance(items, list):
        return 0
    now, saved = utcnow(), 0
    for item in items[:50]:
        if not isinstance(item, dict) or item.get("name") not in EVENTS:
            continue
        try:
            moment = datetime.fromtimestamp(float(item["at"]) / 1000, timezone.utc).replace(tzinfo=None)
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            moment = now
        if not now - timedelta(days=14) <= moment <= now:
            moment = now
        game_id = item.get("game_id") if item.get("game_id") in GAMES else None
        session.add(Event(user_id=user_id, event_name=item["name"], game_id=game_id, props_json=_clean(item.get("props")),
                          occurred_at=moment))
        saved += 1
    return saved


def group_report(session, student_ids_query, days: int = 28) -> dict:
    """Totals of a consultant's students, never a single student. Small groups get no numbers."""
    students = session.scalar(select(func.count()).select_from(student_ids_query.subquery()))
    if students < settings.GROUP_REPORT_MIN:
        return {"enough": False, "need": settings.GROUP_REPORT_MIN, "students": students}
    since = utcnow() - timedelta(days=days)
    mine = Round.user_id.in_(student_ids_query)
    good = (mine, Round.status == "finished", Round.outcome != "invalid", Round.finished_at >= since)
    day = cast(Round.finished_at, Date).label("day")
    players = session.scalar(select(func.count(func.distinct(Round.user_id))).where(*good)) or 0
    if players < settings.GROUP_REPORT_MIN:
        return {"enough": False, "need": settings.GROUP_REPORT_MIN, "students": students, "players_few": True}
    active = session.scalar(select(func.count()).select_from(select(Round.user_id, day).where(*good).distinct().subquery())) or 0
    minutes = (session.scalar(select(func.sum(case((Round.duration_ms > 900000, 900000), else_=Round.duration_ms)))
                              .where(*good)) or 0) / 60000
    popular = session.execute(
        select(Round.game_id, func.count(func.distinct(Round.user_id)), func.count()).where(*good)
        .group_by(Round.game_id).order_by(func.count().desc())).all()
    progress = session.execute(select(Progress.game_id, func.sum(Progress.max_stage - 1), func.count(func.distinct(Progress.user_id)))
                               .where(Progress.user_id.in_(student_ids_query)).group_by(Progress.game_id)).all()
    worlds = {key: [0.0, 0] for key in WORLDS}
    for game_id, stages, people in progress:
        game = GAMES.get(game_id)
        if game:
            worlds[game.world][0] += min(1.0, float(stages or 0) / (game.total * people)) * people
            worlds[game.world][1] += people
    return {
        "enough": True, "days": days, "students": students, "players": players,
        "active_days_avg": round(active / players, 1), "minutes_avg": round(float(minutes) / players, 1),
        "minutes_total": round(float(minutes)),
        # a game tried by only one or two students could point at them
        "popular": [{"game_id": g, "name": GAMES[g].name, "players": p, "rounds": r}
                    for g, p, r in popular if g in GAMES and p >= 3][:8],
        "worlds": [{"world": key, "name": WORLDS[key]["name"], "progress": round(100 * total / people, 1) if people >= 3 else None}
                   for key, (total, people) in worlds.items()],
    }


def cleanup(session, *, apply: bool) -> dict:
    now = utcnow()
    old_rounds = now - timedelta(days=settings.REACTION_RETENTION_DAYS)
    old_events = now - timedelta(days=settings.EVENT_RETENTION_DAYS)
    reactions = (Round.reaction_json.is_not(None), Round.finished_at < old_rounds)
    report = {
        "reaction_rows": session.scalar(select(func.count()).select_from(Round).where(*reactions)),
        "event_rows": session.scalar(select(func.count()).select_from(Event).where(Event.occurred_at < old_events)),
    }
    if apply:
        session.execute(update(Round).where(*reactions).values(reaction_json=None))
        session.execute(delete(Event).where(Event.occurred_at < old_events))
    return report
