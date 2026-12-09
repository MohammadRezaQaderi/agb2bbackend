"""PSY_GARDNER (هوش‌های چندگانه) percents, top three, pairs and report plans.

Rules follow tag_subscale_mapping_final.xlsx: each intelligence 10–50, shown
as percent of range in the «سلاام…» placeholders (one more «ا» per
intelligence, in the workbook's order). Top three = three highest percents,
ties broken by that same order (mapping issue 18). A PAIR block shows when
both of its intelligences are in the top three, at most two, in the
workbook's order; otherwise PAIR-NONE.
"""

from __future__ import annotations

from dataclasses import dataclass

from helper.psy_reports.charts import colored_radar, column_chart, render_png, tube_chart
from helper.psy_reports.context import PsyReportContext, percent_of_range, subscale_ranges
from helper.psy_reports.formatting import fa_int
from helper.psy_reports.plan import DocumentPlan

PACKAGE = "PSY_GARDNER"

# key -> (subscale, label, colour); order = workbook order = placeholder order = tie order
INTELLIGENCES = {
    "visual": ("Visual-spatial", "تصویری", "#3F8FD2"),
    "verbal": ("Linguistic-verbal", "زبانی", "#E8A03A"),
    "logical": ("Logical-mathematical", "منطقی", "#5C6FD6"),
    "bodily": ("Body-kinesthetic", "جسمی", "#D9577A"),
    "musical": ("Musical", "موسیقایی", "#8661C1"),
    "inter": ("Interpersonal", "بین‌فردی", "#4FA567"),
    "intra": ("Intrapersonal", "درون‌فردی", "#2BA59F"),
    "nature": ("Naturalistic", "طبیعت‌گرا", "#6B9A2E"),
}
PLACEHOLDERS = {key: "سل" + "ا" * (index + 2) + "م" for index, key in enumerate(INTELLIGENCES)}
DRAWINGS = {key: f"chart_{key}" for key in INTELLIGENCES}
PAIRS = ("logical-visual", "logical-nature", "inter-verbal", "inter-intra", "bodily-inter",
         "musical-visual", "intra-verbal", "logical-verbal")
MAX_PAIRS = 2
SUMMARY_MEDIA = "d1920e1ada1f492f52eeb575596de477d56efcd7.png"
RADAR_MEDIA = "3b7e0ceedb33910fbbc7b0e326693f12d9e0f0bb.png"


@dataclass(frozen=True)
class GardnerScores:
    pct: dict[str, float]
    top: tuple[str, ...]
    pairs: tuple[str, ...]


def score(labels: dict[str, float]) -> GardnerScores:
    ranges = subscale_ranges(PACKAGE)
    missing = [subscale for subscale, _, _ in INTELLIGENCES.values() if subscale not in labels]
    if missing:
        raise ValueError(f"PSY_GARDNER labels are missing subscales {missing}")
    pct = {key: percent_of_range(float(labels[s]), *ranges[s]) for key, (s, _, _) in INTELLIGENCES.items()}
    order = list(INTELLIGENCES)
    top = tuple(sorted(order, key=lambda key: (-pct[key], order.index(key)))[:3])
    pairs = [pair for pair in PAIRS if set(pair.split("-")) <= set(top)][:MAX_PAIRS]
    return GardnerScores(pct, top, tuple(f"PAIR-{p}" for p in pairs) or ("PAIR-NONE",))


LABELS = (*(f"TOP-{key}" for key in INTELLIGENCES), *(f"PAIR-{p}" for p in PAIRS), "PAIR-NONE")


def _variables(context: PsyReportContext, scores: GardnerScores) -> dict[str, str]:
    return {
        **{placeholder: fa_int(scores.pct[key]) for key, placeholder in PLACEHOLDERS.items()},
        "#name": context.student.name or "—",
        "#inst_name": context.student.institute or "—",
        "#con_name": context.student.consultant or "—",
    }


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(dict(context.current.raw))
    keep = {*(f"TOP-{key}" for key in scores.top), *scores.pairs}
    summary_png = render_png(column_chart(
        [(label, scores.pct[key], color) for key, (_, label, color) in INTELLIGENCES.items()],
        "نمودار هوش‌های چندگانهٔ تو",
    ))
    radar_png = render_png(colored_radar(
        [(label, color) for _, label, color in INTELLIGENCES.values()],
        [scores.pct[key] for key in INTELLIGENCES],
        "نمودار راداری",
    ))
    media = {SUMMARY_MEDIA: summary_png, RADAR_MEDIA: radar_png}
    report = DocumentPlan(
        template="gardner/final_report.docx",
        output="PSY_GARDNER_Report",
        families=(),
        exact_labels=LABELS,
        keep=keep,
        variables=_variables(context, scores),
        media=media,
        # The eight tube charts share one sample image, so each gets its own new picture.
        drawings={drawing: render_png(tube_chart(scores.pct[key], INTELLIGENCES[key][2]))
                  for key, drawing in DRAWINGS.items()},
    )
    summary = DocumentPlan(
        template="gardner/summary_report.docx",
        output="PSY_GARDNER_Summary",
        families=(),
        exact_labels=LABELS,
        keep=keep,
        variables=_variables(context, scores),
        media=media,
    )
    return [report, summary]
