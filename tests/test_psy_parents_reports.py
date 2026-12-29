import re
import zipfile
from datetime import datetime

import pytest

from helper import report_catalog
from helper.psy_reports import REPORT_FILES, TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, parents
from helper.psy_reports.context import subscale_ranges
from helper.psy_reports.docx_engine import DocxTemplate, TemplateError
from quiz_packages.psy.provider import load_packages
from quiz_packages.psy.scoring import score_answers

PACKAGE = "PSY_PARENTS"
SCORING = {q["question_id"]: q["answers"] for q in load_packages().PACKAGES[PACKAGE]["scoring_questions"]}
GOOD_IS_HIGH = ("ippa.trust", "ippa.comm", "eng.", "socialbeh.")


def _answers(concern, **overrides):
    """Every question answered at the given concern (0 = best … 1 = worst); q<number>=… overrides one."""
    chosen = {}
    for question_id, options in SCORING.items():
        points = {answer_id: contributions[0][1] for answer_id, contributions in options.items()}
        scale = next(iter(options.values()))[0][0]
        ordered = sorted(points, key=points.get, reverse=scale.startswith(GOOD_IS_HIGH))
        share = overrides.get(f"q{question_id}", concern)
        chosen[str(question_id)] = [ordered[round(share * (len(ordered) - 1))]]
    return chosen


def _attempt(answers, date=datetime(2026, 11, 20)):
    labels, missing = score_answers(PACKAGE, answers)
    assert not missing
    return PsyAttempt(labels, date, answers)


def _context(answers, history=()):
    student = PsyStudent("دانش‌آموز آزمون", "دوره دوم - ریاضی", consultant="مشاور آزمون")
    return PsyReportContext(PACKAGE, student, _attempt(answers), tuple(history))


def _labels(**shares):
    """Subscale totals at a share (0–1) of their range; the default is the best possible student."""
    best = {scale: 1.0 if scale.startswith(GOOD_IS_HIGH) else 0.0 for scale in subscale_ranges(PACKAGE)}
    ranges = subscale_ranges(PACKAGE)
    chosen = {**best, **{key.replace("_", "."): value for key, value in shares.items()}}
    return {scale: low + chosen[scale] * (high - low) for scale, (low, high) in ranges.items()}


def test_ranges_match_the_scoring_map():
    assert subscale_ranges(PACKAGE) == {
        "ippa.trust": (10, 50),
        "ippa.comm": (9, 45),
        "ippa.alien": (6, 30),
        "cbq.conflict": (0, 20),
        "eng.beh": (5, 25),
        "eng.emo": (6, 30),
        "eng.cog": (8, 40),
        "socialbeh.parents": (0, 10),
        "adhd.parents": (0, 10),
        "emotionsign.parents": (0, 10),
        "odd.parents": (0, 10),
        "peersproblem.parents": (0, 10),
    }


def test_best_and_worst_answers_reach_both_ends():
    best = parents.score(_attempt(_answers(0)).raw)
    worst = parents.score(_attempt(_answers(1)).raw)
    assert best.raw == {"IPPA": 125, "CBQ": 0, "ENG": 95, "SDQ": 0}
    assert worst.raw == {"IPPA": 25, "CBQ": 20, "ENG": 19, "SDQ": 40}
    assert set(best.std.values()) == {0} and set(worst.std.values()) == {100}
    assert (best.index, best.referral) == pytest.approx((100, 0))
    assert (worst.index, worst.referral) == pytest.approx((0, 100))
    assert set(best.level.values()) == {1} and set(worst.level.values()) == {3}
    assert (best.protocol, worst.protocol) == (1, 2)


def test_indices_use_the_published_weights():
    scores = parents.score(
        _labels(
            ippa_trust=0.5,
            ippa_comm=0.5,
            ippa_alien=0.5,
            cbq_conflict=0.6,
            eng_beh=0.25,
            eng_emo=0.25,
            eng_cog=0.25,
            adhd_parents=0.8,
        )
    )
    assert scores.index == pytest.approx(0.4 * 50 + 0.3 * 40 + 0.2 * 25 + 0.1 * 80)
    assert scores.referral == pytest.approx(0.4 * 20 + 0.25 * 60 + 0.2 * 50 + 0.15 * 75)


