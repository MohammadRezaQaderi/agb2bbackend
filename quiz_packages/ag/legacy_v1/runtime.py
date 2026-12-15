"""AG legacy-v1 scoring and report runtime."""

from helper.quiz_engine.runtime_provider import StaticQuizRuntimeProvider
from quiz_packages.ag.legacy_v1 import DEFINITION_VERSION, PACKAGE_NAME, SCORING_VERSION


def score_user(user_id: int, record_missing_answer=None):
    """record_missing_answer(user_id, question_id): by default a quiz_missing_answers row."""
    from helper.quiz.check_score import ag_score_computation

    return ag_score_computation(user_id, user_age=14, record_missing_answer=record_missing_answer)


def calculate_report_data(scores):
    from quiz_packages.ag.legacy_v1.generated_brain import calculate

    return calculate(scores)


def create_runtime_provider():
    return StaticQuizRuntimeProvider(
        package_name=PACKAGE_NAME,
        scoring_version=SCORING_VERSION,
        definition_versions=(DEFINITION_VERSION,),
        required_quiz_count=7,
        scorer=score_user,
        report_handler="_handle_ag_report",
        report_calculator=calculate_report_data,
    )
