import re
import zipfile
from datetime import datetime

import pytest

from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, needs

SAMPLE = {
    "love.needs": 23,
    "survive.needs": 12,
    "freedom.needs": 18,
    "power.needs": 20,
    "game.needs": 15,
    "schoolbelongs.needs": 60,
    "emocollab.needs": 20,
    "cogcollab.needs": 18,
    "behcollab.needs": 16,
    "adhd.needs": 3,
    "emosign.needs": 4,
    "odd.needs": 2,
    "peers.needs": 2,
    "socialbeh.needs": 7,
    "skill.needs": 10,
    "other.needs": 3,
    "bravery.needs": 15,
    "optimism.needs": 12,
}


def _labels(**overrides):
    return {**SAMPLE, **overrides}


def test_sample_scores():
    scores = needs.score(_labels())
    assert scores.satisfaction == pytest.approx(43.7, abs=0.05)
    assert scores.level["IDX"] == 2
    assert scores.need_level == {1: 3, 2: 3, 3: 2, 4: 2, 5: 1}
    assert scores.profile == 1  # love is the strongest need
    assert scores.secondary == (2, 3)
    assert scores.refer == 1


def test_belonging_and_engagement_are_good_when_high():
    best = needs.score(
        _labels(**{"schoolbelongs.needs": 108, "emocollab.needs": 32, "cogcollab.needs": 32, "behcollab.needs": 28})
    )
    assert (best.level["BEL"], best.level["SES"]) == (1, 1)
    worst = needs.score(
        _labels(**{"schoolbelongs.needs": 27, "emocollab.needs": 0, "cogcollab.needs": 0, "behcollab.needs": 0})
    )
    assert (worst.level["BEL"], worst.level["SES"]) == (3, 4)


def test_low_satisfaction_index_means_referral_two():
    labels = _labels(
        **{s: 25 for s in ("love.needs", "survive.needs", "freedom.needs", "power.needs", "game.needs")},
        **{"schoolbelongs.needs": 27, "emocollab.needs": 0, "cogcollab.needs": 0, "behcollab.needs": 0},
    )
    scores = needs.score(labels)
    assert scores.level["IDX"] == 3
    assert scores.refer == 2


def test_abnormal_sdq_means_referral_three():
    assert needs.score(_labels(**{"adhd.needs": 10, "emosign.needs": 10})).refer == 3


def _context(labels, history=()):
    return PsyReportContext(
        "PSY_NEEDS",
        PsyStudent("دانش‌آموز آزمون", "هشتم", consultant="مشاور آزمون"),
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
        _labels(**{"adhd.needs": 10, "emosign.needs": 10, "schoolbelongs.needs": 27}),
        _labels(**{s: 5 for s in ("love.needs", "survive.needs", "freedom.needs", "power.needs", "game.needs")}),
    ],
)
@pytest.mark.private_docx
def test_every_template_fills_without_leftover_markers_or_variables(tmp_path, labels):
    history = [PsyAttempt(_labels(), datetime(2026, 9, 1))]
    plans = needs.build_plans(_context(labels, history))
    assert len(plans) == 5
    for plan in plans:
        texts = _texts(plan.fill(TEMPLATE_DIR, tmp_path))
        assert not re.search(r"\[[A-Z][A-Z0-9_]*\]", "\n".join(texts))
        for family in plan.families:
            assert not any(re.fullmatch(rf"{family}\d+", text) for text in texts), family


@pytest.mark.private_docx
def test_teacher_sheet_fills_dotted_name_fields(tmp_path):
    teacher = needs.build_plans(_context(_labels()))[4]
    assert teacher.keep == {"Teacherprofile1"}
    texts = _texts(teacher.fill(TEMPLATE_DIR, tmp_path))
    assert "نام دانش‌آموز: دانش‌آموز آزمون" in texts
    assert "مشاور مدرسه: مشاور آزمون" in texts
    assert any(text.startswith("نام معلم: ....") for text in texts)


def test_summary_focus_blocks_and_protocol_supplements():
    _, summary, protocols, _, _ = needs.build_plans(_context(_labels()))
    assert {"Kflove1", "Kfpower1"} <= summary.keep
    assert not {"Kfsafe1", "Kffree1", "Kffun1"} & summary.keep
    assert protocols.keep == {"Needprotocol1", "Belong3", "Power3", "Free3", "Game3"}
    assert summary.variables["[IDX_RAW]"] == "—"
