"""PSY_DEP (افسردگی) scoring and report plans.

Rules follow tag_subscale_mapping_final.xlsx («نگاشت تگ‌ها», «تگ‌های قاعده‌ای»,
issues 1–4). Cut points marked «پیشنهادی» there are provisional.
"""

from __future__ import annotations

from dataclasses import dataclass

from helper.psy_reports.charts import profile_radar_chart, render_png, severity_bar_chart
from helper.psy_reports.common import (
    header_variables,
    history_variables,
    priority_variables,
    schedule_variables,
    score_variables,
    student_fields,
    trend,
)
from helper.psy_reports.context import (
    PsyReportContext,
    item_score,
    level_by_cuts,
    percent_of_range,
    subscale_ranges,
)
from helper.psy_reports.formatting import fa, fa_int
from helper.psy_reports.plan import DocumentPlan

PACKAGE = "PSY_DEP"

PHQ = "phq.dep"
HOPELESSNESS = "hoplles.dep"
SELF_ESTEEM = "selfassertivness.dep"
STUDY_SCALES = {  # «تأثیر افسردگی بر تحصیل»; also the summary radar axes
    "focus.dep": "تمرکز",
    "collaborate.dep": "مشارکت",
    "homework.dep": "انجام تکالیف",
    "motivtion.dep": "انگیزه",
    "study.order.dep": "نظم تحصیلی",
    "goals.dep": "پیگیری اهداف",
}
RISK_SCALES = ("deth.thoughts.dep", "deth.wish.dep", "selfharming.dep", "sucideact.dep")
CRITICAL_RISK_SCALES = ("selfharming.dep", "sucideact.dep")  # any positive answer → Riskadvice 3
PHQ_DEATH_QUESTION = 89                                      # any answer above 0 → Riskadvice ≥ 2

PHQ_CUTS = (5, 10, 15)          # raw PHQ-A 0–27
FOUR_LEVEL_CUTS = (25, 50, 75)  # Hopsum / Selfsum, on percent-of-range (higher = worse)
THREE_LEVEL_CUTS = (40, 70)     # Studysum / Riskadvice

CHART_LABELS = {"DEP": "افسردگی", "HOP": "ناامیدی", "SELF": "عزت نفس", "ACAD": "اثر تحصیلی", "RISK": "ریسک"}
DEP_LEVEL_NAMES = {1: "طبیعی", 2: "خفیف", 3: "متوسط", 4: "شدید"}


@dataclass(frozen=True)
class DepScores:
    raw: dict[str, float]
    std: dict[str, float]       # 0–100, higher = more concern (self-esteem reversed)
    level: dict[str, int]
    study_std: dict[str, float]

    @property
    def protocol(self) -> int:
        """1 = protocol A (Riskadvice ≤ 2 and Depsum ≤ 3), otherwise 2 = protocol B."""
        return 1 if self.level["RISK"] <= 2 and self.level["DEP"] <= 3 else 2


def _sum_range(scales) -> tuple[float, float]:
    ranges = subscale_ranges(PACKAGE)
    return sum(ranges[s][0] for s in scales), sum(ranges[s][1] for s in scales)


def score(labels: dict[str, float], answers=None) -> DepScores:
    ranges = subscale_ranges(PACKAGE)
    required = (PHQ, HOPELESSNESS, SELF_ESTEEM, *STUDY_SCALES, *RISK_SCALES)
    missing = [scale for scale in required if scale not in labels]
    if missing:
        raise ValueError(f"PSY_DEP labels are missing subscales {missing}")

    raw = {
        "DEP": float(labels[PHQ]),
        "HOP": float(labels[HOPELESSNESS]),
        "SELF": float(labels[SELF_ESTEEM]),
        "ACAD": sum(float(labels[s]) for s in STUDY_SCALES),
        "RISK": sum(float(labels[s]) for s in RISK_SCALES),
    }
    self_low, self_high = ranges[SELF_ESTEEM]
    std = {
        "DEP": percent_of_range(raw["DEP"], *ranges[PHQ]),
        "HOP": percent_of_range(raw["HOP"], *ranges[HOPELESSNESS]),
        "SELF": 100 - percent_of_range(raw["SELF"], self_low, self_high),  # low self-esteem = higher
        "ACAD": percent_of_range(raw["ACAD"], *_sum_range(STUDY_SCALES)),
        "RISK": percent_of_range(raw["RISK"], *_sum_range(RISK_SCALES)),
    }
    level = {
        "DEP": level_by_cuts(raw["DEP"], PHQ_CUTS),
        "HOP": level_by_cuts(std["HOP"], FOUR_LEVEL_CUTS),
        "SELF": level_by_cuts(std["SELF"], FOUR_LEVEL_CUTS),
        "ACAD": level_by_cuts(std["ACAD"], THREE_LEVEL_CUTS),
        "RISK": level_by_cuts(std["RISK"], THREE_LEVEL_CUTS),
    }
    # Critical answers must not be averaged away (mapping issue 4 and the Riskadvice rule).
    if any(float(labels[s]) > ranges[s][0] for s in CRITICAL_RISK_SCALES):
        level["RISK"] = 3
    if item_score(PACKAGE, answers, PHQ_DEATH_QUESTION, PHQ) > 0:
        level["RISK"] = max(level["RISK"], 2)
    study_std = {s: percent_of_range(float(labels[s]), *ranges[s]) for s in STUDY_SCALES}
    return DepScores(raw, std, level, study_std)