@pytest.mark.parametrize("raw, level", [(6, 1), (7, 2), (12, 2), (13, 3)])
def test_conflict_bands(raw, level):
    assert parents.score({**_labels(), "cbq.conflict": raw}).level["CBQ"] == level


@pytest.mark.parametrize("raw, level", [(15, 1), (16, 2), (19, 2), (20, 3)])
def test_sdq_published_bands_leave_out_prosocial_behaviour(raw, level):
    labels = {**_labels(), "adhd.parents": raw, "socialbeh.parents": 0}
    assert parents.score(labels).level["SDQ"] == level


@pytest.mark.parametrize("percent, level", [(33.4, 3), (33.6, 2), (66.4, 2), (66.6, 1)])
def test_a_score_between_two_bands_follows_the_printed_number(percent, level):
    assert parents.score(_labels(ippa_trust=percent / 100)).level["Ippatrust"] == level


@pytest.mark.parametrize("percent, level", [(33.4, 1), (33.6, 2), (66.4, 2), (66.6, 3)])
def test_alienation_is_banded_the_other_way_round(percent, level):
    assert parents.score(_labels(ippa_alien=percent / 100)).level["Ippaalien"] == level


def test_low_engagement_with_high_conflict_means_protocol_b():
    low = {"eng_beh": 0.2, "eng_emo": 0.2, "eng_cog": 0.2}
    scores = parents.score(_labels(cbq_conflict=0.65, **low))
    assert (scores.level["INDEX"], scores.refer) == (2, 1)  # neither index asks for protocol B
    assert scores.protocol == 2
    assert parents.score(_labels(cbq_conflict=0.6, **low)).protocol == 1


def test_patterns_four_and_five_come_from_their_own_questions():
    pressure = _answers(0, q9=1, q31=1, q37=1, q40=1)
    patterns = parents.find_patterns(_attempt(pressure).raw, pressure)
    assert (patterns.score[4], patterns.score[5]) == (100, 0)
    support = _answers(0, q18=1, q7=1, q19=1, q25=1, q44=1)
    patterns = parents.find_patterns(_attempt(support).raw, support)
    assert (patterns.score[4], patterns.score[5]) == (0, 100)
    assert patterns.dominant == 5
    assert patterns.companion == 1  # still a mostly secure relationship


def test_secure_pattern_needs_sixty_to_dominate():
    answers = _answers(0)
    # Secure 55, highest of all five, but below 60: the best of the others leads and nothing accompanies it.
    labels = _labels(ippa_trust=0.2, ippa_comm=0.6, ippa_alien=0.6, cbq_conflict=0)
    patterns = parents.find_patterns(labels, answers)
    assert patterns.score[1] == pytest.approx(55) and patterns.score[3] == pytest.approx(50)
    assert (patterns.dominant, patterns.companion) == (3, None)


def test_patterns_need_the_answers():
    with pytest.raises(ValueError, match="answers"):
        parents.find_patterns(_labels(), None)


def test_only_the_final_report_is_visible_to_the_student():
    kinds = REPORT_FILES[PACKAGE]
    assert set(kinds) == {"report", "summary", "protocols", "family", "parent_guide", "student_guide"}
    assert [k for k in kinds if not report_catalog.PSY_REPORT_KINDS[k]["advisor"]] == ["report"]
    assert [f"{plan.output}.pdf" for plan in parents.build_plans(_context(_answers(0.5)))] == list(kinds.values())


