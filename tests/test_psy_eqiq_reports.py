import re
import zipfile
from datetime import datetime

import pytest

from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, eqiq
from helper.psy_reports.context import subscale_ranges
from quiz_packages.psy.provider import load_packages
from quiz_packages.psy.scoring import score_answers

RANGES = subscale_ranges("PSY_EQ_IQ")
PACKAGE = load_packages().PACKAGES["PSY_EQ_IQ"]
RAVEN_IDS = [
    q["question_id"]
    for q in PACKAGE["scoring_questions"]
    if any(s == "raven.eqiq" for c in q["answers"].values() for s, _ in c)
]


def _labels(eq_share=0.5, correct=36):
    labels = {s: low + (high - low) * eq_share for s, (low, high) in RANGES.items()}
    labels["raven.eqiq"] = correct
    return labels


@pytest.mark.parametrize(
    "correct, iq, level",
    [
        (36, 100, 3),
        (30, 90, 3),
        (29, 88, 2),
        (24, 80, 2),
        (23, 78, 1),
        (42, 110, 4),
        (48, 120, 4),
        (54, 130, 5),
        (0, 40, 1),
        (60, 140, 5),
    ],
)
def test_provisional_iq_and_levels(correct, iq, level):
    scores = eqiq.score(_labels(correct=correct))
    assert (scores.iq, scores.raven_level) == (iq, level)


@pytest.mark.parametrize("share, level", [(0.0, 1), (0.39, 1), (0.40, 2), (0.55, 3), (0.70, 4), (0.85, 5), (1.0, 5)])
def test_provisional_eq_levels(share, level):
    scores = eqiq.score(_labels(eq_share=share))
    assert scores.eq_level == level
    assert set(scores.skill_level.values()) == {level}


def test_wrong_and_unanswered_come_from_raven_answers():
    answers = {}
    for q in PACKAGE["scoring_questions"][:]:
        if q["question_id"] in RAVEN_IDS[:50]:
            answers[str(q["question_id"])] = 1
    labels, _ = score_answers("PSY_EQ_IQ", answers)
    labels = {**_labels(), **{k: v for k, v in labels.items() if k == "raven.eqiq"}}
    scores = eqiq.score(labels, answers)
    assert scores.correct + scores.wrong == 50
    assert scores.unanswered == 10
    assert eqiq.score(labels).wrong is None


def _context(labels, answers=None):
    return PsyReportContext(
        "PSY_EQ_IQ", PsyStudent("دانش‌آموز آزمون"), PsyAttempt(labels, datetime(2026, 11, 20), answers)
    )


def _texts(path):
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml").decode()
    return [
        "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p)).strip()
        for p in re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S)
    ]


@pytest.mark.private_docx
@pytest.mark.parametrize("share, correct", [(0.1, 10), (0.6, 36), (0.95, 58)])
def test_templates_fill_without_placeholders_or_markers(tmp_path, share, correct):
    answers = {str(q): 1 for q in RAVEN_IDS}
    for plan in eqiq.build_plans(_context(_labels(share, correct), answers)):
        texts = _texts(plan.fill(TEMPLATE_DIR, tmp_path))
        joined = "\n".join(texts)
        assert not any(placeholder in joined for placeholder in eqiq.PLACEHOLDERS.values())
        for family in plan.families:
            assert not any(re.fullmatch(rf"{family}\d", text) for text in texts), family
