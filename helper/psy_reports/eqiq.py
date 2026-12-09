"""PSY_EQ_IQ (هوش ریون و هیجانی) scoring and report plans.

The mapping workbook asks for norm tables that are not available yet, so two
provisional rules are used (agreed with the product owner) until real norms
replace them — both live in this module only:

* Raven IQ = 100 + 15 × (correct − 36) ÷ 9, i.e. an assumed teen mean of 36/60
  and SD 9; levels follow the workbook: <80 · 80–89 · 90–109 · 110–129 · ≥130.
* EQ total and every skill use percent of range: level 1 <40 · 2: 40–54 ·
  3: 55–69 · 4: 70–84 · 5: ≥85 (level 5 = «بسیار خوب»).
"""

from __future__ import annotations

from dataclasses import dataclass

from helper.psy_reports.charts import colored_radar, column_chart, render_png, track_bar_chart
from helper.psy_reports.context import PsyReportContext, level_by_cuts, percent_of_range, subscale_ranges
from helper.psy_reports.formatting import fa_int
from helper.psy_reports.plan import DocumentPlan

PACKAGE = "PSY_EQ_IQ"

RAVEN = "raven.eqiq"
RAVEN_ITEMS = 60
PROVISIONAL_RAVEN_MEAN, PROVISIONAL_RAVEN_SD = 36, 9
IQ_CUTS = (80, 90, 110, 130)
EQ_CUTS = (40, 55, 70, 85)

# area -> (label, colour, [(template family, subscale, skill label), ...])
AREAS = {
    "intra": ("هوش درون‌فردی", "#3F8FD2", [
        ("selfest", "selfacc.eqiq", "عزت نفس"),
        ("emoselawa", "selfawer.eqiq", "خودآگاهی هیجانی"),
        ("selfasse", "selfpersent.eqiq", "ابراز وجود"),
        ("independence", "indepe.eqiq", "استقلال"),
        ("selfactu", "selfactualiz.eqiq", "خودشکوفایی"),
    ]),
    "inter": ("هوش بین‌فردی", "#4FA567", [
        ("empaty", "empha.eqiq", "همدلی"),
        ("responsibil", "socialrespon.eqiq", "مسئولیت‌پذیری"),
        ("interpersonal", "interpersonal.eqiq", "روابط بین‌فردی"),
    ]),
    "stress": ("مدیریت استرس", "#8661C1", [
        ("resilensi", "resilanc.eqiq", "تحمل فشار"),
        ("control", "contorl.eqiq", "کنترل تکانه"),
    ]),
    "adapt": ("سازگاری", "#E8A03A", [
        ("reality", "reality.eqiq", "واقعیت‌سنجی"),
        ("flexebil", "felex.eqiq", "انعطاف‌پذیری"),
        ("problem", "problemsolv.eqiq", "حل مسئله"),
    ]),
    "mood": ("خلق عمومی", "#D9577A", [
        ("optimistic", "optimisim.eqiq", "خوش‌بینی"),
        ("happy", "happ.eqiq", "شادمانی"),
    ]),
}
SKILLS = [skill for _, _, skills in AREAS.values() for skill in skills]
PLACEHOLDERS = {"correct": "کتلدرست", "wrong": "کتلغلط", "unanswered": "کتلنزده", "iq": "نمرههوشششش"}
EQ_RADAR_MEDIA = "9ae6a6721c3f57c250e158646828ff3410538fbb.png"
EQ_BAR_MEDIA = "76c229355c3c86d001f5f43af764957091e6afbd.png"
RAVEN_BAR_MEDIA = "2dbcb6326a546eadcbac106be19cffb253c51aa5.png"


@dataclass(frozen=True)
class EqIqScores:
    correct: int
    wrong: int | None
    unanswered: int | None
    iq: int
    raven_level: int
    eq_pct: float
    eq_level: int
    skill_pct: dict[str, float]
    skill_level: dict[str, int]
    area_pct: dict[str, float]


def _raven_answered(answers) -> int | None:
    if not answers:
        return None
    from quiz_packages.psy.provider import load_packages

    raven_ids = {
        str(q["question_id"]) for q in load_packages().PACKAGES[PACKAGE]["scoring_questions"]
        if any(scale == RAVEN for contributions in q["answers"].values() for scale, _ in contributions)
    }
    return sum(1 for question_id in raven_ids if answers.get(question_id) not in (None, "", []))


