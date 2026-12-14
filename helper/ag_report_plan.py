"""Which AG report set a student gets, decided only by the registered education.

First cycle (and every legacy student) receives the accepted two-PDF set. A
second-cycle student receives three PDFs: Report1, a Report2 limited to the
student's own registered track, and the full guidance report as Report2Other.
The track comes from ``education_field`` alone, never from recommendation results.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import config
from helper.student_education import TECHNICAL_VOCATIONAL, canonical_education_field

REPORT1 = "Report1.pdf"
REPORT2 = "Report2.pdf"
REPORT2_OTHER = "Report2Other.pdf"


@dataclass(frozen=True)
class TrackTemplate:
    folder: str
    branch_ids: tuple[int, ...]
    sha256: str  # of the reviewed reference template; recorded for verification outside CI


# Canonical Report2 BranchIds (see helper.diagram.ag_report2.report.BRANCHES).
HIGH_SCHOOL_TRACKS = {
    "experimental": TrackTemplate("tajrobi", (1,), "faff579278d32e0908777e229de6351c433cda89ecabb3c611bed89532415169"),
    "mathematics": TrackTemplate("riazi", (2,), "cfcad394184498228221c04344cda5abaa0be24583444648ed20d528f87faf39"),
    "humanities": TrackTemplate("ensani", (3,), "4f2331b9be72ff4c42a585df6e03e5e9ff41092f5ee6be777ff1349edeccbaae"),
    TECHNICAL_VOCATIONAL: TrackTemplate(
        "fani", (4, 5, 6, 7), "e66b929f490c01a98b2d48915177a72f2ea0a2d4ebbf1e5f2322d48b2b642169",
    ),
}

# Template contract of the track files: they keep the domain bar chart, the 18
# domain gauges, the logo and their own branches' field tables, and intentionally
# omit the branch-fit chart, the field scatter chart and the branch-state texts.
TRACK_REPORT2_ABSENT_MEDIA = frozenset({"image7.png", "image58.png"})


class AgReportPlanError(ValueError):
    """The registered education does not identify an AG report set."""


@dataclass(frozen=True)
class AgReportPlan:
    track: TrackTemplate | None

    @property
    def outputs(self) -> tuple[str, ...]:
        return (REPORT1, REPORT2) if self.track is None else (REPORT1, REPORT2, REPORT2_OTHER)

    @property
    def track_template(self) -> Path | None:
        if self.track is None:
            return None
        return Path(config.AG_HIGH_SCHOOL_TEMPLATE_DIR) / self.track.folder / "Report2.docx"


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
