"""PSY_NEEDS (نیازهای اساسی) scoring and report plans.

Rules follow tag_subscale_mapping_final.xlsx («نگاشت تگ‌ها», «تگ‌های قاعده‌ای»).
Glasser items ask how strongly each need is felt, so a higher score means the
need is less met (level 1 = «تأمین مطلوب»). Belonging and engagement are good
when high; their levels use the difficulty side. The needs-satisfaction index
is high when needs are met (≥ 70 = level 1). The resilience questionnaire
(skill/other/bravery/optimism) is not used by any report (mapping issue 14).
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

PACKAGE = "PSY_NEEDS"

# Needprofile number -> (subscale, profile family, short label)
NEEDS = {
    1: ("love.needs", "Needlove", "عشق و تعلق"),
    2: ("power.needs", "Needpower", "قدرت"),
    3: ("freedom.needs", "Needfree", "آزادی"),
    4: ("game.needs", "Needfun", "تفریح"),
    5: ("survive.needs", "Needsafe", "امنیت"),
}
FOCUS_FAMILIES = {"Needsafe": "Kfsafe", "Needlove": "Kflove", "Needpower": "Kfpower",
                  "Needfree": "Kffree", "Needfun": "Kffun"}
PROTOCOL_FAMILIES = {"Needsafe": "Safe", "Needpower": "Power", "Needfree": "Free", "Needfun": "Game"}
BELONGING = "schoolbelongs.needs"
ENGAGEMENT_SCALES = ("emocollab.needs", "cogcollab.needs", "behcollab.needs")
SDQ_SCALES = ("adhd.needs", "emosign.needs", "odd.needs", "peers.needs")

FOUR_LEVEL_CUTS = (25, 50, 75)
THREE_LEVEL_CUTS = (40, 70)
SDQ_MAX = 40
SECONDARY_MIN = 40

CHART_LABELS = {"GLAS": "نیازها", "BEL": "تعلق", "SES": "تعهد تحصیلی", "SDQ": "SDQ"}
INDEX_NAMES = {1: "مطلوب", 2: "نیازمند توجه", 3: "ناکافی"}
RADAR_ORDER = (5, 1, 2, 3, 4)  # safety, love, power, freedom, fun


@dataclass(frozen=True)
class NeedsScores:
    raw: dict[str, float]
    std: dict[str, float]          # 0–100, higher = more concern
    level: dict[str, int]
    need_pct: dict[int, float]     # strength of each need (higher = less met)
    need_level: dict[int, int]
    satisfaction: float            # needs-satisfaction index, higher = better
    profile: int
    secondary: tuple[int, ...]

    @property
    def refer(self) -> int:
        return self.level["REFER"]

    @property
    def protocol(self) -> int:
        """1 = protocol A (Referadvice ≤ 2 and Needsindex ≤ 3), otherwise 2 = protocol B."""
        return 1 if self.refer <= 2 and self.level["IDX"] <= 3 else 2


def _sum_pct(labels, scales) -> tuple[float, float]:
    ranges = subscale_ranges(PACKAGE)
    raw = sum(float(labels[s]) for s in scales)
    return raw, percent_of_range(raw, sum(ranges[s][0] for s in scales), sum(ranges[s][1] for s in scales))


def score(labels: dict[str, float]) -> NeedsScores:
    glasser_scales = [scale for scale, _, _ in NEEDS.values()]
    required = (*glasser_scales, BELONGING, *ENGAGEMENT_SCALES, *SDQ_SCALES)
    missing = [scale for scale in required if scale not in labels]
    if missing:
        raise ValueError(f"PSY_NEEDS labels are missing subscales {missing}")
    ranges = subscale_ranges(PACKAGE)

    glas_raw, glas_pct = _sum_pct(labels, glasser_scales)
    bel_raw = float(labels[BELONGING])
    bel_pct = percent_of_range(bel_raw, *ranges[BELONGING])
    ses_raw, ses_pct = _sum_pct(labels, ENGAGEMENT_SCALES)
    sdq_total = sum(float(labels[s]) for s in SDQ_SCALES)
    satisfaction = 0.40 * (100 - glas_pct) + 0.35 * bel_pct + 0.25 * ses_pct

    raw = {"GLAS": glas_raw, "BEL": bel_raw, "SES": ses_raw, "SDQ": sdq_total}
    std = {
        "IDX": 100 - satisfaction,
        "GLAS": glas_pct,
        "BEL": 100 - bel_pct,
        "SES": 100 - ses_pct,
        "SDQ": sdq_total / SDQ_MAX * 100,
    }
    level = {
        "IDX": 1 if satisfaction >= 70 else 2 if satisfaction >= 40 else 3,
        "GLAS": level_by_cuts(std["GLAS"], THREE_LEVEL_CUTS),
        "BEL": level_by_cuts(std["BEL"], THREE_LEVEL_CUTS),
        "SES": level_by_cuts(std["SES"], FOUR_LEVEL_CUTS),
        "SDQ": 1 if sdq_total <= 15 else 2 if sdq_total <= 19 else 3,
    }
    level["REFER"] = 3 if level["SDQ"] == 3 else 2 if level["SDQ"] == 2 or level["IDX"] == 3 else 1

    need_pct = {n: percent_of_range(float(labels[s]), *ranges[s]) for n, (s, _, _) in NEEDS.items()}
    need_level = {n: level_by_cuts(v, THREE_LEVEL_CUTS) for n, v in need_pct.items()}
    ranked = sorted(need_pct, key=lambda n: (-need_pct[n], n))
    profile = ranked[0]
    secondary = tuple(sorted([n for n in ranked[1:] if need_pct[n] >= SECONDARY_MIN][:2]))
    return NeedsScores(raw, std, level, need_pct, need_level, satisfaction, profile, secondary)


def _priorities(scores: NeedsScores) -> list[str]:
    items = []
    if scores.refer == 3:
        items.append("ارجاع برای ارزیابی تخصصی و هماهنگی با خانواده")
    elif scores.refer == 2:
        items.append("گفت‌وگو با خانواده دربارهٔ بررسی بیشتر")
    if scores.level["BEL"] >= 2:
        items.append("تقویت احساس تعلق به مدرسه با نقش و مسئولیت کوچک در کلاس")
    for need in sorted((n for n in NEEDS if scores.need_level[n] >= 2), key=lambda n: -scores.need_pct[n]):
        items.append(f"پاسخ سالم به نیاز «{NEEDS[need][2]}» در مدرسه و خانه")
    if scores.level["SES"] >= 2:
        items.append("افزایش تعهد تحصیلی با اهداف کوچک و بازخورد منظم")
    items.append("پایش دوره‌ای و حفظ ارتباط حمایتی با دانش‌آموز")
    return items


def _portrait(scores: NeedsScores) -> str:
    parts = [
        f"شاخص رضایت از نیازهای اساسی {fa_int(scores.satisfaction)} از ۱۰۰ و در سطح «{INDEX_NAMES[scores.level['IDX']]}» است.",
        f"پررنگ‌ترین نیاز «{NEEDS[scores.profile][2]}» است",
    ]
    if scores.secondary:
        parts[-1] += " و " + " و ".join(f"«{NEEDS[n][2]}»" for n in scores.secondary) + " نیز پررنگ است."
    else:
        parts[-1] += "."
    if scores.level["BEL"] >= 2:
        parts.append("احساس تعلق به مدرسه نیازمند توجه است.")
    if scores.refer == 3:
        parts.append("بر اساس SDQ، ارزیابی تخصصی ضروری است.")
    elif scores.refer == 2:
        parts.append("بررسی بیشتر و گفت‌وگو با خانواده توصیه می‌شود.")
    return " ".join(parts)


def _student_report(context: PsyReportContext, scores: NeedsScores) -> DocumentPlan:
    lv = scores.level
    return DocumentPlan(
        template="needs/final_report.docx",
        output="PSY_NEEDS_Report",
        families=("Glassersum", "Glasseradvice", "Belongsum", "Belongadvice", "Sessum", "sesadvice",
                  "Sdqsum", "Sdqadvice", "Needsindexsum", "Needsindex", "Referadvice",
                  "Needprofile", "Secprofile", *FOCUS_FAMILIES),
        keep={
            f"Glassersum{lv['GLAS']}", f"Glasseradvice{lv['GLAS']}",
            f"Belongsum{lv['BEL']}", f"Belongadvice{lv['BEL']}",
            f"Sessum{lv['SES']}", f"sesadvice{lv['SES']}",
            f"Sdqsum{lv['SDQ']}", f"Sdqadvice{lv['SDQ']}",
            f"Needsindexsum{lv['IDX']}", f"Needsindex{lv['IDX']}",
            f"Referadvice{lv['REFER']}",
            f"Needprofile{scores.profile}",
            *(f"Secprofile{n}" for n in scores.secondary),
            *(f"{NEEDS[n][1]}{scores.need_level[n]}" for n in NEEDS),
        },
        fields=student_fields(context),
    )


def _summary_report(context: PsyReportContext, scores: NeedsScores) -> DocumentPlan:
    previous = score(dict(context.previous.raw)) if context.previous else None
    lv = scores.level
    keep = {
        f"Kidx{lv['IDX']}", f"Cidxsum{lv['IDX']}",
        f"Kbel{lv['BEL']}", f"Cbelsum{lv['BEL']}",
        f"Cglassum{lv['GLAS']}", f"Csessum{lv['SES']}", f"Csdqsum{lv['SDQ']}",
        f"Kprofile{scores.profile}",
        f"Ktrend{trend(scores.std['IDX'], previous.std['IDX'] if previous else None)}",
        f"Kproto{scores.protocol}", f"Ksteps{scores.protocol}", f"Krefer{scores.refer}",
        *(f"{FOCUS_FAMILIES[NEEDS[n][1]]}1" for n in NEEDS if scores.need_level[n] == 3),
    }
    keys = {"IDX": "رضایت از نیازها", **CHART_LABELS}
    raw_text = {"IDX": "—", **{key: fa_int(value) for key, value in scores.raw.items()}}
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
        (label, scores.std[key], level_by_cuts(scores.std[key], THREE_LEVEL_CUTS))
        for key, label in keys.items()
    ])
    radar = profile_radar_chart(  # «میزان برآورده شدن پنج نیاز»: higher = more met
        [NEEDS[n][2] for n in RADAR_ORDER],
        [100 - scores.need_pct[n] for n in RADAR_ORDER],
        [100 - previous.need_pct[n] for n in RADAR_ORDER] if previous else None,
    )
    return DocumentPlan(
        template="needs/summary_report.docx",
        output="PSY_NEEDS_Summary",
        families=("Kidx", "Kbel", "Kprofile", "Ktrend", "Cidxsum", "Cglassum", "Cbelsum", "Csessum",
                  "Csdqsum", "Kproto", "Krefer", "Ksteps", *FOCUS_FAMILIES.values()),
        keep=keep,
        variables=variables,
        media={"n_needs_bar.png": render_png(bar), "n_needs_radar.png": render_png(radar)},
    )


def _protocols(scores: NeedsScores) -> DocumentPlan:
    # Supplementary sections carry the protocol's suffix: 3 inside protocol A, 4 inside B.
    suffix = 3 if scores.protocol == 1 else 4
    by_family = {NEEDS[n][1]: scores.need_level[n] for n in NEEDS}
    triggers = {  # «نیازمند توجه» or higher
        "Referral": scores.refer >= 2,
        "Belong": scores.level["BEL"] >= 2,
        **{block: by_family[family] >= 2 for family, block in PROTOCOL_FAMILIES.items()},
    }
    return DocumentPlan(
        template="needs/protocols.docx",
        output="PSY_NEEDS_Protocols",
        families=("Needprotocol", "Referral", "Belong", *PROTOCOL_FAMILIES.values()),
        keep={f"Needprotocol{scores.protocol}",
              *(f"{family}{suffix}" for family, shown in triggers.items() if shown)},
    )


def _family_guide(context: PsyReportContext, scores: NeedsScores) -> DocumentPlan:
    return DocumentPlan(
        template="needs/family_guide.docx",
        output="PSY_NEEDS_Family",
        families=("Familyprofile", "Familyrefer"),
        keep={f"Familyprofile{scores.profile}", f"Familyrefer{scores.refer}"},
        fields={
            "نام دانش‌آموز:": context.student.name or "—",
            "نام مشاور مدرسه:": context.student.consultant or "—",
        },
    )


def _teacher_sheet(context: PsyReportContext, scores: NeedsScores) -> DocumentPlan:
    return DocumentPlan(
        template="needs/teacher_sheet.docx",
        output="PSY_NEEDS_Teacher",
        families=("Teacherprofile",),
        keep={f"Teacherprofile{scores.profile}"},
        dotted_fields={
            "نام دانش‌آموز:": context.student.name or "—",
            "مشاور مدرسه:": context.student.consultant or "—",
        },
    )


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(dict(context.current.raw))
    return [
        _student_report(context, scores),
        _summary_report(context, scores),
        _protocols(scores),
        _family_guide(context, scores),
        _teacher_sheet(context, scores),
    ]
