"""PSY_PARENTS (رابطه با والدین) scoring and report plans.

Rules follow relationship-pack-scoring-map.xlsx. Everything the workbook marks
«پیشنهادی» (IPPA, CBQ and engagement cut points, patterns, protocol choice, trend
and focus rules) is provisional until a psychologist confirms it; the SDQ cut
points are the published self-report bands.

The workbook writes its bands in whole numbers (34–66, then ≥ 67), so a score is
banded by the same rounded number that the report prints.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from helper.psy_reports.charts import profile_radar_chart, render_png, severity_bar_chart
from helper.psy_reports.common import (
    TREND_THRESHOLD,
    header_variables,
    history_variables,
    priority_variables,
    schedule_variables,
    score_variables,
    student_fields,
    trend,
)
from helper.psy_reports.context import PsyReportContext, item_score, level_by_cuts, percent_of_range, subscale_ranges
from helper.psy_reports.formatting import fa_delta, fa_int
from helper.psy_reports.plan import DocumentPlan

PACKAGE = "PSY_PARENTS"

TRUST, COMM, ALIEN = "ippa.trust", "ippa.comm", "ippa.alien"
CONFLICT = "cbq.conflict"
ENGAGEMENT = {"Engbeh": "eng.beh", "Engemo": "eng.emo", "Engcog": "eng.cog"}
SDQ_SCALES = ("adhd.parents", "emotionsign.parents", "odd.parents", "peersproblem.parents")

STD_CUTS = (34, 67)       # IPPA, engagement and their subscales
CONFLICT_CUTS = (7, 13)   # raw CBQ, 0–20
SDQ_CUTS = (16, 20)       # raw total difficulties, 0–40
INDEX_CUTS = (40, 70)     # relationship and referral indices

# Patterns 4 and 5 are averages of single questions: question id -> its subscale.
PRESSURE_ITEMS = {9: TRUST, 31: CONFLICT, 37: CONFLICT, 40: CONFLICT}
LOW_SUPPORT_ITEMS = {18: ALIEN, 7: COMM, 19: COMM, 25: COMM, 44: CONFLICT}
SECURE_MIN = 60    # pattern 1 can only dominate from here
PATTERN_MIN = 50   # companion pattern, and the «فشار تحصیلی» protocol section

PROFILE_NAMES = {
    1: "رابطهٔ حمایتگر و امن",
    2: "رابطهٔ تعارض‌محور",
    3: "فاصلهٔ عاطفی و قطع ارتباط",
    4: "کنترل و فشار تحصیلی والدین",
    5: "حمایت و نظارت ناکافی",
}
RADAR_LABELS = {1: "رابطهٔ امن", 2: "تعارض‌محور", 3: "فاصلهٔ عاطفی", 4: "کنترل و فشار", 5: "حمایت ناکافی"}
CHART_LABELS = {"IPPA": "دلبستگی به والدین", "CBQ": "رفتار تعارضی", "ENG": "تعهد تحصیلی", "SDQ": "SDQ"}
INDEX_NAMES = {1: "حمایتگر", 2: "در معرض آسیب", 3: "آسیب‌دیده"}


# The supplied student report says the counselor already knows the result or will soon be in touch.
# Nothing notifies anyone, so the student is told that and asked to share the result.
TRUTHFUL_WORDING = {
    "مشاور مدرسه به‌زودی با تو گفت‌وگو می‌کند و در صورت نیاز، با همراهی خانواده‌ات، مراجعه به یک متخصص را پیشنهاد می‌دهد.":
        "این کارنامه به‌طور خودکار به مشاور مدرسه خبر نمی‌دهد؛ بهتر است خودت نتیجهٔ این بخش را با او در میان "
        "بگذاری. مشاور در صورت نیاز، با همراهی خانواده‌ات، مراجعه به یک متخصص را پیشنهاد می‌دهد.",
    "مشاور مدرسه از نتیجهٔ این بخش مطلع است و برای کمک به تو اقدام می‌کند و در صورت نیاز با خانواده‌ات هم برای مراجعه به متخصص هماهنگ می‌کند.":
        "این کارنامه به‌طور خودکار به مشاور مدرسه خبر نمی‌دهد. لطفاً خودت هرچه زودتر نتیجهٔ این بخش را با مشاور "
        "مدرسه یا یک بزرگسال مورد اعتماد در میان بگذار. مشاور می‌تواند به تو کمک کند و در صورت نیاز با خانواده‌ات "
        "هم برای مراجعه به متخصص هماهنگ کند.",
}


@dataclass(frozen=True)
class ParentScores:
    raw: dict[str, float]
    std: dict[str, float]    # 0–100 as printed: higher = more concern for all four tools
    level: dict[str, int]    # 1 = best … 3 = most concerning
    index: float             # relationship quality, higher = better
    referral: float          # need for referral, higher = more risk

    @property
    def refer(self) -> int:
        return self.level["REFER"]

    @property
    def protocol(self) -> int:
        """2 = protocol B: damaged relationship, referral ≥ 40, or low engagement with high conflict."""
        lv = self.level
        return 2 if lv["INDEX"] == 3 or lv["REFER"] >= 2 or (lv["ENG"] == 3 and lv["CBQ"] == 3) else 1


@dataclass(frozen=True)
class Patterns:
    score: dict[int, float]  # 0–100 per pattern
    dominant: int
    companion: int | None


def _pct(labels: Mapping[str, float], scale: str) -> float:
    return percent_of_range(float(labels[scale]), *subscale_ranges(PACKAGE)[scale])


def _good_level(percent: float) -> int:
    """1 high · 2 middle · 3 low, for scores where higher is better."""
    return 4 - level_by_cuts(round(percent), STD_CUTS)


def score(labels: Mapping[str, float]) -> ParentScores:
    required = (TRUST, COMM, ALIEN, CONFLICT, *ENGAGEMENT.values(), *SDQ_SCALES)
    missing = [scale for scale in required if scale not in labels]
    if missing:
        raise ValueError(f"{PACKAGE} labels are missing subscales {missing}")

    ranges = subscale_ranges(PACKAGE)
    raw = {
        # Alienation counts reversed in the attachment total (6–30 becomes 30–6).
        "IPPA": float(labels[TRUST]) + float(labels[COMM]) + sum(ranges[ALIEN]) - float(labels[ALIEN]),
        "CBQ": float(labels[CONFLICT]),
        "ENG": sum(float(labels[s]) for s in ENGAGEMENT.values()),
        "SDQ": sum(float(labels[s]) for s in SDQ_SCALES),
    }

    def total_pct(key: str, scales: tuple[str, ...]) -> float:
        return percent_of_range(raw[key], sum(ranges[s][0] for s in scales), sum(ranges[s][1] for s in scales))

    attachment = total_pct("IPPA", (TRUST, COMM, ALIEN))
    engagement = total_pct("ENG", tuple(ENGAGEMENT.values()))
    conflict = _pct(labels, CONFLICT)
    difficulties = total_pct("SDQ", SDQ_SCALES)

    index = 0.4 * attachment + 0.3 * (100 - conflict) + 0.2 * engagement + 0.1 * (100 - difficulties)
    referral = 0.4 * difficulties + 0.25 * conflict + 0.2 * (100 - attachment) + 0.15 * (100 - engagement)
    level = {
        "IPPA": _good_level(attachment),
        "CBQ": level_by_cuts(raw["CBQ"], CONFLICT_CUTS),
        "ENG": _good_level(engagement),
        "SDQ": level_by_cuts(raw["SDQ"], SDQ_CUTS),
        "Ippatrust": _good_level(_pct(labels, TRUST)),
        "Ippacomm": _good_level(_pct(labels, COMM)),
        "Ippaalien": level_by_cuts(round(_pct(labels, ALIEN)), STD_CUTS),
        **{family: _good_level(_pct(labels, scale)) for family, scale in ENGAGEMENT.items()},
        "INDEX": 4 - level_by_cuts(round(index), INDEX_CUTS),
        "REFER": level_by_cuts(round(referral), INDEX_CUTS),
    }
    std = {"IPPA": 100 - attachment, "CBQ": conflict, "ENG": 100 - engagement, "SDQ": difficulties}
    return ParentScores(raw, std, level, index, referral)


def _item_concern(answers: Mapping[str, Any], items: Mapping[int, str]) -> float:
    """Average concern (0–100) of single questions; an unanswered one is left out."""
    values = []
    for question_id, scale in items.items():
        if answers.get(str(question_id)) is None:
            continue
        points = item_score(PACKAGE, answers, question_id, scale)
        # CBQ questions are scored 0/1, IPPA questions 1–5 (trust and communication: 5 = best).
        concern = points * 100 if scale == CONFLICT else (points - 1) / 4 * 100
        values.append(100 - concern if scale in (TRUST, COMM) else concern)
    if not values:
        raise ValueError(f"{PACKAGE} needs the answers of questions {sorted(items)}")
    return sum(values) / len(values)


def find_patterns(labels: Mapping[str, float], answers: Mapping[str, Any] | None) -> Patterns:
    answers = answers or {}
    trust, comm, alien, conflict = (_pct(labels, s) for s in (TRUST, COMM, ALIEN, CONFLICT))
    values = {
        1: (trust + comm + (100 - alien) + (100 - conflict)) / 4,
        2: conflict,
        3: (alien + (100 - comm)) / 2,
        4: _item_concern(answers, PRESSURE_ITEMS),
        5: _item_concern(answers, LOW_SUPPORT_ITEMS),
    }
    ranked = sorted(values, key=lambda p: (-values[p], p))  # a tie goes to the lower pattern number
    dominant = next(p for p in ranked if p != 1 or values[1] >= SECURE_MIN)
    second = ranked[1]
    companion = second if values[second] >= PATTERN_MIN and second != dominant else None
    return Patterns(values, dominant, companion)


PRIORITY_TEXT = {
    "IPPA": "تقویت احساس امنیت و یافتن یک فرد حمایتگر برای دانش‌آموز",
    "CBQ": "شناخت موقعیت‌های شروع‌کنندهٔ بحث و تمرین گفت‌وگوی بدون تنش",
    "ENG": "تعیین یک هدف درسی کوچک و هماهنگی با یک معلم برای حفظ مشارکت",
    "SDQ": "بررسی حال هیجانی و رفتاری پیش از برنامهٔ تحصیلی",
}


def _focus(scores: ParentScores) -> dict[str, bool]:
    """«تمرکزهای ویژه» conditions, shared by the summary and the protocol."""
    lv = scores.level
    return {
        "IPPA": lv["IPPA"] != 1 or lv["Ippatrust"] == 3 or lv["Ippaalien"] == 3,
        "CBQ": lv["CBQ"] >= 2,
        "ENG": lv["ENG"] != 1,
        "SDQ": lv["SDQ"] != 1,
    }


def _focus_markers(scores: ParentScores) -> set[str]:
    # Kfsafety1 needs a sign of violence recorded by the counselor. The system has no such
    # record, so the block is never shown; it must not be guessed from the answers.
    return {f"Kf{key.lower()}1" for key, shown in _focus(scores).items() if shown}


def _priorities(scores: ParentScores) -> list[str]:
    items = []
    if scores.refer == 3:
        items.append("ارجاع برای ارزیابی تخصصی و هماهنگی فوری با خانواده")
    elif scores.refer == 2:
        items.append("گفت‌وگو با خانواده دربارهٔ ارزیابی تخصصی")
    flagged = sorted((key for key, shown in _focus(scores).items() if shown), key=lambda key: -scores.std[key])
    items.extend(PRIORITY_TEXT[key] for key in flagged)
    items.append("پایش دوره‌ای و حفظ الگوهای ارتباطی مؤثر")
    return items


def _portrait(scores: ParentScores, patterns: Patterns) -> str:
    pattern = f"الگوی غالب «{PROFILE_NAMES[patterns.dominant]}» است"
    if patterns.companion:
        pattern += f" و الگوی «{PROFILE_NAMES[patterns.companion]}» نیز دیده می‌شود"
    parts = [
        f"شاخص کیفیت رابطه با والدین {fa_int(scores.index)} از ۱۰۰ و در سطح «{INDEX_NAMES[scores.level['INDEX']]}» است.",
        pattern + ".",
    ]
    if any(_focus(scores).values()):
        top = max(CHART_LABELS, key=lambda key: scores.std[key])
        parts.append(f"بیشترین نگرانی در بخش «{CHART_LABELS[top]}» ({fa_int(scores.std[top])}) است.")
    if scores.refer == 3:
        parts.append("بر اساس ترکیب نتایج، ارزیابی تخصصی ضروری است.")
    elif scores.refer == 2:
        parts.append("بررسی بیشتر و گفت‌وگو با خانواده توصیه می‌شود.")
    return " ".join(parts)


def _student_report(context: PsyReportContext, scores: ParentScores, patterns: Patterns) -> DocumentPlan:
    lv = scores.level
    subscales = ("Ippatrust", "Ippacomm", "Ippaalien", *ENGAGEMENT)
    keep = {f"{family}{lv[family]}" for family in subscales}
    for key in CHART_LABELS:
        keep |= {f"{key.capitalize()}sum{lv[key]}", f"{key.capitalize()}advice{lv[key]}"}
    keep |= {f"Referadvice{scores.refer}", f"Relprofile{patterns.dominant}"}
    if patterns.companion:
        keep.add(f"Secprofile{patterns.companion}")
    return DocumentPlan(
        template="parents/final_report.docx",
        output="PSY_PARENTS_Report",
        families=("Ippasum", "Cbqsum", "Engsum", "Sdqsum", "Ippaadvice", "Cbqadvice", "Engadvice", "Sdqadvice",
                  "Referadvice", "Relprofile", "Secprofile", *subscales),
        keep=keep,
        wording=TRUTHFUL_WORDING,
        fields=student_fields(context),
    )


def _summary_report(context: PsyReportContext, scores: ParentScores, patterns: Patterns) -> DocumentPlan:
    before = context.previous
    previous = score(before.raw) if before else None
    previous_patterns = find_patterns(before.raw, before.answers).score if before and before.answers else None
    lv = scores.level
    # Ktrend follows the relationship index, where higher is better; trend() expects higher = worse.
    direction = trend(100 - scores.index, 100 - previous.index if previous else None)
    variables = {
        **header_variables(context),
        "[PORTRAIT]": _portrait(scores, patterns),
        **score_variables(CHART_LABELS, scores.raw, scores.std, None),
        **priority_variables(_priorities(scores)),
        **history_variables(context, {
            key: (lambda attempt, key=key: score(attempt.raw).std[key]) for key in CHART_LABELS
        }),
        **schedule_variables(context, scores.protocol),
    }
    if previous:
        for key in CHART_LABELS:
            delta = scores.std[key] - previous.std[key]
            # This package's workbook prints ■ for any change below 5 points.
            variables[f"[{key}_DELTA]"] = fa_delta(delta if abs(delta) >= TREND_THRESHOLD else 0)
    bar = severity_bar_chart([(CHART_LABELS[key], scores.std[key], lv[key]) for key in CHART_LABELS], STD_CUTS)
    radar = profile_radar_chart(
        list(RADAR_LABELS.values()),
        [patterns.score[p] for p in RADAR_LABELS],
        [previous_patterns[p] for p in RADAR_LABELS] if previous_patterns else None,
    )
    return DocumentPlan(
        template="parents/summary_report.docx",
        output="PSY_PARENTS_Summary",
        families=("Kindex", "Kcbq", "Kprofile", "Ktrend", "Cippasum", "Ccbqsum", "Cengsum", "Csdqsum",
                  "Kproto", "Krefer", "Ksteps", "Kfippa", "Kfcbq", "Kfeng", "Kfsdq", "Kfsafety"),
        keep={
            f"Kindex{lv['INDEX']}", f"Kcbq{lv['CBQ']}", f"Kprofile{patterns.dominant}", f"Ktrend{direction}",
            *(f"C{key.lower()}sum{lv[key]}" for key in CHART_LABELS),
            f"Kproto{scores.protocol}", f"Ksteps{scores.protocol}", f"Krefer{scores.refer}",
            *_focus_markers(scores),
        },
        variables=variables,
        media={"n_mot_bar.png": render_png(bar), "n_mot_radar.png": render_png(radar)},
    )


def _protocols(scores: ParentScores, patterns: Patterns) -> DocumentPlan:
    keep = {f"Kproto{scores.protocol}", *_focus_markers(scores)}
    if scores.refer >= 2:  # the protocol has no block for «حمایت مدرسه کافی»
        keep.add(f"Krefer{scores.refer}")
    if patterns.score[4] >= PATTERN_MIN:
        keep.add("Kfpress1")
    return DocumentPlan(
        template="parents/protocols.docx",
        output="PSY_PARENTS_Protocols",
        families=("Kproto", "Krefer", "Kfippa", "Kfcbq", "Kfpress", "Kfeng", "Kfsdq", "Kfsafety"),
        keep=keep,
    )


def _guides(context: PsyReportContext, scores: ParentScores, patterns: Patterns) -> list[DocumentPlan]:
    """The counselor hands these over; their own date line stays empty for the day of handover."""
    counselor = {"نام مشاور مدرسه:": context.student.consultant or "—"}
    name = context.student.name or "—"
    family = [
        DocumentPlan(
            template=f"parents/{template}.docx",
            output=output,
            families=("Familyprofile", "Familyrefer"),
            keep={f"Familyprofile{patterns.dominant}", f"Familyrefer{scores.refer}"},
            fields={"نام دانش‌آموز:": name, **counselor},
        )
        for template, output in (
            ("family_guide", "PSY_PARENTS_Family"),
            ("parent_communication_guide", "PSY_PARENTS_ParentGuide"),
        )
    ]
    student = DocumentPlan(
        template="parents/student_communication_guide.docx",
        output="PSY_PARENTS_StudentGuide",
        families=("Relprofile", "Referadvice"),
        keep={f"Relprofile{patterns.dominant}", f"Referadvice{scores.refer}"},
        fields={"نام:": name, **counselor},
    )
    return [*family, student]


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(context.current.raw)
    patterns = find_patterns(context.current.raw, context.current.answers)
    return [
        _student_report(context, scores, patterns),
        _summary_report(context, scores, patterns),
        _protocols(scores, patterns),
        *_guides(context, scores, patterns),
    ]
