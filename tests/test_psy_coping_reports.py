import re
import zipfile
from datetime import datetime

import pytest

from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, coping
from helper.psy_reports.context import subscale_ranges

RANGES = subscale_ranges("PSY_COPING_STRATEGIES")
GOOD_WHEN_HIGH = {*coping.ADAPTIVE, *coping.RESILIENCE, *coping.ENGAGEMENT, "goodsocialbeh.cope"}


def _labels(good=1.0, **overrides):
    labels = {}
    for scale, (low, high) in RANGES.items():
        if scale in GOOD_WHEN_HIGH:
            labels[scale] = low + (high - low) * good
        elif scale in coping.SDQ_SCALES:
            labels[scale] = low
        else:  # maladaptive strategies
            labels[scale] = high - (high - low) * good
    labels.update(overrides)
    return labels


def test_ideal_student_is_flexible():
    scores = coping.score(_labels(1.0))
    assert scores.flexibility == pytest.approx(100)
    assert scores.profile == 5
    assert {k: scores.level[k] for k in ("FLEX", "COPE", "RESI", "SES", "REFER")} == dict.fromkeys(
        ("FLEX", "COPE", "RESI", "SES", "REFER"), 1
    )
    assert scores.level["Copeactive"] == 1 and scores.level["Copeavoid"] == 1


def test_worst_student_needs_referral():
    scores = coping.score(_labels(0.0))
    assert (scores.level["FLEX"], scores.level["RESI"]) == (3, 3)
    assert scores.refer == 3
    assert scores.protocol == 2
    assert scores.substance


def test_any_substance_answer_warns_and_lifts_referral():
    scores = coping.score(_labels(1.0, **{"substance.cope": 1}))
    assert scores.substance
    assert scores.refer == 2


def test_avoidant_style_is_detected():
    labels = _labels(0.5, **{"distraction.cope": 6, "denial.cope": 6, "disengage.cope": 6, "substance.cope": 0})
    assert coping.score(labels).profile == 3


def _context(labels, history=()):
    return PsyReportContext(
        "PSY_COPING_STRATEGIES",
        PsyStudent("دانش‌آموز آزمون", "دهم"),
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
@pytest.mark.parametrize("good", [1.0, 0.6, 0.3, 0.0])
def test_every_template_fills_without_leftover_markers_or_variables(tmp_path, good):
    history = [PsyAttempt(_labels(0.5), datetime(2026, 9, 1))]
    for plan in coping.build_plans(_context(_labels(good), history)):
        texts = _texts(plan.fill(TEMPLATE_DIR, tmp_path))
        assert not re.search(r"\[[A-Z][A-Z0-9_]*\]", "\n".join(texts))
        for family in plan.families:
            assert not any(re.fullmatch(rf"{family}\d+", text) for text in texts), family


@pytest.mark.private_docx
def test_student_report_wording(tmp_path):
    texts = _texts(coping.build_plans(_context(_labels(1.0)))[0].fill(TEMPLATE_DIR, tmp_path))
    assert "وضعیت تو در این بخش:  مقابلهٔ سازگارانه" in texts
    assert "وضعیت تو در این بخش:  تاب‌آوری بالا" in texts


def test_summary_substance_focus_and_protocol_supplements():
    _, summary, protocols = coping.build_plans(_context(_labels(0.0)))
    assert {"Kfsubst1", "Kfrefer1", "Kfcope1", "Kfresi1"} <= summary.keep
    assert summary.variables["[PRIORITY_1]"].startswith("پیگیری فوری پاسخ مثبت")
    assert protocols.keep == {"Copprotocol2", "Referral4", "Cope4", "Resi4", "Ses4"}
