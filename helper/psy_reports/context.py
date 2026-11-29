"""Inputs shared by every PSY report builder."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache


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
    """1 + number of cut points the score reaches (cuts ascending)."""
    return 1 + sum(score >= cut for cut in cuts)
