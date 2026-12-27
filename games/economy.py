"""XP, coins, badges, wardrobe and the gentle weekly streak. Pure functions and constants."""

from __future__ import annotations

from datetime import date, timedelta

from games.catalog import Game
from games.settings import WEEK_GOAL_DAYS

ROUND_XP, STAR_XP, STAGE_XP, CHAPTER_XP, CALM_XP = 10, 5, 15, 50, 20
STAR_COINS, STAGE_COINS, CHAPTER_COINS, QUEST_COINS = 2, 5, 25, 20


def xp_for_next(level: int) -> int:
    return round(100 * level ** 1.35)


def level_state(xp: int) -> dict:
    level, rest = 1, xp
    while rest >= xp_for_next(level):
        rest -= xp_for_next(level)
        level += 1
    return {"level": level, "into": rest, "need": xp_for_next(level)}


def round_reward(game: Game, outcome: str, stars: int) -> tuple[int, int]:
    if outcome == "invalid":
        return 0, 0
    if game.calm:  # finishing is what counts, not the grade
        return (CALM_XP // 2, 1) if outcome == "practice" else (CALM_XP, 4)
    xp, coins = ROUND_XP + STAR_XP * stars, STAR_COINS * stars
    if outcome == "practice":
        return round(xp / 2), coins // 2
    return xp, coins


def week_key(day: date) -> str:
    """The Iranian week starts on Saturday."""
    return (day - timedelta(days=(day.weekday() + 2) % 7)).isoformat()


def roll_week(week: str | None, active_days: int, streak: int, today: date) -> tuple[str, int, int]:
    """Move the weekly counters to the current week. A missed week pauses the streak at zero, silently."""
    current = week_key(today)
    if week == current:
        return week, active_days, streak
    previous = week_key(today - timedelta(days=7))
    if week == previous and active_days >= WEEK_GOAL_DAYS:
        return current, 0, streak + 1
    return current, 0, 0


SHOP = {
    # slot, title, price
    "hat_cap": ("hat", "کلاه نقاب‌دار", 60), "hat_beanie": ("hat", "کلاه بافتنی", 60),
    "hat_pilot": ("hat", "کلاه خلبانی", 140), "hat_crown": ("hat", "تاج نورانی", 300),
    "hat_party": ("hat", "کلاه جشن", 80), "hat_explorer": ("hat", "کلاه کاوشگر", 120),
    "hat_wizard": ("hat", "کلاه جادوگر", 180), "hat_astro": ("hat", "کلاه فضانورد", 260),
    "eye_round": ("eyes", "عینک گرد", 70), "eye_neon": ("eyes", "عینک نئونی", 130),
    "eye_star": ("eyes", "عینک ستاره‌ای", 110), "eye_ski": ("eyes", "عینک اسکی", 160),
    "neck_scarf": ("neck", "شال گرم", 70), "neck_bow": ("neck", "پاپیون", 60),
    "neck_medal": ("neck", "مدال", 150), "neck_phones": ("neck", "هدفون", 190),
    "hand_lantern": ("hand", "فانوس", 100), "hand_flag": ("hand", "پرچم قله", 90),
    "hand_book": ("hand", "کتاب جادویی", 120), "hand_board": ("hand", "اسکیت‌برد", 220),
    "bg_aurora": ("bg", "شفق قطبی", 150), "bg_city": ("bg", "شهر نئونی", 150),
    "bg_ring": ("bg", "حلقه سیاره", 200), "bg_sun": ("bg", "طلوع قله", 200),
}
SLOTS = ("hat", "eyes", "neck", "hand", "bg")
PLUS_ITEMS = frozenset({"hat_crown", "hat_astro", "bg_ring"})  # only meaningful when the paywall is on

BADGES = {
    "first_round": "اولین قدم", "first_chapter": "اولین فصل", "stars_50": "پنجاه ستاره", "stars_200": "دویست ستاره",
    "rounds_100": "صد دور", "explorer_5": "جهانگرد", "week_goal": "هفته پربار", "weeks_4": "چهار هفته همراهی",
    "challenge": "رقیب دوست‌داشتنی", "compass_full": "قطب‌نمای کامل",
}


def milestone_badges(*, rounds: int, chapters: int, stars: int, worlds: int, week_days: int, weeks: int,
                     challenge: bool, pieces: int) -> list[str]:
    rules = [
        ("first_round", rounds >= 1), ("first_chapter", chapters >= 1), ("stars_50", stars >= 50),
        ("stars_200", stars >= 200), ("rounds_100", rounds >= 100), ("explorer_5", worlds >= 5),
        ("week_goal", week_days >= WEEK_GOAL_DAYS), ("weeks_4", weeks >= 4), ("challenge", challenge),
        ("compass_full", pieces >= 10),
    ]
    return [code for code, reached in rules if reached]
