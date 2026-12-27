"""Safety lock. Every threshold of the section lives here; the reason never leaves this module."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Mapping

from sqlalchemy import select
from sqlalchemy.orm import Session

from games.catalog import Game

logger = logging.getLogger(__name__)

OPEN, CAUTION, LOCKED = "open", "caution", "locked"
RISK_LEVEL_LOCK = 2                 # "medium" or higher in the RISK part of ANX / DEP / OCD
SELF_REPORT_LOCK = 3                # depression, anxiety, truma in the self-report profile (0-4)
SELF_REPORT_KEYS = ("depression", "anxiety", "truma")
CAUTION_CHAPTERS = 2                # without any test data the guarded worlds stop here
SIMPLE_CHAPTERS_A2 = 2              # breathing stays available, on its simple patterns


@dataclass(frozen=True)
class Signals:
    """Test results of one student, already read from Hedayat (read-only)."""

    labels: Mapping[str, dict]      # package -> {"labels": …, "answers": …}
    self_report: Mapping[str, float]
    failed: bool = False


def latest_attempts(records: list[dict]) -> dict[str, dict]:
    """PSY_X and PSY_X@n rows -> the newest complete one of every package."""
    best: dict[str, tuple] = {}
    for record in records:
        kind = str(record.get("quiz_kind") or "").upper()
        if not kind.startswith("PSY_") or not record.get("labels"):
            continue
        package, _, attempt = kind.partition("@")
        order = (int(attempt) if attempt.isdigit() else 1, str(record.get("edited_time") or ""))
        if package not in best or order > best[package][0]:
            best[package] = (order, {"labels": record["labels"],
                                     "answers": (record.get("metadata") or {}).get("answers")})
    return {package: value for package, (_, value) in best.items()}


def read_signals(session: Session, user_id: int) -> Signals:
    from helper.db.sqlalchemy.models import SclScore
    from helper.db.sqlalchemy.queries.quiz_labels import list_quiz_labels_for_user

    try:
        with session.begin_nested():
            labels = latest_attempts(list_quiz_labels_for_user(session, user_id=user_id))
            raw = session.execute(
                select(SclScore.scl_date).where(SclScore.user_id == user_id).order_by(SclScore.scores_id.desc())
            ).scalars().first()
        report = {}
        for key, item in (json.loads(raw) if raw else {}).items():
            value = item.get("value") if isinstance(item, dict) else item
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                report[key] = float(value)
        return Signals(labels, report)
    except Exception:
        logger.warning("games: test results could not be read; falling back to the no-test mode")
        return Signals({}, {}, failed=True)


def _package_risk(package: str, data: dict) -> bool:
    from helper.psy_reports import anx, dep, ocd, scl90

    labels, answers = dict(data["labels"]), data.get("answers")
    if package == "PSY_ANX":
        return anx.score(labels).level["RISK"] >= RISK_LEVEL_LOCK
    if package == "PSY_DEP":
        return dep.score(labels, answers).level["RISK"] >= RISK_LEVEL_LOCK
    if package == "PSY_OCD":
        return ocd.score(labels, answers).level["RISK"] >= RISK_LEVEL_LOCK
    return bool(scl90.score(labels, answers).critical)


RISK_PACKAGES = ("PSY_ANX", "PSY_DEP", "PSY_OCD", "PSY_SCL90")


def lock_state(signals: Signals) -> str:
    if any(signals.self_report.get(key, 0) >= SELF_REPORT_LOCK for key in SELF_REPORT_KEYS):
        return LOCKED
    known, broken = bool(signals.self_report), signals.failed
    for package in RISK_PACKAGES:
        if package not in signals.labels:
            continue
        try:
            if _package_risk(package, signals.labels[package]):
                return LOCKED
            known = True
        except Exception:
            logger.warning("games: one test result could not be scored for the safety check")
            broken = True
    return OPEN if known and not broken else CAUTION


def chapter_limit(game: Game, state: str) -> int:
    """How many chapters the safety state leaves open (99 = no limit, 0 = the game is closed)."""
    if not game.guarded:
        return 99
    if state == LOCKED:
        return SIMPLE_CHAPTERS_A2 if game.id == "a2" else 0
    return CAUTION_CHAPTERS if state == CAUTION else 99


# ---------------------------------------------------------------- free text

_ARABIC = str.maketrans({"ي": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه", "أ": "ا", "إ": "ا", "ؤ": "و"})
_SELF = r"(?:خودم\s?(?:رو|را|و)?|خودمو)"
_PATTERNS = [re.compile(pattern) for pattern in (
    r"خود\s?کشی",
    _SELF + r"\s*(?:ب|می\s?|خواهم\s)?\s?کش(?:م|تم|ته|ت)\b",
    r"می\s?خوا(?:م|هم)\s+(?:که\s+)?(?:خودم\s?(?:رو|را|و)?\s*)?بمیرم",
    r"(?:کاش|ای\s?کاش)\s+(?:می\s?مردم|مرده\s+بودم|نبودم|زنده\s+نبودم|هیچ\s?وقت\s+به\s+دنیا\s+نمی\s?(?:آ|ا)مدم)",
    r"(?:دلم|دیگه|دیگر)\s+(?:می\s?خوا(?:د|هد)|نمی\s?خوا(?:م|هم))\s+(?:بمیرم|زنده\s+(?:باشم|بمونم|بمانم)|زندگی\s+کنم)",
    r"(?:زندگیم|زندگی\s?ام|زندگی\s?مو|زندگی\s+خودم)\s*(?:رو|را|و)?\s+(?:تموم|تمام)\s+(?:کنم|می\s?کنم)",
    _SELF + r"\s*(?:آسیب|اسیب|صدمه)\s*(?:می\s?|ب)?\s?(?:زنم|زدم|زده)",
    r"به\s+خودم\s+(?:آسیب|اسیب|صدمه)",
    r"(?:دستم|رگم|رگ\s?دستم|مچم)\s*(?:رو|را|و)\s+(?:بریدم|می\s?برم|ببرم|بزنم|زدم)\s*(?:$|[.!،]|که|تا|چون)",
    r"خود\s?زنی",
    r"(?:از\s+)?(?:زنده\s+(?:بودن|موندن|ماندن))\s+خسته",
)]


def normalize(text: str) -> str:
    text = text.translate(_ARABIC).replace("\u200c", " ").replace("\u200f", "").replace("ـ", "")
    text = re.sub(r"[\u064B-\u0652]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def text_needs_help(text: Any) -> bool:
    if not isinstance(text, str) or not text:
        return False
    value = normalize(text)
    return any(pattern.search(value) for pattern in _PATTERNS)
