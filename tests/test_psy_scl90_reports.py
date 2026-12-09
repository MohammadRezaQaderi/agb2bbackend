import re
import zipfile
from datetime import datetime

import pytest

from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, scl90
from quiz_packages.psy.provider import load_packages
from quiz_packages.psy.scoring import score_answers

QUESTIONS = [q["question_id"] for q in load_packages().PACKAGES["PSY_SCL90"]["scoring_questions"]]


def _answered(answer_id=1, **overrides):
    """All 90 items answered with one option (1 = «خیلی کم» = 0 … 5 = «خیلی زیاد» = 4)."""
    answers = {str(q): answer_id for q in QUESTIONS}
    answers.update({str(k): v for k, v in overrides.items()})
    labels, missing = score_answers("PSY_SCL90", answers)
    assert not missing
    return labels, answers


@pytest.mark.parametrize("answer_id, level", [(1, 1), (2, 2), (3, 3), (4, 4), (5, 4)])
def test_area_levels_and_global_indices(answer_id, level):
    labels, answers = _answered(answer_id)
    scores = scl90.score(labels, answers)
    assert {code: value for code, value in scores.level.items() if code != "ADD"} == dict.fromkeys(
        [code for code in scl90.AREAS if code != "ADD"], level
    )
    # Questions 15 and 59 are answered above «خیلی کم» whenever answer_id > 1, which forces ADD4.
    assert scores.level["ADD"] == (4 if answer_id > 1 else 1)
    assert scores.gsi == pytest.approx(answer_id - 1)
    assert scores.pst == (0 if answer_id == 1 else 90)


def test_psdi_is_total_over_positive_answers():
    labels, answers = _answered(1, **{"1": 5, "2": 3})  # 4 + 2 over two positive answers
    scores = scl90.score(labels, answers)
    assert scores.pst == 2
    assert scores.psdi == pytest.approx(3)


@pytest.mark.parametrize("question", [15, 59])
def test_death_thoughts_force_add4(question):
    labels, answers = _answered(1, **{str(question): 2})
    scores = scl90.score(labels, answers)
    assert scores.critical
    assert scores.level["ADD"] == 4
    assert scl90.score(*_answered(1)).level["ADD"] == 1


def _context(labels, answers):
    return PsyReportContext(
        "PSY_SCL90",
        PsyStudent("دانش‌آموز آزمون", "دهم", "موسسهٔ آزمون"),
        PsyAttempt(labels, datetime(2026, 11, 20), answers),
    )


def _texts(path):
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml").decode()
    return [
        "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p)).strip()
        for p in re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S)
    ]


@pytest.mark.private_docx
@pytest.mark.parametrize("answer_id", [1, 3, 5])
def test_templates_fill_without_tokens_or_markers(tmp_path, answer_id):
    labels, answers = _answered(answer_id, **{"59": 3})
    for plan in scl90.build_plans(_context(labels, answers)):
        texts = _texts(plan.fill(TEMPLATE_DIR, tmp_path))
        joined = "\n".join(texts)
        assert not re.search(r"#[A-Za-z_]+", joined)
        assert not any(re.fullmatch(r"(SOM|OC|INT|DEP|ANX|HOS|PHOB|PAR|PSY|ADD|GSI)\d", t) for t in texts)
        assert "ADD4" in plan.keep
