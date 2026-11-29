"""PSY_NEO (NEO short form) bands, trait combinations and report plans.

Rules follow tag_subscale_mapping_final.xlsx: each factor 0–48, percent of
range; L < 33 %, M 33–66 %, H > 66 % (provisional). Up to two trait
combinations are shown in the workbook's priority order, otherwise COMBO-NONE.
"""

from __future__ import annotations

from dataclasses import dataclass

from helper.psy_reports.charts import bipolar_chart, colored_radar, gradient_marker_bar, render_png
from helper.psy_reports.context import PsyReportContext, percent_of_range, subscale_ranges
from helper.psy_reports.plan import DocumentPlan

PACKAGE = "PSY_NEO"

# letter -> (subscale, radar label, high pole, low pole, colour)
FACTORS = {
    "E": ("Extraversion", "برون‌گرایی", "برون‌گرایی", "درون‌گرایی", "#E8A03A"),
    "A": ("Agreeableness", "سازگاری", "همدلی و همکاری", "استقلال و رقابت", "#4FA567"),
    "N": ("Neuroticism", "حساسیت هیجانی", "حساسیت هیجانی", "آرامش و ثبات", "#3F8FD2"),
    "C": ("Conscientiousness", "مسئولیت‌پذیری", "نظم و پشتکار", "انعطاف و تنوع", "#8661C1"),
    "O": ("Openness", "گشودگی به تجربه", "کنجکاوی و نوآوری", "واقع‌گرایی و ثبات", "#D9577A"),
}
COMBINATIONS = ("CO-HH", "EA-HH", "EA-HL", "EO-LH", "CO-HL", "NC-LH", "EC-HL", "AN-HH")  # priority order
MAX_COMBINATIONS = 2


@dataclass(frozen=True)
class NeoScores:
    pct: dict[str, float]
    band: dict[str, str]          # L / M / H
    combinations: tuple[str, ...]


def _band(pct: float) -> str:
    return "L" if pct < 33 else "H" if pct > 66 else "M"


def score(labels: dict[str, float]) -> NeoScores:
    ranges = subscale_ranges(PACKAGE)
    missing = [subscale for subscale, *_ in FACTORS.values() if subscale not in labels]
    if missing:
        raise ValueError(f"PSY_NEO labels are missing subscales {missing}")
    pct = {letter: percent_of_range(float(labels[s]), *ranges[s]) for letter, (s, *_) in FACTORS.items()}
    band = {letter: _band(value) for letter, value in pct.items()}
    matched = [combo for combo in COMBINATIONS
               if band[combo[0]] == combo[3] and band[combo[1]] == combo[4]]
    return NeoScores(pct, band, tuple(matched[:MAX_COMBINATIONS]) or ("COMBO-NONE",))


def _keep(scores: NeoScores) -> set[str]:
    return {f"{letter}-{band}" for letter, band in scores.band.items()} | set(scores.combinations)


LABELS = (*(f"{letter}-{band}" for letter in FACTORS for band in "LMH"), *COMBINATIONS, "COMBO-NONE")


def _summary_chart(scores: NeoScores) -> bytes:
    return render_png(bipolar_chart(
        [(high, low, scores.pct[letter], color) for letter, (_, _, high, low, color) in FACTORS.items()],
        "نمودار خلاصهٔ نتایج",
    ))


def _radar_chart(scores: NeoScores) -> bytes:
    return render_png(colored_radar(
        [(label, color) for _, label, _, _, color in FACTORS.values()],
        [scores.pct[letter] for letter in FACTORS],
        "نمودار راداری",
    ))


def _names(context: PsyReportContext) -> dict[str, str]:
    return {
        "#name": context.student.name or "—",
        "#con_name": context.student.consultant or "—",
        "#inst_name": context.student.institute or "—",
    }


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(dict(context.current.raw))
    summary_png, radar_png = _summary_chart(scores), _radar_chart(scores)
    factor_media = {"E": "image7.png", "A": "image9.png", "N": "image11.png", "C": "image13.png", "O": "image15.png"}
    report = DocumentPlan(
        template="neo/final_report.docx",
        output="PSY_NEO_Report",
        families=(),
        exact_labels=LABELS,
        keep=_keep(scores),
        variables=_names(context),
        media={
            "image4.png": radar_png,  # chart_radar and chart_radar_card share this image
            "image5.png": summary_png,
            **{media: render_png(gradient_marker_bar(scores.pct[letter], FACTORS[letter][4]))
               for letter, media in factor_media.items()},
        },
    )
    summary = DocumentPlan(
        template="neo/summary_report.docx",
        output="PSY_NEO_Summary",
        families=(),
        exact_labels=LABELS,
        keep=_keep(scores),
        variables=_names(context),
        media={
            "94251d182b6accc88acb410a0dfcc7455a500ab4.png": radar_png,
            "3805a8b00c415db3d3f8dfc4f08f36f0225f6bd2.png": summary_png,
        },
    )
    return [report, summary]
