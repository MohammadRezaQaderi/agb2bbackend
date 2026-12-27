"""The safety lock against the project's own PSY scorers, so a change there cannot silently open it."""

import json

import pytest

from games import safety
from helper.db.sqlalchemy.models import QuizLabel
from helper.db.sqlalchemy.session import session_scope
from helper.psy_reports.context import subscale_ranges
from quiz_packages.psy.provider import load_packages


def _result(package, highest):
    labels = {name: bounds[1 if highest else 0] for name, bounds in subscale_ranges(package).items()}
    answers = {}
    for question in load_packages().PACKAGES[package]["scoring_questions"]:
        totals = {option: sum(value for _, value in effects) for option, effects in question["answers"].items()}
        answers[str(question.get("id") or question.get("question_id"))] = (max if highest else min)(
            totals, key=totals.get
        )
    return {"labels": labels, "answers": answers}


@pytest.mark.parametrize("package", safety.RISK_PACKAGES)
def test_the_highest_result_locks_and_the_lowest_opens(package):
    assert safety.lock_state(safety.Signals({package: _result(package, True)}, {})) == safety.LOCKED
    assert safety.lock_state(safety.Signals({package: _result(package, False)}, {})) == safety.OPEN


def test_the_newest_attempt_decides(student):
    """NAMA keeps later attempts as PSY_X@n."""
    from games import service

    with session_scope() as session:
        for kind, highest in (("PSY_DEP", False), ("PSY_DEP@2", True)):
            result = _result("PSY_DEP", highest)
            session.add(
                QuizLabel(
                    user_id=student,
                    quiz_kind=kind,
                    labels_json=json.dumps(result["labels"]),
                    definition_version="1",
                    scoring_version="1",
                    metadata_json=json.dumps({"answers": result["answers"]}),
                )
            )
    assert any(game["lock"] for game in service.hub(student)["games"])
