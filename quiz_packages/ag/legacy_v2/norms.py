"""Norm age and norm table of AG scoring legacy-v2.

stu.birth_date is a four-digit Jalali birth year. Without a month and day the completed years
can't be known, so the age is the years certainly completed: test year - birth year - 1. The test
year is the Jalali year in which the student's first Cattell answer was saved, which never changes.
An age outside the norm table uses its youngest or oldest column.

legacy-v1 measures every age in the year 1400 and scores a student without a birth year as 14.
"""

from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.queries.quiz import get_attempt_for_user_kind_quiz
from helper.db.sqlalchemy.queries.students import get_student_birth_date
from helper.psy_reports.formatting import gregorian_to_jalali
from helper.quiz.check_score import iq_scores_ages

FIRST_BIRTH_YEAR = 1300  # as in the student import workbook
CATTELL_QUIZ_ID = 1

# The published value (IQ 20) contradicts its own level and its neighbours, and no source for the
# right one was found. None holds the report until a psychologist confirms it.
UNCONFIRMED = {(15, 43)}
NORMS = {
    age: {raw: None if (age, raw) in UNCONFIRMED else entry for raw, entry in column.items()}
    for age, column in iq_scores_ages.items()
}


class NormAgeError(ValueError):
    """The norm age can't be determined. Messages never contain the stored value."""


def norm_age(birth_date, tested_at) -> dict[str, int]:
    """The norm age and what it was calculated from."""
    if tested_at is None:
        raise NormAgeError("Cattell norm age: the test date is missing")
    test_year = gregorian_to_jalali(tested_at.year, tested_at.month, tested_at.day)[0]
    text = str(birth_date or "").strip()
    if not text:
        raise NormAgeError("Cattell norm age: the student's birth year is missing")
    if len(text) != 4 or not text.isdecimal():
        raise NormAgeError("Cattell norm age: the student's birth year is not a four-digit year")
    birth_year = int(text)
    if not FIRST_BIRTH_YEAR <= birth_year < test_year:
        raise NormAgeError("Cattell norm age: the student's birth year is not a Jalali year before the test year")
    age = test_year - birth_year - 1
    return {
        "birth_year": birth_year,
        "test_year": test_year,
        "age": age,
        "norm_age": min(max(age, min(NORMS)), max(NORMS)),
    }


def student_norm_age(user_id: int) -> dict[str, int]:
    with session_scope() as session:
        birth_date = get_student_birth_date(session=session, user_id=user_id)
        cattell = get_attempt_for_user_kind_quiz(session, user_id, "AG", CATTELL_QUIZ_ID)
    return norm_age(birth_date, cattell["created_time"] if cattell else None)
