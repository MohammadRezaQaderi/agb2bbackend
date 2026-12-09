"""PSY_SCL90 symptom areas, global indices and report plans.

Rules follow tag_subscale_mapping_final.xlsx: each area's level comes from the
mean item score (0–4): 1 < 1 · 2 < 2 · 3 < 3 · 4 ≥ 3. GSI = mean of all 90
items, PST = number of answers above 0, PSDI = total ÷ PST. Any answer above
«خیلی کم» to question 15 (ending one's life) or 59 (thoughts of death) shows
the ADD4 block regardless of the area mean (mapping issue 6).
"""

from __future__ import annotations

from dataclasses import dataclass

from helper.psy_reports.charts import colored_radar, render_png, zone_bar_chart
from helper.psy_reports.context import PsyReportContext, item_score, subscale_ranges
from helper.psy_reports.formatting import fa, fa_int
from helper.psy_reports.plan import DocumentPlan

PACKAGE = "PSY_SCL90"

# code -> (subscale, label, colour); order = workbook order = chart order
AREAS = {
    "SOM": ("body.scl90", "جسمی", "#E67E22"),
    "OC": ("ocd.scl90", "تکرار", "#5C6FD6"),
    "INT": ("inter.scl90", "روابط", "#D9577A"),
    "DEP": ("dep.scl90", "غم", "#3F8FD2"),
    "ANX": ("anx.scl90", "اضطراب", "#8661C1"),
    "HOS": ("anger.scl90", "خشم", "#C0392B"),
    "PHOB": ("phobia.scl90", "ترس", "#2BA59F"),
    "PAR": ("paranoid.scl90", "بی‌اعتمادی", "#7F8C8D"),
    "PSY": ("psychos.scl90", "تنهایی", "#5D6D7E"),
    "ADD": ("other.scl90", "خواب و اشتها", "#B8860B"),
}
CRITICAL_QUESTIONS = {15: "dep.scl90", 59: "other.scl90"}
ZONES = (("طبیعی", "#3A9A5B"), ("نیازمند توجه", "#E0A030"), ("مراقبت بیشتر", "#E07A2E"), ("حمایت فوری", "#C0392B"))
BAR_MEDIA = "f36c312015088a0eccbf65070d08a71cc42dfcdf.png"
RADAR_MEDIA = "94b0704673240a7f968e3bc8fba65f6aebc59578.png"


@dataclass(frozen=True)
class Scl90Scores:
    mean: dict[str, float]
    level: dict[str, int]
    gsi: float
    pst: int | None
    psdi: float | None
    critical: bool


def _level(mean: float) -> int:
    return 1 if mean < 1 else 2 if mean < 2 else 3 if mean < 3 else 4


def _all_item_scores(answers) -> list[float]:
    """Score of every answered question (each SCL-90 item scores 0–4 on one area)."""
    from quiz_packages.psy.provider import load_packages

    scores = []
    for question in load_packages().PACKAGES[PACKAGE]["scoring_questions"]:
        selected = answers.get(str(question["question_id"]))
        if selected is None:
            continue
        ids = selected if isinstance(selected, list) else [selected]
        scores.append(sum(value for answer_id in ids for _, value in question["answers"].get(int(answer_id), ())))
    return scores


def score(labels: dict[str, float], answers=None) -> Scl90Scores:
    ranges = subscale_ranges(PACKAGE)
    missing = [subscale for subscale, _, _ in AREAS.values() if subscale not in labels]
    if missing:
        raise ValueError(f"PSY_SCL90 labels are missing subscales {missing}")
    mean = {code: float(labels[s]) / (ranges[s][1] / 4) for code, (s, _, _) in AREAS.items()}  # items = max ÷ 4
    level = {code: _level(value) for code, value in mean.items()}
    total = sum(float(labels[s]) for s, _, _ in AREAS.values())
    items = sum(ranges[s][1] / 4 for s, _, _ in AREAS.values())
    gsi = total / items
    if answers:
        scored = _all_item_scores(answers)
        pst = sum(1 for value in scored if value > 0)
        psdi = total / pst if pst else 0.0
        critical = any(item_score(PACKAGE, answers, q, scale) > 0 for q, scale in CRITICAL_QUESTIONS.items())
    else:
        pst = psdi = None
        critical = False
    if critical:
        level["ADD"] = 4
    return Scl90Scores(mean, level, gsi, pst, psdi, critical)


def _two(value: float) -> str:
    return fa(f"{value:.2f}")


def _variables(context: PsyReportContext, scores: Scl90Scores) -> dict[str, str]:
    return {
        **{f"#{code}": _two(scores.mean[code]) for code in AREAS},
        "#GSI": _two(scores.gsi),
        "#PST": "—" if scores.pst is None else fa_int(scores.pst),
        "#PSDI": "—" if scores.psdi is None else _two(scores.psdi),
        "#name": context.student.name or "—",
        "#inst_name": context.student.institute or "—",
        "#con_name": context.student.consultant or "—",
    }


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(dict(context.current.raw), context.current.answers)
    keep = {*(f"{code}{scores.level[code]}" for code in AREAS), f"GSI{_level(scores.gsi)}"}
    bar = render_png(zone_bar_chart(
        [(label, scores.mean[code], color) for code, (_, label, color) in AREAS.items()],
        ZONES, 4, "نمودار میله‌ای خرده‌مقیاس‌ها",
    ))
    radar_codes = [code for code in AREAS if code != "ADD"]
    radar = render_png(colored_radar(
        [(AREAS[code][1], AREAS[code][2]) for code in radar_codes],
        [scores.mean[code] / 4 * 100 for code in radar_codes],
        "نمودار عنکبوتی نه حوزه",
    ))
    plans = []
    for template, output in (("scl90/final_report.docx", "PSY_SCL90_Report"),
                             ("scl90/summary_report.docx", "PSY_SCL90_Summary")):
        plans.append(DocumentPlan(
            template=template,
            output=output,
            families=(*AREAS, "GSI"),
            keep=keep,
            variables=_variables(context, scores),
            media={BAR_MEDIA: bar, RADAR_MEDIA: radar},
        ))
    return plans
