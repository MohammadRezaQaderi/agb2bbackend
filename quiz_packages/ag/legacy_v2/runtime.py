"""AG legacy-v2 scoring runtime; reports are the legacy-v1 ones except for the IQ explanation."""

from helper.quiz_engine.runtime_provider import StaticQuizRuntimeProvider
from quiz_packages.ag.legacy_v1 import DEFINITION_VERSION, PACKAGE_NAME
from quiz_packages.ag.legacy_v1.runtime import calculate_report_data
from quiz_packages.ag.legacy_v2 import SCORING_VERSION
from quiz_packages.ag.legacy_v2.reports import catel_info


def score_user(user_id: int, record_missing_answer=None):
    """record_missing_answer(user_id, question_id): by default a quiz_missing_answers row."""
    from helper.quiz.check_score import ag_score_computation
    from quiz_packages.ag.legacy_v2 import norms, scoring

    age = norms.student_norm_age(user_id)
    labels, correct, wrong, unanswered = ag_score_computation(
        user_id,
        user_age=age["norm_age"],
        age_from_birth_date=False,
        record_missing_answer=record_missing_answer,
        schema=scoring.quiz_questions_answer_schema,
        cattell_ids=scoring.CATTELL_QUESTION_IDS,
        any_choice_order=True,
        norms=norms.NORMS,
    )
    labels["Cattell_Norm_Age"] = age  # what the IQ was based on; birth_date can be edited later
    return labels, correct, wrong, unanswered


def create_runtime_provider():
    return StaticQuizRuntimeProvider(
        package_name=PACKAGE_NAME,
        scoring_version=SCORING_VERSION,
        definition_versions=(DEFINITION_VERSION,),
        required_quiz_count=7,
        scorer=score_user,
        report_handler="_handle_ag_report",
        report_calculator=calculate_report_data,
        iq_text=catel_info,
    )
