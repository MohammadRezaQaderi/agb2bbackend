"""From test results to suggested games. Read-only; the output is a neutral skill label, never a reason."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from games.catalog import GAMES, STARTER_GAMES
from games.engine import clamp
from games.safety import LOCKED, Signals, chapter_limit
from helper.student_education import canonical_education_field

logger = logging.getLogger(__name__)

# (package, part, "low" = a low value needs practice / "high") -> games with weights, student text
_STUDY = [
    ("readingPSSHI", {"r1": 3, "r2": 2, "r3": 3, "r4": 1}, "سرعت و دقت خواندن"),
    ("memoryPSSHI", {"y3": 3, "l1": 3, "y2": 1, "y1": 1}, "حافظه ماندگارتر"),
    ("examPSSHI", {"r4": 3, "m2": 2, "m3": 2, "a2": 1, "o3": 1}, "آمادگی سر جلسه"),
    ("timePSSHI", {"f3": 3, "f1": 2, "o4": 2}, "درس خواندن بی‌مزاحم"),
    ("placePSSHI", {"f3": 3, "f1": 2, "o4": 2}, "درس خواندن بی‌مزاحم"),
    ("writtingPSSHI", {"l3": 3, "o4": 1}, "خلاصه و نقشه ذهنی"),
    ("motivationPSSHI", {"d2": 3, "e2": 2}, "شروع و ادامه دادن"),
]
_PARTS = {
    "PSY_ANX": [
        ("EXAM", {"a2": 3, "a3": 2, "m2": 1}, "آرام ماندن در آزمون"),
        ("WOR", {"a3": 3, "o2": 2, "a2": 2}, "خلوت کردن ذهن"),
        ("AVOID", {"a4": 3, "e3": 2}, "قدم‌های کوچک شجاعانه"),
        ("ACAD", {"l2": 2, "a2": 1, "m3": 1}, "اعتماد به حل مسئله"),
    ],
    "PSY_DEP": [
        ("DEP", {"d2": 3, "d3": 2}, "انرژی روزانه"),
        ("HOP", {"d1": 3, "d3": 2}, "نگاه روشن‌تر"),
        ("SELF", {"e1": 3, "e2": 3}, "رفیق خودت بودن"),
    ],
    "PSY_OCD": [
        ("PER", {"o4": 3, "o3": 2}, "تحویل به‌موقع"),
        ("OCD", {"o2": 2, "o3": 1}, "رها کردن و جلو رفتن"),  # o1 only through the consultant
    ],
    "PSY_INTERNET": [(part, {"f3": 3, "f2": 2, "f1": 1, "d2": 1}, "مدیریت حواس‌پرتی") for part in ("NET", "GAME", "ENG")],
    "PSY_SOCIAL": [
        ("REL", {"s1": 2, "s2": 2, "s3": 3}, "رابطه بهتر"), ("BEL", {"s1": 2, "s2": 2, "s3": 3}, "رابطه بهتر"),
        ("SELF", {"s1": 2, "e3": 2, "e2": 1}, "گفتن حرف خودت"),
    ],
    "PSY_MOTIVATION": [
        ("SEFF", {"e2": 3, "e1": 2, "l2": 1}, "باور به توانایی"), ("SES", {"e2": 3, "e1": 2, "l2": 1}, "باور به توانایی"),
        ("MSLQ", {"l1": 2, "l3": 2, "l2": 1}, "یادگیری هوشمند"),
    ],
    "PSY_COPING": [(part, {"a3": 2, "d1": 2, "a2": 1}, "راه‌های تازه برای روز سخت") for part in ("FLEX", "COPE")],
}
_SELF_REPORT = {
    "adhd": ({"f1": 2, "f2": 3, "f4": 3, "y1": 2}, "تمرکز تیزتر"),
    "study_problem": ({"r3": 2, "l1": 2, "f3": 1}, "روش مطالعه"),
    "anxiety": ({"a2": 3, "a3": 2}, "آرامش"),
    "motivation": ({"d2": 3, "e3": 1}, "شروع کردن"),
    "interpersonal": ({"s1": 2, "s2": 2, "s3": 2}, "رابطه بهتر"),
    "self_confident": ({"e1": 2, "e2": 3, "e3": 2}, "اعتمادبه‌نفس"),
    "game_addiction": ({"f3": 3, "f2": 2}, "مدیریت حواس‌پرتی"),
}
_MODULES = {"PSY_ANX": "anx", "PSY_DEP": "dep", "PSY_OCD": "ocd", "PSY_INTERNET": "internet", "PSY_SOCIAL": "social",
            "PSY_MOTIVATION": "motivation", "PSY_COPING": "coping", "PSY_COPING_STRATEGIES": "coping"}
_WITH_ANSWERS = {"PSY_DEP", "PSY_OCD", "PSY_SOCIAL"}
MIN_SEVERITY = 0.4


def _severities(signals: Signals):
    """Yield (severity 0..1, weights, student text)."""
    from importlib import import_module

    for package, data in signals.labels.items():
        labels = dict(data["labels"])
        try:
            if package == "PSY_STUDY_SKILLS":
                from helper.psy_reports.context import percent_of_range, subscale_ranges

                ranges = subscale_ranges(package)
                for scale, weights, text in _STUDY:
                    if scale in labels:
                        yield 1 - percent_of_range(float(labels[scale]), *ranges[scale]) / 100, weights, text
                continue
            module = _MODULES.get(package)
            if not module:
                continue
            score = import_module(f"helper.psy_reports.{module}").score
            result = score(labels, data.get("answers")) if package in _WITH_ANSWERS else score(labels)
            for part, weights, text in _PARTS["PSY_COPING" if module == "coping" else package]:
                value = result.std.get(part)
                if value is not None:
                    yield float(value) / 100, weights, text
        except Exception:
            logger.warning("games: one test result was skipped in suggestions")
    for key, (weights, text) in _SELF_REPORT.items():
        value = signals.self_report.get(key, 0)
        if value >= 1:
            yield clamp((value - 1) / 3, 0, 1) * 0.6 + 0.4, weights, text


def suggest(signals: Signals, lock: str, *, last_played: dict[str, datetime] | None = None,
            now: datetime | None = None, field: str | None = None, limit: int = 5,
            needs: dict[str, str] | None = None) -> list[dict]:
    """Return [{"game_id", "text"}]; ``needs`` are weak spots found from play itself."""
    total: dict[str, float] = {}
    weight_sum: dict[str, float] = {}
    texts: dict[str, tuple[float, str]] = {}
    for severity, weights, text in _severities(signals):
        if severity < MIN_SEVERITY:
            continue
        for game_id, weight in weights.items():
            total[game_id] = total.get(game_id, 0) + severity * weight
            weight_sum[game_id] = weight_sum.get(game_id, 0) + weight
            if (severity * weight, text) > texts.get(game_id, (0, "")):
                texts[game_id] = (severity * weight, text)
    heaviest = max(weight_sum.values(), default=1)
    ranked = {
        game_id: total[game_id] / weight_sum[game_id] * (0.7 + 0.3 * weight_sum[game_id] / heaviest)
        for game_id in total
    }
    for game_id, text in (needs or {}).items():
        ranked[game_id] = max(ranked.get(game_id, 0), 0.55)
        texts.setdefault(game_id, (0, text))
    for game_id, played in (last_played or {}).items():
        if game_id in ranked and now and now - played < timedelta(days=3):
            ranked[game_id] *= 0.6

    chosen, per_world = [], {}
    for game_id in sorted(ranked, key=lambda g: (-ranked[g], g)):
        game = GAMES[game_id]
        if chapter_limit(game, lock) == 0 or per_world.get(game.world, 0) >= 2 or not suits(game_id, field):
            continue
        per_world[game.world] = per_world.get(game.world, 0) + 1
        chosen.append({"game_id": game_id, "text": f"تمرین امروزت: {texts[game_id][1]}"})
        if len(chosen) == limit:
            break
    for game_id in STARTER_GAMES:
        if len(chosen) >= 3:
            break
        if all(item["game_id"] != game_id for item in chosen):
            chosen.append({"game_id": game_id, "text": GAMES[game_id].motto})
    return chosen


def suits(game_id: str, field: str | None) -> bool:
    fields = GAMES[game_id].fields
    return not fields or not field or canonical_education_field(field) in fields


def has_tests(signals: Signals) -> bool:
    return bool(signals.labels or signals.self_report)


__all__ = ["suggest", "has_tests", "suits", "LOCKED"]