PRIORITY_TEXT = {
    "DEP": "کاهش اثر خلق پایین و کمبود انرژی با برنامهٔ فعالیت روزانهٔ ساده",
    "HOP": "تقویت امید با اهداف کوتاه‌مدت قابل دستیابی و مرور موفقیت‌ها",
    "SELF": "تقویت عزت نفس با تمرکز بر نقاط قوت و بازخورد مثبت و مشخص",
    "ACAD": "کاهش افت تحصیلی با انتخاب یک درس برای شروع و پایش هفتگی",
}


def _priorities(scores: DepScores) -> list[str]:
    items = []
    if scores.level["RISK"] == 3:
        items.append("ایمنی دانش‌آموز: اقدامات ایمنی، اطلاع به والدین و ارجاع فوری")
    elif scores.level["RISK"] == 2:
        items.append("گفت‌وگوی ایمنی در جلسهٔ اول و تصمیم دربارهٔ اطلاع به والدین و ارجاع")
    flagged = sorted(
        (key for key in PRIORITY_TEXT if scores.level[key] >= (2 if key == "ACAD" else 3)),
        key=lambda key: -scores.std[key],
    )
    items.extend(PRIORITY_TEXT[key] for key in flagged)
    items.append("پایش دوره‌ای خلق و حفظ برنامهٔ روزانهٔ منظم")
    return items


def _portrait(scores: DepScores) -> str:
    parts = [f"شدت افسردگی (PHQ-A) در سطح «{DEP_LEVEL_NAMES[scores.level['DEP']]}» است "
             f"(نمرهٔ خام {fa_int(scores.raw['DEP'])} از ۲۷)."]
    concerns = [label for key, label in (("HOP", "ناامیدی"), ("SELF", "عزت نفس پایین"))
                if scores.level[key] >= 3]
    if concerns:
        parts.append(f"{' و '.join(concerns)} نیز در محدودهٔ نیازمند توجه است.")
    weakest = max(STUDY_SCALES, key=lambda s: scores.study_std[s])
    parts.append(f"اثر بر عملکرد تحصیلی در سطح {fa(scores.level['ACAD'])} از ۳ است و بیشترین افت "
                 f"در «{STUDY_SCALES[weakest]}» دیده می‌شود.")
    if scores.level["RISK"] == 3:
        parts.append("غربالگری ریسک در سطح ارجاع فوری است و اقدامات ایمنی بر همه مقدم است.")
    elif scores.level["RISK"] == 2:
        parts.append("غربالگری ریسک نیازمند بررسی بیشتر و گفت‌وگوی ایمنی است.")
    return " ".join(parts)


def _student_report(context: PsyReportContext, scores: DepScores) -> DocumentPlan:
    lv = scores.level
    return DocumentPlan(
        template="dep/final_report.docx",
        output="PSY_DEP_Report",
        families=("Depsum", "Hopsum", "Selfsum", "Studysum", "Riskadvice",
                  "Depadvice", "hopadvice", "selfadvice", "Studyadvice"),
        keep={
            f"Depsum{lv['DEP']}", f"Depadvice{lv['DEP']}",
            f"Hopsum{lv['HOP']}", f"hopadvice{lv['HOP']}",
            f"Selfsum{lv['SELF']}", f"selfadvice{lv['SELF']}",
            f"Studysum{lv['ACAD']}", f"Studyadvice{lv['ACAD']}",
            f"Riskadvice{lv['RISK']}",
        },
        fields=student_fields(context),
    )


