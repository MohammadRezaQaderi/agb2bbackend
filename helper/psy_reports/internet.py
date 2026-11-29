"""PSY_INTERNET (بازی و اینترنت) scoring and report plans.

Rules follow tag_subscale_mapping_final.xlsx («نگاشت تگ‌ها», «محاسبه‌گر
اینترنت», «تگ‌های قاعده‌ای»). Cut points marked «پیشنهادی» are provisional;
the SDQ cut points are the published self-report bands.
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

PACKAGE = "PSY_INTERNET"

GAME = "internetgameaddict.inter"
INTERNET_SCALES = ("onlinesocial.inter", "moodstablizer.inter", "mind.inter",
                   "internetOCD.inter", "negetive.inter")
SLEEP = "sleepPSQ.inter"
ENGAGEMENT_SCALES = ("emocollab.internet", "cogcollab.internet", "behcollab.internet")
SDQ_SCALES = ("adhd.inter", "emotionsign.inter", "odd.inter", "peersproblem.inter")

FOUR_LEVEL_CUTS = (25, 50, 75)  # Internetsum
THREE_LEVEL_CUTS = (40, 70)     # Gamesum, Sleepsum, Impactadvice
SDQ_MAX = 40                    # total difficulties 0–40

# Netprofile 1–5 pattern scores (percent); 6 = wider difficulties (SDQ rule).
PROFILE_NAMES = {
    1: "مدیریت زمان",
    2: "استفادهٔ شبانه و خواب",
    3: "بازی در اولویت",
    4: "پناه بردن هیجانی به فضای آنلاین",
    5: "فاصله گرفتن از یادگیری",
    6: "دشواری‌های گسترده‌تر",
}
PROFILE_SHORT = {1: "مدیریت زمان", 2: "شبانه و خواب", 3: "بازی", 4: "پناه آنلاین", 5: "فاصله از یادگیری"}
PATTERN_MIN = 40

CHART_LABELS = {"NET": "اینترنت", "GAME": "بازی", "SLEEP": "خواب", "ENG": "درگیری تحصیلی", "SDQ": "SDQ"}
IMPACT_NAMES = {1: "محدود", 2: "در معرض افزایش", 3: "قابل توجه"}


@dataclass(frozen=True)
class InternetScores:
    raw: dict[str, float]
    std: dict[str, float]      # 0–100, higher = more concern (engagement reversed)
    level: dict[str, int]
    engagement_pct: float      # 0–100, higher = more engaged
    patterns: dict[int, float]
    profile: int
    secondary: tuple[int, ...]

    @property
    def refer(self) -> int:
        return self.level["REFER"]

    @property
    def protocol(self) -> int:
        """1 = protocol A (Referadvice ≤ 2 and Impactadvice ≤ 3), otherwise 2 = protocol B."""
        return 1 if self.refer <= 2 and self.level["IMPACT"] <= 3 else 2


def _pct(labels, scale) -> float:
    return percent_of_range(float(labels[scale]), *subscale_ranges(PACKAGE)[scale])


def _sum_pct(labels, scales) -> tuple[float, float]:
    ranges = subscale_ranges(PACKAGE)
    raw = sum(float(labels[s]) for s in scales)
    return raw, percent_of_range(raw, sum(ranges[s][0] for s in scales), sum(ranges[s][1] for s in scales))


def score(labels: dict[str, float]) -> InternetScores:
    required = (GAME, *INTERNET_SCALES, SLEEP, *ENGAGEMENT_SCALES, *SDQ_SCALES)
    missing = [scale for scale in required if scale not in labels]
    if missing:
        raise ValueError(f"PSY_INTERNET labels are missing subscales {missing}")

    net_raw, net_pct = _sum_pct(labels, INTERNET_SCALES)
    eng_raw, eng_pct = _sum_pct(labels, ENGAGEMENT_SCALES)
    sdq_total = sum(float(labels[s]) for s in SDQ_SCALES)
    raw = {
        "NET": net_raw,
        "GAME": float(labels[GAME]),
        "SLEEP": float(labels[SLEEP]),
        "ENG": eng_raw,
        "SDQ": sdq_total,
    }
    std = {
        "NET": net_pct,
        "GAME": _pct(labels, GAME),
        "SLEEP": _pct(labels, SLEEP),
        "ENG": 100 - eng_pct,
        "SDQ": sdq_total / SDQ_MAX * 100,
    }
    std["IMPACT"] = (0.25 * std["NET"] + 0.20 * std["GAME"] + 0.20 * std["SLEEP"]
                     + 0.25 * std["ENG"] + 0.10 * std["SDQ"])
    level = {
        "NET": level_by_cuts(std["NET"], FOUR_LEVEL_CUTS),
        "GAME": level_by_cuts(std["GAME"], THREE_LEVEL_CUTS),
        "SLEEP": level_by_cuts(std["SLEEP"], THREE_LEVEL_CUTS),
        "ENG": 1 if eng_pct >= 60 else 2 if eng_pct >= 40 else 3,
        "SDQ": 1 if sdq_total <= 15 else 2 if sdq_total <= 19 else 3,
        "IMPACT": level_by_cuts(std["IMPACT"], THREE_LEVEL_CUTS),
    }
    if level["SDQ"] == 3 or (level["IMPACT"] == 3 and level["GAME"] == 3):
        level["REFER"] = 3
    elif level["IMPACT"] == 3 or level["SDQ"] == 2 or level["GAME"] == 3:
        level["REFER"] = 2
    else:
        level["REFER"] = 1

    patterns = {
        1: sum(_pct(labels, s) for s in ("mind.inter", "internetOCD.inter", "negetive.inter")) / 3,
        2: std["SLEEP"],
        3: std["GAME"],
        4: sum(_pct(labels, s) for s in ("moodstablizer.inter", "onlinesocial.inter")) / 2,
        5: 100 - eng_pct,
    }
    ranked = sorted(patterns, key=lambda p: (-patterns[p], p))
    flagged = [p for p in ranked if patterns[p] >= PATTERN_MIN]
    profile = 6 if level["SDQ"] >= 2 and len(flagged) >= 3 else ranked[0]
    # Secprofile: up to two other patterns at ≥ 40, by score.
    secondary = tuple(sorted([p for p in flagged if p != profile][:2]))
    return InternetScores(raw, std, level, eng_pct, patterns, profile, secondary)


PRIORITY_TEXT = {
    "GAME": "مدیریت بازی با قرارداد زمان بازی و جایگزین‌های سالم",
    "NET": "کاهش استفادهٔ بی‌هدف از اینترنت با برنامهٔ روزانهٔ مشخص",
    "SLEEP": "بهبود خواب با «خاموشی دیجیتال» یک ساعت پیش از خواب",
    "ENG": "بازگرداندن درگیری تحصیلی با اهداف کوچک درسی و پیگیری هفتگی",
    "SDQ": "بررسی دقیق‌تر دشواری‌های هیجانی و رفتاری همراه",
}


def _priorities(scores: InternetScores) -> list[str]:
    items = []
    if scores.refer == 3:
        items.append("ارجاع برای ارزیابی تخصصی و هماهنگی فوری با خانواده")
    elif scores.refer == 2:
        items.append("گفت‌وگو با خانواده دربارهٔ بررسی بیشتر")
    flagged = sorted(
        (key for key in PRIORITY_TEXT if scores.level[key] >= 2),
        key=lambda key: -scores.std[key],
    )
    items.extend(PRIORITY_TEXT[key] for key in flagged)
    items.append("پایش دوره‌ای و تقویت مدیریت زمان در استفادهٔ دیجیتال")
    return items


def _portrait(scores: InternetScores) -> str:
    parts = [
        f"شاخص اثر تحصیلی {fa_int(scores.std['IMPACT'])} از ۱۰۰ و در سطح «{IMPACT_NAMES[scores.level['IMPACT']]}» است.",
        f"الگوی غالب استفاده «{PROFILE_NAMES[scores.profile]}» است",
    ]
    if scores.secondary:
        names = " و ".join(f"«{PROFILE_NAMES[p]}»" for p in scores.secondary)
        parts[-1] += f" و {names} نیز دیده می‌شود."
    else:
        parts[-1] += "."
    top = max(("NET", "GAME", "SLEEP", "ENG"), key=lambda key: scores.std[key])
    parts.append(f"بیشترین نگرانی در بخش «{CHART_LABELS[top]}» ({fa_int(scores.std[top])}) است.")
    if scores.refer == 3:
        parts.append("بر اساس ترکیب نتایج، ارزیابی تخصصی ضروری است.")
    elif scores.refer == 2:
        parts.append("بررسی بیشتر و گفت‌وگو با خانواده توصیه می‌شود.")
    return " ".join(parts)


def _student_report(context: PsyReportContext, scores: InternetScores) -> DocumentPlan:
    lv = scores.level
    return DocumentPlan(
        template="internet/final_report.docx",
        output="PSY_INTERNET_Report",
        families=("Internetsum", "Gamesum", "Sleepsum", "Engagesum", "Sdqsum", "Referadvice",
                  "Netprofile", "Secprofile", "Impactadvice", "Internetadvice", "Gameadvice",
                  "Sleepadvice", "Engageadvice", "Sdqadvice"),
        keep={
            f"Internetsum{lv['NET']}", f"Internetadvice{lv['NET']}",
            f"Gamesum{lv['GAME']}", f"Gameadvice{lv['GAME']}",
            f"Sleepsum{lv['SLEEP']}", f"Sleepadvice{lv['SLEEP']}",
            f"Engagesum{lv['ENG']}", f"Engageadvice{lv['ENG']}",
            f"Sdqsum{lv['SDQ']}", f"Sdqadvice{lv['SDQ']}",
            f"Impactadvice{lv['IMPACT']}", f"Referadvice{lv['REFER']}",
            f"Netprofile{scores.profile}",
            *(f"Secprofile{p}" for p in scores.secondary),
        },
        fields=student_fields(context),
    )


def _summary_report(context: PsyReportContext, scores: InternetScores) -> DocumentPlan:
    previous = score(dict(context.previous.raw)) if context.previous else None
    lv = scores.level
    keep = {
        f"Kimpact{lv['IMPACT']}", f"Cimpactsum{lv['IMPACT']}",
        f"Kprofile{scores.profile}",
        f"Ksleep{lv['SLEEP']}", f"Csleepsum{lv['SLEEP']}",
        f"Ktrend{trend(scores.std['IMPACT'], previous.std['IMPACT'] if previous else None)}",
        f"Cnetsum{lv['NET']}", f"Cgamesum{lv['GAME']}", f"Cengsum{lv['ENG']}", f"Csdqsum{lv['SDQ']}",
        f"Kproto{scores.protocol}", f"Ksteps{scores.protocol}", f"Krefer{scores.refer}",
    }
    for family, key in (("Kfgame", "GAME"), ("Kfsleep", "SLEEP"), ("Kfeng", "ENG"),
                        ("Kfsdq", "SDQ"), ("Kfrefer", "REFER")):
        if lv[key] >= 3:
            keep.add(f"{family}1")

    keys = {**CHART_LABELS, "IMPACT": "اثر تحصیلی"}
    raw_text = {**{key: fa_int(value) for key, value in scores.raw.items()}, "IMPACT": "—"}
    variables = {
        **header_variables(context),
        "[PORTRAIT]": _portrait(scores),
        **score_variables(keys, raw_text, scores.std, previous.std if previous else None),
        **priority_variables(_priorities(scores)),
        **history_variables(context, {
            key: (lambda attempt, key=key: score(dict(attempt.raw)).std[key]) for key in keys
        }),
        **schedule_variables(context, scores.protocol),
    }
    bar = severity_bar_chart([
        (CHART_LABELS[key], scores.std[key], level_by_cuts(scores.std[key], THREE_LEVEL_CUTS))
        for key in ("NET", "GAME", "SLEEP", "ENG", "SDQ")
    ])
    radar = profile_radar_chart(
        list(PROFILE_SHORT.values()),
        [scores.patterns[p] for p in PROFILE_SHORT],
        [previous.patterns[p] for p in PROFILE_SHORT] if previous else None,
    )
    return DocumentPlan(
        template="internet/summary_report.docx",
        output="PSY_INTERNET_Summary",
        families=("Kimpact", "Kprofile", "Ksleep", "Ktrend", "Cnetsum", "Cgamesum", "Csleepsum",
                  "Cengsum", "Csdqsum", "Cimpactsum", "Kproto", "Krefer", "Ksteps",
                  "Kfgame", "Kfsleep", "Kfeng", "Kfsdq", "Kfrefer"),
        keep=keep,
        variables=variables,
        media={"n_net_bar.png": render_png(bar), "n_net_radar.png": render_png(radar)},
    )


def _protocols(scores: InternetScores) -> DocumentPlan:
    # Supplementary sections carry the protocol's suffix: 3 inside protocol A, 4 inside B.
    suffix = 3 if scores.protocol == 1 else 4
    lv = scores.level
    keep = {f"Internetprotocol{scores.protocol}"}
    triggers = {  # «نیازمند توجه» or higher
        "Referral": lv["REFER"] >= 2,
        "Engage": lv["ENG"] >= 2,
        "IGDS": lv["GAME"] >= 2,
        "PIQU": lv["NET"] >= 2,
        "Sleep": lv["SLEEP"] >= 2,
        "Sdq": lv["SDQ"] >= 2,
    }
    keep.update(f"{family}{suffix}" for family, shown in triggers.items() if shown)
    return DocumentPlan(
        template="internet/protocols.docx",
        output="PSY_INTERNET_Protocols",
        families=("Internetprotocol", "Referral", "Engage", "IGDS", "PIQU", "Sleep", "Sdq"),
        keep=keep,
    )


def _family_guide(context: PsyReportContext, scores: InternetScores) -> DocumentPlan:
    return DocumentPlan(
        template="internet/family_guide.docx",
        output="PSY_INTERNET_Family",
        families=("Familyprofile", "Familyrefer"),
        keep={f"Familyprofile{scores.profile}", f"Familyrefer{scores.refer}"},
        fields={
            "نام دانش‌آموز:": context.student.name or "—",
            "نام مشاور مدرسه:": context.student.consultant or "—",
        },
    )


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(dict(context.current.raw))
    return [
        _student_report(context, scores),
        _summary_report(context, scores),
        _protocols(scores),
        _family_guide(context, scores),
    ]
