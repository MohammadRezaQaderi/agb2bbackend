import re
import zipfile
from datetime import date, datetime

import pytest

from helper.office.word_helper import remove_unneeded_files
from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, anx
from helper.psy_reports.context import subscale_ranges
from helper.psy_reports.formatting import fa_delta, jalali_date
from helper.psy_reports.history import build_history_metadata, history_attempts


def _raw(worry, exam, avoid, study, risk):
    return {"pen.worry": worry, "exam.anx": exam, "avoid.beh": avoid, "study.anx": study, "risk.anx": risk}


def test_subscale_ranges_match_the_mapping_workbook():
    assert subscale_ranges("PSY_ANX") == {
        "pen.worry": (16, 80),
        "risk.anx": (30, 150),
        "exam.anx": (0, 37),
        "avoid.beh": (30, 150),
        "study.anx": (45, 225),
    }


def test_index_matches_the_workbook_calculator_example():
    scores = anx.score(_raw(48, 20, 85, 120, 60))
    assert scores.index == pytest.approx(44.5608108)
    assert scores.index_level == 2
    assert scores.risk == 1


def test_severe_risk_lifts_overall_level_to_at_least_three():
    scores = anx.score(_raw(16, 0, 30, 45, 150))
    assert scores.risk == 3
    assert scores.index_level == 3
    assert scores.protocol == 2


def test_profile_is_highest_part_and_secondary_needs_forty_percent():
    scores = anx.score(_raw(80, 0, 90, 45, 30))  # worry 100, exam 0, avoid 50
    assert scores.profile == 1
    assert scores.secondary == (3,)


def _context(raw, history=()):
    return PsyReportContext(
        "PSY_ANX",
        PsyStudent("دانش‌آموز آزمون", "دهم - ریاضی"),
        PsyAttempt(raw, datetime(2026, 11, 20)),
        tuple(history),
    )


def _paragraph_texts(path):
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml").decode()
    return [
        "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p)).strip()
        for p in re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S)
    ]


@pytest.mark.private_docx
@pytest.mark.parametrize("raw", [_raw(16, 0, 30, 45, 30), _raw(60, 28, 95, 140, 70), _raw(80, 37, 150, 225, 150)])
def test_every_template_fills_without_leftover_markers_or_variables(tmp_path, raw):
    history = [PsyAttempt(_raw(50, 20, 80, 120, 60), datetime(2026, 9, 1))]
    for plan in anx.build_plans(_context(raw, history)):
        texts = _paragraph_texts(plan.fill(TEMPLATE_DIR, tmp_path))
        joined = "\n".join(texts)
        assert not re.search(r"\[[A-Z][A-Z0-9_]*\]", joined)
        for family in plan.families:
            assert not any(re.fullmatch(rf"{family}\d+", text) for text in texts), family


@pytest.mark.private_docx
def test_student_report_keeps_only_the_students_level(tmp_path):
    plan = anx.build_plans(_context(_raw(60, 28, 95, 140, 70)))[0]
    texts = _paragraph_texts(plan.fill(TEMPLATE_DIR, tmp_path))
    assert "نام و نام خانوادگی: دانش‌آموز آزمون" in texts
    assert any("وضعیت تو در این بخش:  نیازمند مراقبت بیشتر" in text for text in texts)
    assert not any("وضعیت تو در این بخش:  نیازمند حمایت فوری" in text for text in texts)
    assert sum("الگوی اصلی اضطراب تو:" in text for text in texts) == 1


def test_summary_first_attempt_has_no_trend_or_change(tmp_path):
    plan = anx.build_plans(_context(_raw(60, 28, 95, 140, 70)))[1]
    assert "Ktrend4" in plan.keep
    assert plan.variables["[ANX_DELTA]"] == "—"
    assert plan.variables["[T2_DATE]"] == "—"
    assert set(plan.media) == {"n_anx_bar.png", "n_anx_radar.png"}


def test_protocol_supplements_follow_protocol_and_levels():
    plan = anx.build_plans(_context(_raw(80, 37, 150, 225, 150)))[2]
    assert plan.keep == {"Anxprotocol2", "Riskscale4", "Stableworry4", "Examanx4", "Studyavoid4"}


def test_history_moves_previous_result_only_for_a_new_attempt():
    first = build_history_metadata(None, {"pen.worry": 40}, datetime(2026, 9, 1))
    assert first["history"] == []
    record = {"labels": {"pen.worry": 40}, "metadata": first}
    rescored = build_history_metadata(record, {"pen.worry": 40}, datetime(2026, 9, 1))
    assert rescored["history"] == []
    second = build_history_metadata(record, {"pen.worry": 60}, datetime(2026, 11, 1))
    assert second["history"] == [{"date": "2026-09-01T00:00:00", "labels": {"pen.worry": 40}}]
    assert history_attempts(second)[0].date == datetime(2026, 9, 1)


def test_persian_formatting():
    assert jalali_date(date(2026, 11, 20)) == "۱۴۰۵/۰۸/۲۹"
    assert jalali_date(date(2026, 3, 21)) == "۱۴۰۵/۰۱/۰۱"
    assert fa_delta(None) == "—"
    assert fa_delta(-6.6) == "▼ ۷"
    assert fa_delta(0.2) == "■"


def test_cleanup_keeps_psy_reports(tmp_path):
    for name in ("PSY_ANX_Report.pdf", "Report1.pdf", "stale.docx"):
        (tmp_path / name).write_bytes(b"x")
    remove_unneeded_files(tmp_path, ["Report1.pdf"])
    assert sorted(p.name for p in tmp_path.iterdir()) == ["PSY_ANX_Report.pdf", "Report1.pdf"]
