"""Pure stage engine: no database, no clock, no randomness."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

NEAR_ACCURACY = 0.6
MICRO_STEP = 0.25
MICRO_LIMIT = 0.5
FAST_REACTION_MS = 160
MIN_REACTIONS = 6
FAST_SHARE = 0.30


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


@dataclass(frozen=True)
class Position:
    stage: int
    chapter: int
    sub: int
    lv: float
    d: float
    endless: bool

    def lerp(self, a: float, b: float) -> float:
        return a + (b - a) * self.d


def position(stage: int, per_ch: int, micro: float = 0.0, chapters: int = 10) -> Position:
    if stage < 1 or per_ch < 1:
        raise ValueError("stage and per_ch start at 1")
    total = per_ch * chapters
    if stage > total:
        return Position(stage, chapters, per_ch, 1.0, min(1.3, 1 + 0.03 * (stage - total)), True)
    chapter = math.ceil(stage / per_ch)
    sub = (stage - 1) % per_ch + 1
    lv = (sub - 1) / max(1, per_ch - 1)
    d = clamp((stage - 1 + micro) / max(1, total - 1), 0.0, 1.0)
    return Position(stage, chapter, sub, lv, d, False)


@dataclass(frozen=True)
class State:
    stage: int = 1
    max_stage: int = 1
    streak: int = 0
    fails: int = 0
    micro: float = 0.0


@dataclass(frozen=True)
class Step:
    state: State
    outcome: str                 # advance · badge · half · near · fail · back · practice · invalid
    chapter_done: int | None = None
    show_tip: bool = False


def too_fast(reaction_times: list[float]) -> bool:
    if len(reaction_times) < MIN_REACTIONS:
        return False
    fast = sum(1 for value in reaction_times if value < FAST_REACTION_MS)
    return fast / len(reaction_times) > FAST_SHARE


def apply_round(state: State, *, played_stage: int, passed: bool, accuracy: float, valid: bool,
                per_ch: int, pass_need: int, chapters: int = 10, practice: bool = False) -> Step:
    if not valid:
        return Step(state, "invalid")
    if practice or played_stage != state.stage:
        return Step(state, "practice")

    if passed:
        streak = state.streak + 1
        if streak < pass_need:
            micro = clamp(state.micro + MICRO_STEP, -MICRO_LIMIT, MICRO_LIMIT)
            return Step(replace(state, streak=streak, fails=0, micro=micro), "half")
        following = state.stage + 1
        done = None
        if state.stage <= per_ch * chapters and state.stage % per_ch == 0:
            done = state.stage // per_ch
        new = State(following, max(state.max_stage, following), 0, 0, 0.0)
        return Step(new, "badge" if done else "advance", done)

    micro = clamp(state.micro - MICRO_STEP, -MICRO_LIMIT, MICRO_LIMIT)
    if accuracy >= NEAR_ACCURACY:
        return Step(replace(state, streak=max(0, state.streak - 1), fails=0, micro=micro), "near")

    fails = state.fails + 1
    if fails >= 3:
        lower = max(1, state.stage - 1)
        return Step(State(lower, state.max_stage, 0, 0, 0.0), "back", show_tip=True)
    return Step(replace(state, streak=0, fails=fails, micro=micro), "fail")


def stars_for(accuracy: float, threshold: float, passed: bool) -> int:
    if not passed:
        return 0
    if accuracy >= 0.95:
        return 3
    return 2 if accuracy >= (threshold + 1) / 2 else 1