def provisional_iq(correct: float) -> int:
    iq = 100 + 15 * (correct - PROVISIONAL_RAVEN_MEAN) / PROVISIONAL_RAVEN_SD
    return int(round(max(40, min(160, iq))))


def score(labels: dict[str, float], answers=None) -> EqIqScores:
    ranges = subscale_ranges(PACKAGE)
    missing = [s for s in (RAVEN, *(skill[1] for skill in SKILLS)) if s not in labels]
    if missing:
        raise ValueError(f"PSY_EQ_IQ labels are missing subscales {missing}")

    correct = int(round(float(labels[RAVEN])))
    answered = _raven_answered(answers)
    wrong = None if answered is None else max(0, answered - correct)
    unanswered = None if answered is None else RAVEN_ITEMS - answered
    iq = provisional_iq(correct)

    skill_pct = {family: percent_of_range(float(labels[s]), *ranges[s]) for family, s, _ in SKILLS}
    skill_level = {family: level_by_cuts(pct, EQ_CUTS) for family, pct in skill_pct.items()}
    eq_scales = [s for _, s, _ in SKILLS]
    eq_raw = sum(float(labels[s]) for s in eq_scales)
    eq_pct = percent_of_range(eq_raw, sum(ranges[s][0] for s in eq_scales), sum(ranges[s][1] for s in eq_scales))
    area_pct = {area: sum(skill_pct[f] for f, _, _ in skills) / len(skills)
                for area, (_, _, skills) in AREAS.items()}
    return EqIqScores(
        correct, wrong, unanswered, iq, level_by_cuts(iq, IQ_CUTS),
        eq_pct, level_by_cuts(eq_pct, EQ_CUTS), skill_pct, skill_level, area_pct,
    )


def _variables(scores: EqIqScores) -> dict[str, str]:
    dash = lambda value: "—" if value is None else fa_int(value)
    return {
        PLACEHOLDERS["correct"]: fa_int(scores.correct),
        PLACEHOLDERS["wrong"]: dash(scores.wrong),
        PLACEHOLDERS["unanswered"]: dash(scores.unanswered),
        PLACEHOLDERS["iq"]: fa_int(scores.iq),
    }


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(dict(context.current.raw), context.current.answers)
    keep = {f"Ravan{scores.raven_level}", f"Eq{scores.eq_level}",
            *(f"{family}{level}" for family, level in scores.skill_level.items())}
    families = ("Ravan", "Eq", *(family for family, _, _ in SKILLS))
    eq_radar = render_png(colored_radar(
        [(label, color) for label, color, _ in AREAS.values()],
        [scores.area_pct[area] for area in AREAS],
        "نمودار هوش هیجانی", size=994, width=1704,
    ))
    eq_bar = render_png(track_bar_chart(
        [(label, scores.skill_pct[family], AREAS[area][1])
         for area, (_, _, skills) in AREAS.items() for family, _, label in skills],
        "پانزده مهارت هوش هیجانی",
    ))
    counts = [scores.correct, scores.wrong or 0, scores.unanswered or 0]
    raven_bar = render_png(column_chart(
        [("پاسخ درست", counts[0] / RAVEN_ITEMS * 100, "#4FA567"),
         ("پاسخ غلط", counts[1] / RAVEN_ITEMS * 100, "#C0392B"),
         ("بدون پاسخ", counts[2] / RAVEN_ITEMS * 100, "#8A8FA8")],
        "وضعیت پاسخ‌ها", width=1200, height=900,
        value_labels=[fa_int(scores.correct), _variables(scores)[PLACEHOLDERS["wrong"]],
                      _variables(scores)[PLACEHOLDERS["unanswered"]]],
    ))
    report = DocumentPlan(
        template="eqiq/final_report.docx", output="PSY_EQ_IQ_Report", families=families, keep=keep,
        variables=_variables(scores), media={EQ_RADAR_MEDIA: eq_radar},
    )
    summary = DocumentPlan(
        template="eqiq/summary_report.docx", output="PSY_EQ_IQ_Summary", families=families, keep=keep,
        variables=_variables(scores),
        media={EQ_RADAR_MEDIA: eq_radar, EQ_BAR_MEDIA: eq_bar, RAVEN_BAR_MEDIA: raven_bar},
    )
    return [report, summary]
