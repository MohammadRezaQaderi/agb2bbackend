import re
import zipfile
from datetime import datetime

import pytest

from helper.psy_reports import TEMPLATE_DIR, PsyAttempt, PsyReportContext, PsyStudent, mbti


def _labels(e=25, i=10, s=9, n=18, t=8, f=15, j=15, p=15):
    return {"E": e, "I": i, "S": s, "N": n, "T": t, "F": f, "J": j, "P": p}


def test_type_and_strengths():
    scores = mbti.score(_labels())
    assert scores.type == "ENFP"
    assert scores.winner_pct["EI"] == pytest.approx(71.43, abs=0.01)
    assert scores.strength == {"EI": 2, "SN": 2, "TF": 2, "JP": 1}


@pytest.mark.parametrize("pct, strength", [(50, 1), (59, 1), (60, 2), (74, 2), (75, 3), (100, 3)])
def test_strength_bands(pct, strength):
    assert mbti.score(_labels(e=pct, i=100 - pct)).strength["EI"] == strength


def test_exact_ties_go_to_i_n_f_p():
    assert mbti.score(_labels(e=10, i=10, s=5, n=5, t=7, f=7, j=3, p=3)).type == "INFP"


def _context(labels):
    return PsyReportContext("PSY_MBTI", PsyStudent("دانش‌آموز آزمون", "دهم"), PsyAttempt(labels, datetime(2026, 11, 20)))


def _texts(path):
    with zipfile.ZipFile(path) as archive:
        xml = archive.read("word/document.xml").decode()
    return [
        "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p)).strip()
        for p in re.findall(r"<w:p[ >].*?</w:p>", xml, flags=re.S)
    ]


@pytest.mark.parametrize(
    "labels",
    [
        _labels(),
        _labels(e=5, i=30, s=25, n=2, t=25, f=3, j=28, p=2),
        _labels(e=17, i=17, s=14, n=14),
    ],
)
@pytest.mark.private_docx
def test_templates_fill_with_one_type_and_four_preferences(tmp_path, labels):
    scores = mbti.score(labels)
    for plan in mbti.build_plans(_context(labels)):
        assert plan.keep == {scores.type, *(f"{scores.winner[d]}{scores.strength[d]}" for d in mbti.DIMENSIONS)}
        texts = _texts(plan.fill(TEMPLATE_DIR, tmp_path))
        assert mbti.TYPE_PLACEHOLDER not in texts
        assert scores.type in texts  # the large type-code slot
        others = set(mbti.TYPES) - {scores.type}
        assert not others & set(texts)
        assert not any(re.fullmatch(r"[EISNTFJP]\d", text) for text in texts)
        assert len(plan.media) == 4
