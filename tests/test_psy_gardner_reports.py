import hashlib
import re
import zipfile
from datetime import datetime

import pytest

from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, gardner

SUBSCALES = [subscale for subscale, _, _ in gardner.INTELLIGENCES.values()]


def _labels(*values):
    return dict(zip(SUBSCALES, values))


SAMPLE = _labels(40, 32, 46, 28, 22, 42, 36, 30)  # visual, verbal, logical, bodily, musical, inter, intra, nature


def test_top_three_and_pairs():
    scores = gardner.score(SAMPLE)
    assert scores.top == ("logical", "inter", "visual")
    assert scores.pairs == ("PAIR-logical-visual",)


def test_ties_follow_workbook_order_and_no_pair_gives_pair_none():
    scores = gardner.score(_labels(*([30] * 8)))
    assert scores.top == ("visual", "verbal", "logical")
    assert scores.pairs == ("PAIR-logical-visual", "PAIR-logical-verbal")
    assert gardner.score(_labels(50, 10, 10, 50, 50, 10, 10, 10)).pairs == ("PAIR-musical-visual",)
    assert gardner.score(_labels(10, 10, 10, 50, 50, 10, 10, 50)).pairs == ("PAIR-NONE",)


def test_placeholders_grow_by_one_alef():
    assert gardner.PLACEHOLDERS["visual"] == "سلاام"
    assert gardner.PLACEHOLDERS["nature"] == "سلااااااااام"


def _context(labels):
    return PsyReportContext(
        "PSY_GARDNER",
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
@pytest.mark.parametrize("labels", [SAMPLE, _labels(*([30] * 8)), _labels(50, 10, 50, 10, 50, 10, 50, 10)])
def test_templates_fill_without_placeholders_and_with_eight_distinct_tubes(tmp_path, labels):
    report, summary = gardner.build_plans(_context(labels))
    for plan in (report, summary):
        path = plan.fill(TEMPLATE_DIR, tmp_path)
        texts = _texts(path)
        assert not any(re.fullmatch(r"سلا{2,}م", text) for text in texts)
        assert not set(gardner.LABELS) & set(texts)
    with zipfile.ZipFile(tmp_path / "PSY_GARDNER_Report.docx") as archive:
        tubes = [archive.read(n) for n in archive.namelist() if n.startswith("word/media/psy_chart_")]
        rels = archive.read("word/_rels/document.xml.rels").decode()
    assert len(tubes) == 8 and rels.count("media/psy_chart_") == 8
    assert len({hashlib.md5(t).hexdigest() for t in tubes}) == 8  # one colour per intelligence
