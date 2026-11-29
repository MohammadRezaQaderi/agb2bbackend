"""PSY_SOCIAL (روابط اجتماعی) scoring and report plans.

Rules follow tag_subscale_mapping_final.xlsx («نگاشت تگ‌ها», «تگ‌های قاعده‌ای»),
with one correction taken from the compiled quiz data: every Matson scale,
including goodsocialskill and peers, is scored so that a higher total means
more difficulty (e.g. «هنگام صحبت به آنها نگاه می‌کنم» → «هرگز» = 5). They are
therefore all treated as difficulty scales, not reversed as the workbook
describes. Coopersmith self-esteem and the four relationship scales are good
when high. liescaleSE, norms and community are not used (mapping issue 15).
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
from helper.psy_reports.formatting import fa_int
from helper.psy_reports.plan import DocumentPlan

PACKAGE = "PSY_SOCIAL"

MATSON_SCALES = ("goodsocialskill.social", "antisocial.social", "anger.social",
                 "superiority.social", "peers.social")          # all: higher = more difficulty
SELF_ESTEEM_SCALES = ("generalSE.social", "professionalSE.social", "socialSE.social", "familySE.social")
SDQ_SCALES = ("adhd.social", "emosign.social", "odd.social", "peersproblem.social")
RELATION_SCALES = {"Relteacher": "teacher.social", "Relschool": "school.social", "Relfamily": "family.social"}
CLASSMATE = "classmate.social"
BULLY_QUESTION = 19  # SDQ «بچه‌های دیگر سر به سر من می‌گذارند…»; 1 = partly, 2 = certainly true

FOUR_LEVEL_CUTS = (25, 50, 75)
THREE_LEVEL_CUTS = (40, 70)
SDQ_MAX = 40
PATTERN_MIN = 40

PROFILE_NAMES = {1: "مهارت ارتباطی", 2: "عزت نفس اجتماعی", 3: "انزوا و تنهایی",
                 4: "تعارض و پرخاشگری", 5: "سازگاری پایین با مدرسه"}
RADAR_LABELS = {1: "مهارت ارتباطی", 2: "عزت نفس اجتماعی", 3: "انزوا", 4: "تعارض", 5: "سازگاری"}
CHART_LABELS = {"BEL": "تعلق", "MESSY": "مهارت اجتماعی", "SELF": "عزت نفس", "REL": "روابط", "SDQ": "SDQ"}
BELONG_NAMES = {1: "مطلوب", 2: "در معرض کاهش", 3: "پایین"}


@dataclass(frozen=True)
class SocialScores:
    raw: dict[str, float]
    std: dict[str, float]           # 0–100, higher = more concern
    level: dict[str, int]
    belonging: float                # belonging index, higher = better
    patterns: dict[int, float]
    profile: int
    secondary: tuple[int, ...]
    bullied: bool

    @property
    def refer(self) -> int:
        return self.level["REFER"]

    @property
    def protocol(self) -> int:
        """1 = protocol A (Referadvice ≤ 2 and Belongindex ≤ 3), otherwise 2 = protocol B."""
        return 1 if self.refer <= 2 and self.level["BEL"] <= 3 else 2


def _pct(labels, scale) -> float:
    return percent_of_range(float(labels[scale]), *subscale_ranges(PACKAGE)[scale])


def _sum_pct(labels, scales) -> tuple[float, float]:
    ranges = subscale_ranges(PACKAGE)
    raw = sum(float(labels[s]) for s in scales)
    return raw, percent_of_range(raw, sum(ranges[s][0] for s in scales), sum(ranges[s][1] for s in scales))


def score(labels: dict[str, float], answers=None) -> SocialScores:
    required = (*MATSON_SCALES, *SELF_ESTEEM_SCALES, *SDQ_SCALES, *RELATION_SCALES.values(), CLASSMATE)
    missing = [scale for scale in required if scale not in labels]
    if missing:
        raise ValueError(f"PSY_SOCIAL labels are missing subscales {missing}")

    messy_raw, messy_difficulty = _sum_pct(labels, MATSON_SCALES)
    self_raw, self_pct = _sum_pct(labels, SELF_ESTEEM_SCALES)
    sdq_total = sum(float(labels[s]) for s in SDQ_SCALES)
    sdq_pct = sdq_total / SDQ_MAX * 100

    relation_pct = {family: _pct(labels, scale) for family, scale in RELATION_SCALES.items()}
    relation_pct["Relpeer"] = (
        (100 - _pct(labels, "peers.social")) + (100 - _pct(labels, "peersproblem.social"))
        + _pct(labels, CLASSMATE)
    ) / 3
    rel_pct = (relation_pct["Relpeer"] + relation_pct["Relteacher"] + relation_pct["Relschool"]) / 3
    belonging = 0.40 * rel_pct + 0.25 * (100 - messy_difficulty) + 0.20 * self_pct + 0.15 * (100 - sdq_pct)

    raw = {"MESSY": messy_raw, "SELF": self_raw, "SDQ": sdq_total}
    std = {
        "BEL": 100 - belonging,
        "MESSY": messy_difficulty,
        "SELF": 100 - self_pct,
        "REL": 100 - rel_pct,
        "SDQ": sdq_pct,
    }
    level = {
        "BEL": 1 if belonging >= 70 else 2 if belonging >= 40 else 3,
        "MESSY": level_by_cuts(std["MESSY"], THREE_LEVEL_CUTS),
        "SELF": level_by_cuts(std["SELF"], FOUR_LEVEL_CUTS),
        "REL": 1 if rel_pct >= 60 else 2 if rel_pct >= 40 else 3,
        "SDQ": 1 if sdq_total <= 15 else 2 if sdq_total <= 19 else 3,
        # Relationship rows: good when high, so levels use the difficulty side.
        **{family: level_by_cuts(100 - value, THREE_LEVEL_CUTS) for family, value in relation_pct.items()},
    }
    if level["SDQ"] == 3 or (level["BEL"] == 3 and level["Relpeer"] == 3):
        level["REFER"] = 3
    elif level["SDQ"] == 2 or level["BEL"] == 3 or level["MESSY"] == 3:
        level["REFER"] = 2
    else:
        level["REFER"] = 1

    patterns = {
        1: _pct(labels, "goodsocialskill.social"),
        2: 100 - (_pct(labels, "socialSE.social") + _pct(labels, "generalSE.social")) / 2,
        3: 100 - relation_pct["Relpeer"],
        4: sum(_pct(labels, s) for s in ("anger.social", "antisocial.social", "superiority.social",
                                          "odd.social")) / 4,
        5: 100 - (relation_pct["Relteacher"] + relation_pct["Relschool"]) / 2,
    }
    ranked = sorted(patterns, key=lambda p: (-patterns[p], p))
    profile = ranked[0]
    secondary = tuple(sorted([p for p in ranked[1:] if patterns[p] >= PATTERN_MIN][:2]))
    bullied = item_score(PACKAGE, answers, BULLY_QUESTION, "peersproblem.social") >= 1
    return SocialScores(raw, std, level, belonging, patterns, profile, secondary, bullied)


PRIORITY_TEXT = {
    "MESSY": "آموزش مهارت‌های ارتباطی در موقعیت‌های واقعی کلاس",
    "SELF": "تقویت عزت نفس با نقش‌های موفق و بازخورد مثبت و مشخص",
    "REL": "تقویت روابط با همسالان و معلمان با فعالیت‌های گروهی هدایت‌شده",
    "SDQ": "بررسی دقیق‌تر دشواری‌های هیجانی و رفتاری همراه",
}


def _priorities(scores: SocialScores) -> list[str]:
    items = []
    if scores.bullied:
        items.append("بررسی فوری احتمال آزار یا قلدری همسالان و ایمن‌سازی موقعیت")
    if scores.refer == 3:
        items.append("ارجاع برای ارزیابی تخصصی و هماهنگی با خانواده")
    elif scores.refer == 2:
        items.append("گفت‌وگو با خانواده دربارهٔ بررسی بیشتر")
    flagged = sorted((key for key in PRIORITY_TEXT if scores.level[key] >= 2), key=lambda key: -scores.std[key])
    items.extend(PRIORITY_TEXT[key] for key in flagged)
    items.append("پایش دوره‌ای و تقویت احساس تعلق به مدرسه")
    return items


def _portrait(scores: SocialScores) -> str:
    parts = [
        f"شاخص احساس تعلق به مدرسه {fa_int(scores.belonging)} از ۱۰۰ و در سطح «{BELONG_NAMES[scores.level['BEL']]}» است.",
        f"الگوی غالب «{PROFILE_NAMES[scores.profile]}» است",
    ]
    if scores.secondary:
        parts[-1] += " و " + " و ".join(f"«{PROFILE_NAMES[p]}»" for p in scores.secondary) + " نیز دیده می‌شود."
    else:
        parts[-1] += "."
    if scores.bullied:
        parts.append("دانش‌آموز از آزار یا زورگویی همسالان خبر داده است.")
    if scores.refer == 3:
        parts.append("بر اساس ترکیب نتایج، ارزیابی تخصصی ضروری است.")
    elif scores.refer == 2:
        parts.append("بررسی بیشتر و گفت‌وگو با خانواده توصیه می‌شود.")
    return " ".join(parts)


def _student_report(context: PsyReportContext, scores: SocialScores) -> DocumentPlan:
    lv = scores.level
    return DocumentPlan(
        template="social/final_report.docx",
        output="PSY_SOCIAL_Report",
        families=("Belongindexsum", "Belongindex", "Messysum", "Messyadvice", "Selfsum", "selfadvice",
                  "Relsum", "Reladvice", "Sdqsum", "Sdqadvice", "Referadvice", "Socprofile", "Secprofile",
                  "Relpeer", *RELATION_SCALES),
        keep={
            f"Belongindexsum{lv['BEL']}", f"Belongindex{lv['BEL']}",
            f"Messysum{lv['MESSY']}", f"Messyadvice{lv['MESSY']}",
            f"Selfsum{lv['SELF']}", f"selfadvice{lv['SELF']}",
            f"Relsum{lv['REL']}", f"Reladvice{lv['REL']}",
            f"Sdqsum{lv['SDQ']}", f"Sdqadvice{lv['SDQ']}",
            f"Referadvice{lv['REFER']}",
            f"Socprofile{scores.profile}",
            *(f"Secprofile{p}" for p in scores.secondary),
            *(f"{family}{lv[family]}" for family in ("Relpeer", *RELATION_SCALES)),
        },
        fields=student_fields(context),
    )


def _summary_report(context: PsyReportContext, scores: SocialScores) -> DocumentPlan:
    previous = score(dict(context.previous.raw)) if context.previous else None
    lv = scores.level
    keep = {
        f"Kbel{lv['BEL']}", f"Cbelsum{lv['BEL']}",
        f"Kmessy{lv['MESSY']}", f"Cmessysum{lv['MESSY']}",
        f"Cselfsum{lv['SELF']}", f"Crelsum{lv['REL']}", f"Csdqsum{lv['SDQ']}",
        f"Kprofile{scores.profile}",
        f"Ktrend{trend(scores.std['BEL'], previous.std['BEL'] if previous else None)}",
        f"Kproto{scores.protocol}", f"Ksteps{scores.protocol}", f"Krefer{scores.refer}",
    }
    focus = {
        "Kfmessy1": lv["MESSY"] >= 3,
        "Kfself1": lv["SELF"] >= 3,
        "Kfalone1": lv["Relpeer"] == 3,
        "Kfconflict1": scores.profile == 4 or 4 in scores.secondary,
        "Kfbully1": scores.bullied,
    }
    keep.update(label for label, shown in focus.items() if shown)

    raw_text = {"BEL": "—", "REL": "—", **{key: fa_int(value) for key, value in scores.raw.items()}}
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
        [scores.patterns[p] for p in RADAR_LABELS],
        [previous.patterns[p] for p in RADAR_LABELS] if previous else None,
    )
    return DocumentPlan(
        template="social/summary_report.docx",
        output="PSY_SOCIAL_Summary",
        families=("Kbel", "Kmessy", "Kprofile", "Ktrend", "Cbelsum", "Cmessysum", "Cselfsum", "Crelsum",
                  "Csdqsum", "Kproto", "Krefer", "Ksteps",
                  "Kfmessy", "Kfself", "Kfalone", "Kfconflict", "Kfbully"),
        keep=keep,
        variables=variables,
        # The template reuses the anx chart media names.
        media={"n_anx_bar.png": render_png(bar), "n_anx_radar.png": render_png(radar)},
    )


def _protocols(scores: SocialScores) -> DocumentPlan:
    # Supplementary sections carry the protocol's suffix: 3 inside protocol A, 4 inside B.
    suffix = 3 if scores.protocol == 1 else 4
    lv = scores.level
    triggers = {
        "Referral": scores.refer >= 2,
        "Belongok": lv["BEL"] == 1,      # «مطلوب»
        "Belongrisk": lv["BEL"] == 2,    # «در معرض کاهش»
        "Belonglow": lv["BEL"] == 3,     # «پایین»
        "Messy": lv["MESSY"] == 3,       # social skills «پایین»
        "Self": lv["SELF"] >= 3,         # self-esteem «پایین»
        "Rel": lv["REL"] == 3,           # «نیازمند حمایت»
        "Sdqmid": lv["SDQ"] == 2,        # «مرزی»
        "Sdqhigh": lv["SDQ"] == 3,       # «غیرطبیعی»
    }
    families = ("Socialprotocol", *triggers)
    absent = {"Belongok4"}  # protocol B has no «belonging is fine» section
    keep = {f"Socialprotocol{scores.protocol}"}
    keep.update(f"{family}{suffix}" for family, shown in triggers.items()
                if shown and f"{family}{suffix}" not in absent)
    return DocumentPlan(
        template="social/protocols.docx",
        output="PSY_SOCIAL_Protocols",
        families=families,
        keep=keep,
    )


def _family_guide(context: PsyReportContext, scores: SocialScores) -> DocumentPlan:
    return DocumentPlan(
        template="social/family_guide.docx",
        output="PSY_SOCIAL_Family",
        families=("Familyprofile", "Familyrefer"),
        keep={f"Familyprofile{scores.profile}", f"Familyrefer{scores.refer}"},
        fields={
            "نام دانش‌آموز:": context.student.name or "—",
            "نام مشاور مدرسه:": context.student.consultant or "—",
        },
    )


def _teacher_sheet(context: PsyReportContext, scores: SocialScores) -> DocumentPlan:
    return DocumentPlan(
        template="social/teacher_sheet.docx",
        output="PSY_SOCIAL_Teacher",
        families=("Teacherprofile",),
        keep={f"Teacherprofile{scores.profile}"},
        dotted_fields={
            "نام دانش‌آموز:": context.student.name or "—",
            "مشاور مدرسه:": context.student.consultant or "—",
        },
    )


def build_plans(context: PsyReportContext) -> list[DocumentPlan]:
    scores = score(dict(context.current.raw), context.current.answers)
    return [
        _student_report(context, scores),
        _summary_report(context, scores),
        _protocols(scores),
        _family_guide(context, scores),
        _teacher_sheet(context, scores),
    ]
