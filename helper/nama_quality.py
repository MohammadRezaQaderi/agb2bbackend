"""Assessment response-quality indicators per NAMA package attempt (NAMA-10).

Each questionnaire of an attempt is evaluated on its own; the attempt is flagged when at
least one of its questionnaires meets a criterion. The outcome is stored once per attempt in
``nama_attempt_quality`` and shown only to authorised non-student viewers. These are
indicators of an unusual answering pattern, not clinical conclusions, and they never change
scores, reports or downloads.

Criteria (rule version ``RULE_VERSION``; thresholds live only here):

A. fast responses: ``(last answer time - first answer time) / answered questions`` is
   strictly below ``FAST_AVERAGE_SECONDS``. Times are the server-side timestamps of the
   stored answer rows: the first time is the earliest ``created_time`` (first save of any
   answer), the last time is the latest write (``edited_time``, else ``created_time``), so a
   revision lengthens the span and never shortens it. Missing, inverted or zero spans make
   the criterion not evaluable instead of producing an artificial zero.
B. repeated responses: within each scale (questions offering the identical ordered option
   set, single choice, at least ``MIN_SCALE_QUESTIONS`` questions in the definition) the most
   frequent option position is counted; the ratio is the sum of those counts over all
   comparable answers. Flagged at ``REPEAT_RATIO`` or more. Scales are never mixed;
   multi-select and one-off option sets (aptitude items, forced-choice pairs) are not
   comparable.

Statuses: ``flagged``; ``confirmed_clear`` only when every questionnaire was fully evaluable
and none met a criterion; otherwise ``not_evaluated`` (never shown as clear).
"""

from __future__ import annotations

import json
import logging
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import inspect, insert, literal, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from helper.db.sqlalchemy.models import (
    NamaAttemptQuality,
    NamaPackageAttempt,
    QuizAttempt,
    QuizQuestionAnswer,
)

logger = logging.getLogger(__name__)

RULE_VERSION = "nama-quality-v1"
FAST_AVERAGE_SECONDS = 15.0  # criterion A: average strictly below this flags
REPEAT_RATIO = 0.75  # criterion B: ratio at or above this flags
MIN_TIMED_ANSWERS = 2  # a duration needs two answers
MIN_SCALE_QUESTIONS = 5  # a scale with fewer questions in the definition is not comparable
MIN_COMPARABLE_ANSWERS = 5  # fewer comparable answers: criterion B not evaluable

CLEAR = "confirmed_clear"
FLAGGED = "flagged"
NOT_EVALUATED = "not_evaluated"
STATUSES = (CLEAR, FLAGGED, NOT_EVALUATED)
FINAL_STATUSES = (CLEAR, FLAGGED)

REASON_FAST = "fast_responses"
REASON_REPEATED = "repeated_answers"
# Report jobs still in flight are evaluated by the report workflow, never seeded as clear.
IN_FLIGHT_REPORTS = ("pending", "queued", "generating")


# --------------------------------------------------------------------------- definitions


@dataclass(frozen=True)
class QuestionRule:
    question_id: int
    option_ids: frozenset[int]
    single_choice: bool
    scale: tuple | None  # comparable scale key, or None


def questionnaire_rules(definition: dict | None) -> dict[int, QuestionRule]:
    """Per-question rules of one questionnaire definition (registry content)."""
    questions = [
        question
        for section in (definition or {}).get("sections", [])
        for question in section.get("questions", [])
        if question.get("question_id") is not None
    ]

    def option_set(question: dict) -> tuple:
        return tuple(
            (int(answer.get("answer_id")), str(answer.get("answer_text")))
            for answer in question.get("answers") or []
            if answer.get("answer_id") is not None
        )

    def single(question: dict) -> bool:
        try:
            return int(question.get("max_answer_select") or 0) == 1
        except (TypeError, ValueError):
            return False

    scale_sizes = Counter(
        (question.get("answers_type"), option_set(question)) for question in questions if single(question)
    )
    rules = {}
    for question in questions:
        options = option_set(question)
        key = (question.get("answers_type"), options)
        comparable = single(question) and len(options) >= 2 and scale_sizes[key] >= MIN_SCALE_QUESTIONS
        rules[int(question["question_id"])] = QuestionRule(
            question_id=int(question["question_id"]),
            option_ids=frozenset(answer_id for answer_id, _ in options),
            single_choice=single(question),
            scale=key if comparable else None,
        )
    return rules


def _definition_rules(package_name: str, quiz_id: int) -> dict[int, QuestionRule]:
    from helper.quiz.quiz_data_extractor import get_private_quiz_info

    return questionnaire_rules(get_private_quiz_info(quiz_id, package_name))


