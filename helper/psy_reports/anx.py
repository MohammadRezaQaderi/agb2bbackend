"""PSY_ANX (اضطراب) scoring and report plans.

Rules follow tag_subscale_mapping_final.xlsx (sheets «نگاشت تگ‌ها», «محاسبه‌گر
اضطراب», «تگ‌های قاعده‌ای»). Cut points marked «پیشنهادی» there are provisional.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from helper.psy_reports.charts import profile_radar_chart, render_png, severity_bar_chart
from helper.psy_reports.context import (
    PsyAttempt,
    PsyReportContext,
    level_by_cuts,
    percent_of_range,
    subscale_ranges,
)
from helper.psy_reports.formatting import fa, fa_delta, fa_int, jalali_date
from helper.psy_reports.plan import DocumentPlan

PACKAGE = "PSY_ANX"

# key: (subscale, short chart label, weight in the overall index)
PARTS = {
    "WOR": ("pen.worry", "نگرانی", 0.25),
    "EXAM": ("exam.anx", "اضطراب امتحان", 0.20),
    "AVOID": ("avoid.beh", "اجتناب", 0.20),
    "ACAD": ("study.anx", "اثر تحصیلی", 0.20),
    "RISK": ("risk.anx", "ریسک", 0.15),
}
PART_CUTS = (40, 70)          # three levels: <40 · 40–69 · ≥70
INDEX_CUTS = (25, 50, 75)     # four levels: <25 · 25–49 · 50–74 · ≥75
PROFILE_PARTS = ("WOR", "EXAM", "AVOID")  # Anxprofile1–3, ties resolved in this order
PROFILE_NAMES = {1: "نگرانی مزمن", 2: "اضطراب امتحان", 3: "اجتناب تحصیلی"}
INDEX_LEVEL_NAMES = {1: "طبیعی", 2: "خفیف", 3: "متوسط", 4: "شدید"}
TREND_THRESHOLD = 5
SECONDARY_MIN = 40


@dataclass(frozen=True)
class AnxScores:
    raw: dict[str, float]
    std: dict[str, float]
    level: dict[str, int]
    index: float
    index_level: int
    profile: int
    secondary: tuple[int, ...]

    @property
    def risk(self) -> int:
        return self.level["RISK"]

    @property
    def protocol(self) -> int:
        """1 = protocol A (Riskadvice ≤ 2 and Anxsum ≤ 3), otherwise 2 = protocol B."""
        return 1 if self.risk <= 2 and self.index_level <= 3 else 2


def score(raw_scores: dict[str, float]) -> AnxScores:
    ranges = subscale_ranges(PACKAGE)
    raw, std, level = {}, {}, {}
    for key, (subscale, _, _) in PARTS.items():
        if subscale not in raw_scores:
            raise ValueError(f"PSY_ANX labels are missing subscale {subscale}")
        raw[key] = float(raw_scores[subscale])
        std[key] = percent_of_range(raw[key], *ranges[subscale])
        level[key] = level_by_cuts(std[key], PART_CUTS)
    index = sum(std[key] * weight for key, (_, _, weight) in PARTS.items())
    index_level = level_by_cuts(index, INDEX_CUTS)
    if level["RISK"] == 3 and index_level < 3:  # safety rule: severe risk is never averaged away
        index_level = 3
    ranked = sorted(range(len(PROFILE_PARTS)), key=lambda i: (-std[PROFILE_PARTS[i]], i))
    profile = ranked[0] + 1
    secondary = tuple(
        sorted(i + 1 for i in ranked[1:] if std[PROFILE_PARTS[i]] >= SECONDARY_MIN)
    )
    return AnxScores(raw, std, level, index, index_level, profile, secondary)


def _trend(current: AnxScores, previous: AnxScores | None) -> int:
    if previous is None:
        return 4
    delta = current.index - previous.index
    if abs(delta) < TREND_THRESHOLD:
        return 2
    return 1 if delta < 0 else 3


PRIORITY_TEXT = {
    "WOR": "مدیریت نگرانی مزمن با «زمان نگرانی» و «درخت تصمیم نگرانی»",
    "EXAM": "کاهش اضطراب امتحان با امتحان‌های تمرینی تدریجی و برنامهٔ روز امتحان",
    "AVOID": "کاهش اجتناب تحصیلی با «نردبان روبه‌رو شدن» و «قانون پنج دقیقه»",
    "ACAD": "کاهش اثر اضطراب بر درس و مدرسه و هماهنگی با معلمان",
}


def _priorities(scores: AnxScores) -> list[str]:
    items = []
    if scores.risk == 3:
        items.append("ایمنی دانش‌آموز: اقدامات ایمنی، اطلاع به والدین و ارجاع فوری")
    elif scores.risk == 2:
        items.append("بررسی دقیق‌تر ریسک و گفت‌وگو با خانواده دربارهٔ ارزیابی تخصصی")
    flagged = sorted(
        (key for key in PRIORITY_TEXT if scores.level[key] >= 2),
        key=lambda key: -scores.std[key],
    )
    items.extend(PRIORITY_TEXT[key] for key in flagged)
    items.append("پایش دوره‌ای و تقویت مهارت‌های آرام‌سازی")
    items = list(dict.fromkeys(items))[:3]
    return items + ["—"] * (3 - len(items))


def _portrait(scores: AnxScores) -> str:
    parts = [
        f"شاخص کلی اضطراب {fa_int(scores.index)} از ۱۰۰ و در سطح «{INDEX_LEVEL_NAMES[scores.index_level]}» است.",
        f"الگوی غالب «{PROFILE_NAMES[scores.profile]}» است",
    ]
    if scores.secondary:
        names = " و ".join(f"«{PROFILE_NAMES[i]}»" for i in scores.secondary)
        parts[-1] += f" و {names} نیز به‌عنوان الگوی همراه دیده می‌شود."
    else:
        parts[-1] += "."
    top = max(("WOR", "EXAM", "AVOID", "ACAD"), key=lambda key: scores.std[key])
    parts.append(f"بالاترین نمرهٔ استاندارد در بخش «{PARTS[top][1]}» ({fa_int(scores.std[top])}) است.")
    if scores.risk == 3:
        parts.append("غربالگری ریسک در سطح ارجاع فوری است و اقدامات ایمنی بر همه مقدم است.")
    elif scores.risk == 2:
        parts.append("غربالگری ریسک نیازمند بررسی بیشتر است.")
    return " ".join(parts)


def _student_report(context: PsyReportContext, scores: AnxScores) -> DocumentPlan:
    keep = {
        f"Anxsum{scores.index_level}", f"Anxadvice{scores.index_level}",
        f"Worrysum{scores.level['WOR']}", f"Worryadvice{scores.level['WOR']}",
        f"Examsum{scores.level['EXAM']}", f"Examadvice{scores.level['EXAM']}",
        f"Avoidsum{scores.level['AVOID']}", f"Avoidadvice{scores.level['AVOID']}",
        f"Studysum{scores.level['ACAD']}", f"Studyadvice{scores.level['ACAD']}",
        f"Riskadvice{scores.risk}",
        f"Anxprofile{scores.profile}",
        *(f"Secprofile{i}" for i in scores.secondary),
    }
    return DocumentPlan(
        template="anx/final_report.docx",
        output="PSY_ANX_Report",
        families=("Anxsum", "Anxadvice", "Worrysum", "Worryadvice", "Examsum", "Examadvice",
                  "Avoidsum", "Avoidadvice", "Studysum", "Studyadvice", "Riskadvice",
                  "Anxprofile", "Secprofile"),
        keep=keep,
        fields={
            "نام و نام خانوادگی:": context.student.name or "—",
            "پایه و رشته:": context.student.grade or "—",
            "تاریخ:": jalali_date(context.current.date),
        },
    )


def _summary_report(context: PsyReportContext, scores: AnxScores) -> DocumentPlan:
    previous = score(dict(context.previous.raw)) if context.previous else None
    keep = {
        f"Kanx{scores.index_level}", f"Canxsum{scores.index_level}",
        f"Kprofile{scores.profile}",
        f"Kacad{scores.level['ACAD']}", f"Cacadsum{scores.level['ACAD']}",
        f"Ktrend{_trend(scores, previous)}",
        f"Cworsum{scores.level['WOR']}", f"Cexamsum{scores.level['EXAM']}",
        f"Cavoidsum{scores.level['AVOID']}", f"Crisksum{scores.risk}",
        f"Kproto{scores.protocol}", f"Ksteps{scores.protocol}", f"Krefer{scores.risk}",
    }
    for family, key in (("Kfwor", "WOR"), ("Kfexam", "EXAM"), ("Kfavoid", "AVOID"), ("Kfrisk", "RISK")):
        if scores.level[key] >= 3:
            keep.add(f"{family}1")

    variables = {
        "[STUDENT_NAME]": context.student.name or "—",
        "[GRADE]": context.student.grade or "—",
        "[TEST_DATE]": jalali_date(context.current.date),
        "[ATTEMPT_NO]": fa(context.attempt_number),
        "[ATTEMPT_TOTAL]": fa(context.attempt_number),
        "[ANX_IDX]": fa_int(scores.index),
        "[ANX_DELTA]": fa_delta(scores.index - previous.index if previous else None),
        "[PORTRAIT]": _portrait(scores),
    }
    for key in PARTS:
        variables[f"[{key}_RAW]"] = fa_int(scores.raw[key])
        variables[f"[{key}_STD]"] = fa_int(scores.std[key])
        variables[f"[{key}_DELTA]"] = fa_delta(scores.std[key] - previous.std[key] if previous else None)
    for number, text in enumerate(_priorities(scores), start=1):
        variables[f"[PRIORITY_{number}]"] = text

    recent: list[PsyAttempt] = [*context.history, context.current][-3:]
    for slot in range(1, 4):
        attempt = recent[slot - 1] if slot <= len(recent) else None
        attempt_scores = score(dict(attempt.raw)) if attempt else None
        variables[f"[T{slot}_DATE]"] = jalali_date(attempt.date) if attempt else "—"
        variables[f"[T{slot}_ANX_IDX]"] = fa_int(attempt_scores.index) if attempt_scores else "—"
        for key in PARTS:
            variables[f"[T{slot}_{key}]"] = fa_int(attempt_scores.std[key]) if attempt_scores else "—"

    test_date = context.current.date
    variables["[NEXT_SESSION]"] = jalali_date(test_date + timedelta(days=7)) if test_date else "—"
    retest_weeks = 6 if scores.protocol == 1 else 4
    variables["[RETEST_DATE]"] = jalali_date(test_date + timedelta(weeks=retest_weeks)) if test_date else "—"

    bar = severity_bar_chart([
        (PARTS[key][1], scores.std[key], scores.level[key])
        for key in ("WOR", "EXAM", "AVOID", "ACAD", "RISK")
    ])
    radar_keys = ("WOR", "EXAM", "AVOID", "ACAD")
    radar = profile_radar_chart(
        [PARTS[key][1] for key in radar_keys],
        [scores.std[key] for key in radar_keys],
        [previous.std[key] for key in radar_keys] if previous else None,
    )
    return DocumentPlan(
        template="anx/summary_report.docx",
        output="PSY_ANX_Summary",
        families=("Kanx", "Kprofile", "Kacad", "Ktrend", "Canxsum", "Cworsum", "Cexamsum",
                  "Cavoidsum", "Cacadsum", "Crisksum", "Kproto", "Krefer", "Ksteps",
                  "Kfwor", "Kfexam", "Kfavoid", "Kfrisk"),
        keep=keep,
        variables=variables,
        media={"n_anx_bar.png": render_png(bar), "n_anx_radar.png": render_png(radar)},
    )


def _protocols(scores: AnxScores) -> DocumentPlan:
    # Supplementary sections carry the protocol's suffix: 3 inside protocol A, 4 inside B.
    suffix = 3 if scores.protocol == 1 else 4
    keep = {f"Anxprotocol{scores.protocol}"}
    for family, key in (("Riskscale", "RISK"), ("Stableworry", "WOR"),
                        ("Examanx", "EXAM"), ("Studyavoid", "AVOID")):
        if scores.level[key] >= 2:  # «نیازمند توجه» or higher
            keep.add(f"{family}{suffix}")
    # Bodyanx and Anxperfect have no subscale in the PSY_ANX quiz, so they stay hidden.
    return DocumentPlan(
        template="anx/protocols.docx",
        output="PSY_ANX_Protocols",
        families=("Anxprotocol", "Riskscale", "Stableworry", "Examanx", "Studyavoid",
                  "Bodyanx", "Anxperfect"),
        keep=keep,
    )


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(dict(context.current.raw))
    return [
        _student_report(context, scores),
        _summary_report(context, scores),
        _protocols(scores),
    ]
