"""AG scoring legacy-v2: the legacy-v1 questionnaires with corrected Cattell scoring.

The questions are unchanged, so attempts keep definition version legacy-v1. ``scoring`` lists the
differences from scoring legacy-v1, which stays available for the attempts that were taken under it.
"""

from helper.quiz_engine import StaticQuizPackageProvider
from quiz_packages.ag.legacy_v1 import DEFINITION_VERSION, PACKAGE_NAME
from quiz_packages.ag.legacy_v1.catalog import quiz_summaries
from quiz_packages.ag.legacy_v1.questions import ag_quiz_info

SCORING_VERSION = "legacy-v2"


def create_provider():
    return StaticQuizPackageProvider(
        package_name=PACKAGE_NAME,
        definition_version=DEFINITION_VERSION,
        scoring_version=SCORING_VERSION,
        quizzes=ag_quiz_info,
        quiz_summaries=quiz_summaries,
    )
