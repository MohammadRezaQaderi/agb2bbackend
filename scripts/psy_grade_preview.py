"""The anxiety summary of an invented student in each cycle, to check the Persian grade line on this computer.

    python -m scripts.psy_grade_preview <empty output folder>

It uses no database, queue, scheduler or Reports folder.
"""

import sys
from datetime import datetime
from pathlib import Path

from helper.office.word_helper import convert_docx_to_pdf
from helper.psy_reports import BUILDERS, TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent
from helper.psy_reports.context import subscale_ranges
from helper.student_education import education_title

PACKAGE = "PSY_ANX"
CASES = {"first": ("first", None), "second": ("second", "mathematics")}


def main(folder: str) -> int:
    out = Path(folder)
    if out.exists() and any(out.iterdir()):
        print("STOP: the output folder is not empty.")
        return 1
    middle = {key: (low + high) / 2 for key, (low, high) in subscale_ranges(PACKAGE).items()}
    for name, (level, field) in CASES.items():
        student = PsyStudent("دانش‌آموز آزمایشی", education_title(level, field), "مرکز آزمایشی", "مشاور آزمایشی")
        attempt = PsyAttempt(raw=middle, date=datetime(2026, 11, 20), answers={})
        plans = BUILDERS[PACKAGE](PsyReportContext(PACKAGE, student, attempt, ()))
        target = out / name
        target.mkdir(parents=True)
        docx = next(plan for plan in plans if plan.output.endswith("_Summary")).fill(TEMPLATE_DIR, target)
        convert_docx_to_pdf(docx, docx.with_suffix(".pdf"))
    print("PSY_PREVIEW OK")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    sys.exit(main(sys.argv[1]))
