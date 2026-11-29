"""PSY_MBTI preferences, type and report plans.

Rules follow tag_subscale_mapping_final.xlsx: each item scores one pole; the
winning pole's percent = its score ÷ the two poles' total. Strength 1: 50–59 %
(خفیف) · 2: 60–74 % (متوسط) · 3: 75–100 % (روشن); only the winning pole's
markers are shown. Exact 50 % ties go to I, N, F, P (mapping issue 18).
"""

from __future__ import annotations

from dataclasses import dataclass

from helper.psy_reports.charts import donut_chart, render_png
from helper.psy_reports.common import student_fields
from helper.psy_reports.context import PsyReportContext
from helper.psy_reports.plan import DocumentPlan

PACKAGE = "PSY_MBTI"

# Dimension: (right pole, left pole / tie winner, chart media, right label, left label, colour)
DIMENSIONS = {
    "EI": ("E", "I", "f2105167bf459afb5fe65a511b333ac9dfa2e45a.png", "برون‌گرا (E)", "درون‌گرا (I)", "#E8A03A"),
    "SN": ("S", "N", "4c5ff55fdef615fc22a56714afa2f5e10fc3af84.png", "حسی (S)", "شهودی (N)", "#3F8FD2"),
    "TF": ("T", "F", "915932bb334255fedd406e3fdd38f60d8391f305.png", "منطقی (T)", "احساسی (F)", "#4FA567"),
    "JP": ("J", "P", "fa06823c5db20cf0d6b59b3f074fb4b0a6da5d1f.png", "قضاوت‌گر (J)", "پذیرش‌گر (P)", "#8661C1"),
}
POLE_NAMES = {"E": "برون‌گرا", "I": "درون‌گرا", "S": "حسی", "N": "شهودی",
              "T": "منطقی", "F": "احساسی", "J": "قضاوت‌گر", "P": "پذیرش‌گر"}
TYPES = tuple(a + b + c + d for a in "EI" for b in "SN" for c in "TF" for d in "JP")
TYPE_PLACEHOLDER = "امبیتیای"  # the large type-code slot in both templates


@dataclass(frozen=True)
class MbtiScores:
    right_pct: dict[str, float]   # share of the right pole per dimension
    winner: dict[str, str]
    winner_pct: dict[str, float]
    strength: dict[str, int]

    @property
    def type(self) -> str:
        return "".join(self.winner[d] for d in DIMENSIONS)


def _strength(pct: float) -> int:
    return 1 if pct < 60 else 2 if pct < 75 else 3


def score(labels: dict[str, float]) -> MbtiScores:
    missing = [pole for pole in POLE_NAMES if pole not in labels]
    if missing:
        raise ValueError(f"PSY_MBTI labels are missing poles {missing}")
    right_pct, winner, winner_pct, strength = {}, {}, {}, {}
    for dimension, (right, left, *_rest) in DIMENSIONS.items():
        r, l = float(labels[right]), float(labels[left])
        share = r / (r + l) * 100 if r + l else 50.0
        right_pct[dimension] = share
        winner[dimension] = right if share > 50 else left  # exact ties go to I, N, F, P
        winner_pct[dimension] = max(share, 100 - share)
        strength[dimension] = _strength(winner_pct[dimension])
    return MbtiScores(right_pct, winner, winner_pct, strength)


def _plan(template: str, output: str, scores: MbtiScores, charts: dict[str, bytes],
          fields: dict[str, str] | None = None) -> DocumentPlan:
    return DocumentPlan(
        template=template,
        output=output,
        families=tuple(POLE_NAMES),
        exact_labels=TYPES,
        keep={scores.type, *(f"{scores.winner[d]}{scores.strength[d]}" for d in DIMENSIONS)},
        media=charts,
        fields=fields or {},
        variables={TYPE_PLACEHOLDER: scores.type},
    )


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(dict(context.current.raw))
    charts = {
        media: render_png(donut_chart(right_label, left_label, scores.right_pct[dimension], color,
                                      POLE_NAMES[scores.winner[dimension]], scores.winner_pct[dimension]))
        for dimension, (_, _, media, right_label, left_label, color) in DIMENSIONS.items()
    }
    return [
        _plan("mbti/final_report.docx", "PSY_MBTI_Report", scores, charts, student_fields(context)),
        _plan("mbti/summary_report.docx", "PSY_MBTI_Summary", scores, charts),
    ]
