import re
import zipfile
from datetime import datetime

import pytest

from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, dep
from helper.psy_reports.context import item_score, subscale_ranges


def _labels(phq=0, hope=20, self_esteem=10, study=0.0, risk_low=True, **overrides):
    ranges = subscale_ranges("PSY_DEP")
    labels = {
        "phq.dep": phq,
        "hoplles.dep": hope,
        "selfassertivness.dep": self_esteem,
        **{s: ranges[s][0] + (ranges[s][1] - ranges[s][0]) * study for s in dep.STUDY_SCALES},
        **{s: ranges[s][0] for s in dep.RISK_SCALES},
    }
    labels.update(overrides)
    return labels


@pytest.mark.parametrize("phq, level", [(0, 1), (4, 1), (5, 2), (9, 2), (10, 3), (14, 3), (15, 4), (27, 4)])
def test_phq_cut_points(phq, level):
    assert dep.score(_labels(phq=phq)).level["DEP"] == level


def test_self_esteem_is_reversed_so_low_self_esteem_scores_high():
    high = dep.score(_labels(self_esteem=10))
    low = dep.score(_labels(self_esteem=-10))
    assert (high.std["SELF"], high.level["SELF"]) == (0, 1)
    assert (low.std["SELF"], low.level["SELF"]) == (100, 4)


def test_any_self_harm_or_attempt_answer_means_urgent_risk():
    assert dep.score(_labels()).level["RISK"] == 1
    scores = dep.score(_labels(**{"sucideact.dep": 6}))
    assert scores.level["RISK"] == 3
    assert scores.protocol == 2


def test_phq_question_89_lifts_risk_to_at_least_two():
    assert item_score("PSY_DEP", {"89": 1}, 89, "phq.dep") == 0
    assert item_score("PSY_DEP", {"89": 3}, 89, "phq.dep") == 2
    assert dep.score(_labels(), {"89": 1}).level["RISK"] == 1
    assert dep.score(_labels(), {"89": 2}).level["RISK"] == 2


def _context(labels, answers=None, history=()):
    return PsyReportContext(
        "PSY_DEP",
        PsyStudent("دانش‌آموز آزمون", "یازدهم - تجربی"),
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


@pytest.mark.parametrize(
    "labels",
    [
        _labels(),
        _labels(phq=12, hope=62, self_esteem=-3, study=0.5),
        _labels(phq=27, hope=100, self_esteem=-10, study=1.0, **{"selfharming.dep": 25}),
    ],
)
@pytest.mark.private_docx
def test_every_template_fills_without_leftover_markers_or_variables(tmp_path, labels):
    history = [PsyAttempt(_labels(phq=8, study=0.3), datetime(2026, 9, 1))]
    for plan in dep.build_plans(_context(labels, {"89": 2}, history)):
        texts = _texts(plan.fill(TEMPLATE_DIR, tmp_path))
        assert not re.search(r"\[[A-Z][A-Z0-9_]*\]", "\n".join(texts))
        for family in plan.families:
            assert not any(re.fullmatch(rf"{family}\d+", text) for text in texts), family


@pytest.mark.private_docx
def test_self_esteem_level_two_block_uses_the_fixed_closing_marker(tmp_path):
    labels = _labels(self_esteem=3)  # 35% low self-esteem → level 2
    assert dep.score(labels).level["SELF"] == 2
    plan = dep.build_plans(_context(labels))[0]
    assert "selfadvice2" in plan.keep
    plan.fill(TEMPLATE_DIR, tmp_path)


def test_summary_focus_blocks_and_protocol_supplements():
    labels = _labels(phq=12, hope=62, self_esteem=-3, study=0.5)
    summary, protocols = dep.build_plans(_context(labels, {"89": 2}))[1:]
    assert {"Hopscale3", "Selfscale3"} <= summary.keep
    assert "Riskscale3" not in summary.keep  # Riskadvice 2 is not a summary focus
    assert protocols.keep == {"Depprotocol1", "Riskscale3", "Hopscale3", "Selfscale3", "Studyscale3", "Activityscale3"}
    assert summary.variables["[SELF_RAW]"] == "−۳"
    assert set(summary.media) == {"n_c_bar.png", "n_c_radar.png"}
