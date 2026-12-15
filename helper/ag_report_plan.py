"""Which AG report set a student gets, decided only by the registered education.

First cycle (and every legacy student) receives the accepted two-PDF set from the
main templates. A second-cycle student receives three PDFs: Report1 from the main
template, and Report2 and Report2Other from the two templates in the student's own
track folder (``high_school/<track>/Report2.docx`` and ``Report2other.docx``); the
main Report2 template is never used for them. The track comes from
``education_field`` alone, never from recommendation results.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import config
from helper.student_education import TECHNICAL_VOCATIONAL, canonical_education_field

REPORT1 = "Report1.pdf"
REPORT2 = "Report2.pdf"
REPORT2_OTHER = "Report2Other.pdf"


REPORT2_TEMPLATE_NAME = "Report2.docx"
REPORT2_OTHER_TEMPLATE_NAME = "Report2other.docx"  # template name; the published PDF is Report2Other.pdf
# Every track folder holds the same reviewed Report2other.docx (the full guidance report).
REPORT2_OTHER_SHA256 = "f166cf61273b9b1b378516e162abe8c19da56a6b6ca715dd6dea5edd8b764791"


@dataclass(frozen=True)
class TrackTemplate:
    folder: str
    branch_ids: tuple[int, ...]
    sha256: str  # of the reviewed track Report2.docx; recorded for verification outside CI


# Canonical Report2 BranchIds (see helper.diagram.ag_report2.report.BRANCHES).
HIGH_SCHOOL_TRACKS = {
    "experimental": TrackTemplate("tajrobi", (1,), "faff579278d32e0908777e229de6351c433cda89ecabb3c611bed89532415169"),
    "mathematics": TrackTemplate("riazi", (2,), "cfcad394184498228221c04344cda5abaa0be24583444648ed20d528f87faf39"),
    "humanities": TrackTemplate("ensani", (3,), "4f2331b9be72ff4c42a585df6e03e5e9ff41092f5ee6be777ff1349edeccbaae"),
    TECHNICAL_VOCATIONAL: TrackTemplate(
        "fani",
        (4, 5, 6, 7),
        "e66b929f490c01a98b2d48915177a72f2ea0a2d4ebbf1e5f2322d48b2b642169",
    ),
}

# Template contracts, verified against the documents:
# * track Report2.docx keeps the domain bar chart, the 18 domain gauges, the logo and
#   its own branches' field tables, and omits the branch-fit chart, the field scatter
#   chart and the branch-state texts;
# * Report2other.docx is the full guidance report: field tables and states of all
#   seven branches (the student's own included) and every chart.
TRACK_REPORT2_ABSENT_MEDIA = frozenset({"image7.png", "image58.png"})


@dataclass(frozen=True)
class SecondReport:
    """One Report2 variant: its template (None = main Report2), contract and PDF name."""

    template: Path | None
    branch_ids: tuple[int, ...] | None
    absent_media: frozenset[str]
    output_pdf_name: str


class AgReportPlanError(ValueError):
    """The registered education does not identify an AG report set."""


@dataclass(frozen=True)
class AgReportPlan:
    track: TrackTemplate | None

    @property
    def outputs(self) -> tuple[str, ...]:
        return (REPORT1, REPORT2) if self.track is None else (REPORT1, REPORT2, REPORT2_OTHER)

    @property
    def track_folder(self) -> Path | None:
        return None if self.track is None else Path(config.AG_HIGH_SCHOOL_TEMPLATE_DIR) / self.track.folder

    @property
    def second_reports(self) -> tuple[SecondReport, ...]:
        if self.track is None:
            return (SecondReport(None, None, frozenset(), REPORT2),)
        return (
            SecondReport(
                self.track_folder / REPORT2_TEMPLATE_NAME, self.track.branch_ids, TRACK_REPORT2_ABSENT_MEDIA, REPORT2
            ),
            SecondReport(self.track_folder / REPORT2_OTHER_TEMPLATE_NAME, None, frozenset(), REPORT2_OTHER),
        )

    def require_templates(self) -> None:
        """Fail before rendering anything when a track template is missing."""
        for report in self.second_reports:
            if report.template is not None and not report.template.is_file():
                raise FileNotFoundError(f"High school AG template is missing: {report.template}")


def plan_ag_reports(education_level: str | None, education_field: str | None) -> AgReportPlan:
    if education_level in (None, "first"):
        # Legacy students are first cycle by policy, even before their row is corrected.
        return AgReportPlan(None)
    if education_level != "second":
        raise AgReportPlanError(f"Unknown education level: {education_level!r}")
    track = HIGH_SCHOOL_TRACKS.get(canonical_education_field(education_field))
    if track is None:
        raise AgReportPlanError(
            "A second-cycle student needs a registered academic track (education_field) for the AG report."
        )
    return AgReportPlan(track)
