"""PSY package reports: scoring rules, template filling and PDF rendering."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from helper.psy_reports import (
    anx,
    coping,
    dep,
    eqiq,
    gardner,
    internet,
    mbti,
    motivation,
    needs,
    neo,
    ocd,
    parents,
    scl90,
    social,
    study,
)
from helper.psy_reports.context import PsyAttempt, PsyReportContext, PsyStudent
from helper.psy_reports.history import build_history_metadata, history_attempts
from helper.psy_reports.plan import DocumentPlan

TEMPLATE_DIR = Path(__file__).resolve().parents[2] / "report_templates" / "psy"

BUILDERS: dict[str, Callable[[PsyReportContext], list[DocumentPlan]]] = {
    anx.PACKAGE: anx.build_plans,
    dep.PACKAGE: dep.build_plans,
    internet.PACKAGE: internet.build_plans,
    motivation.PACKAGE: motivation.build_plans,
    needs.PACKAGE: needs.build_plans,
    social.PACKAGE: social.build_plans,
    coping.PACKAGE: coping.build_plans,
    ocd.PACKAGE: ocd.build_plans,
    study.PACKAGE: study.build_plans,
    neo.PACKAGE: neo.build_plans,
    mbti.PACKAGE: mbti.build_plans,
    gardner.PACKAGE: gardner.build_plans,
    scl90.PACKAGE: scl90.build_plans,
    eqiq.PACKAGE: eqiq.build_plans,
    parents.PACKAGE: parents.build_plans,
}

# File names served to students and advisors, per package (see helper/report_catalog.py).
REPORT_FILES: dict[str, dict[str, str]] = {
    anx.PACKAGE: {
        "report": "PSY_ANX_Report.pdf",
        "summary": "PSY_ANX_Summary.pdf",
        "protocols": "PSY_ANX_Protocols.pdf",
    },
    dep.PACKAGE: {
        "report": "PSY_DEP_Report.pdf",
        "summary": "PSY_DEP_Summary.pdf",
        "protocols": "PSY_DEP_Protocols.pdf",
    },
    internet.PACKAGE: {
        "report": "PSY_INTERNET_Report.pdf",
        "summary": "PSY_INTERNET_Summary.pdf",
        "protocols": "PSY_INTERNET_Protocols.pdf",
        "family": "PSY_INTERNET_Family.pdf",
    },
    motivation.PACKAGE: {
        "report": "PSY_MOTIVATION_Report.pdf",
        "summary": "PSY_MOTIVATION_Summary.pdf",
        "protocols": "PSY_MOTIVATION_Protocols.pdf",
        "family": "PSY_MOTIVATION_Family.pdf",
    },
    needs.PACKAGE: {
        "report": "PSY_NEEDS_Report.pdf",
        "summary": "PSY_NEEDS_Summary.pdf",
        "protocols": "PSY_NEEDS_Protocols.pdf",
        "family": "PSY_NEEDS_Family.pdf",
        "teacher": "PSY_NEEDS_Teacher.pdf",
    },
    social.PACKAGE: {
        "report": "PSY_SOCIAL_Report.pdf",
        "summary": "PSY_SOCIAL_Summary.pdf",
        "protocols": "PSY_SOCIAL_Protocols.pdf",
        "family": "PSY_SOCIAL_Family.pdf",
        "teacher": "PSY_SOCIAL_Teacher.pdf",
    },
    coping.PACKAGE: {
        "report": "PSY_COPING_STRATEGIES_Report.pdf",
        "summary": "PSY_COPING_STRATEGIES_Summary.pdf",
        "protocols": "PSY_COPING_STRATEGIES_Protocols.pdf",
    },
    ocd.PACKAGE: {
        "report": "PSY_OCD_Report.pdf",
        "summary": "PSY_OCD_Summary.pdf",
        "protocols": "PSY_OCD_Protocols.pdf",
        "parent": "PSY_OCD_Parent.pdf",
    },
    study.PACKAGE: {
        "report": "PSY_STUDY_SKILLS_Report.pdf",
        "summary": "PSY_STUDY_SKILLS_Summary.pdf",
    },
    neo.PACKAGE: {
        "report": "PSY_NEO_Report.pdf",
        "summary": "PSY_NEO_Summary.pdf",
    },
    mbti.PACKAGE: {
        "report": "PSY_MBTI_Report.pdf",
        "summary": "PSY_MBTI_Summary.pdf",
    },
    gardner.PACKAGE: {
        "report": "PSY_GARDNER_Report.pdf",
        "summary": "PSY_GARDNER_Summary.pdf",
    },
    scl90.PACKAGE: {
        "report": "PSY_SCL90_Report.pdf",
        "summary": "PSY_SCL90_Summary.pdf",
    },
    eqiq.PACKAGE: {
        "report": "PSY_EQ_IQ_Report.pdf",
        "summary": "PSY_EQ_IQ_Summary.pdf",
    },
    parents.PACKAGE: {
        "report": "PSY_PARENTS_Report.pdf",
        "summary": "PSY_PARENTS_Summary.pdf",
        "protocols": "PSY_PARENTS_Protocols.pdf",
        "family": "PSY_PARENTS_Family.pdf",
        "parent_guide": "PSY_PARENTS_ParentGuide.pdf",
        "student_guide": "PSY_PARENTS_StudentGuide.pdf",
    },
}


def has_reports(package_name: str) -> bool:
    return package_name in BUILDERS


def render_psy_reports(context: PsyReportContext, output_dir: Path | str) -> list[Path]:
    """Fill every template of the package, convert to PDF, then publish all at once."""
    from helper.office.word_helper import convert_docx_to_pdf

    builder = BUILDERS[context.package_name]
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    published = []
    with tempfile.TemporaryDirectory(prefix="psy-report-", dir=output_dir) as staging:
        staging_dir = Path(staging)
        staged = []
        for plan in builder(context):
            docx = plan.fill(TEMPLATE_DIR, staging_dir)
            pdf = docx.with_suffix(".pdf")
            convert_docx_to_pdf(docx, pdf)
            if not pdf.is_file() or pdf.stat().st_size == 0:
                raise RuntimeError(f"PSY report was not rendered: {pdf.name}")
            staged.append(pdf)
        for pdf in staged:
            target = output_dir / pdf.name
            os.replace(pdf, target)
            published.append(target)
    return published


__all__ = [
    "BUILDERS",
    "REPORT_FILES",
    "PsyAttempt",
    "PsyReportContext",
    "PsyStudent",
    "build_history_metadata",
    "has_reports",
    "history_attempts",
    "render_psy_reports",
]
