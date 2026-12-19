import re
import shutil
from pathlib import Path
from zipfile import ZipFile

from lxml import etree

from helper.office.word_helper import (
    _REPORT5_ADVICE_PREFIXES,
    _apply_report5_advice_selection,
    generate_fifth_report_documents,
)
from scheduler.scheduler import REPORT5_ADVICE_PREFIX_BY_CALC_KEY, select_report5_advice

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": W}
TEMPLATES = Path(__file__).resolve().parents[1] / "report_templates" / "scl"


def _w(tag):
    return f"{{{W}}}{tag}"


def _paragraph(text):
    paragraph = etree.Element(_w("p"))
    run = etree.SubElement(paragraph, _w("r"))
    etree.SubElement(run, _w("t")).text = text
    return paragraph


def test_advice_level_selection_covers_legacy_factor_aliases_and_all_levels():
    keys = list(REPORT5_ADVICE_PREFIX_BY_CALC_KEY)
    scores = {key: (index % 4) + 0.25 for index, key in enumerate(keys)}
    scores["study_problem"] = 2.25
    selected = select_report5_advice(scores)

    assert len(selected) == 15
    assert "study_problem" not in selected
    assert selected["drug_addicion"] == "addictionadvice1"
    assert selected["truma"] == "Trumaadvice3"
    assert {label[-1] for label in selected.values()} == {"1", "2", "3", "4"}


def test_report5_advice_selection_preserves_chosen_nested_content_and_cleans_markers():
    document = etree.ElementTree(etree.Element(_w("document")))
    body = etree.SubElement(document.getroot(), _w("body"))
    selected = {}
    expected_content = {}

    for factor_index, prefix in enumerate(_REPORT5_ADVICE_PREFIXES):
        cell = etree.SubElement(etree.SubElement(etree.SubElement(body, _w("tbl")), _w("tr")), _w("tc"))
        chosen_level = factor_index % 4 + 1
        selected[f"factor_{factor_index}"] = f"{prefix}{chosen_level}"
        for level in range(1, 5):
            marker = f"{prefix}{level}"
            cell.append(_paragraph(marker))
            content = etree.SubElement(cell, _w("p"))
            etree.SubElement(etree.SubElement(content, _w("r")), _w("t")).text = f"rtl-content-{factor_index}-{level}"
            if factor_index == 0 and level == chosen_level:
                nested = etree.SubElement(cell, _w("tbl"))
                nested_cell = etree.SubElement(etree.SubElement(nested, _w("tr")), _w("tc"))
                nested_cell.append(_paragraph("nested-selected-table"))
            cell.append(_paragraph(marker))
            if level == chosen_level:
                expected_content[factor_index] = f"rtl-content-{factor_index}-{level}"

    _apply_report5_advice_selection(document, selected)
    text = "".join(document.getroot().itertext())
    assert not re.search(r"(?i)(?:" + "|".join(map(re.escape, _REPORT5_ADVICE_PREFIXES)) + r")[1-4]", text)
    for factor_index, prefix in enumerate(_REPORT5_ADVICE_PREFIXES):
        for level in range(1, 5):
            content = f"rtl-content-{factor_index}-{level}"
            assert (content in text) is (level == factor_index % 4 + 1)
    assert "nested-selected-table" in text