def _package_quiz_ids(package_name: str) -> list[int]:
    from helper.quiz.quiz_data_extractor import get_quiz_table_info
    from helper.quiz_engine import quiz_package_registry

    if quiz_package_registry.get_optional(package_name) is None:
        return []
    return sorted(int(item["id"]) for item in get_quiz_table_info(package_name) or [])


# --------------------------------------------------------------------------- answers


@dataclass
class AnswerRow:
    question_id: int
    value: Any
    created_time: datetime | None
    edited_time: datetime | None
    row_id: int = 0


def _option_ids(value: Any) -> list[int] | None:
    """Chosen option ids of a decoded answer; None when it is not an option answer."""
    from helper.quiz.answer_store import decode_answer_value

    decoded = decode_answer_value(value) if isinstance(value, str) or value is None else value
    items = decoded if isinstance(decoded, list) else [decoded]
    chosen = []
    for item in items:
        if item is None or item == "":
            continue
        if isinstance(item, bool):
            return None
        try:
            number = float(item)
        except (TypeError, ValueError):
            return None
        if number != int(number):
            return None
        chosen.append(int(number))
    return chosen


@dataclass
class QuestionnaireResult:
    quiz_id: int
    answered: int = 0
    average_response_seconds: float | None = None
    fast_responses: bool | None = None  # None: not evaluable
    comparable: int = 0
    repeated_answer_ratio: float | None = None
    repeated_answers: bool | None = None  # None: not evaluable
    repeated_applicable: bool = True
    notes: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.fast_responses or self.repeated_answers:
            return FLAGGED
        if self.fast_responses is None or (self.repeated_applicable and self.repeated_answers is None):
            return NOT_EVALUATED
        return CLEAR

    def as_dict(self) -> dict[str, Any]:
        return {
            "quiz_id": self.quiz_id,
            "status": self.status,
            "answered": self.answered,
            "average_response_seconds": self.average_response_seconds,
            "fast_responses": self.fast_responses,
            "comparable": self.comparable,
            "repeated_answer_ratio": self.repeated_answer_ratio,
            "repeated_answers": self.repeated_answers if self.repeated_applicable else None,
            "repeated_applicable": self.repeated_applicable,
            "notes": sorted(set(self.notes)),
        }


def evaluate_questionnaire(quiz_id: int, rules: dict[int, QuestionRule], rows: Iterable[AnswerRow]) -> QuestionnaireResult:
    """Both criteria for one questionnaire from its stored answer rows (pure)."""
    result = QuestionnaireResult(quiz_id=quiz_id)
    by_question: dict[int, list[AnswerRow]] = defaultdict(list)
    for row in rows:
        if row.question_id in rules:
            by_question[row.question_id].append(row)
        else:
            result.notes.append("answer_outside_definition")

    answered: list[tuple[QuestionRule, list[int], datetime | None, datetime | None]] = []
    for question_id, question_rows in by_question.items():
        if len(question_rows) > 1:
            result.notes.append("duplicate_answer_rows")
        # The stored answer is the last write (as in scoring); its span covers every write.
        question_rows.sort(key=lambda item: (item.edited_time or item.created_time or datetime.min, item.row_id))
        chosen = _option_ids(question_rows[-1].value)
        if chosen is None:
            result.notes.append("non_option_answer")
            continue
        if not chosen:
            continue  # skipped (optional question)
        rule = rules[question_id]
        if not set(chosen) <= rule.option_ids:
            result.notes.append("unknown_option")
            continue
        created = [item.created_time for item in question_rows]
        writes = [item.edited_time or item.created_time for item in question_rows]
        first = None if any(value is None for value in created) else min(created)
        last = None if any(value is None for value in writes) else max(writes)
        if first is not None and last is not None and last < first:
            first = last = None  # inverted edit stamp: unreliable
        answered.append((rule, chosen, first, last))

    result.answered = len(answered)
    # Criterion A
    if result.answered < MIN_TIMED_ANSWERS:
        result.notes.append("too_few_answers")
    elif any(first is None or last is None for _, _, first, last in answered):
        result.notes.append("missing_timestamps")
    else:
        span = (max(last for *_, last in answered) - min(first for _, _, first, _ in answered)).total_seconds()
        if span <= 0:
            result.notes.append("unreliable_timestamps")
        else:
            average = span / result.answered
            result.average_response_seconds = round(average, 3)
            result.fast_responses = average < FAST_AVERAGE_SECONDS

    # Criterion B
    if not any(rule.scale is not None for rule in rules.values()):
        result.repeated_applicable = False
        return result
    scales: dict[tuple, Counter] = defaultdict(Counter)
    for rule, chosen, _, _ in answered:
        if rule.scale is not None and len(chosen) == 1:
            scales[rule.scale][chosen[0]] += 1
    result.comparable = sum(sum(counter.values()) for counter in scales.values())
    if result.comparable < MIN_COMPARABLE_ANSWERS:
        result.notes.append("too_few_comparable_answers")
        return result
    repeated = sum(max(counter.values()) for counter in scales.values())
    ratio = repeated / result.comparable
    result.repeated_answer_ratio = round(ratio, 4)
    result.repeated_answers = ratio >= REPEAT_RATIO
    return result


