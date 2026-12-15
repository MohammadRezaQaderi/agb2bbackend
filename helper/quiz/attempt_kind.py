"""Storage key of one package attempt in the existing per-kind tables.

Attempt 1 of every package keeps the plain package name, so all existing rows (answers,
labels, report folders) are attempt 1 without any backfill. Later PSY attempts use
``<PACKAGE>@<n>`` (n >= 2) in ``quiz_attempt.quiz_kind``, ``quiz_question_answer``,
``quiz_labels`` and the report folder ``psy/<PACKAGE>/attempt-<n>/``. The authoritative
attempt identity is the ``nama_package_attempt`` row; this key is derived from it.
"""

from __future__ import annotations

import re

SEPARATOR = "@"
MAX_STORAGE_KIND = 25  # quiz_attempt.quiz_kind is VARCHAR(25)
_STORAGE = re.compile(r"(?P<package>[A-Z][A-Z0-9_]*)(?:@(?P<attempt>[2-9]|[1-9][0-9]))?")


def storage_kind(package_name: str, attempt_no: int) -> str:
    package_name = str(package_name or "").upper()
    attempt_no = int(attempt_no)
    if attempt_no < 1 or SEPARATOR in package_name:
        raise ValueError(f"invalid attempt {package_name!r} #{attempt_no}")
    key = package_name if attempt_no == 1 else f"{package_name}{SEPARATOR}{attempt_no}"
    if len(key) > MAX_STORAGE_KIND:
        raise ValueError(f"attempt key too long for quiz_attempt.quiz_kind: {key}")
    return key


def split_storage_kind(kind: str) -> tuple[str, int]:
    """``PSY_ANX@3`` -> (``PSY_ANX``, 3); a plain package name is attempt 1."""
    match = _STORAGE.fullmatch(str(kind or "").upper())
    if not match:
        raise ValueError(f"invalid quiz kind: {kind!r}")
    return match["package"], int(match["attempt"] or 1)


def package_of(kind: str) -> str:
    return split_storage_kind(kind)[0]
