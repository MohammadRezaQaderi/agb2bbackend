"""Norm age and norm table of AG scoring legacy-v2.

stu.birth_date is a four-digit Jalali birth year. Without a month and day the completed years
can't be known, so the age is the years certainly completed: test year - birth year - 1. The test
year is the Jalali year of quiz_attempt.created_time of the Cattell questionnaire. That row is created
with the student's first saved answer, or when the last timer runs out if there was none, and its
created_time never changes. An age outside the norm table uses its youngest or oldest column.

Without a usable birth year (or test date) the norm age is DEFAULT_NORM_AGE, a product decision, and
the result says so. legacy-v1 measures every age in the year 1400.
"""

from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.queries.quiz import get_attempt_for_user_kind_quiz
from helper.db.sqlalchemy.queries.students import get_student_birth_date
from helper.psy_reports.formatting import gregorian_to_jalali
from helper.quiz.check_score import iq_scores_ages

FIRST_BIRTH_YEAR = 1300  # as in the student import workbook
CATTELL_QUIZ_ID = 1
DEFAULT_NORM_AGE = 14

# The published value (IQ 20) contradicts its own level and its neighbours, and no source for the
# right one was found. None holds the report until a psychologist confirms it.
UNCONFIRMED = {(15, 43)}
NORMS = {
    age: {raw: None if (age, raw) in UNCONFIRMED else entry for raw, entry in column.items()}
    for age, column in iq_scores_ages.items()
}


def _default(reason: str) -> dict:
    return {"source": "default", "reason": reason, "norm_age": DEFAULT_NORM_AGE}


def norm_age(birth_date, tested_at) -> dict:
    """The norm age, whether it was calculated or defaulted, and what it is based on."""
    text = str(birth_date or "").strip()
    if not text:
        return _default("birth_year_missing")
    if len(text) != 4 or not text.isdecimal() or int(text) < FIRST_BIRTH_YEAR:
        return _default("birth_year_invalid")
    if tested_at is None:
        return _default("test_date_missing")
    birth_year = int(text)
    test_year = gregorian_to_jalali(tested_at.year, tested_at.month, tested_at.day)[0]
    if birth_year >= test_year:  # a future year, or a Gregorian one
        return _default("birth_year_not_before_test_year")
    age = test_year - birth_year - 1
    return {
        "source": "calculated",
        "birth_year": birth_year,
        "test_year": test_year,
        "age": age,
        "norm_age": min(max(age, min(NORMS)), max(NORMS)),
    }


def student_norm_age(user_id: int) -> dict:
    with session_scope() as session:
        birth_date = get_student_birth_date(session=session, user_id=user_id)
        cattell = get_attempt_for_user_kind_quiz(session, user_id, "AG", CATTELL_QUIZ_ID)
    return norm_age(birth_date, cattell["created_time"] if cattell else None)
