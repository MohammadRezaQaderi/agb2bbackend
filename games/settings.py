"""Every switch and limit of the student games in one place. The switches are read in config.py."""

from __future__ import annotations

import json
import logging
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import config

logger = logging.getLogger(__name__)

ENABLED = config.GAMES_ENABLED
PAYWALL = config.GAMES_PAYWALL
TEST_MODE = config.GAMES_TEST_MODE


def _tehran():
    try:
        return ZoneInfo("Asia/Tehran")
    except ZoneInfoNotFoundError:  # Windows has no time zone data of its own; Iran has no daylight saving time
        return timezone(timedelta(hours=3, minutes=30))


TIMEZONE = _tehran()

HAPPY_END_SECONDS = 20 * 60   # friendly "enough for today" message
REWARD_CAP_SECONDS = 30 * 60  # XP and coins stop, playing does not
WEEK_GOAL_DAYS = 4
GROUP_REPORT_MIN = 10         # anonymous reports need at least this many students
ROUND_STARTS_PER_MINUTE = 30
EVENT_BATCHES_PER_MINUTE = 20
NOTES_PER_MINUTE = 10
REACTION_RETENTION_DAYS = 90
EVENT_RETENTION_DAYS = 180

REAL_WORLD_MIN_SECONDS = 5 if TEST_MODE else 10 * 60
REAL_WORLD_MAX_DAYS = 7


def help_contacts() -> list[dict]:
    """Numbers shown to a student who may need help; empty until AG_GAMES_HELP_CONTACTS is set."""
    if not config.GAMES_HELP_CONTACTS.strip():
        return []
    try:
        parsed = json.loads(config.GAMES_HELP_CONTACTS)
    except ValueError:
        parsed = None
    if not isinstance(parsed, list) or not all(
        isinstance(item, dict) and str(item.get("name") or "").strip() and str(item.get("phone") or "").strip()
        for item in parsed
    ):
        logger.error("AG_GAMES_HELP_CONTACTS is not a list of {name, phone}; no help number is shown")
        return []
    return [{"name": str(item["name"]).strip(), "phone": str(item["phone"]).strip()} for item in parsed]


SEASONS = {
    "mehr": {"title": "فصل شروع", "color": "#FF9E3D"},
    "dey": {"title": "فصل امتحان دی", "color": "#7CC6FF"},
    "eid": {"title": "فصل جمع‌بندی عید", "color": "#8CE99A"},
    "final": {"title": "ماه آخر", "color": "#FF7AA8"},
}


def season() -> dict | None:
    code = config.GAMES_SEASON
    return {"code": code, **SEASONS[code]} if code in SEASONS else None
