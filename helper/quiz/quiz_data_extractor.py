from helper.quiz_engine import quiz_package_registry
from quiz_packages.ag.legacy_v1.catalog import quiz_summaries as ag_quiz_table_info
from quiz_packages.builtin import BUILTIN_PACKAGE_FACTORIES
from quiz_packages.scl.legacy_v1.catalog import quiz_summaries as scl_quiz_table_info


def get_ag_quiz_table_info():
    return ag_quiz_table_info


def get_scl_quiz_table_info():
    return scl_quiz_table_info


# Backward compatibility - keep old variable and function names pointing to AG pack
# quiz_info = ag_quiz_info
quiz_table_info = ag_quiz_table_info


def _register_static_packages():
    for create_provider in BUILTIN_PACKAGE_FACTORIES:
        provider = create_provider()
        if quiz_package_registry.get_optional(provider.package_name) is None:
            quiz_package_registry.register(provider)


_register_static_packages()


def get_quiz_info(quiz_id, kind="AG"):
    """
    Return API-safe quiz data for the given quiz_id and kind.
    Data is loaded from:
      - AG:  quiz_packages.ag.legacy_v1.questions.ag_quiz_info
      - SCL: quiz_packages.scl.legacy_v1.questions.scl_quiz_info
    """
    provider = quiz_package_registry.get_optional(kind)
    return provider.get_public_quiz(quiz_id) if provider else None


def get_private_quiz_info(quiz_id, kind="AG"):
    """Return the complete static definition for trusted backend processing."""
    provider = quiz_package_registry.get_optional(kind)
    return provider.get_quiz(quiz_id) if provider else None


def real_question_ids(quiz_info):
    """Question ids of a questionnaire that students answer, i.e. without its examples."""
    return sorted(
        int(question["question_id"])
        for section in (quiz_info or {}).get("sections", [])
        for question in section.get("questions", [])
        if question.get("question_id") is not None and not question.get("is_example")
    )


def opening_question_ids(quiz_info):
    """Question ids that may be the first stored answer of a questionnaire.

    The student client shows examples locally and submits every other question in order, except
    that a timed section can run out: the client then moves on to the next section and submits
    nothing for the unanswered questions. So the first stored answer is the first real question
    of the first section that has one, or of a later section when every section before it is
    timed or holds only examples. The very first question also stays valid when it is an
    example, because older clients submitted the examples.
    """
    opening = set()
    for section in (quiz_info or {}).get("sections", []):
        questions = [question for question in section.get("questions", []) if question.get("question_id") is not None]
        if questions and not opening:
            opening.add(int(questions[0]["question_id"]))
        first_real = next((question for question in questions if not question.get("is_example")), None)
        if first_real is None:
            continue
        opening.add(int(first_real["question_id"]))
        if not section.get("time"):
            break
    return opening


def timeout_question_ids(quiz_info):
    """Questions on which the client may report that time ran out and finish the questionnaire.

    The client does that only in the last section and only when that section is timed; when an
    earlier timed section runs out it just moves on. So a questionnaire whose last section has no
    time limit has none. The server keeps no timer: this checks the structure, not that the time
    really ran out.
    """
    sections = [section for section in (quiz_info or {}).get("sections", []) if section.get("questions")]
    if not sections or not sections[-1].get("time"):
        return set()
    return set(real_question_ids({"sections": sections[-1:]}))


def is_acceptable_answer(quiz_info, question_id, answer):
    """Whether ``answer`` is a non-empty choice the client would let the student submit."""
    for section in (quiz_info or {}).get("sections", []):
        for question in section.get("questions", []):
            if question.get("question_id") != question_id or question.get("is_example"):
                continue
            if not isinstance(answer, list) or not all(type(item) is int for item in answer):
                return False
            options = {option.get("answer_id") for option in question.get("answers", [])}
            smallest = max(1, int(question.get("min_answer_select") or 0))
            largest = int(question.get("max_answer_select") or 1)
            return smallest <= len(answer) <= largest and len(set(answer)) == len(answer) and set(answer) <= options
    return False


def get_quiz_table_info(kind="AG"):
    provider = quiz_package_registry.get_optional(kind)
    if provider:
        return provider.list_quiz_summaries()
    # Preserve the legacy fallback until all callers validate package names.
    return quiz_package_registry.get("AG").list_quiz_summaries()


def get_package_quiz_counts(package_names=None):
    names = package_names or quiz_package_registry.package_names()
    return {
        package_name: len(get_quiz_table_info(package_name))
        for package_name in names
        if quiz_package_registry.get_optional(package_name)
    }


def get_quiz_name(quiz_id, kind="AG"):
    provider = quiz_package_registry.get_optional(kind)
    return provider.get_quiz_name(quiz_id) if provider else None


def get_last_question_id(kind="AG"):
    provider = quiz_package_registry.get_optional(kind)
    return provider.get_last_question_id() if provider else None


def get_definition_version(kind="AG"):
    provider = quiz_package_registry.get_optional(kind)
    return provider.definition_version if provider else None


def get_scoring_version(kind="AG"):
    provider = quiz_package_registry.get_optional(kind)
    return provider.scoring_version if provider else None
