import re
import zipfile
from datetime import datetime

import pytest

from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, social
from helper.psy_reports.context import subscale_ranges

RANGES = subscale_ranges("PSY_SOCIAL")
GOOD_WHEN_HIGH = {*social.SELF_ESTEEM_SCALES, *social.RELATION_SCALES.values(), social.CLASSMATE}


def _labels(good=1.0, **overrides):
    """good=1 → ideal student, good=0 → most difficulties (SDQ scales kept at minimum)."""
    labels = {}
    for scale, (low, high) in RANGES.items():
        if scale in GOOD_WHEN_HIGH:
            labels[scale] = low + (high - low) * good
        elif scale in social.SDQ_SCALES or scale == "socialbeh.social":
            labels[scale] = low
        else:  # Matson scales (difficulty) and unused scales
            labels[scale] = high - (high - low) * good
    labels.update(overrides)
    return labels


def test_ideal_student():
    scores = social.score(_labels(1.0))
    assert scores.belonging == pytest.approx(100)
    assert {k: scores.level[k] for k in ("BEL", "MESSY", "SELF", "REL", "SDQ", "REFER", "Relpeer")} == dict.fromkeys(
        ("BEL", "MESSY", "SELF", "REL", "SDQ", "REFER", "Relpeer"), 1
    )
    assert not scores.bullied


def test_matson_skills_are_difficulty_scales():
    poor = social.score(_labels(1.0, **{"goodsocialskill.social": 90}))
    assert poor.std["MESSY"] > social.score(_labels(1.0)).std["MESSY"]
    assert poor.profile == 1


def test_low_belonging_and_isolation_mean_referral_three():
    scores = social.score(_labels(0.0, **{"peersproblem.social": 10}))
    assert scores.level["SDQ"] == 1  # referral comes from belonging + isolation, not SDQ
    assert (scores.level["BEL"], scores.level["Relpeer"]) == (3, 3)
    assert scores.refer == 3
    assert scores.protocol == 2


@pytest.mark.parametrize("answer, bullied", [(1, False), (2, True), (3, True)])
def test_bullying_flag_from_sdq_question_19(answer, bullied):
    assert social.score(_labels(), {"19": answer}).bullied is bullied


def _context(labels, answers=None, history=()):
    return PsyReportContext(
        "PSY_SOCIAL",
        PsyStudent("دانش‌آموز آزمون", "نهم", consultant="مشاور آزمون"),
        PsyAttempt(labels, datetime(2026, 11, 20), answers),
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
@pytest.mark.parametrize("good", [1.0, 0.6, 0.35, 0.0])
def test_every_template_fills_without_leftover_markers_or_variables(tmp_path, good):
    history = [PsyAttempt(_labels(0.5), datetime(2026, 9, 1))]
    plans = social.build_plans(_context(_labels(good), {"19": 3}, history))
    assert len(plans) == 5
    for plan in plans:
        texts = _texts(plan.fill(TEMPLATE_DIR, tmp_path))
        assert not re.search(r"\[[A-Z][A-Z0-9_]*\]", "\n".join(texts))
        for family in plan.families:
            assert not any(re.fullmatch(rf"{family}\d+", text) for text in texts), family


@pytest.mark.private_docx
def test_self_esteem_level_two_uses_fixed_closing_marker(tmp_path):
    labels = _labels(
        1.0, **{"generalSE.social": 18, "professionalSE.social": 5, "socialSE.social": 5, "familySE.social": 5}
    )
    assert social.score(labels).level["SELF"] == 2
    social.build_plans(_context(labels))[0].fill(TEMPLATE_DIR, tmp_path)


def test_ideal_student_gets_belonging_ok_and_bullying_focus_when_reported():
    _, summary, protocols, _, _ = social.build_plans(_context(_labels(1.0), {"19": 3}))
    assert "Kfbully1" in summary.keep
    assert protocols.keep == {"Socialprotocol1", "Belongok3"}
    assert summary.variables["[PRIORITY_1]"].startswith("بررسی فوری احتمال آزار")
