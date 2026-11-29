"""Keep earlier PSY attempts inside quiz_labels.metadata_json.

quiz_labels holds one row per student and package and is overwritten by every
new attempt, so the summary report's trend and «سه آزمون آخر» columns need the
earlier results kept alongside. When a newly finished attempt is scored, the
previous result moves into ``metadata["history"]``; re-scoring the same attempt
(same ``attempt_marker``) leaves the history unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from helper.psy_reports.context import PsyAttempt

MAX_HISTORY = 10


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value else None


def build_history_metadata(
    previous: Mapping[str, Any] | None,
    labels: Mapping[str, Any],
    attempt_marker: datetime | None,
    extra: Mapping[str, Any] | None = None,
    answers: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    old_metadata = dict((previous or {}).get("metadata") or {})
    history = list(old_metadata.get("history") or [])
    marker = _iso(attempt_marker)
    if previous and previous.get("labels") and old_metadata.get("attempt_marker") != marker:
        entry = {
            "date": old_metadata.get("attempt_marker") or _iso(previous.get("edited_time")),
            "labels": dict(previous["labels"]),
        }
        if old_metadata.get("answers"):
            entry["answers"] = old_metadata["answers"]
        history.append(entry)
    metadata = {
        **(extra or {}),
        "attempt_marker": marker,
        "history": history[-MAX_HISTORY:],
    }
    if answers:
        # Kept so item-level rules (e.g. single risk questions) work for past attempts too.
        metadata["answers"] = dict(answers)
    return metadata


def history_attempts(metadata: Mapping[str, Any] | None) -> list[PsyAttempt]:
    attempts = []
    for entry in (metadata or {}).get("history") or []:
        date = entry.get("date")
        attempts.append(PsyAttempt(
            raw=dict(entry.get("labels") or {}),
            date=datetime.fromisoformat(date) if date else None,
            answers=entry.get("answers"),
        ))
    return attempts