def test_summary_trend_and_changes_against_the_previous_attempt():
    worse, better = _answers(0.75), _answers(0.25)
    summary = parents.build_plans(_context(better, [_attempt(worse, datetime(2026, 9, 1))]))[1]
    assert "Ktrend1" in summary.keep  # relationship index went up
    assert summary.variables["[IPPA_DELTA]"].startswith("▼")
    assert summary.variables["[ATTEMPT_NO]"] == "۲"
    first = parents.build_plans(_context(better))[1]
    assert "Ktrend4" in first.keep and first.variables["[IPPA_DELTA]"] == "—"


def test_a_change_below_five_points_is_printed_as_unchanged():
    history = [_attempt(_answers(0.5, q1=1), datetime(2026, 9, 1))]
    summary = parents.build_plans(_context(_answers(0.5), history))[1]
    assert summary.variables["[IPPA_DELTA]"] == "■"
    assert "Ktrend2" in summary.keep


def test_earlier_attempt_without_stored_answers_still_reports():
    earlier = PsyAttempt(_attempt(_answers(0.5)).raw, datetime(2026, 9, 1), None)
    assert "Ktrend3" in parents.build_plans(_context(_answers(1), [earlier]))[1].keep


@pytest.mark.parametrize("concern", [0, 0.5, 1])
def test_safety_block_is_never_shown_without_a_counselor_record(concern):
    for plan in parents.build_plans(_context(_answers(concern))):
        assert "Kfsafety1" not in plan.keep


def _texts(path):
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml").decode()
    return [
        "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p)).strip()
        for p in re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S)
    ]


CASES = {
    "secure": _answers(0),
    "middle": _answers(0.5),
    "severe": _answers(1),
    "conflict": _answers(0.25, **{f"q{n}": 1 for n in range(26, 46)}),
    "distance": _answers(0, **{f"q{n}": 1 for n in range(1, 26)}),
    "pressure": _answers(0, q9=1, q31=1, q37=1, q40=1),
    "support": _answers(0, q18=1, q7=1, q19=1, q25=1, q44=1),
}


@pytest.mark.private_docx
@pytest.mark.parametrize("case", CASES)
def test_every_template_fills_without_leftover_markers_or_variables(tmp_path, case):
    history = [_attempt(_answers(0.5), datetime(2026, 9, 1))]
    for plan in parents.build_plans(_context(CASES[case], history)):
        texts = _texts(plan.fill(TEMPLATE_DIR, tmp_path))
        assert not re.search(r"\[[A-Z][A-Z0-9_]*\]", "\n".join(texts))
        for family in plan.families:
            assert not any(re.fullmatch(rf"{family}\d+", text) for text in texts), (plan.output, family)


@pytest.mark.private_docx
@pytest.mark.parametrize("referral, share", [(2, 0.58), (3, 1)])
def test_student_report_does_not_claim_that_the_counselor_was_informed(tmp_path, referral, share):
    """No notification exists, so the report asks the student to share the result instead."""
    plan = parents.build_plans(_context(_answers(share)))[0]
    assert f"Referadvice{referral}" in plan.keep
    text = "\n".join(_texts(plan.fill(TEMPLATE_DIR, tmp_path)))
    for claim in ("مطلع است", "به‌زودی با تو گفت‌وگو می‌کند"):
        assert claim not in text
    assert "به‌طور خودکار به مشاور مدرسه خبر نمی‌دهد" in text


def test_wording_correction_replaces_the_whole_sentence_and_refuses_a_changed_template(tmp_path):
    path = tmp_path / "t.docx"
    body = "<w:p><w:r><w:t>old </w:t></w:r><w:r><w:t>claim</w:t></w:r></w:p><w:p><w:r><w:t>other</w:t></w:r></w:p>"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body>{body}</w:body></w:document>",
        )
    template = DocxTemplate(path)
    template.correct_wording({"old claim": "true sentence"})
    assert _texts(template.save(tmp_path / "out.docx")) == ["true sentence", "other"]
    DocxTemplate(tmp_path / "out.docx").correct_wording({"old claim": "true sentence"})  # already corrected
    with pytest.raises(TemplateError, match="not found"):
        DocxTemplate(path).correct_wording({"another claim": "true sentence"})
