"""Cattell rules of AG scoring legacy-v2.

Differences from legacy-v1; every other AG scale is scored identically:

* The scored questions are the ones the questionnaire definition does not mark as examples.
  legacy-v1 kept its own flags, shifted by one in the matrices section: it scored example 33,
  which has no key, and skipped real question 36, which has one.
* Correct, wrong and unanswered count those 50 questions, not all 61.
* The two choices of a classification question (19-32) are correct in either order. legacy-v1
  compared them in the order the student clicked.
* The norm age is the student's age when Cattell was taken, or 14 without a usable birth year.
  The one unconfirmed norm value holds the report (see norms.py).
* IQ 85-119 gets its own explanation in Report 1 (see reports.py).
"""

from quiz_packages.ag.legacy_v1.questions import ag_quiz_info
from quiz_packages.ag.legacy_v1.scoring import quiz_questions_answer_schema as legacy_v1_schema

EXAMPLE_IDS = frozenset(
    question["question_id"]
    for quiz in ag_quiz_info
    for section in quiz["sections"]
    for question in section["questions"]
    if question.get("question_answer")
)

quiz_questions_answer_schema = [
    {**question, "have_answer": question["question_id"] in EXAMPLE_IDS} for question in legacy_v1_schema
]

CATTELL_QUESTION_IDS = tuple(
    question["question_id"]
    for question in quiz_questions_answer_schema
    if question["kind"] == "ca" and not question["have_answer"]
)