@dataclass
class AttemptEvaluation:
    status: str
    fast_responses: bool
    repeated_answers: bool
    details: dict[str, Any]


def combine(questionnaires: list[QuestionnaireResult], expected_quiz_ids: list[int]) -> AttemptEvaluation:
    """Attempt outcome: flagged if any questionnaire is, clear only if all are clear."""
    fast = any(item.fast_responses for item in questionnaires)
    repeated = any(item.repeated_answers for item in questionnaires)
    seen = {item.quiz_id for item in questionnaires}
    if fast or repeated:
        status = FLAGGED
    elif expected_quiz_ids and seen >= set(expected_quiz_ids) and all(item.status == CLEAR for item in questionnaires):
        status = CLEAR
    else:
        status = NOT_EVALUATED
    details = {
        "rule_version": RULE_VERSION,
        "thresholds": {
            "fast_average_seconds": FAST_AVERAGE_SECONDS,
            "repeat_ratio": REPEAT_RATIO,
            "min_scale_questions": MIN_SCALE_QUESTIONS,
            "min_comparable_answers": MIN_COMPARABLE_ANSWERS,
        },
        "questionnaires": [item.as_dict() for item in sorted(questionnaires, key=lambda item: item.quiz_id)],
    }
    if not expected_quiz_ids:
        details["reason"] = "package_not_registered"
    elif status == NOT_EVALUATED:
        details["reason"] = "insufficient_data"
    return AttemptEvaluation(status, fast, repeated, details)


def evaluate_attempt(session: Session, attempt: NamaPackageAttempt) -> AttemptEvaluation:
    """Evaluate every questionnaire of the attempt's own package and storage key."""
    quiz_ids = _package_quiz_ids(attempt.package_name)
    quiz_rows = {
        int(row.quiz_id): int(row.id)
        for row in session.execute(
            select(QuizAttempt.id, QuizAttempt.quiz_id).where(
                QuizAttempt.user_id == attempt.stu_user_id,
                QuizAttempt.quiz_kind == attempt.storage_kind,
                QuizAttempt.quiz_id.in_(quiz_ids or [-1]),
            )
        )
    }
    results = []
    for quiz_id in quiz_ids:
        row_id = quiz_rows.get(quiz_id)
        rules = _definition_rules(attempt.package_name, quiz_id)
        rows = []
        if row_id is not None:
            rows = [
                AnswerRow(
                    question_id=int(item.question_id),
                    value=item.answer_value,
                    created_time=item.created_time,
                    edited_time=item.edited_time,
                    row_id=int(item.id),
                )
                for item in session.execute(
                    select(
                        QuizQuestionAnswer.id,
                        QuizQuestionAnswer.question_id,
                        QuizQuestionAnswer.answer_value,
                        QuizQuestionAnswer.created_time,
                        QuizQuestionAnswer.edited_time,
                    ).where(QuizQuestionAnswer.attempt_id == row_id)
                )
            ]
        result = evaluate_questionnaire(quiz_id, rules, rows)
        if row_id is None:
            result.notes.append("questionnaire_missing")
        results.append(result)
    return combine(results, quiz_ids)


# --------------------------------------------------------------------------- persistence


_table_ok = False


def table_ready(bind) -> bool:
    """True once ``nama_attempt_quality`` exists (the API degrades to 'not evaluated')."""
    global _table_ok
    if not _table_ok:
        _table_ok = inspect(bind).has_table(NamaAttemptQuality.__tablename__)
    return _table_ok


def _store(session: Session, attempt: NamaPackageAttempt, evaluation: AttemptEvaluation) -> str:
    """Insert, or replace a ``not_evaluated`` row; a final outcome is never overwritten.

    Runs in a session that has only read so far, so a lost insert race can roll it back.
    """
    now = datetime.now()
    values = {
        "status": evaluation.status,
        "fast_responses": evaluation.fast_responses,
        "repeated_answers": evaluation.repeated_answers,
        "rule_version": RULE_VERSION,
        "details_json": json.dumps(evaluation.details, ensure_ascii=False, sort_keys=True),
        "evaluated_at": now,
    }
    existing = session.execute(
        select(NamaAttemptQuality.status).where(NamaAttemptQuality.attempt_id == attempt.id)
    ).scalar_one_or_none()
    if existing is None:
        identity = {
            "attempt_id": attempt.id,
            "stu_user_id": attempt.stu_user_id,
            "package_name": attempt.package_name,
            "attempt_no": attempt.attempt_no,
        }
        try:
            session.add(NamaAttemptQuality(**identity, **values))
            session.commit()  # this session only read before; the unique index decides races
            return evaluation.status
        except IntegrityError:
            session.rollback()  # a concurrent job stored it first; use the conditional update
    session.execute(
        update(NamaAttemptQuality)
        .where(NamaAttemptQuality.attempt_id == attempt.id, NamaAttemptQuality.status == NOT_EVALUATED)
        .values(**values, edited_time=now)
    )
    session.flush()
    return session.execute(
        select(NamaAttemptQuality.status).where(NamaAttemptQuality.attempt_id == attempt.id)
    ).scalar_one()


