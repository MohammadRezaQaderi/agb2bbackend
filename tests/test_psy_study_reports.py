import re
import zipfile
from datetime import datetime

import pytest

from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, study
from helper.psy_reports.context import subscale_ranges

RANGES = subscale_ranges("PSY_STUDY_SKILLS")


def _labels(habits=1.0, intrinsic=1.0, controlled=0.0, **overrides):
    labels = {}
    for scale, (low, high) in RANGES.items():
        if scale.endswith("PSSHI"):
            share = habits
        elif scale in ("intrsicmotSRQ", "determindSRQ", "internalHEMS"):
            share = intrinsic
        else:  # internalSRQ, externalSRQ, extrnalHEMS
            share = controlled
        labels[scale] = low + (high - low) * share
    labels.update(overrides)
    return labels


def test_rai_formula_spans_minus_nine_to_nine():
    assert study.score(_labels(intrinsic=1.0, controlled=0.0)).rai == pytest.approx(9)
    assert study.score(_labels(intrinsic=0.0, controlled=1.0)).rai == pytest.approx(-9)
    assert study.score(_labels(intrinsic=1.0, controlled=0.0)).level["RAI"] == 1


@pytest.mark.parametrize("intrinsic, controlled, style", [(1, 0, 1), (1, 1, 2), (0, 1, 3), (0, 0, 4)])
def test_motivation_styles(intrinsic, controlled, style):
    assert study.score(_labels(intrinsic=intrinsic, controlled=controlled)).style == style


def test_priority_is_weakest_skill_and_second_only_below_seventy():
    scores = study.score(_labels(habits=0.9, **{"examPSSHI": 8, "memoryPSSHI": 10}))
    assert scores.priority == 7  # exam 20%
    assert scores.second == 5  # memory 62.5% < 70
    strong = study.score(_labels(habits=0.9, **{"examPSSHI": 8}))
    assert strong.second is None  # every other skill ≥ 70%


def test_low_wellbeing_and_low_motivation_mean_referral_three():
    scores = study.score(_labels(habits=0.6, intrinsic=0.0, controlled=0.0, **{"wellbeingPSSHI": 2}))
    assert scores.habit_level[8] == 3 and scores.style == 4
    assert scores.refer == 3
    assert scores.protocol == 2


def _context(labels, history=()):
    return PsyReportContext(
        "PSY_STUDY_SKILLS",
        PsyStudent("دانش‌آموز آزمون", "یازدهم"),
        PsyAttempt(labels, datetime(2026, 11, 20)),
        tuple(history),
    )


def _texts(path):
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml").decode()
    return [
        "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p)).strip()
        for p in re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S)
    ]


@pytest.mark.private_docx
@pytest.mark.parametrize("labels", [_labels(), _labels(0.5, 0.5, 0.5), _labels(0.0, 0.0, 1.0)])
def test_every_template_fills_without_leftover_markers_or_variables(tmp_path, labels):
    history = [PsyAttempt(_labels(0.4, 0.4, 0.4), datetime(2026, 9, 1))]
    for plan in study.build_plans(_context(labels, history)):
        texts = _texts(plan.fill(TEMPLATE_DIR, tmp_path))
        assert not re.search(r"\[[A-Z][A-Z0-9_]*\]", "\n".join(texts))
        for family in plan.families:
            assert not any(re.fullmatch(rf"{family}\d+", text) for text in texts), family


def test_summary_counts_a_rise_as_improvement_and_shows_signed_rai():
    better = _context(_labels(0.9, 0.9, 0.1), [PsyAttempt(_labels(0.4, 0.4, 0.4), datetime(2026, 9, 1))])
    summary = study.build_plans(better)[1]
    assert "Ktrend1" in summary.keep
    assert summary.variables["[HAB_DELTA]"].startswith("▲")
    assert summary.variables["[RAI_RAW]"].startswith("+")
    assert set(summary.media) == {"st_n_study_bar.png", "st_n_study_radar.png"}
