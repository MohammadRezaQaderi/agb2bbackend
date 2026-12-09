import re
import zipfile
from datetime import datetime

import pytest

from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, ocd
from helper.psy_reports.context import subscale_ranges
from helper.psy_reports.history import build_history_metadata, history_attempts

RANGES = subscale_ranges("PSY_OCD")
NO_RISK = {"85": 1, "89": 1, "90": 1}


def _labels(level=0.0, **overrides):
    """level 0 → no difficulty, 1 → maximum on every scale."""
    labels = {scale: low + (high - low) * level for scale, (low, high) in RANGES.items()}
    labels.update(overrides)
    return labels


@pytest.mark.parametrize(
    "answers, risk",
    [
        (NO_RISK, 1),
        ({"85": 2, "89": 1, "90": 1}, 2),  # «کم» = 1
        ({"85": 1, "89": 3, "90": 1}, 2),  # «متوسط» = 2
        ({"85": 1, "89": 1, "90": 4}, 3),  # «زیاد» = 3
    ],
)
def test_risk_from_three_padua_answers(answers, risk):
    assert ocd.score(_labels(), answers).risk == risk


def test_severe_behaviours_or_risk_mean_protocol_b():
    assert ocd.score(_labels(0.3), NO_RISK).protocol == 1
    assert ocd.score(_labels(0.9), NO_RISK).protocol == 2
    assert ocd.score(_labels(0.3), {"85": 5, "89": 1, "90": 1}).protocol == 2


def test_checking_pattern_is_detected():
    labels = _labels(0.1, **{"checking.ocd": 40})
    scores = ocd.score(labels, NO_RISK)
    assert scores.profile == 4
    assert scores.level["Paduacheck"] == 3


def test_history_keeps_answers_for_item_rules():
    first = build_history_metadata(None, _labels(), datetime(2026, 9, 1), answers={"85": 4})
    record = {"labels": _labels(), "metadata": first}
    second = build_history_metadata(record, _labels(0.5), datetime(2026, 11, 1), answers=NO_RISK)
    past = history_attempts(second)[0]
    assert past.answers == {"85": 4}
    assert ocd.score(dict(past.raw), past.answers).risk == 3


def _context(labels, answers, history=()):
    return PsyReportContext(
        "PSY_OCD",
        PsyStudent("دانش‌آموز آزمون", "دهم - ریاضی", consultant="مشاور آزمون"),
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
@pytest.mark.parametrize("level", [0.0, 0.45, 1.0])
def test_every_template_fills_without_leftover_markers_or_variables(tmp_path, level):
    history = [PsyAttempt(_labels(0.4), datetime(2026, 9, 1))]  # old entry without answers
    for plan in ocd.build_plans(_context(_labels(level), {"85": 3, "89": 1, "90": 1}, history)):
        texts = _texts(plan.fill(TEMPLATE_DIR, tmp_path))
        assert not re.search(r"\[[A-Z][A-Z0-9_]*\]", "\n".join(texts))
        for family in plan.families:
            assert not any(re.fullmatch(rf"{family}\d+", text) for text in texts), family


def test_summary_shows_dash_for_risk_of_attempts_without_answers():
    history = [PsyAttempt(_labels(0.4), datetime(2026, 9, 1))]
    summary = ocd.build_plans(_context(_labels(0.5), NO_RISK, history))[1]
    assert summary.variables["[T1_RISK]"] == "—"
    assert summary.variables["[RISK_DELTA]"] == "—"
    assert summary.variables["[T2_RISK]"] == "۰"


@pytest.mark.private_docx
def test_parent_report_fields_and_blocks(tmp_path):
    parent = ocd.build_plans(_context(_labels(0.5), {"85": 2, "89": 1, "90": 1}))[3]
    scores = ocd.score(_labels(0.5), {"85": 2, "89": 1, "90": 1})
    assert parent.keep == {"Pper3", "Pocd3", f"Pprofile{scores.profile}", "Prefer2"}
    texts = _texts(parent.fill(TEMPLATE_DIR, tmp_path))
    assert "نام فرزند: دانش‌آموز آزمون" in texts
    assert "نام مشاور مدرسه: مشاور آزمون" in texts