def test_supplied_templates_have_report5_advice_and_no_report3_advice_markers():
    marker = re.compile(r"(?i)(?:" + "|".join(map(re.escape, _REPORT5_ADVICE_PREFIXES)) + r")[1-4]")

    def package_text(path):
        with ZipFile(path) as archive:
            return "".join(
                archive.read(name).decode("utf-8", errors="ignore")
                for name in archive.namelist()
                if name.startswith("word/") and name.endswith(".xml")
            )

    report3_text = package_text(TEMPLATES / "Report3.docx")
    report5_text = package_text(TEMPLATES / "Report5.docx")
    assert marker.search(report3_text) is None
    counts = {}
    with ZipFile(TEMPLATES / "Report5.docx") as archive:
        root = etree.fromstring(archive.read("word/document.xml"))
    for paragraph in root.xpath(".//w:p", namespaces=NS):
        text = "".join(paragraph.xpath(".//w:t/text()", namespaces=NS)).strip()
        if marker.fullmatch(text):
            counts[text] = counts.get(text, 0) + 1
    assert len(counts) == 60
    assert set(counts.values()) == {2}
    assert marker.search(report5_text)
    with ZipFile(TEMPLATES / "Report5.docx") as archive:
        document_text = "".join(
            etree.fromstring(archive.read("word/document.xml")).xpath(".//w:t/text()", namespaces=NS)
        ).lower()
    assert all(f"study{name}" in document_text for name in ("statefast", "interfast", "scorefast"))
    assert "studyadvice" not in document_text
    assert not re.search(r"studyfast[1-4]", document_text)


def test_report5_generator_keeps_advice_and_fast_blocks_independently(tmp_path, monkeypatch):
    template = TEMPLATES / "Report5.docx"
    scores = {key: (index % 4) + 0.25 for index, key in enumerate(REPORT5_ADVICE_PREFIX_BY_CALC_KEY)}
    selected = select_report5_advice(scores)
    fast_prefixes = (
        "addict",
        "body",
        "sleep",
        "future",
        "game",
        "study",
        "anx",
        "dep",
        "ocd",
        "motive",
        "conf",
        "ptsd",
        "adhd",
        "family",
        "interp",
        "ideal",
    )
    needed = [f"{prefix}fast2" for prefix in fast_prefixes]
    unneeded = [f"{prefix}fast{level}" for prefix in fast_prefixes for level in (1, 3, 4)]
    user_info = {key: "نمونه" for key in ("studentname", "instname", "conname", "#name", "#con_name", "#inst_name")}
    for prefix in fast_prefixes:
        user_info.update({f"{prefix}statefast": "معتدل", f"{prefix}interfast": "کم", f"{prefix}scorefast": "۵"})

    with ZipFile(template) as archive:
        source_root = etree.fromstring(archive.read("word/document.xml"))

    def block_text(root, label):
        matches = []
        for paragraph in root.xpath(".//w:p", namespaces=NS):
            if "".join(paragraph.xpath(".//w:t/text()", namespaces=NS)).strip() == label:
                matches.append(paragraph)
        parent = matches[0].getparent()
        start, end = parent.index(matches[0]), parent.index(matches[1])
        return "".join("".join(node.itertext()) for node in list(parent)[start + 1 : end]).strip()

    selected_advice_text = {label: block_text(source_root, label) for label in selected.values()}
    selected_fast_text = block_text(source_root, "addictfast2")
    output = tmp_path / "generated.docx"
    monkeypatch.setattr(
        "helper.office.word_helper.convert_docx_to_pdf",
        lambda docx, pdf: shutil.copyfile(docx, output),
    )
    user_dir = tmp_path / "user"
    user_dir.mkdir()
    generate_fifth_report_documents(
        user_dir,
        user_info,
        [],
        [],
        "synthetic",
        needed,
        unneeded,
        selected_advice=selected,
    )

    with ZipFile(output) as archive:
        generated = etree.fromstring(archive.read("word/document.xml"))
    generated_text = "".join(generated.xpath(".//w:t/text()", namespaces=NS))
    assert not re.search(r"(?i)(?:" + "|".join(map(re.escape, _REPORT5_ADVICE_PREFIXES)) + r")[1-4]", generated_text)
    assert not re.search(
        r"(?:addict|body|sleep|future|game|anx|dep|ocd|motive|conf|ptsd|adhd|family|interp|ideal)fast[1-4]",
        generated_text,
    )
    for content in selected_advice_text.values():
        assert content and content in generated_text
    assert selected_fast_text and selected_fast_text in generated_text
