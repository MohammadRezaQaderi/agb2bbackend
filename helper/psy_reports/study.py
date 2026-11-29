"""PSY_STUDY_SKILLS (مهارت‌های مطالعه) scoring and report plans.

Rules follow tag_subscale_mapping_final.xlsx («نگاشت تگ‌ها», «تگ‌های قاعده‌ای»).
Unlike the other packages, this summary's standard scores are «higher =
better» («عدد بالاتر یعنی وضعیت بهتر»; ▲ = improvement), so they are reported
as is and the trend counts a rise as improvement. There is no protocols file.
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
from helper.psy_reports.formatting import fa, fa_int
from helper.psy_reports.plan import DocumentPlan

PACKAGE = "PSY_STUDY_SKILLS"

HABITS = {  # Habprofile number -> (subscale, profile family, label)
    1: ("timePSSHI", "Habtime", "مدیریت زمان"),
    2: ("placePSSHI", "Habplace", "محیط مطالعه"),
    3: ("readingPSSHI", "Habread", "خواندن"),
    4: ("writtingPSSHI", "Habwrite", "یادداشت‌برداری"),
    5: ("memoryPSSHI", "Habmem", "حافظه"),
    6: ("motivationPSSHI", "Habmot", "انگیزهٔ مطالعه"),
    7: ("examPSSHI", "Habexam", "امتحان دادن"),
    8: ("wellbeingPSSHI", "Habhealth", "خواب و انرژی"),
}
MOTIVATION_PROFILE = {  # family -> subscale; level 1 = high amount, even for external motives
    "Motin": "internalHEMS", "Srqintr": "intrsicmotSRQ", "Srqiden": "determindSRQ",
    "Srqintro": "internalSRQ", "Srqext": "externalSRQ", "Motout": "extrnalHEMS",
}
HEMS = "internalHEMS"

GOOD_CUTS = (40, 70)  # higher = better: ≥70 → 1, 40–69 → 2, <40 → 3
STYLE_NAMES = {1: "خودانگیخته", 2: "پرانگیزهٔ ترکیبی", 3: "وابسته به عوامل بیرونی", 4: "کم‌انگیزه"}
INDEX_NAMES = {1: "مؤثر", 2: "متوسط", 3: "نیازمند تقویت"}
CHART_LABELS = {"IDX": "شاخص کلی", "HAB": "عادت‌های مطالعه", "RAI": "کیفیت انگیزه", "HEMS": "علاقهٔ درونی"}


def _good_level(score: float) -> int:
    return 1 if score >= GOOD_CUTS[1] else 2 if score >= GOOD_CUTS[0] else 3


@dataclass(frozen=True)
class StudyScores:
    raw: dict[str, float]
    std: dict[str, float]          # 0–100, higher = better
    level: dict[str, int]
    rai: float
    habit_pct: dict[int, float]
    habit_level: dict[int, int]
    priority: int
    second: int | None
    style: int

    @property
    def refer(self) -> int:
        return self.level["REFER"]

    @property
    def protocol(self) -> int:
        """1 = protocol A (skills) if Referadvice = 1 and Skindex ≤ 2, otherwise 2 = protocol B."""
        return 1 if self.refer == 1 and self.level["IDX"] <= 2 else 2


def _pct(labels, scale) -> float:
    return percent_of_range(float(labels[scale]), *subscale_ranges(PACKAGE)[scale])


def _item_mean(labels, scale) -> float:
    low, _ = subscale_ranges(PACKAGE)[scale]  # SRQ items score 1–4, so the minimum is the item count
    return float(labels[scale]) / low


def score(labels: dict[str, float]) -> StudyScores:
    ranges = subscale_ranges(PACKAGE)
    required = (*(s for s, _, _ in HABITS.values()), *MOTIVATION_PROFILE.values())
    missing = [scale for scale in required if scale not in labels]
    if missing:
        raise ValueError(f"PSY_STUDY_SKILLS labels are missing subscales {missing}")

    habit_scales = [s for s, _, _ in HABITS.values()]
    hab_raw = sum(float(labels[s]) for s in habit_scales)
    hab_pct = percent_of_range(hab_raw, sum(ranges[s][0] for s in habit_scales),
                               sum(ranges[s][1] for s in habit_scales))
    rai = (2 * _item_mean(labels, "intrsicmotSRQ") + _item_mean(labels, "determindSRQ")
           - _item_mean(labels, "internalSRQ") - 2 * _item_mean(labels, "externalSRQ"))
    rai_std = max(0.0, min(100.0, (rai + 9) / 18 * 100))
    hems_pct = _pct(labels, HEMS)
    index = 0.6 * hab_pct + 0.4 * rai_std

    raw = {"HAB": hab_raw, "HEMS": float(labels[HEMS])}
    std = {"IDX": index, "HAB": hab_pct, "RAI": rai_std, "HEMS": hems_pct}
    level = {
        "IDX": _good_level(index),
        "HAB": _good_level(hab_pct),
        "RAI": 1 if rai >= 3 else 2 if rai >= 0 else 3,
        "HEMS": _good_level(hems_pct),
        **{family: _good_level(_pct(labels, scale)) for family, scale in MOTIVATION_PROFILE.items()},
    }
    habit_pct = {n: _pct(labels, s) for n, (s, _, _) in HABITS.items()}
    habit_level = {n: _good_level(v) for n, v in habit_pct.items()}
    ranked = sorted(habit_pct, key=lambda n: (habit_pct[n], n))  # weakest first
    priority = ranked[0]
    second = ranked[1] if habit_pct[ranked[1]] < 70 else None

    autonomous = (_pct(labels, "intrsicmotSRQ") + _pct(labels, "determindSRQ")) / 2 >= 50
    controlled = (_pct(labels, "internalSRQ") + _pct(labels, "externalSRQ")) / 2 >= 50
    style = {(True, False): 1, (True, True): 2, (False, True): 3, (False, False): 4}[(autonomous, controlled)]

    health_low = habit_level[8] == 3
    if health_low and style == 4:
        level["REFER"] = 3
    elif health_low or style == 4 or level["IDX"] == 3:
        level["REFER"] = 2
    else:
        level["REFER"] = 1
    return StudyScores(raw, std, level, rai, habit_pct, habit_level, priority, second, style)


def _priorities(scores: StudyScores) -> list[str]:
    """Workbook rule: weakest skill; second-weakest (else motivation quality); sleep (else interest)."""
    items = [f"تقویت مهارت «{HABITS[scores.priority][2]}»"]
    if scores.second is not None:
        items.append(f"تقویت مهارت «{HABITS[scores.second][2]}»")
    elif scores.level["RAI"] == 3:
        items.append("بهبود کیفیت انگیزه و پیوند درس با اهداف شخصی")
    if scores.habit_level[8] == 3:
        items.append("بهبود خواب و انرژی")
    elif scores.level["HEMS"] == 3:
        items.append("تقویت علاقهٔ درونی به یادگیری")
    return items


def _portrait(scores: StudyScores) -> str:
    parts = [
        f"شاخص کلی مطالعه {fa_int(scores.std['IDX'])} از ۱۰۰ و در سطح «{INDEX_NAMES[scores.level['IDX']]}» است.",
        f"مهارت اولویت‌دار «{HABITS[scores.priority][2]}» است"
        + (f" و پس از آن «{HABITS[scores.second][2]}»." if scores.second else "."),
        f"الگوی انگیزشی «{STYLE_NAMES[scores.style]}» است.",
    ]
    if scores.refer == 3:
        parts.append("ترکیب خواب و انرژی پایین با انگیزهٔ پایین نیازمند بررسی تخصصی است.")
    elif scores.refer == 2:
        parts.append("بررسی بیشتر و گفت‌وگو با خانواده توصیه می‌شود.")
    return " ".join(parts)


def _student_report(context: PsyReportContext, scores: StudyScores) -> DocumentPlan:
    lv = scores.level
    return DocumentPlan(
        template="study/final_report.docx",
        output="PSY_STUDY_SKILLS_Report",
        families=("Skindex", "Habitsum", "Habitadvice", "Raisum", "Raiadvice", "Hemssum", "Hemsadvice",
                  "Motstyle", "Referadvice", "Habprofile", "Sechabprofile",
                  *(family for _, family, _ in HABITS.values()), *MOTIVATION_PROFILE),
        keep={
            f"Skindex{lv['IDX']}",
            f"Habitsum{lv['HAB']}", f"Habitadvice{lv['HAB']}",
            f"Raisum{lv['RAI']}", f"Raiadvice{lv['RAI']}",
            f"Hemssum{lv['HEMS']}", f"Hemsadvice{lv['HEMS']}",
            f"Motstyle{scores.style}", f"Referadvice{scores.refer}",
            f"Habprofile{scores.priority}",
            *([f"Sechabprofile{scores.second}"] if scores.second else []),
            *(f"{HABITS[n][1]}{scores.habit_level[n]}" for n in HABITS),
            *(f"{family}{lv[family]}" for family in MOTIVATION_PROFILE),
        },
        fields=student_fields(context),
    )


def _summary_report(context: PsyReportContext, scores: StudyScores) -> DocumentPlan:
    previous = score(dict(context.previous.raw)) if context.previous else None
    lv = scores.level
    keep = {
        f"Kidx{lv['IDX']}", f"Khab{lv['HAB']}", f"Chabsum{lv['HAB']}",
        f"Craisum{lv['RAI']}", f"Chemssum{lv['HEMS']}",
        f"Kmotstyle{scores.style}",
        # Higher is better here, so compare the shortfall (100 − index) to count a rise as improvement.
        f"Ktrend{trend(100 - scores.std['IDX'], 100 - previous.std['IDX'] if previous else None)}",
        f"Kproto{scores.protocol}", f"Ksteps{scores.protocol}", f"Krefer{scores.refer}",
    }
    focus = {"Kfhab1": lv["HAB"] == 3, "Kfrai1": lv["RAI"] == 3, "Kftime1": scores.habit_level[1] == 3,
             "Kfexam1": scores.habit_level[7] == 3, "Kfhealth1": scores.habit_level[8] == 3}
    keep.update(label for label, shown in focus.items() if shown)

    raw_text = {"IDX": "—", "HAB": fa_int(scores.raw["HAB"]), "HEMS": fa_int(scores.raw["HEMS"]),
                "RAI": fa(f"{scores.rai:+.1f}")}  # RAI is −9…+9, shown signed, e.g. «+۲٫۵»
    keys = {key: label for key, label in CHART_LABELS.items() if key != "IDX"}
    variables = {
        **header_variables(context),
        "[PORTRAIT]": _portrait(scores),
        **score_variables(keys, raw_text, scores.std, previous.std if previous else None),
        **priority_variables(_priorities(scores)),
        **history_variables(context, {
            key: (lambda attempt, key=key: score(dict(attempt.raw)).std[key]) for key in CHART_LABELS
        }),
        **schedule_variables(context, scores.protocol),
    }
    bar = severity_bar_chart([
        (label, scores.std[key], level_by_cuts(scores.std[key], GOOD_CUTS))
        for key, label in CHART_LABELS.items()
    ])
    radar = profile_radar_chart(
        [label for _, _, label in HABITS.values()],
        [scores.habit_pct[n] for n in HABITS],
        [previous.habit_pct[n] for n in HABITS] if previous else None,
    )
    return DocumentPlan(
        template="study/summary_report.docx",
        output="PSY_STUDY_SKILLS_Summary",
        families=("Kidx", "Khab", "Kmotstyle", "Ktrend", "Chabsum", "Craisum", "Chemssum", "Kproto",
                  "Krefer", "Ksteps", "Kfhab", "Kfrai", "Kftime", "Kfexam", "Kfhealth"),
        keep=keep,
        variables=variables,
        media={"st_n_study_bar.png": render_png(bar), "st_n_study_radar.png": render_png(radar)},
    )


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(dict(context.current.raw))
    return [_student_report(context, scores), _summary_report(context, scores)]