def _summary_report(context: PsyReportContext, scores: DepScores) -> DocumentPlan:
    previous = score(dict(context.previous.raw)) if context.previous else None
    lv = scores.level
    keep = {
        f"Kdep{lv['DEP']}", f"Cdepsum{lv['DEP']}",
        f"Krisk{lv['RISK']}", f"Crisksum{lv['RISK']}", f"Krefer{lv['RISK']}",
        f"Kacad{lv['ACAD']}", f"Cacadsum{lv['ACAD']}",
        f"Chopsum{lv['HOP']}", f"Cselfsum{lv['SELF']}",
        f"Ktrend{trend(scores.std['DEP'], previous.std['DEP'] if previous else None)}",
        f"Kproto{scores.protocol}", f"Ksteps{scores.protocol}",
    }
    # Focus blocks: level 3 or 4 of the matching section.
    for family, key in (("Hopscale", "HOP"), ("Selfscale", "SELF")):
        if lv[key] >= 3:
            keep.add(f"{family}{lv[key]}")
    if lv["ACAD"] == 3:
        keep.add("Studyscale3")
    if lv["RISK"] == 3:
        keep.add("Riskscale3")

    raw_text = {key: fa_int(value) for key, value in scores.raw.items()}
    variables = {
        **header_variables(context),
        "[PORTRAIT]": _portrait(scores),
        **score_variables(CHART_LABELS, raw_text, scores.std, previous.std if previous else None),
        **priority_variables(_priorities(scores)),
        **history_variables(context, {
            key: (lambda attempt, key=key: score(dict(attempt.raw)).std[key]) for key in CHART_LABELS
        }),
        **schedule_variables(context, scores.protocol),
    }
    bar = severity_bar_chart([  # bar colour follows the chart's own 40/70 guide lines
        (CHART_LABELS[key], scores.std[key], level_by_cuts(scores.std[key], THREE_LEVEL_CUTS))
        for key in ("DEP", "HOP", "SELF", "ACAD", "RISK")
    ])
    radar = profile_radar_chart(
        list(STUDY_SCALES.values()),
        [scores.study_std[s] for s in STUDY_SCALES],
        [previous.study_std[s] for s in STUDY_SCALES] if previous else None,
    )
    return DocumentPlan(
        template="dep/summary_report.docx",
        output="PSY_DEP_Summary",
        families=("Kdep", "Krisk", "Kacad", "Ktrend", "Cdepsum", "Chopsum", "Cselfsum", "Cacadsum",
                  "Crisksum", "Kproto", "Krefer", "Ksteps", "Hopscale", "Selfscale", "Studyscale",
                  "Riskscale"),
        keep=keep,
        variables=variables,
        media={"n_c_bar.png": render_png(bar), "n_c_radar.png": render_png(radar)},
    )


def _protocols(scores: DepScores) -> DocumentPlan:
    # Supplementary sections carry the protocol's suffix: 3 inside protocol A, 4 inside B.
    suffix = 3 if scores.protocol == 1 else 4
    lv = scores.level
    keep = {f"Depprotocol{scores.protocol}"}
    triggers = {
        "Riskscale": lv["RISK"] >= 2,
        "Hopscale": lv["HOP"] >= 3,       # «ناامید»
        "Selfscale": lv["SELF"] >= 3,     # «عزت نفس پایین»
        "Studyscale": lv["ACAD"] >= 2,    # «عملکرد تحصیلی افت داشته»
        "Activityscale": lv["DEP"] >= 3,  # no activity subscale; PHQ-A mood/energy stands in
    }
    keep.update(f"{family}{suffix}" for family, shown in triggers.items() if shown)
    return DocumentPlan(
        template="dep/protocols.docx",
        output="PSY_DEP_Protocols",
        families=("Depprotocol", "Riskscale", "Hopscale", "Selfscale", "Activityscale", "Studyscale"),
        keep=keep,
    )


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(dict(context.current.raw), context.current.answers)
    return [
        _student_report(context, scores),
        _summary_report(context, scores),
        _protocols(scores),
    ]
