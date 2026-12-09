"""PSY_COPING_STRATEGIES (سبک‌های مقابله) scoring and report plans.

Rules follow tag_subscale_mapping_final.xlsx («نگاشت تگ‌ها», «تگ‌های قاعده‌ای»).
Copesum («level 1 = سازگارانه») is not defined numerically in the workbook; it
is computed here as adaptive use balanced against maladaptive use:
adaptiveness = (adaptive % + (100 − maladaptive %)) ÷ 2, and the level uses the
difficulty side (100 − adaptiveness). Questions 48–49 form substance.cope; any
answer above zero raises a substance warning and Referadvice to at least 2.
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
    level_by_cuts,
    percent_of_range,
    subscale_ranges,
)
from helper.psy_reports.formatting import fa_int
from helper.psy_reports.plan import DocumentPlan

PACKAGE = "PSY_COPING_STRATEGIES"

ADAPTIVE = ("active.cope", "planning.cope", "reframing.cope", "instrsupport.cope",
            "acceptance.cope", "humor.cope", "religion.cope", "emosupport.cope")
MALADAPTIVE = ("venting.cope", "selfblame.cope", "distraction.cope", "denial.cope",
               "substance.cope", "disengage.cope")
RESILIENCE = ("posadmission.cope", "spirtiaulity.cope", "negetiveresis.cope", "selfstability.cope", "deny.cope")
ENGAGEMENT = ("emocollab.cope", "cogcollab.cope", "behcollab.cope")
SDQ_SCALES = ("adhd.cope", "emosign.cope", "odd.cope", "peersproblem.cope")
SUBSTANCE = "substance.cope"

# Strategy profile rows: family -> (subscales, True if frequent use is favourable)
STRATEGIES = {
    "Copeactive": (("active.cope", "planning.cope"), True),
    "Copesupport": (("emosupport.cope", "instrsupport.cope"), True),
    "Copepositive": (("reframing.cope", "acceptance.cope"), True),
    "Copeavoid": (("distraction.cope", "denial.cope", "disengage.cope"), False),
    "Copeblame": (("venting.cope", "selfblame.cope"), False),
}
STRATEGY_LABELS = {"Copeactive": "حل مسئله", "Copesupport": "حمایت‌جویی", "Copepositive": "نگاه مثبت",
                   "Copeavoid": "اجتناب", "Copeblame": "هیجان‌محور"}
PROFILE_FAMILY = {1: "Copeactive", 2: "Copesupport", 3: "Copeavoid", 4: "Copeblame"}
PROFILE_NAMES = {1: "حل مسئله", 2: "جستجوی حمایت", 3: "اجتنابی", 4: "هیجان‌محور", 5: "انعطاف‌پذیر"}

THREE_LEVEL_CUTS = (40, 70)
SDQ_MAX = 40
PATTERN_MIN = 40
CHART_LABELS = {"FLEX": "انعطاف‌پذیری", "COPE": "سبک مقابله", "RESI": "تاب‌آوری", "SES": "تعهد تحصیلی", "SDQ": "SDQ"}
FLEX_NAMES = {1: "بالا", 2: "در معرض کاهش", 3: "پایین"}


@dataclass(frozen=True)
class CopingScores:
    raw: dict[str, float]
    std: dict[str, float]            # 0–100, higher = more concern
    level: dict[str, int]
    flexibility: float               # higher = better
    usage: dict[str, float]          # strategy use, percent
    profile: int
    secondary: tuple[int, ...]
    substance: bool

    @property
    def refer(self) -> int:
        return self.level["REFER"]

    @property
    def protocol(self) -> int:
        """1 = protocol A (Referadvice ≤ 2 and Flexindex ≤ 3), otherwise 2 = protocol B."""
        return 1 if self.refer <= 2 and self.level["FLEX"] <= 3 else 2


def _sum_pct(labels, scales) -> tuple[float, float]:
    ranges = subscale_ranges(PACKAGE)
    raw = sum(float(labels[s]) for s in scales)
    return raw, percent_of_range(raw, sum(ranges[s][0] for s in scales), sum(ranges[s][1] for s in scales))


def score(labels: dict[str, float]) -> CopingScores:
    required = (*ADAPTIVE, *MALADAPTIVE, *RESILIENCE, *ENGAGEMENT, *SDQ_SCALES)
    missing = [scale for scale in required if scale not in labels]
    if missing:
        raise ValueError(f"PSY_COPING_STRATEGIES labels are missing subscales {missing}")

    _, adaptive_pct = _sum_pct(labels, ADAPTIVE)
    _, maladaptive_pct = _sum_pct(labels, MALADAPTIVE)
    adaptiveness = (adaptive_pct + (100 - maladaptive_pct)) / 2
    resi_raw, resi_pct = _sum_pct(labels, RESILIENCE)
    ses_raw, ses_pct = _sum_pct(labels, ENGAGEMENT)
    sdq_total = sum(float(labels[s]) for s in SDQ_SCALES)
    sdq_pct = sdq_total / SDQ_MAX * 100
    flexibility = 0.35 * adaptiveness + 0.30 * resi_pct + 0.20 * ses_pct + 0.15 * (100 - sdq_pct)
    substance = float(labels[SUBSTANCE]) > 0

    raw = {"RESI": resi_raw, "SES": ses_raw, "SDQ": sdq_total}
    std = {
        "FLEX": 100 - flexibility,
        "COPE": 100 - adaptiveness,
        "RESI": 100 - resi_pct,
        "SES": 100 - ses_pct,
        "SDQ": sdq_pct,
    }
    level = {
        "FLEX": 1 if flexibility >= 60 else 2 if flexibility >= 40 else 3,
        "COPE": level_by_cuts(std["COPE"], THREE_LEVEL_CUTS),
        "RESI": level_by_cuts(std["RESI"], THREE_LEVEL_CUTS),
        "SES": level_by_cuts(std["SES"], THREE_LEVEL_CUTS),
        "SDQ": 1 if sdq_total <= 15 else 2 if sdq_total <= 19 else 3,
    }
    usage = {family: _sum_pct(labels, scales)[1] for family, (scales, _) in STRATEGIES.items()}
    for family, (_, favourable) in STRATEGIES.items():
        level[family] = level_by_cuts(100 - usage[family] if favourable else usage[family], THREE_LEVEL_CUTS)

    if level["SDQ"] == 3 or (level["FLEX"] == 3 and level["RESI"] == 3):
        level["REFER"] = 3
    elif level["SDQ"] == 2 or level["FLEX"] == 3 or substance:
        level["REFER"] = 2
    else:
        level["REFER"] = 1

    patterns = {number: usage[family] for number, family in PROFILE_FAMILY.items()}
    ranked = sorted(patterns, key=lambda p: (-patterns[p], p))
    flexible = (min(usage["Copeactive"], usage["Copesupport"], usage["Copepositive"]) >= 50
                and max(usage["Copeavoid"], usage["Copeblame"]) < 40)
    profile = 5 if flexible else ranked[0]
    secondary = tuple(sorted([p for p in ranked if p != profile and patterns[p] >= PATTERN_MIN][:2]))
    return CopingScores(raw, std, level, flexibility, usage, profile, secondary, substance)


PRIORITY_TEXT = {
    "COPE": "جایگزینی راهبردهای اجتنابی و هیجان‌محور با حل مسئلهٔ گام‌به‌گام",
    "RESI": "تقویت تاب‌آوری با مرور تجربه‌های موفق و شبکهٔ حمایتی",
    "SES": "افزایش تعهد تحصیلی با اهداف کوچک و پیگیری هفتگی",
    "SDQ": "بررسی دقیق‌تر دشواری‌های هیجانی و رفتاری همراه",
}


def _priorities(scores: CopingScores) -> list[str]:
    items = []
    if scores.substance:
        items.append("پیگیری فوری پاسخ مثبت به سؤال‌های مصرف مواد و هماهنگی با خانواده")
    if scores.refer == 3:
        items.append("ارجاع برای ارزیابی تخصصی و هماهنگی با خانواده")
    elif scores.refer == 2 and not scores.substance:
        items.append("گفت‌وگو با خانواده دربارهٔ بررسی بیشتر")
    flagged = sorted((key for key in PRIORITY_TEXT if scores.level[key] >= 2), key=lambda key: -scores.std[key])
    items.extend(PRIORITY_TEXT[key] for key in flagged)
    items.append("پایش دوره‌ای و تمرین راهبردهای مقابلهٔ سازگارانه")
    return items


def _portrait(scores: CopingScores) -> str:
    parts = [
        f"شاخص انعطاف‌پذیری مقابله‌ای {fa_int(scores.flexibility)} از ۱۰۰ و در سطح «{FLEX_NAMES[scores.level['FLEX']]}» است.",
        f"سبک غالب «{PROFILE_NAMES[scores.profile]}» است",
    ]
    if scores.secondary:
        parts[-1] += " و " + " و ".join(f"«{PROFILE_NAMES[p]}»" for p in scores.secondary) + " نیز دیده می‌شود."
    else:
        parts[-1] += "."
    if scores.substance:
        parts.append("دانش‌آموز به سؤال‌های مصرف مواد پاسخ مثبت داده است.")
    if scores.refer == 3:
        parts.append("بر اساس ترکیب نتایج، ارزیابی تخصصی ضروری است.")
    elif scores.refer == 2:
        parts.append("بررسی بیشتر و گفت‌وگو با خانواده توصیه می‌شود.")
    return " ".join(parts)


def _student_report(context: PsyReportContext, scores: CopingScores) -> DocumentPlan:
    lv = scores.level
    return DocumentPlan(
        template="coping/final_report.docx",
        output="PSY_COPING_STRATEGIES_Report",
        families=("Copesum", "Copeadvice", "Resisum", "Resiadvice", "Sessum", "Sesadvice", "Sdqsum",
                  "Sdqadvice", "Flexindexsum", "Flexindex", "Referadvice", "Copprofile", "Secprofile",
                  *STRATEGIES),
        keep={
            f"Copesum{lv['COPE']}", f"Copeadvice{lv['COPE']}",
            f"Resisum{lv['RESI']}", f"Resiadvice{lv['RESI']}",
            f"Sessum{lv['SES']}", f"Sesadvice{lv['SES']}",
            f"Sdqsum{lv['SDQ']}", f"Sdqadvice{lv['SDQ']}",
            f"Flexindexsum{lv['FLEX']}", f"Flexindex{lv['FLEX']}",
            f"Referadvice{lv['REFER']}",
            f"Copprofile{scores.profile}",
            *(f"Secprofile{p}" for p in scores.secondary),
            *(f"{family}{lv[family]}" for family in STRATEGIES),
        },
        fields=student_fields(context),
    )


def _summary_report(context: PsyReportContext, scores: CopingScores) -> DocumentPlan:
    previous = score(dict(context.previous.raw)) if context.previous else None
    lv = scores.level
    keep = {
        f"Kflex{lv['FLEX']}", f"Cflexsum{lv['FLEX']}",
        f"Kresi{lv['RESI']}", f"Cresisum{lv['RESI']}",
        f"Ccopesum{lv['COPE']}", f"Csessum{lv['SES']}", f"Csdqsum{lv['SDQ']}",
        f"Kprofile{scores.profile}",
        f"Ktrend{trend(scores.std['FLEX'], previous.std['FLEX'] if previous else None)}",
        f"Kproto{scores.protocol}", f"Ksteps{scores.protocol}", f"Krefer{scores.refer}",
    }
    focus = {
        "Kfcope1": lv["COPE"] >= 3, "Kfresi1": lv["RESI"] >= 3, "Kfses1": lv["SES"] >= 3,
        "Kfsdq1": lv["SDQ"] >= 3, "Kfrefer1": scores.refer >= 3, "Kfsubst1": scores.substance,
    }
    keep.update(label for label, shown in focus.items() if shown)

    raw_text = {"FLEX": "—", "COPE": "—", **{key: fa_int(value) for key, value in scores.raw.items()}}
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
    bar = severity_bar_chart([
        (CHART_LABELS[key], scores.std[key], level_by_cuts(scores.std[key], THREE_LEVEL_CUTS))
        for key in CHART_LABELS
    ])
    radar = profile_radar_chart(  # «نیمرخ راهبردهای مقابله»: how much each strategy is used
        list(STRATEGY_LABELS.values()),
        [scores.usage[family] for family in STRATEGY_LABELS],
        [previous.usage[family] for family in STRATEGY_LABELS] if previous else None,
    )
    return DocumentPlan(
        template="coping/summary_report.docx",
        output="PSY_COPING_STRATEGIES_Summary",
        families=("Kflex", "Kresi", "Kprofile", "Ktrend", "Cflexsum", "Ccopesum", "Cresisum", "Csessum",
                  "Csdqsum", "Kproto", "Krefer", "Ksteps",
                  "Kfcope", "Kfresi", "Kfses", "Kfsdq", "Kfrefer", "Kfsubst"),
        keep=keep,
        variables=variables,
        media={"n_cop_bar.png": render_png(bar), "n_cop_radar.png": render_png(radar)},
    )


def _protocols(scores: CopingScores) -> DocumentPlan:
    # Supplementary sections carry the protocol's suffix: 3 inside protocol A, 4 inside B.
    suffix = 3 if scores.protocol == 1 else 4
    lv = scores.level
    triggers = {
        "Referral": scores.refer >= 2,
        "Cope": lv["COPE"] >= 2,   # not «سازگارانه»; the section lets the counselor pick by style
        "Resi": lv["RESI"] == 3,   # resilience «پایین»
        "Ses": lv["SES"] == 3,     # engagement «پایین»
        "Sdq": lv["SDQ"] >= 2,
    }
    return DocumentPlan(
        template="coping/protocols.docx",
        output="PSY_COPING_STRATEGIES_Protocols",
        families=("Copprotocol", *triggers),
        keep={f"Copprotocol{scores.protocol}",
              *(f"{family}{suffix}" for family, shown in triggers.items() if shown)},
    )


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(dict(context.current.raw))
    return [
        _student_report(context, scores),
        _summary_report(context, scores),
        _protocols(scores),
    ]
