"""Difficulty parameters and pass rules of every game (server side is the only judge)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from games.catalog import GAMES, Game
from games.engine import Position, clamp, position, stars_for


class BadCounts(ValueError):
    """The numbers of a round can not belong to a real round."""


@dataclass(frozen=True)
class Verdict:
    passed: bool
    accuracy: float
    stars: int
    score: float
    highlights: list = field(default_factory=list)  # up to three numbers for the result screen


# ---------------------------------------------------------------- parameters

def _steps(value: float, low: int, high: int) -> int:
    return int(clamp(round(value), low, high))


Y1_PLAN = [(1, 0), (2, 0), (2, 0), (3, 0), (1, 1), (2, 1), (2, 1), (3, 0), (3, 1), (3, 1)]
Y2_MODES = ["forward", "forward", "forward", "reverse", "forward", "reverse", "shuffle", "reverse",
            "shuffle_reverse", "mixed"]
M1_OPS = ["add", "sub", "mul", "div", "four", "frac", "percent", "power", "negative", "all"]
F4_SIZES = [3, 3, 4, 4, 5, 5, 5, 6, 6, 6]


def _r1(p):
    top = 600 if p.endless else 450
    return {"wpm": int(clamp(p.lerp(150, 450), 150, top)), "questions": 5}


def _r2(p):
    return {"trials": 10, "words": min(5, 1 + int(5 * p.d)), "show_ms": round(clamp(p.lerp(400, 120), 120, 400)),
            "side_word": p.chapter >= 4}


def _r3(p):
    return {"missions": 5, "sec_per_150": clamp(p.lerp(48, 16), 13, 48), "min_sec": 8, "title_factor": 1.5}


def _r4(p):
    return {"questions": 10, "bank": 3, "seconds": clamp(p.lerp(35, 12), 11, 35),
            "fillers": 2 if p.d > 0.8 else 1 if p.d > 0.45 else 0}


def _m1(p):
    return {"op": M1_OPS[p.chapter - 1], "lv": p.lv, "target": 20, "lives": 3,
            "fall_s": clamp(p.lerp(13, 5.5), 4.5, 13), "together": 1 + int(3.2 * p.lv)}


def _m2(p, adapt=1.0):
    return {"rounds": 10, "rival_ms": round(clamp(p.lerp(10000, 3800), 3200, 10000) * adapt), "adapt": adapt,
            "chapter": p.chapter, "lv": p.lv}


def _m3(p):
    return {"questions": 12, "gap": clamp(p.lerp(0.35, 0.08), 0.07, 0.35), "seconds": clamp(p.lerp(12, 4), 3.5, 12)}


def _m4(p):
    return {"cases": 5, "steps": _steps(p.lerp(3, 9), 3, 9), "subtle": clamp(p.d, 0, 1),
            "healthy": 0.25 if p.d > 0.5 else 0.0, "negatives": p.chapter >= 9}


def _m5(p):
    return {"set": p.stage, "questions": 50, "station": 10}


def _y1(p):
    n, dual = Y1_PLAN[p.chapter - 1]
    if p.endless:
        n, dual = (4, 1) if p.d < 1.15 else (5, 1)
    return {"n": n, "dual": bool(dual), "gap_ms": round(clamp(p.lerp(2700, 1700), 1500, 2700)),
            "length": 20 + n + int(10 * p.lv), "target_rate": 0.3}


def _y2(p):
    length = _steps(p.lerp(3, 9), 3, 12)
    return {"stones": max(length, _steps(p.lerp(6, 12), 6, 12)), "length": length,
            "mode": Y2_MODES[p.chapter - 1], "sequences": 4}


def _y3(p):
    items = 30 if p.d >= 1.25 else _steps(p.lerp(5, 20), 5, 26)
    kind = "objects" if p.chapter <= 3 else "words" if p.chapter <= 6 else "concepts"
    return {"items": items, "place_s": clamp(p.lerp(15, 5), 4.5, 15), "pause_s": _steps(p.lerp(20, 45), 20, 45),
            "kind": kind, "typed": p.chapter >= 6}


def _f1(p):
    seconds = clamp(p.lerp(90, 210), 90, 210)
    cross = clamp(p.lerp(3000, 1800), 1600, 3000)
    ships = int(seconds * 1000 / cross)
    targets = max(10, round(ships * clamp(p.lerp(0.34, 0.12), 0.12, 0.34)))
    return {"seconds": round(seconds), "cross_ms": round(cross), "ships": ships, "targets": targets,
            "decoy": min(3, int(4 * p.d))}


def _f2(p):
    return {"trials": 24, "mode": "fish" if p.chapter % 2 else "color",
            "incongruent": clamp(p.lerp(0.3, 0.8), 0.3, 0.85), "limit_ms": round(clamp(p.lerp(2300, 800), 700, 2300)),
            "switches": 2 if p.chapter >= 7 else 0}


def _f3(p):
    return {"cards": 36, "limit_ms": round(clamp(p.lerp(3200, 1100), 950, 3200)),
            "notif_rate": clamp(p.lerp(0.18, 0.6), 0.18, 0.7), "grace_ms": 200}


def _f4(p):
    size = 7 if p.endless else F4_SIZES[p.chapter - 1]
    turn = (p.stage - 1) % 10 + 1
    mode = "forward" if turn <= 4 else "reverse" if turn <= 6 else "letters" if turn <= 8 else "shuffle"
    factor = {"forward": 1.0, "reverse": 1.15, "letters": 1.4, "shuffle": 1.3}[mode]
    cells = size * size
    if mode == "letters" and cells % 2:
        cells -= 1
    return {"size": size, "cells": cells, "mode": mode, "shuffle_every": 5,
            "target_ms": round(cells * clamp(p.lerp(1.9, 1.1), 1.0, 1.9) * factor * 1000)}


def _a1(p):
    return {"trials": 20, "faces": _steps(p.lerp(4, 9), 4, 9), "intensity": clamp(p.lerp(1, 0.45), 0.45, 1),
            "limit_ms": round(clamp(p.lerp(3200, 1300), 1200, 3200))}


def _a2(p):
    pattern = [4, 0, 4] if p.chapter <= 2 else [4, 0, 6] if p.chapter <= 6 else [4, 7, 8]
    return {"pattern": pattern, "alternative": [5, 0, 5], "seconds": _steps(p.lerp(60, 150), 60, 150),
            "storms": p.chapter >= 5, "tolerance_ms": 600}


def _a3(p):
    return {"cases": 3, "seconds": round(clamp(p.lerp(110, 60), 55, 110)), "double": p.chapter >= 7, "decisions": 18}


def _d1(p):
    return {"shadows": 7, "together": min(2, 1 + int(1.4 * p.d)), "arrive_s": clamp(p.lerp(26, 13), 12, 26),
            "trick": p.chapter >= 4}


def _d3(p):
    return {"stories": 7, "gaps": _steps(p.lerp(1, 4), 1, 4), "seconds": clamp(p.lerp(32, 14), 13, 32)}


def _o1(p):
    return {"seconds": _steps(p.lerp(45, 180), 45, 180), "ask_every": 20, "scene": p.stage}


def _o2(p):
    return {"leaves": _steps(p.lerp(8, 14), 8, 14), "cross_ms": round(clamp(p.lerp(10000, 5500), 5000, 10000)),
            "swipe_share": 0.08}


def _o3(p):
    return {"questions": 12, "backs": int(clamp(round(p.lerp(3, 0)), 0, 3)), "hidden": clamp(p.lerp(0.2, 1), 0.2, 1),
            "seconds": round(12 * clamp(p.lerp(11, 5.5), 5, 11)), "need": 8}


def _o4(p):
    return {"tasks": 5, "seconds": round(clamp(p.lerp(80, 35), 32, 80)), "mistake": p.chapter >= 6}


def _s1(p):
    return {"turns": 3, "seconds": round(clamp(p.lerp(30, 12), 12, 30)) if p.d > 0.5 else 0}


def _s2(p):
    return {"faces": 7, "messages": 5, "show_ms": round(clamp(p.lerp(3500, 800), 700, 3500)),
            "intensity": clamp(p.lerp(1, 0.45), 0.45, 1), "guess_level": p.chapter >= 6}


def _s3(p):
    return {"sentences": 5, "options": 2 if p.chapter <= 3 else 3, "free": p.chapter >= 8}


def _l1(p):
    return {"questions": 6}


def _l2(p):
    return {"problems": 8, "methods": _steps(p.lerp(3, 13), 3, 13), "seconds": clamp(p.lerp(40, 15), 14, 40)}


def _l3(p):
    return {"extras": _steps(p.lerp(0, 3), 0, 3)}


def _e1(p):
    return {"cases": 5, "seconds": round(clamp(p.lerp(45, 20), 18, 45)), "self": p.chapter >= 3, "half": p.chapter >= 7}


def _e2(p):
    return {"cases": 5, "seconds": round(clamp(p.lerp(40, 18), 16, 40)), "multi": p.chapter >= 6}


def _real(p):
    return {"alternatives": 2}


def _d2(p):
    return {"days": 7, "need": 4}


PARAMS: dict[str, Callable] = {
    "r1": _r1, "r2": _r2, "r3": _r3, "r4": _r4, "m1": _m1, "m2": _m2, "m3": _m3, "m4": _m4, "m5": _m5,
    "y1": _y1, "y2": _y2, "y3": _y3, "f1": _f1, "f2": _f2, "f3": _f3, "f4": _f4, "a1": _a1, "a2": _a2,
    "a3": _a3, "a4": _real, "d1": _d1, "d2": _d2, "d3": _d3, "o1": _o1, "o2": _o2, "o3": _o3, "o4": _o4,
    "s1": _s1, "s2": _s2, "s3": _s3, "l1": _l1, "l2": _l2, "l3": _l3, "e1": _e1, "e2": _e2, "e3": _real,
}

# Time-like parameters stretched by the "more time" accessibility option.
_STRETCH_UP = ("show_ms", "sec_per_150", "min_sec", "seconds", "fall_s", "rival_ms", "gap_ms", "place_s", "limit_ms",
               "target_ms", "arrive_s", "cross_ms")
_NO_STRETCH = {"a2", "o1", "f1"}  # there "seconds" is the length of the exercise, not a deadline


def params_for(game: Game, stage: int, micro: float = 0.0, *, adapt: float = 1.0, more_time: bool = False) -> dict:
    p = position(stage, game.per_ch, micro)
    build = PARAMS[game.id]
    values = build(p, adapt) if game.id == "m2" else build(p)
    values.update({"stage": stage, "chapter": p.chapter, "sub": p.sub, "d": round(p.d, 4), "endless": p.endless})
    if more_time and game.id not in _NO_STRETCH:
        for key in _STRETCH_UP:
            if values.get(key):
                stretched = values[key] * 1.5
                values[key] = round(stretched) if isinstance(values[key], int) else stretched
        values["more_time"] = True
    return values


# ---------------------------------------------------------------- verdicts

def _int(counts: Mapping[str, Any], key: str, low: int = 0, high: int = 100000) -> int:
    value = counts.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value != int(value):
        raise BadCounts(key)
    if not low <= value <= high:
        raise BadCounts(key)
    return int(value)


def _num(counts, key, low, high) -> float:
    value = counts.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise BadCounts(key)
    return float(value)


def _base_score(accuracy: float, params, duration_ms: int, par_ms: float | None = None) -> float:
    pace = clamp(par_ms / max(duration_ms, 1), 0.5, 2.0) if par_ms else 1.0
    return round(1000 * accuracy * (1 + params["d"]) * pace, 2)


def _simple(total_key: str, need: int, labels=("درست",)):
    def judge(counts, params, duration):
        total = params[total_key]
        correct = _int(counts, "correct", 0, total)
        if _int(counts, "total", 0, total) != total:
            raise BadCounts("total")
        accuracy = correct / total
        passed = correct >= need
        return Verdict(passed, accuracy, stars_for(accuracy, need / total, passed),
                       _base_score(accuracy, params, duration), [[labels[0], correct, total]])
    return judge


def _v_r1(c, p, ms):
    correct = _int(c, "correct", 0, 5)
    wpm = _int(c, "wpm", 40, 700)
    accuracy = correct / 5
    passed = correct >= 4
    return Verdict(passed, accuracy, stars_for(accuracy, 0.8, passed), round(wpm * accuracy, 2),
                   [["سرعت", wpm, None], ["درست", correct, 5]])


def _v_r4(c, p, ms):
    correct, spotted = _int(c, "correct", 0, 10), _int(c, "spotted", 0, 10)
    accuracy = correct / 10
    passed = correct >= 9
    return Verdict(passed, accuracy, stars_for(accuracy, 0.9, passed),
                   _base_score(accuracy, p, ms) + 20 * spotted, [["درست", correct, 10], ["تله خنثی", spotted, 10]])


def _v_m1(c, p, ms):
    solved, wrong, lost = _int(c, "solved", 0, p["target"]), _int(c, "wrong", 0, 2000), _int(c, "lost", 0, p["lives"])
    if solved * 250 > ms:
        raise BadCounts("solved")
    clean = solved / max(1, solved + wrong)
    accuracy = min(clean, solved / p["target"])
    passed = solved >= p["target"] and clean >= 0.9 and lost < p["lives"]
    return Verdict(passed, accuracy, stars_for(accuracy, 0.9, passed), _base_score(accuracy, p, ms, 70000),
                   [["حل شد", solved, p["target"]], ["دقت", round(clean * 100), 100]])


def _v_m2(c, p, ms):
    wins = _int(c, "wins", 0, 10)
    if _int(c, "rounds", 0, 10) != 10:
        raise BadCounts("rounds")
    return Verdict(wins >= 7, wins / 10, stars_for(wins / 10, 0.7, wins >= 7),
                   _base_score(wins / 10, p, ms, 45000), [["برد", wins, 10]])


def _v_m4(c, p, ms):
    correct, fast = _int(c, "correct", 0, 5), _int(c, "fast", 0, 5)
    passed = correct >= 4 and fast < 2
    accuracy = correct / 5
    return Verdict(passed, accuracy if passed or fast < 2 else min(accuracy, 0.6), stars_for(accuracy, 0.8, passed),
                   _base_score(accuracy, p, ms), [["خرابی پیدا شد", correct, 5]])


def _v_m5(c, p, ms):
    correct, skipped = _int(c, "correct", 0, 50), _int(c, "skipped", 0, 50)
    if correct + skipped > 50:
        raise BadCounts("correct")
    accuracy = correct / 50
    passed = correct >= 40
    return Verdict(passed, accuracy, stars_for(accuracy, 0.8, passed), correct * 20,
                   [["درست", correct, 50], ["رد شده", skipped, 50]])


def _balanced(c, prefix, total):
    hit, miss = _int(c, prefix + "hit"), _int(c, prefix + "miss")
    false, rest = _int(c, prefix + "fa"), _int(c, prefix + "cr")
    if hit + miss + false + rest != total or hit + miss == 0 or false + rest == 0:
        raise BadCounts(prefix)
    return (hit / (hit + miss) + rest / (false + rest)) / 2, hit, hit + miss


def _v_y1(c, p, ms):
    total = p["length"] - p["n"]
    first, hit, targets = _balanced(c, "", total)
    channels = [first]
    if p["dual"]:
        channels.append(_balanced(c, "l_", total)[0])
    accuracy = sum(channels) / len(channels)
    passed = accuracy >= 0.8 and min(channels) >= 0.7
    return Verdict(passed, accuracy, stars_for(accuracy, 0.8, passed), _base_score(accuracy, p, ms),
                   [["پژواک درست", hit, targets], ["دقت", round(accuracy * 100), 100]])


def _v_y3(c, p, ms):
    total = _int(c, "total", 1, 40)
    # study terms come from at most two sequences, so a long list may be a little shorter than planned
    least = p["items"] * 0.6 if p["kind"] == "concepts" else p["items"]
    if not least <= total <= p["items"]:
        raise BadCounts("total")
    correct = _int(c, "correct", 0, total)
    accuracy = correct / total
    passed = accuracy >= 0.85
    return Verdict(passed, accuracy, stars_for(accuracy, 0.85, passed), _base_score(accuracy, p, ms),
                   [["یادت ماند", correct, total]])


def _v_f1(c, p, ms):
    hit, miss, false = _int(c, "hit"), _int(c, "miss"), _int(c, "fa")
    others = p["ships"] - p["targets"]
    if hit + miss != p["targets"] or false > others:
        raise BadCounts("ships")
    accuracy = (hit / p["targets"] + (others - false) / max(1, others)) / 2
    passed = miss <= max(1, int(0.1 * p["targets"])) and false <= 0.1 * others
    # Hitting nothing (or everything) balances to 0.5, so it can never look like a near miss.
    return Verdict(passed, accuracy, stars_for(accuracy, 0.9, passed), _base_score(accuracy, p, ms),
                   [["کشتی مزاحم", hit, p["targets"]], ["زنگ اشتباه", false, None]])


def _v_f3(c, p, ms):
    correct, taps = _int(c, "correct", 0, 36), _int(c, "notif_taps", 0, 500)
    accuracy = correct / 36
    passed = accuracy >= 0.85 and taps <= 1
    return Verdict(passed, accuracy, stars_for(accuracy, 0.85, passed), _base_score(accuracy, p, ms),
                   [["کارت درست", correct, 36], ["ضربه به اعلان", taps, None]])


def _v_f4(c, p, ms):
    found, errors = _int(c, "found", 0, p["cells"]), _int(c, "errors", 0, 1000)
    if found * 90 > ms:
        raise BadCounts("found")
    done = found == p["cells"]
    pace = min(1.0, p["target_ms"] / max(ms, 1))
    accuracy = found / p["cells"] * pace * (1 - min(1.0, errors / p["cells"]))
    passed = done and ms <= p["target_ms"] and errors <= 1
    stars = 0 if not passed else 3 if ms <= 0.7 * p["target_ms"] and errors == 0 else 2 if ms <= 0.85 * p["target_ms"] else 1
    return Verdict(passed, accuracy, stars, _base_score(1 - min(1, errors / p["cells"]) if done else accuracy, p, ms, p["target_ms"]),
                   [["ثانیه", round(ms / 1000, 1), round(p["target_ms"] / 1000)], ["خطا", errors, None]])


def _v_a2(c, p, ms):
    if ms < p["seconds"] * 900:
        raise BadCounts("seconds")
    sync = _num(c, "sync", 0, 1)
    accuracy = max(0.6, sync)  # finishing the practice always counts
    return Verdict(sync >= 0.7, accuracy, stars_for(sync, 0.7, sync >= 0.7), round(100 * accuracy, 2),
                   [["هماهنگی با موج", round(sync * 100), 100]])


def _v_a3(c, p, ms):
    points = _num(c, "points", 0, 18)
    if _int(c, "cases", 0, 3) != 3:
        raise BadCounts("cases")
    accuracy = points / 18
    return Verdict(points >= 15, accuracy, stars_for(accuracy, 15 / 18, points >= 15), round(100 * accuracy, 2),
                   [["تصمیم منصفانه", round(points, 1), 18]])


def _v_o1(c, p, ms):
    stayed = bool(_int(c, "stayed", 0, 1)) and ms >= p["seconds"] * 950
    share = clamp(ms / (p["seconds"] * 1000), 0, 1)
    return Verdict(stayed, 1.0 if stayed else min(0.59, share), 3 if stayed else 0, round(100 * share, 2),
                   [["ثانیه کنار آمدن", round(ms / 1000), p["seconds"]]])


def _v_o2(c, p, ms):
    named, pushed = _int(c, "named", 0, p["leaves"]), _int(c, "pushed", 0, 200)
    accuracy = named / p["leaves"]
    passed = accuracy >= 0.85 and pushed <= 1
    return Verdict(passed, accuracy, stars_for(accuracy, 0.85, passed), round(100 * accuracy, 2),
                   [["برگ رها شد", named, p["leaves"]]])


def _v_o3(c, p, ms):
    correct, answered, backs = _int(c, "correct", 0, 12), _int(c, "answered", 0, 12), _int(c, "backs", 0, 100)
    if correct > answered:
        raise BadCounts("correct")
    in_time = answered == 12 and ms <= p["seconds"] * 1000 + 1500
    passed = in_time and backs <= p["backs"] and correct >= p["need"]
    accuracy = correct / 12
    return Verdict(passed, accuracy, stars_for(accuracy, 8 / 12, passed), round(100 * accuracy, 2),
                   [["درست", correct, 12], ["برگشت", backs, p["backs"]]])


def _v_o4(c, p, ms):
    done, cleared = _int(c, "delivered", 0, 5), _int(c, "cleared", 0, 50)
    if _int(c, "tasks", 0, 5) != 5:
        raise BadCounts("tasks")
    accuracy = done / 5
    passed = done >= 4 and cleared == 0
    return Verdict(passed, accuracy, stars_for(accuracy, 0.8, passed), round(100 * accuracy, 2),
                   [["بسته تحویل شد", done, 5]])


def _v_s1(c, p, ms):
    bond, own = _int(c, "rel", 0, 100), _int(c, "self", 0, 100)
    if _int(c, "turns", 0, 3) != 3:
        raise BadCounts("turns")
    low = min(bond, own)
    passed = low >= 70
    return Verdict(passed, low / 100, 0 if not passed else 3 if low >= 85 else 2 if low >= 77 else 1, low,
                   [["رابطه", bond, 100], ["احترام به خودم", own, 100]])


def _v_l2(c, p, ms):
    methods, answers = _int(c, "methods", 0, 8), _int(c, "answers", 0, 8)
    accuracy = (methods + answers) / 16
    passed = methods >= 7 and answers >= 6
    return Verdict(passed, accuracy, stars_for(accuracy, 13 / 16, passed), _base_score(accuracy, p, ms),
                   [["کلید درست", methods, 8], ["جواب درست", answers, 8]])


def _v_l3(c, p, ms):
    expert = _int(c, "expert", 3, 40)
    correct, wrong = _int(c, "correct", 0, expert), _int(c, "wrong", 0, 1000)
    accuracy = correct / (expert + wrong)
    return Verdict(accuracy >= 0.75, accuracy, stars_for(accuracy, 0.75, accuracy >= 0.75), _base_score(accuracy, p, ms),
                   [["وصل درست", correct, expert]])


def _v_l1(c, p, ms):
    before, after = _int(c, "first", 0, 6), _int(c, "correct", 0, 6)
    accuracy = after / 6
    return Verdict(accuracy >= 0.8, accuracy, stars_for(accuracy, 0.8, accuracy >= 0.8), _base_score(accuracy, p, ms),
                   [["قبل از خواندن", before, 6], ["بعد از خواندن", after, 6]])


def _v_e2(c, p, ms):
    points = _num(c, "points", 0, 5)
    if _int(c, "cases", 0, 5) != 5:
        raise BadCounts("cases")
    accuracy = points / 5
    return Verdict(points >= 4, accuracy, stars_for(accuracy, 0.8, points >= 4), round(100 * accuracy, 2),
                   [["توانایی پیدا شد", round(points, 1), 5]])


def _v_real(c, p, ms):
    _int(c, "done", 1, 1)
    return Verdict(True, 1.0, 3, 100, [["قدم", 1, 1]])


def _v_d2(c, p, ms):
    lamps = _int(c, "lamps", 0, 7)
    passed = lamps >= p["need"]
    return Verdict(passed, 1.0 if passed else 0.6, 0 if not passed else 3 if lamps == 7 else 2 if lamps >= 5 else 1,
                   lamps * 10, [["چراغ روشن", lamps, 7]])


VERDICTS: dict[str, Callable] = {
    "r1": _v_r1, "r2": _simple("trials", 9), "r3": _simple("missions", 4, ("سرنخ",)), "r4": _v_r4,
    "m1": _v_m1, "m2": _v_m2, "m3": _simple("questions", 10, ("نزدیک به هدف",)), "m4": _v_m4, "m5": _v_m5,
    "y1": _v_y1, "y2": _simple("sequences", 3, ("مسیر درست",)), "y3": _v_y3,
    "f1": _v_f1, "f2": _simple("trials", 22), "f3": _v_f3, "f4": _v_f4,
    "a1": _simple("trials", 18, ("چهره آرام",)), "a2": _v_a2, "a3": _v_a3, "a4": _v_real,
    "d1": _simple("shadows", 6, ("سایه روشن شد",)), "d2": _v_d2, "d3": _simple("stories", 6, ("پایان روشن",)),
    "o1": _v_o1, "o2": _v_o2, "o3": _v_o3, "o4": _v_o4,
    "s1": _v_s1, "s2": lambda c, p, ms: _simple_total(c, p, ms, 12, 10, "حس درست"),
    "s3": _simple("sentences", 4, ("جمله کامل",)),
    "l1": _v_l1, "l2": _v_l2, "l3": _v_l3,
    "e1": _simple("cases", 4, ("جواب مهربان",)), "e2": _v_e2, "e3": _v_real,
}


def _simple_total(c, p, ms, total, need, label):
    correct = _int(c, "correct", 0, total)
    if _int(c, "total", 0, total) != total:
        raise BadCounts("total")
    accuracy = correct / total
    return Verdict(correct >= need, accuracy, stars_for(accuracy, need / total, correct >= need),
                   round(100 * accuracy, 2), [[label, correct, total]])


def judge(game_id: str, counts: Mapping[str, Any], params: Mapping[str, Any], duration_ms: int) -> Verdict:
    game = GAMES[game_id]
    if duration_ms < game.min_ms:
        raise BadCounts("duration")
    return VERDICTS[game_id](counts, params, duration_ms)
