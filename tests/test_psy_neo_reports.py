import itertools
import re
import zipfile
from datetime import datetime

import pytest

from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, neo

FACTORS = ("Extraversion", "Agreeableness", "Neuroticism", "Conscientiousness", "Openness")


def _labels(e=24, a=24, n=24, c=24, o=24):
    return dict(zip(FACTORS, (e, a, n, c, o)))


# 32/48 = 66.7%, which is above 66%, so it is H.
@pytest.mark.parametrize("raw, band", [(0, "L"), (15, "L"), (16, "M"), (31, "M"), (32, "H"), (48, "H")])
def test_bands(raw, band):
    assert neo.score(_labels(e=raw)).band["E"] == band


def test_combinations_follow_priority_and_stop_at_two():
    scores = neo.score(_labels(e=10, a=40, c=40, o=40))  # matches CO-HH, EO-LH (EA needs E high)
    assert scores.combinations == ("CO-HH", "EO-LH")
    assert neo.score(_labels()).combinations == ("COMBO-NONE",)
    assert neo.score(_labels(e=40, a=40, c=40, o=40, n=40)).combinations == ("CO-HH", "EA-HH")


def _context(labels):
    return PsyReportContext(
        "PSY_NEO",
        PsyStudent("دانش‌آموز آزمون", "دهم", "موسسهٔ آزمون", "مشاور آزمون"),
        PsyAttempt(labels, datetime(2026, 11, 20)),
    )


def _texts(path):
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml").decode()
    return [
        "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p)).strip()
        for p in re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S)
    ]


@pytest.mark.private_docx
@pytest.mark.parametrize("values", list(itertools.product((5, 40), repeat=5))[::5])
def test_templates_fill_and_keep_one_result_per_factor(tmp_path, values):
    report, summary = neo.build_plans(_context(_labels(*values)))
    texts = _texts(report.fill(TEMPLATE_DIR, tmp_path))
    assert sum(text.startswith("🎯  نتیجهٔ تو:") for text in texts) == 5
    assert "نام و نام خانوادگی: دانش‌آموز آزمون" in texts
    assert not any(text.startswith("#") for text in texts)
    summary_texts = _texts(summary.fill(TEMPLATE_DIR, tmp_path))
    for text_list in (texts, summary_texts):
        for label in neo.LABELS:
            assert label not in text_list


def test_charts_replace_every_sample_image():
    report, summary = neo.build_plans(_context(_labels(10, 40, 30, 40, 38)))
    assert {"image4.png", "image5.png", "image7.png", "image9.png", "image11.png", "image13.png", "image15.png"} == set(
        report.media
    )
    assert len(summary.media) == 2
