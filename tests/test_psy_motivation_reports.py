import re
import zipfile
from datetime import datetime

import pytest

from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, motivation
from helper.psy_reports.context import subscale_ranges

RANGES = subscale_ranges("PSY_MOTIVATION")
FAVOURABLE_HIGH = {
    "efficency.motive",
    "innerworth.motive",
    "cognetive.motive",
    "selfcontol.motive",
    "effort.motive",
    "emocollab.motive",
    "cogcollab.motive",
    "behcollab.motive",
}


def _labels(good=1.0, **overrides):
    """good=1 → best possible student, good=0 → worst; SDQ scales at their minimum."""
    labels = {}
    for scale, (low, high) in RANGES.items():
        if scale in FAVOURABLE_HIGH:
            labels[scale] = low + (high - low) * good
        elif scale.endswith(".motive") and scale.split(".")[0] in {
            "adhd",
            "emotionsign",
            "odd",
            "peersproblem",
            "socialbeh",
        }:
            labels[scale] = low
        else:  # procrastination and exam anxiety: high is unfavourable
            labels[scale] = high - (high - low) * good
    labels.update(overrides)
    return labels


def test_best_student_is_level_one_everywhere():
    scores = motivation.score(_labels(1.0))
    assert {key: scores.level[key] for key in ("POST", "MSLQ", "SEFF", "SES", "SDQ", "REFER")} == dict.fromkeys(
        ("POST", "MSLQ", "SEFF", "SES", "SDQ", "REFER"), 1
    )
    assert set(scores.profile_level.values()) == {1}
    assert scores.std["MSLQ"] == pytest.approx(0)


def test_worst_student_needs_referral_and_protocol_b():
    scores = motivation.score(_labels(0.0))
    assert (scores.level["POST"], scores.level["SES"]) == (4, 4)
    assert scores.refer == 3
    assert scores.protocol == 2
    assert scores.profile_level["Mslqanx"] == 3


def test_exam_anxiety_is_reversed_inside_the_mslq_total():
    calm = motivation.score(_labels(0.5, **{"examanx.motive": 6}))
    anxious = motivation.score(_labels(0.5, **{"examanx.motive": 30}))
    assert calm.std["MSLQ"] < anxious.std["MSLQ"]


def test_borderline_sdq_alone_gives_referral_two():
    scores = motivation.score(_labels(1.0, **{"adhd.motive": 10, "emotionsign.motive": 7}))
    assert scores.level["SDQ"] == 2
    assert scores.refer == 2


def _context(labels, history=()):
    return PsyReportContext(
        "PSY_MOTIVATION",
        PsyStudent("دانش‌آموز آزمون", "دهم", consultant="مشاور آزمون"),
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
@pytest.mark.parametrize("good", [1.0, 0.55, 0.0])
def test_every_template_fills_without_leftover_markers_or_variables(tmp_path, good):
    history = [PsyAttempt(_labels(0.4), datetime(2026, 9, 1))]
    for plan in motivation.build_plans(_context(_labels(good), history)):
        texts = _texts(plan.fill(TEMPLATE_DIR, tmp_path))
        assert not re.search(r"\[[A-Z][A-Z0-9_]*\]", "\n".join(texts))
        for family in plan.families:
            assert not any(re.fullmatch(rf"{family}\d+", text) for text in texts), family


@pytest.mark.private_docx
def test_student_report_wording_follows_favourable_direction(tmp_path):
    plan = motivation.build_plans(_context(_labels(1.0)))[0]
    texts = _texts(plan.fill(TEMPLATE_DIR, tmp_path))
    assert "وضعیت تو در این بخش:  انگیزهٔ بالا" in texts
    assert "وضعیت تو در این بخش:  خودکارآمدی بالا" in texts


def test_protocol_supplements_and_family_guide():
    _, _, protocols, family = motivation.build_plans(_context(_labels(0.0)))
    assert protocols.keep == {"Motivationprotocol2", "Referral4", "MSLQ4", "PASS4", "SES4"}
    assert family.keep == {f"Familyprofile{motivation.score(_labels(0.0)).profile}", "Familyrefer3"}
