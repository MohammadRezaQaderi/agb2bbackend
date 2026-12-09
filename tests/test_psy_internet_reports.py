import re
import zipfile
from datetime import datetime

import pytest

from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, internet

CALCULATOR_EXAMPLE = {  # «محاسبه‌گر اینترنت» sample student
    "internetgameaddict.inter": 27,
    "onlinesocial.inter": 9,
    "moodstablizer.inter": 11,
    "mind.inter": 8,
    "internetOCD.inter": 9,
    "negetive.inter": 7,
    "sleepPSQ.inter": 22,
    "emocollab.internet": 18,
    "cogcollab.internet": 16,
    "behcollab.internet": 17,
    "adhd.inter": 4,
    "emotionsign.inter": 5,
    "odd.inter": 2,
    "peersproblem.inter": 3,
    "socialbeh.inter": 5,
}


def _labels(**overrides):
    return {**CALCULATOR_EXAMPLE, **overrides}


def test_matches_the_workbook_calculator():
    scores = internet.score(_labels())
    assert scores.std["NET"] == pytest.approx(48.3333333)
    assert scores.engagement_pct == pytest.approx(55.4347826)
    assert scores.raw["SDQ"] == 14
    assert scores.std["IMPACT"] == pytest.approx(45.3520887)
    assert (scores.level["ENG"], scores.level["SDQ"], scores.level["GAME"]) == (2, 1, 2)
    assert (scores.level["IMPACT"], scores.refer) == (2, 1)
    assert scores.profile == 4
    assert scores.secondary == (3, 5)


@pytest.mark.parametrize("sdq, level", [(15, 1), (16, 2), (19, 2), (20, 3)])
def test_sdq_published_bands(sdq, level):
    labels = _labels(**{"adhd.inter": sdq, "emotionsign.inter": 0, "odd.inter": 0, "peersproblem.inter": 0})
    assert internet.score(labels).level["SDQ"] == level


def test_abnormal_sdq_means_referral_and_protocol_b():
    labels = _labels(**{"adhd.inter": 10, "emotionsign.inter": 10})
    scores = internet.score(labels)
    assert scores.refer == 3
    assert scores.protocol == 2


def test_wider_difficulties_pattern_needs_sdq_and_three_patterns():
    labels = _labels(**{"adhd.inter": 10, "emotionsign.inter": 6})  # SDQ 21, five patterns ≥ 40
    assert internet.score(labels).profile == 6


def _context(labels, history=()):
    return PsyReportContext(
        "PSY_INTERNET",
        PsyStudent("دانش‌آموز آزمون", "نهم", consultant="مشاور آزمون"),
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


@pytest.mark.parametrize(
    "labels",
    [
        _labels(),
        {scale: 0 if "collab" in scale else value for scale, value in _labels().items()},
        _labels(**{"adhd.inter": 10, "emotionsign.inter": 10, "internetgameaddict.inter": 45}),
    ],
)
@pytest.mark.private_docx
def test_every_template_fills_without_leftover_markers_or_variables(tmp_path, labels):
    history = [PsyAttempt(_labels(), datetime(2026, 9, 1))]
    for plan in internet.build_plans(_context(labels, history)):
        texts = _texts(plan.fill(TEMPLATE_DIR, tmp_path))
        assert not re.search(r"\[[A-Z][A-Z0-9_]*\]", "\n".join(texts))
        for family in plan.families:
            assert not any(re.fullmatch(rf"{family}\d+", text) for text in texts), family


@pytest.mark.private_docx
def test_family_guide_names_and_referral(tmp_path):
    labels = _labels(**{"adhd.inter": 10, "emotionsign.inter": 6})
    family = internet.build_plans(_context(labels))[3]
    assert family.keep == {"Familyprofile6", "Familyrefer3"}
    texts = _texts(family.fill(TEMPLATE_DIR, tmp_path))
    assert "نام دانش‌آموز: دانش‌آموز آزمون" in texts
    assert "نام مشاور مدرسه: مشاور آزمون" in texts


def test_summary_reverses_engagement_and_has_no_impact_raw():
    summary = internet.build_plans(_context(_labels()))[1]
    assert summary.variables["[ENG_STD]"] == "۴۵"  # 100 − 55.4
    assert summary.variables["[IMPACT_RAW]"] == "—"
    assert set(summary.media) == {"n_net_bar.png", "n_net_radar.png"}
