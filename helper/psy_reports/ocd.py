"""PSY_OCD (کمال‌گرایی و وسواس) scoring and report plans.

Rules follow tag_subscale_mapping_final.xlsx («نگاشت تگ‌ها», «تگ‌های قاعده‌ای»).
All scales are «higher = more difficulty». Riskadvice comes from three single
Padua answers (questions 85, 89, 90): all «به هیچ وجه» → 1, highest answer
score 1–2 → 2, any answer score ≥ 3 → 3. The Hill subscale split follows the
workbook as is (mapping issue 12 is still open).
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
from helper.psy_reports.formatting import fa_int, jalali_date
from helper.psy_reports.plan import DocumentPlan

PACKAGE = "PSY_OCD"

HILL = {  # profile family -> (subscale, radar label)
    "Perfexcel": ("great.ocd", "تلاش برای عالی بودن"),
    "Perfmistake": ("mistake.ocd", "نگرانی از اشتباه"),
    "Perfapproval": ("approval.ocd", "نیاز به تأیید"),
    "Perfrumin": ("rumination.ocd", "نشخوار فکری"),
    "Perfothers": ("highstandard.ocd", "استاندارد برای دیگران"),
    "Perfparent": ("parents.ocd", "فشار والدین"),
    "Perforder": ("order.ocd", "نظم"),
    "Perfplan": ("porpose.ocd", "هدفمندی"),
}
PADUA = {
    "Paduaclean": "contam.ocd",
    "Paduagroom": "groom.ocd",
    "Paduacheck": "checking.ocd",
    "Paduaharm": "harmthought.ocd",
    "Paduaimpulse": "impulse.ocd",
}
RISK_QUESTIONS = {85: "harmthought.ocd", 89: "impulse.ocd", 90: "impulse.ocd"}
RISK_MAX = 12  # three questions scored 0–4

PATTERNS = {  # Ocdprofile -> subscales; protocol supplement family
    1: (("great.ocd", "highstandard.ocd"), "Perfect"),
    2: (("harmthought.ocd", "rumination.ocd"), "Doubt"),
    3: (("mistake.ocd", "approval.ocd"), "Avoidperfect"),
    4: (("checking.ocd",), "Check"),
    5: (("order.ocd", "groom.ocd", "contam.ocd"), "Control"),
}
PROFILE_NAMES = {1: "کمال‌گرایی عملکردی", 2: "شک و تردید", 3: "کمال‌گرایی اجتنابی",
                 4: "وارسی", 5: "نظم و کنترل افراطی"}
FOUR_LEVEL_CUTS = (25, 50, 75)
THREE_LEVEL_CUTS = (40, 70)
PATTERN_MIN = 40
CHART_LABELS = {"PER": "کمال‌گرایی", "OCD": "رفتار وسواسی", "RISK": "ریسک"}
LEVEL_NAMES = {1: "طبیعی", 2: "نیازمند توجه", 3: "مراقبت بیشتر", 4: "حمایت فوری"}


@dataclass(frozen=True)
class OcdScores:
    raw: dict[str, float | None]
    std: dict[str, float | None]     # 0–100; RISK is None when the attempt's answers are unknown
    level: dict[str, int]
    hill_pct: dict[str, float]
    patterns: dict[int, float]
    profile: int
    secondary: tuple[int, ...]

    @property
    def risk(self) -> int:
        return self.level["RISK"]

    @property
    def protocol(self) -> int:
        """1 = protocol A (Riskadvice ≤ 2 and Ocdsum ≤ 3), otherwise 2 = protocol B (severe behaviours)."""
        return 1 if self.risk <= 2 and self.level["OCD"] <= 3 else 2


def _pct(labels, scale) -> float:
    return percent_of_range(float(labels[scale]), *subscale_ranges(PACKAGE)[scale])


def _sum_pct(labels, scales) -> tuple[float, float]:
    ranges = subscale_ranges(PACKAGE)
    raw = sum(float(labels[s]) for s in scales)
    return raw, percent_of_range(raw, sum(ranges[s][0] for s in scales), sum(ranges[s][1] for s in scales))


def score(labels: dict[str, float], answers=None) -> OcdScores:
    required = (*(s for s, _ in HILL.values()), *PADUA.values())
    missing = [scale for scale in required if scale not in labels]
    if missing:
        raise ValueError(f"PSY_OCD labels are missing subscales {missing}")

    per_raw, per_pct = _sum_pct(labels, [s for s, _ in HILL.values()])
    ocd_raw, ocd_pct = _sum_pct(labels, PADUA.values())
    if answers is None:
        risk_raw = risk_pct = None
        risk_level = 1
    else:
        items = [item_score(PACKAGE, answers, q, scale) for q, scale in RISK_QUESTIONS.items()]
        risk_raw = sum(items)
        risk_pct = risk_raw / RISK_MAX * 100
        risk_level = 3 if max(items) >= 3 else 2 if max(items) >= 1 else 1

    raw = {"PER": per_raw, "OCD": ocd_raw, "RISK": risk_raw}
    std = {"PER": per_pct, "OCD": ocd_pct, "RISK": risk_pct}
    level = {
        "PER": level_by_cuts(per_pct, FOUR_LEVEL_CUTS),
        "OCD": level_by_cuts(ocd_pct, FOUR_LEVEL_CUTS),
        "RISK": risk_level,
        **{family: level_by_cuts(_pct(labels, scale), THREE_LEVEL_CUTS) for family, (scale, _) in HILL.items()},
        **{family: level_by_cuts(_pct(labels, scale), THREE_LEVEL_CUTS) for family, scale in PADUA.items()},
    }
    hill_pct = {family: _pct(labels, scale) for family, (scale, _) in HILL.items()}
    patterns = {p: sum(_pct(labels, s) for s in scales) / len(scales) for p, (scales, _) in PATTERNS.items()}
    ranked = sorted(patterns, key=lambda p: (-patterns[p], p))
    profile = ranked[0]
    secondary = tuple(sorted([p for p in ranked[1:] if patterns[p] >= PATTERN_MIN][:2]))
    return OcdScores(raw, std, level, hill_pct, patterns, profile, secondary)


PRIORITY_TEXT = {
    1: "تعدیل استانداردهای سخت‌گیرانه با هدف‌گذاری «به اندازهٔ کافی خوب»",
    2: "کاهش شک و تردید و نشخوار فکری با تمرین تحمل عدم قطعیت",
    3: "کاهش اجتناب ناشی از ترس از اشتباه با قدم‌های کوچک",
    4: "کاهش وارسی و چک کردن مکرر با برنامهٔ تدریجی",
    5: "انعطاف در نظم و کنترل افراطی با تمرین‌های کوچک تغییر",
}


def _priorities(scores: OcdScores) -> list[str]:
    items = []
    if scores.risk == 3:
        items.append("ارزیابی فوری افکار آسیب به خود، اطلاع به والدین و ارجاع")
    elif scores.risk == 2:
        items.append("گفت‌وگوی ایمنی دربارهٔ افکار مزاحم آسیب و تصمیم دربارهٔ ارجاع")
    for pattern in sorted(scores.patterns, key=lambda p: -scores.patterns[p]):
        if scores.patterns[pattern] >= PATTERN_MIN:
            items.append(PRIORITY_TEXT[pattern])
    if scores.level["Perfparent"] == 3:
        items.append("گفت‌وگو با والدین دربارهٔ کاهش فشار و انتظارات")
    items.append("پایش دوره‌ای و تقویت انعطاف‌پذیری در مطالعه")
    return items


def _portrait(scores: OcdScores) -> str:
    parts = [
        f"کمال‌گرایی در سطح «{LEVEL_NAMES[scores.level['PER']]}» و رفتارهای وسواس‌گونه در سطح "
        f"«{LEVEL_NAMES[scores.level['OCD']]}» است.",
        f"الگوی اصلی «{PROFILE_NAMES[scores.profile]}» است",
    ]
    if scores.secondary:
        parts[-1] += " و " + " و ".join(f"«{PROFILE_NAMES[p]}»" for p in scores.secondary) + " نیز دیده می‌شود."
    else:
        parts[-1] += "."
    if scores.risk == 3:
        parts.append("پاسخ به سؤال‌های افکار آسیب نیازمند ارزیابی فوری است.")
    elif scores.risk == 2:
        parts.append("پاسخ به سؤال‌های افکار آسیب نیازمند بررسی است.")
    return " ".join(parts)


def _student_report(context: PsyReportContext, scores: OcdScores) -> DocumentPlan:
    lv = scores.level
    return DocumentPlan(
        template="ocd/final_report.docx",
        output="PSY_OCD_Report",
        families=("Persum", "peradvice", "Ocdsum", "Anxadvice", "Riskadvice", "Ocdprofile", "Secprofile",
                  *HILL, *PADUA),
        keep={
            f"Persum{lv['PER']}", f"peradvice{lv['PER']}",
            f"Ocdsum{lv['OCD']}", f"Anxadvice{lv['OCD']}",
            f"Riskadvice{lv['RISK']}",
            f"Ocdprofile{scores.profile}",
            *(f"Secprofile{p}" for p in scores.secondary),
            *(f"{family}{lv[family]}" for family in (*HILL, *PADUA)),
        },
        fields=student_fields(context),
    )


def _summary_report(context: PsyReportContext, scores: OcdScores) -> DocumentPlan:
    previous = score(dict(context.previous.raw), context.previous.answers) if context.previous else None
    lv = scores.level
    keep = {
        f"Kper{lv['PER']}", f"Cpersum{lv['PER']}",
        f"Kocd{lv['OCD']}", f"Cocdsum{lv['OCD']}",
        f"Crisksum{lv['RISK']}",
        f"Kprofile{scores.profile}",
        f"Ktrend{trend(scores.std['OCD'], previous.std['OCD'] if previous else None)}",
        f"Kproto{scores.protocol}", f"Ksteps{scores.protocol}", f"Krefer{scores.risk}",
    }
    focus = {"Kfper1": lv["PER"] >= 3, "Kfocd1": lv["OCD"] >= 3, "Kfrisk1": lv["RISK"] >= 3,
             "Kfparent1": lv["Perfparent"] == 3}
    keep.update(label for label, shown in focus.items() if shown)

    raw_text = {key: ("—" if value is None else fa_int(value)) for key, value in scores.raw.items()}
    std = {key: (0.0 if value is None else value) for key, value in scores.std.items()}
    variables = {
        **header_variables(context),
        "[PORTRAIT]": _portrait(scores),
        **score_variables(CHART_LABELS, raw_text, std, previous.std if previous else None),
        **priority_variables(_priorities(scores)),
        **history_variables(context, {
            key: (lambda attempt, key=key: score(dict(attempt.raw), attempt.answers).std[key])
            for key in CHART_LABELS
        }),
        **schedule_variables(context, scores.protocol),
    }
    if scores.std["RISK"] is None:
        variables["[RISK_STD]"] = "—"
    bar = severity_bar_chart([
        (CHART_LABELS[key], std[key], level_by_cuts(std[key], THREE_LEVEL_CUTS)) for key in CHART_LABELS
    ])
    radar = profile_radar_chart(
        [label for _, label in HILL.values()],
        [scores.hill_pct[family] for family in HILL],
        [previous.hill_pct[family] for family in HILL] if previous else None,
    )
    return DocumentPlan(
        template="ocd/summary_report.docx",
        output="PSY_OCD_Summary",
        families=("Kper", "Kocd", "Kprofile", "Ktrend", "Cpersum", "Cocdsum", "Crisksum", "Kproto",
                  "Krefer", "Ksteps", "Kfper", "Kfocd", "Kfrisk", "Kfparent"),
        keep=keep,
        variables=variables,
        media={"n_ocd_bar.png": render_png(bar), "n_ocd_radar.png": render_png(radar)},
    )


def _protocols(scores: OcdScores) -> DocumentPlan:
    # Supplementary sections carry the protocol's suffix: 3 inside protocol A, 4 inside B.
    suffix = 3 if scores.protocol == 1 else 4
    keep = {f"Ocdprotocol{scores.protocol}"}
    if scores.risk >= 2:
        keep.add(f"Referral{suffix}")
    keep.update(f"{family}{suffix}" for p, (_, family) in PATTERNS.items()
                if scores.patterns[p] >= PATTERN_MIN)  # «نیازمند توجه»
    return DocumentPlan(
        template="ocd/protocols.docx",
        output="PSY_OCD_Protocols",
        families=("Ocdprotocol", "Referral", *(family for _, family in PATTERNS.values())),
        keep=keep,
    )


def _parent_report(context: PsyReportContext, scores: OcdScores) -> DocumentPlan:
    lv = scores.level
    return DocumentPlan(
        template="ocd/parent_report.docx",
        output="PSY_OCD_Parent",
        families=("Pper", "Pocd", "Pprofile", "Prefer"),
        keep={f"Pper{lv['PER']}", f"Pocd{lv['OCD']}", f"Pprofile{scores.profile}", f"Prefer{scores.risk}"},
        fields={
            "نام فرزند:": context.student.name or "—",
            "پایه و رشته:": context.student.grade or "—",
            "تاریخ آزمون:": jalali_date(context.current.date),
            "نام مشاور مدرسه:": context.student.consultant or "—",
        },
    )


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(dict(context.current.raw), context.current.answers or {})
    return [
        _student_report(context, scores),
        _summary_report(context, scores),
        _protocols(scores),
        _parent_report(context, scores),
    ]
