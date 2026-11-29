"""Inputs shared by every PSY report builder."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from typing import Any


@dataclass(frozen=True)
class PsyStudent:
    name: str
    grade: str = ""
    institute: str = ""
    consultant: str = ""


@dataclass(frozen=True)
class PsyAttempt:
    """Raw subscale totals of one finished attempt."""

    raw: Mapping[str, float]
    date: datetime | None = None
    answers: Mapping[str, Any] | None = None  # question_id -> answer id(s); current attempt only


@dataclass(frozen=True)
class PsyReportContext:
    package_name: str
    student: PsyStudent
    current: PsyAttempt
    history: Sequence[PsyAttempt] = field(default_factory=tuple)  # oldest first, excludes current

    @property
    def previous(self) -> PsyAttempt | None:
        return self.history[-1] if self.history else None

    @property
    def attempt_number(self) -> int:
        return len(self.history) + 1


@lru_cache(maxsize=None)
def subscale_ranges(package_name: str) -> dict[str, tuple[float, float]]:
    """Minimum and maximum raw total of every subscale, from the compiled quiz data."""
    from quiz_packages.psy.provider import load_packages

    package = load_packages().PACKAGES[package_name]
    minimum = {scale: 0.0 for scale in package["subscale_labels"]}
    maximum = dict(minimum)
    for question in package["scoring_questions"]:
        answers = question["answers"]
        per_scale: dict[str, list[float]] = {}
        for contributions in answers.values():
            for scale, value in contributions:
                per_scale.setdefault(scale, []).append(value)
        for scale, values in per_scale.items():
            values = values + [0] * (len(answers) - len(values))
            minimum[scale] += min(values)
            maximum[scale] += max(values)
    return {scale: (minimum[scale], maximum[scale]) for scale in minimum}


def percent_of_range(raw: float, low: float, high: float) -> float:
    """(raw − min) ÷ (max − min) × 100, clamped to 0–100."""
    if high == low:
        return 0.0
    return max(0.0, min(100.0, (float(raw) - low) / (high - low) * 100))


def level_by_cuts(score: float, cuts: Sequence[float]) -> int:
    """1 + number of cut points the score reaches (cuts ascending); tolerant of float noise at a cut."""
    return 1 + sum(score >= cut - 1e-9 for cut in cuts)


def item_score(package_name: str, answers: Mapping[str, Any] | None, question_id: int, scale: str) -> float:
    """Score one answered question on ``scale`` (0 when unanswered)."""
    from quiz_packages.psy.provider import load_packages

    selected = (answers or {}).get(str(question_id))
    if selected is None:
        return 0.0
    selected = selected if isinstance(selected, list) else [selected]
    question = next(
        q for q in load_packages().PACKAGES[package_name]["scoring_questions"]
        if q["question_id"] == question_id
    )
    return float(sum(
        value
        for answer_id in selected
        for name, value in question["answers"].get(int(answer_id), ())
        if name == scale
    ))
