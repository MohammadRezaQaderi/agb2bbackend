"""PSY_MOTIVATION (انگیزه و اهمال‌کاری) scoring and report plans.

Rules follow tag_subscale_mapping_final.xlsx («نگاشت تگ‌ها», «تگ‌های قاعده‌ای»).
Several scales are «good when high» (MSLQ, self-efficacy, engagement); their
levels and standard scores use the difficulty side (100 − percent), so level 1
is always the favourable end, matching the templates' wording.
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

PACKAGE = "PSY_MOTIVATION"

PROCRASTINATION = {"Passstudy": "studyproblem.motive", "Passtask": "homeworkproblem.motive",
                   "Passexam": "examperfer.motive"}
EFFICACY = "efficency.motive"
VALUE = "innerworth.motive"
EXAM_ANXIETY = "examanx.motive"           # reversed inside the MSLQ total
COGNITIVE = "cognetive.motive"
REGULATION = "selfcontol.motive"
EFFORT = "effort.motive"
MSLQ_SCALES = (EFFICACY, VALUE, EXAM_ANXIETY, COGNITIVE, REGULATION, EFFORT)
ENGAGEMENT_SCALES = ("emocollab.motive", "cogcollab.motive", "behcollab.motive")
SDQ_SCALES = ("adhd.motive", "emotionsign.motive", "odd.motive", "peersproblem.motive")

FOUR_LEVEL_CUTS = (25, 50, 75)
THREE_LEVEL_CUTS = (40, 70)
SDQ_MAX = 40
PATTERN_MIN = 40

# MSLQ profile rows: family -> (subscale, True if high is favourable)
MSLQ_PROFILE = {
    "Mslqval": (VALUE, True),
    "Mslqeff": (EFFICACY, True),
    "Mslqanx": (EXAM_ANXIETY, False),
    "Mslqcog": (COGNITIVE, True),
    "Mslqreg": (REGULATION, True),
    "Mslqeffort": (EFFORT, True),
}
RADAR_LABELS = {"Mslqval": "ارزش درس", "Mslqeff": "خودکارآمدی", "Mslqanx": "اضطراب امتحان",
                "Mslqcog": "راهبرد شناختی", "Mslqreg": "خودتنظیمی", "Mslqeffort": "تلاش"}
PROFILE_NAMES = {1: "مدیریت زمان و اهمال‌کاری", 2: "انگیزهٔ درونی پایین", 3: "خودکارآمدی پایین",
                 4: "ضعف در خودتنظیمی", 5: "فاصله از مشارکت در کلاس"}
CHART_LABELS = {"POST": "اهمال‌کاری", "MSLQ": "انگیزه", "SEFF": "خودکارآمدی", "SES": "درگیری", "SDQ": "SDQ"}
POST_LEVEL_NAMES = {1: "طبیعی", 2: "نیازمند توجه", 3: "مراقبت بیشتر", 4: "حمایت فوری"}


@dataclass(frozen=True)
class MotivationScores:
    raw: dict[str, float]
    std: dict[str, float]          # 0–100, higher = more concern
    level: dict[str, int]
    profile_std: dict[str, float]  # MSLQ profile rows, concern side
    profile_level: dict[str, int]
    patterns: dict[int, float]
    profile: int
    secondary: tuple[int, ...]

    @property
    def refer(self) -> int:
        return self.level["REFER"]

    @property
    def protocol(self) -> int:
        """1 = protocol A (Referadvice ≤ 2 and Postponesum ≤ 3), otherwise 2 = protocol B."""
        return 1 if self.refer <= 2 and self.level["POST"] <= 3 else 2


def _pct(labels, scale) -> float:
    return percent_of_range(float(labels[scale]), *subscale_ranges(PACKAGE)[scale])


def _sum_pct(labels, scales) -> tuple[float, float]:
    ranges = subscale_ranges(PACKAGE)
    raw = sum(float(labels[s]) for s in scales)
    return raw, percent_of_range(raw, sum(ranges[s][0] for s in scales), sum(ranges[s][1] for s in scales))


def score(labels: dict[str, float]) -> MotivationScores:
    required = (*PROCRASTINATION.values(), *MSLQ_SCALES, *ENGAGEMENT_SCALES, *SDQ_SCALES)
    missing = [scale for scale in required if scale not in labels]
    if missing:
        raise ValueError(f"PSY_MOTIVATION labels are missing subscales {missing}")
    ranges = subscale_ranges(PACKAGE)

    post_raw, post_pct = _sum_pct(labels, PROCRASTINATION.values())
    low, high = ranges[EXAM_ANXIETY]
    oriented = {s: float(labels[s]) for s in MSLQ_SCALES}
    oriented[EXAM_ANXIETY] = low + high - oriented[EXAM_ANXIETY]  # calmer = more motivated
    mslq_raw = sum(oriented.values())
    mslq_pct = percent_of_range(mslq_raw, sum(ranges[s][0] for s in MSLQ_SCALES),
                                sum(ranges[s][1] for s in MSLQ_SCALES))
    ses_raw, ses_pct = _sum_pct(labels, ENGAGEMENT_SCALES)
    sdq_total = sum(float(labels[s]) for s in SDQ_SCALES)

    raw = {"POST": post_raw, "MSLQ": mslq_raw, "SEFF": float(labels[EFFICACY]),
           "SES": ses_raw, "SDQ": sdq_total}
    std = {
        "POST": post_pct,
        "MSLQ": 100 - mslq_pct,
        "SEFF": 100 - _pct(labels, EFFICACY),
        "SES": 100 - ses_pct,
        "SDQ": sdq_total / SDQ_MAX * 100,
    }
    level = {
        "POST": level_by_cuts(std["POST"], FOUR_LEVEL_CUTS),
        "MSLQ": level_by_cuts(std["MSLQ"], THREE_LEVEL_CUTS),
        "SEFF": level_by_cuts(std["SEFF"], THREE_LEVEL_CUTS),
        "SES": level_by_cuts(std["SES"], FOUR_LEVEL_CUTS),
        "SDQ": 1 if sdq_total <= 15 else 2 if sdq_total <= 19 else 3,
    }
    if level["SDQ"] == 3 or (level["POST"] == 4 and level["SES"] == 4):
        level["REFER"] = 3
    elif level["SDQ"] == 2 or level["POST"] >= 3 or level["SES"] >= 3:
        level["REFER"] = 2
    else:
        level["REFER"] = 1
    for family, scale in PROCRASTINATION.items():
        level[family] = level_by_cuts(_pct(labels, scale), THREE_LEVEL_CUTS)

    profile_std = {
        family: (100 - _pct(labels, scale)) if favourable else _pct(labels, scale)
        for family, (scale, favourable) in MSLQ_PROFILE.items()
    }
    profile_level = {family: level_by_cuts(value, THREE_LEVEL_CUTS) for family, value in profile_std.items()}

    patterns = {
        1: std["POST"],
        2: 100 - _pct(labels, VALUE),
        3: std["SEFF"],
        4: 100 - sum(_pct(labels, s) for s in (REGULATION, COGNITIVE, EFFORT)) / 3,
        5: std["SES"],
    }
    ranked = sorted(patterns, key=lambda p: (-patterns[p], p))
    profile = ranked[0]
    secondary = tuple(sorted([p for p in ranked[1:] if patterns[p] >= PATTERN_MIN][:2]))
    return MotivationScores(raw, std, level, profile_std, profile_level, patterns, profile, secondary)


PRIORITY_TEXT = {
    "POST": "کاهش اهمال‌کاری با شکستن کارها به گام‌های کوچک و «قانون پنج دقیقه»",
    "MSLQ": "تقویت انگیزه با پیوند دادن درس به اهداف شخصی دانش‌آموز",
    "SEFF": "تقویت خودکارآمدی با تجربه‌های موفقیت کوچک و مرور پیشرفت‌ها",
    "SES": "افزایش درگیری در کلاس با مشارکت‌های کوچک و بازخورد معلم",
    "SDQ": "بررسی دقیق‌تر دشواری‌های هیجانی و رفتاری همراه",
}


def _priorities(scores: MotivationScores) -> list[str]:
    items = []
    if scores.refer == 3:
        items.append("ارجاع برای ارزیابی تخصصی و هماهنگی با خانواده")
    elif scores.refer == 2:
        items.append("گفت‌وگو با خانواده دربارهٔ بررسی بیشتر")
    flagged = sorted((key for key in PRIORITY_TEXT if scores.level[key] >= 2), key=lambda key: -scores.std[key])
    items.extend(PRIORITY_TEXT[key] for key in flagged)
    items.append("پایش دوره‌ای و حفظ برنامهٔ مطالعهٔ منظم")
    return items


def _portrait(scores: MotivationScores) -> str:
    parts = [
        f"اهمال‌کاری تحصیلی در سطح «{POST_LEVEL_NAMES[scores.level['POST']]}» است "
        f"(نمرهٔ استاندارد {fa_int(scores.std['POST'])}).",
        f"الگوی غالب «{PROFILE_NAMES[scores.profile]}» است",
    ]
    if scores.secondary:
        parts[-1] += " و " + " و ".join(f"«{PROFILE_NAMES[p]}»" for p in scores.secondary) + " نیز دیده می‌شود."
    else:
        parts[-1] += "."
    weakest = max(scores.profile_std, key=lambda family: scores.profile_std[family])
    parts.append(f"در نیمرخ انگیزشی، بیشترین نیاز به تقویت در «{RADAR_LABELS[weakest]}» است.")
    if scores.refer == 3:
        parts.append("بر اساس ترکیب نتایج، ارزیابی تخصصی ضروری است.")
    elif scores.refer == 2:
        parts.append("بررسی بیشتر و گفت‌وگو با خانواده توصیه می‌شود.")
    return " ".join(parts)


def _student_report(context: PsyReportContext, scores: MotivationScores) -> DocumentPlan:
    lv = scores.level
    keep = {
        f"Postponesum{lv['POST']}", f"Postponeadvice{lv['POST']}",
        f"Mslqsum{lv['MSLQ']}", f"Mslqadvice{lv['MSLQ']}",
        f"Seffsum{lv['SEFF']}", f"Seffadvice{lv['SEFF']}",
        f"Sessum{lv['SES']}", f"sesadvice{lv['SES']}",
        f"Sdqsum{lv['SDQ']}", f"Sdqadvice{lv['SDQ']}",
        f"Referadvice{lv['REFER']}",
        f"Motprofile{scores.profile}",
        *(f"Secprofile{p}" for p in scores.secondary),
        *(f"{family}{lv[family]}" for family in PROCRASTINATION),
        *(f"{family}{level}" for family, level in scores.profile_level.items()),
    }
    return DocumentPlan(
        template="motivation/final_report.docx",
        output="PSY_MOTIVATION_Report",
        families=("Postponesum", "Postponeadvice", "Mslqsum", "Mslqadvice", "Seffsum", "Seffadvice",
                  "Sessum", "sesadvice", "Sdqsum", "Sdqadvice", "Referadvice", "Motprofile",
                  "Secprofile", *PROCRASTINATION, *MSLQ_PROFILE),
        keep=keep,
        fields=student_fields(context),
    )


def _summary_report(context: PsyReportContext, scores: MotivationScores) -> DocumentPlan:
    previous = score(dict(context.previous.raw)) if context.previous else None
    lv = scores.level
    keep = {
        f"Kpost{lv['POST']}", f"Cpostsum{lv['POST']}",
        f"Kmslq{lv['MSLQ']}", f"Cmslqsum{lv['MSLQ']}",
        f"Cseffsum{lv['SEFF']}", f"Csessum{lv['SES']}", f"Csdqsum{lv['SDQ']}",
        f"Kprofile{scores.profile}",
        f"Ktrend{trend(scores.std['POST'], previous.std['POST'] if previous else None)}",
        f"Kproto{scores.protocol}", f"Ksteps{scores.protocol}", f"Krefer{scores.refer}",
    }
    for family, key in (("Kfpost", "POST"), ("Kfmslq", "MSLQ"), ("Kfseff", "SEFF"),
                        ("Kfses", "SES"), ("Kfsdq", "SDQ")):
        if lv[key] >= 3:
            keep.add(f"{family}1")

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
    bar = severity_bar_chart([
        (CHART_LABELS[key], scores.std[key], level_by_cuts(scores.std[key], THREE_LEVEL_CUTS))
        for key in CHART_LABELS
    ])
    radar = profile_radar_chart(
        list(RADAR_LABELS.values()),
        [scores.profile_std[family] for family in RADAR_LABELS],
        [previous.profile_std[family] for family in RADAR_LABELS] if previous else None,
    )
    return DocumentPlan(
        template="motivation/summary_report.docx",
        output="PSY_MOTIVATION_Summary",
        families=("Kpost", "Kmslq", "Kprofile", "Ktrend", "Cpostsum", "Cmslqsum", "Cseffsum",
                  "Csessum", "Csdqsum", "Kproto", "Krefer", "Ksteps",
                  "Kfpost", "Kfmslq", "Kfseff", "Kfses", "Kfsdq"),
        keep=keep,
        variables=variables,
        media={"n_mot_bar.png": render_png(bar), "n_mot_radar.png": render_png(radar)},
    )


def _protocols(scores: MotivationScores) -> DocumentPlan:
    # Supplementary sections carry the protocol's suffix: 3 inside protocol A, 4 inside B.
    suffix = 3 if scores.protocol == 1 else 4
    lv = scores.level
    triggers = {  # «نیازمند توجه» or higher
        "Referral": lv["REFER"] >= 2,
        "MSLQ": lv["MSLQ"] >= 2,
        "PASS": lv["POST"] >= 2,
        "SES": lv["SES"] >= 2,
        "SDQ": lv["SDQ"] >= 2,
    }
    return DocumentPlan(
        template="motivation/protocols.docx",
        output="PSY_MOTIVATION_Protocols",
        families=("Motivationprotocol", "Referral", "MSLQ", "PASS", "SES", "SDQ"),
        keep={f"Motivationprotocol{scores.protocol}",
              *(f"{family}{suffix}" for family, shown in triggers.items() if shown)},
    )


def _family_guide(context: PsyReportContext, scores: MotivationScores) -> DocumentPlan:
    return DocumentPlan(
        template="motivation/family_guide.docx",
        output="PSY_MOTIVATION_Family",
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