def ensure_evaluated(session_factory: Callable, attempt_id: int) -> str | None:
    """Evaluate a completed attempt once, inside the report workflow. Never raises.

    A completed outcome is kept on regeneration; ``not_evaluated`` is retried. A failure is
    recorded as ``not_evaluated`` (when possible) and never blocks or alters the report.
    """
    try:
        with session_factory() as session:
            if not table_ready(session.get_bind()):
                logger.warning("nama_attempt_quality is missing; attempt %s stays unevaluated", attempt_id)
                return None
            attempt = session.get(NamaPackageAttempt, attempt_id)
            if attempt is None or attempt.state != "completed":
                return None
            current = session.execute(
                select(NamaAttemptQuality.status).where(NamaAttemptQuality.attempt_id == attempt_id)
            ).scalar_one_or_none()
            if current in FINAL_STATUSES:
                return current
            return _store(session, attempt, evaluate_attempt(session, attempt))
    except Exception:
        logger.exception("Quality evaluation of attempt %s failed; the report continues", attempt_id)
    try:
        with session_factory() as session:
            attempt = session.get(NamaPackageAttempt, attempt_id)
            if attempt is not None and attempt.state == "completed":
                failed = AttemptEvaluation(
                    NOT_EVALUATED, False, False, {"rule_version": RULE_VERSION, "reason": "evaluation_error"}
                )
                return _store(session, attempt, failed)
    except Exception:
        logger.exception("Could not record the failed quality evaluation of attempt %s", attempt_id)
    return None


def seed_historical(session: Session) -> int:
    """Existing completed attempts start as ``confirmed_clear`` without any calculation.

    Additive and idempotent: only completed attempts without a row whose report job is not in
    flight. Attempts completed later are evaluated normally by the report workflow.
    """
    now = datetime.now()
    source = select(
        NamaPackageAttempt.id,
        NamaPackageAttempt.stu_user_id,
        NamaPackageAttempt.package_name,
        NamaPackageAttempt.attempt_no,
        literal(CLEAR),
        literal(False),
        literal(False),
        literal("{}"),
        literal(now),
        literal(now),
    ).where(
        NamaPackageAttempt.state == "completed",
        NamaPackageAttempt.report_status.not_in(IN_FLIGHT_REPORTS),
        ~select(NamaAttemptQuality.id).where(NamaAttemptQuality.attempt_id == NamaPackageAttempt.id).exists(),
    )
    result = session.execute(
        insert(NamaAttemptQuality).from_select(
            [
                "attempt_id",
                "stu_user_id",
                "package_name",
                "attempt_no",
                "status",
                "fast_responses",
                "repeated_answers",
                "details_json",
                "created_time",
                "edited_time",
            ],
            source,
        )
    )
    session.flush()
    return int(result.rowcount or 0)


# --------------------------------------------------------------------------- read model


def public_view(row: NamaAttemptQuality | None) -> dict[str, Any]:
    """What an authorised manager sees: status and reasons, never the raw details."""
    if row is None or row.status not in STATUSES:
        return {"status": NOT_EVALUATED, "reasons": []}
    reasons = []
    if row.status == FLAGGED:
        if row.fast_responses:
            reasons.append(REASON_FAST)
        if row.repeated_answers:
            reasons.append(REASON_REPEATED)
    return {"status": row.status, "reasons": reasons}


def views_for(session: Session, attempt_ids: Iterable[int]) -> dict[int, dict[str, Any]]:
    """Manager quality views keyed by attempt id; missing rows read as 'not_evaluated'."""
    ids = sorted({int(item) for item in attempt_ids if item is not None})
    if not ids:
        return {}
    rows = {}
    if table_ready(session.get_bind()):
        rows = {
            row.attempt_id: row
            for row in session.execute(
                select(NamaAttemptQuality).where(NamaAttemptQuality.attempt_id.in_(ids))
            ).scalars()
        }
    return {attempt_id: public_view(rows.get(attempt_id)) for attempt_id in ids}
