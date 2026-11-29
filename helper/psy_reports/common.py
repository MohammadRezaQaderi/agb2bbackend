"""Variables and rules shared by the PSY summary («کارنامهٔ خلاصه») templates.

From «تگ‌های قاعده‌ای»: Ktrend compares the package's main standard score with
the previous attempt (a change below 5 counts as no change); [X_RAW]/[X_STD]/
[X_DELTA] are raw, percent-of-range and change; [T1–T3_X] are the last three
attempts' standard scores.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any

from helper.psy_reports.context import PsyAttempt, PsyReportContext
from helper.psy_reports.formatting import fa, fa_delta, fa_int, jalali_date

TREND_THRESHOLD = 5


def trend(current: float, previous: float | None) -> int:
    """Ktrend: 1 improved · 2 unchanged · 3 worse · 4 first attempt (higher score = worse)."""
    if previous is None:
        return 4
    delta = current - previous
    if abs(delta) < TREND_THRESHOLD:
        return 2
    return 1 if delta < 0 else 3


def header_variables(context: PsyReportContext) -> dict[str, str]:
    return {
        "[STUDENT_NAME]": context.student.name or "—",
        "[GRADE]": context.student.grade or "—",
        "[TEST_DATE]": jalali_date(context.current.date),
        "[ATTEMPT_NO]": fa(context.attempt_number),
        "[ATTEMPT_TOTAL]": fa(context.attempt_number),
    }


def student_fields(context: PsyReportContext) -> dict[str, str]:
    """Name / grade / date labels on the student report cover."""
    return {
        "نام و نام خانوادگی:": context.student.name or "—",
        "پایه و رشته:": context.student.grade or "—",
        "تاریخ:": jalali_date(context.current.date),
    }


def score_variables(
    keys: Mapping[str, str],
    raw: Mapping[str, Any],
    std: Mapping[str, float],
    previous_std: Mapping[str, float] | None,
) -> dict[str, str]:
    """[X_RAW] / [X_STD] / [X_DELTA] for every key; ``raw`` values may be preformatted text."""
    variables = {}
    for key in keys:
        value = raw[key]
        variables[f"[{key}_RAW]"] = value if isinstance(value, str) else fa_int(value)
        variables[f"[{key}_STD]"] = fa_int(std[key])
        before = previous_std.get(key) if previous_std else None
        variables[f"[{key}_DELTA]"] = fa_delta(None if before is None else std[key] - before)
    return variables


def history_variables(
    context: PsyReportContext,
    columns: Mapping[str, Callable[[PsyAttempt], float]],
) -> dict[str, str]:
    """[T1–T3_DATE] and [T1–T3_<column>] for the last three attempts, oldest first."""
    recent = [*context.history, context.current][-3:]
    variables = {}
    for slot in range(1, 4):
        attempt = recent[slot - 1] if slot <= len(recent) else None
        variables[f"[T{slot}_DATE]"] = jalali_date(attempt.date) if attempt else "—"
        for column, value_of in columns.items():
            value = value_of(attempt) if attempt else None
            variables[f"[T{slot}_{column}]"] = "—" if value is None else fa_int(value)
    return variables


def schedule_variables(context: PsyReportContext, protocol: int) -> dict[str, str]:
    """Next session one week after the test; retest 6 weeks (protocol A) or 4 weeks (B)."""
    test_date = context.current.date
    if test_date is None:
        return {"[NEXT_SESSION]": "—", "[RETEST_DATE]": "—"}
    weeks = 6 if protocol == 1 else 4
    return {
        "[NEXT_SESSION]": jalali_date(test_date + timedelta(days=7)),
        "[RETEST_DATE]": jalali_date(test_date + timedelta(weeks=weeks)),
    }


def priority_variables(items: list[str]) -> dict[str, str]:
    items = list(dict.fromkeys(items))[:3]
    items += ["—"] * (3 - len(items))
    return {f"[PRIORITY_{number}]": text for number, text in enumerate(items, start=1)}
