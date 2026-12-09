"""Content-box borders of SCL Report3 and Report4 (fabricated data only)."""

import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from lxml import etree
from PIL import Image, ImageChops

from helper.office import scl_psshi, word_helper
from helper.office.word_helper import load_xml_file, remove_labeled_texts, repair_level_callouts

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
TEMPLATES = Path(__file__).resolve().parents[1] / "report_templates" / "scl"
ADVICE = (
    "addictionadvice",
    "bodyadvice",
    "Sleepadvice",
    "Wagefutureadvice",
    "Mobileadvice",
    "studyadvice",
    "Anxadvice",
    "Depadvice",
    "Ocdadvice",
    "Motadvice",
    "Confadvice",
    "Trumaadvice",
    "Adhdadvice",
    "Familyadvice",
    "Interadvice",
    "Idealadvice",
)
OUTLINE = ("top", "left", "bottom")
LIGHT, STRIPE_SIZE = "E5E7EB", 24

needs_templates = pytest.mark.skipif(
    not all((TEMPLATES / f"Report{n}.docx").is_file() for n in (3, 4)),
    reason="needs the SCL templates",
)


def _soffice() -> str | None:
    for candidate in (
        os.environ.get("AG_LIBREOFFICE_PATH"),
        shutil.which("soffice"),
        "/opt/libreoffice26.8/program/soffice",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


needs_libreoffice = pytest.mark.skipif(_soffice() is None, reason="needs LibreOffice")


def _template(report: int, folder: Path) -> etree._ElementTree:
    word_helper.unzip_word_file(TEMPLATES / f"Report{report}.docx", folder)
    return load_xml_file(folder / "word" / "document.xml")


def _filter(report: int, tree, level: int, challenge: str = "dep"):
    """The conditional filtering of each report, without the repair."""
    if report == 3:
        needed = [f"{name}{level}" for name in ADVICE]
        unneeded = [f"{name}{other}" for name in ADVICE for other in range(1, 5) if other != level]
        return remove_labeled_texts(tree, unneeded, needed)
    scl_psshi._filter_psshi_blocks(tree, {skill: level for skill in scl_psshi.PSSHI_SKILLS}, challenge)
    return tree


def _text(element) -> str:
    return "".join(node.text or "" for node in element.iter(f"{W}t"))


def _blocks(cell) -> list:
    return [child for child in cell if child.tag != f"{W}tcPr"]


def _borders(cell) -> dict[str, tuple[int, str]]:
    borders = cell.find(f"{W}tcPr/{W}tcBorders")
    return {
        etree.QName(edge).localname: (int(edge.get(f"{W}sz")), edge.get(f"{W}color"))
        for edge in (borders if borders is not None else ())
        if edge.get(f"{W}val") not in ("nil", "none")
    }


def _content_boxes(tree) -> list:
    """Cells with a thin light outline and a thick coloured stripe (stored as ``right`` in these RTL tables)."""
    return [
        cell
        for cell in tree.getroot().iter(f"{W}tc")
        if all(_borders(cell).get(edge) == (6, LIGHT) for edge in OUTLINE)
        and _borders(cell).get("right", (0, ""))[0] >= STRIPE_SIZE
    ]


def _cells_with_blocks_missing(tree) -> list:
    return [cell for cell in tree.getroot().iter(f"{W}tc") if not _blocks(cell) or _blocks(cell)[-1].tag != f"{W}p"]


@pytest.mark.private_docx
@needs_templates
@pytest.mark.parametrize("level", [1, 2, 3, 4])
@pytest.mark.parametrize("report, boxes", [(3, 16), (4, 8)])
def test_filtered_boxes_keep_borders_and_content(report, boxes, level, tmp_path):
    tree = _filter(report, _template(report, tmp_path), level)
    assert _cells_with_blocks_missing(tree)  # what LibreOffice cannot handle
    root = tree.getroot()
    properties = [etree.tostring(cell.find(f"{W}tcPr")) for cell in _content_boxes(tree)]
    text, drawings = _text(root), len(list(root.iter(f"{W}drawing")))
    assert len(properties) == boxes

    repair_level_callouts(tree)

    assert not _cells_with_blocks_missing(tree)
    assert [etree.tostring(cell.find(f"{W}tcPr")) for cell in _content_boxes(tree)] == properties
    assert all(_text(cell).strip() for cell in _content_boxes(tree))
    assert (_text(root), len(list(root.iter(f"{W}drawing")))) == (text, drawings)
    # A remaining callout always belongs to the student's level.
    assert all(_text(table).strip() for cell in _content_boxes(tree) for table in cell.iter(f"{W}tbl"))
    once = etree.tostring(root)
    repair_level_callouts(tree)
    assert etree.tostring(root) == once


@pytest.mark.private_docx
@needs_templates
def test_tables_outside_the_boxes_are_untouched(tmp_path):
    tree = _filter(3, _template(3, tmp_path), 3)
    tables = [
        t
        for t in tree.getroot().find(f"{W}body").iterchildren(f"{W}tbl")
        if not any(_blocks(c) == [] or _blocks(c)[-1].tag != f"{W}p" for c in t.iter(f"{W}tc"))
    ]
    before = [etree.tostring(table) for table in tables]
    assert len(before) > 50
    repair_level_callouts(tree)
    assert [etree.tostring(table) for table in tables] == before


def _convert(docx: Path, kind: str) -> Path:
    subprocess.run(
        [
            _soffice(),
            f"-env:UserInstallation={(docx.parent / 'profile').as_uri()}",
            "--headless",
            "--convert-to",
            kind,
            "--outdir",
            str(docx.parent),
            str(docx),
        ],
        check=True,
        capture_output=True,
        timeout=240,
    )
    return docx.with_suffix(f".{kind}")


def _lost_boxes(tree, docx: Path) -> list[str]:
    """Boxes whose text is not in a cell with the box's stripe colour after LibreOffice's import."""
    style, text = (
        "{urn:oasis:names:tc:opendocument:xmlns:style:1.0}",
        "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}",
    )
    table = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
    with zipfile.ZipFile(_convert(docx, "odt")) as odt:
        content = etree.fromstring(odt.read("content.xml"))
    styles = {item.get(f"{style}name"): etree.tostring(item).decode().upper() for item in content.iter(f"{style}style")}
    found: dict[str, list[str]] = {}
    for paragraph in content.iter(f"{text}p"):
        key = "".join("".join(paragraph.itertext()).split())
        cell = next(paragraph.iterancestors(f"{table}table-cell"), None)
        found.setdefault(key, []).append("" if cell is None else styles.get(cell.get(f"{table}style-name"), ""))
    lost = []
    for box in _content_boxes(tree):
        color = _borders(box)["right"][1]
        key = max(("".join(_text(p).split()) for p in box.iterchildren(f"{W}p")), key=len)
        if not any(f"#{color}" in css and f"#{LIGHT}" in css for css in found.get(key, ())):
            lost.append(key[:40])
    return lost


@pytest.mark.private_docx
@needs_templates
@needs_libreoffice
@pytest.mark.parametrize("report, level", [(3, 3), (3, 4), (4, 1), (4, 3)])
def test_libreoffice_keeps_outline_and_stripe_of_every_box(report, level, tmp_path):
    folder = tmp_path / "docx"
    tree = repair_level_callouts(_filter(report, _template(report, folder), level))
    word_helper.save_xml_to_file(tree, folder / "word" / "document.xml")
    docx = tmp_path / "Report.docx"
    word_helper.zip_word_folder(folder, docx)
    assert _lost_boxes(tree, docx) == []


@pytest.mark.private_docx
@needs_templates
def test_report3_generator_repairs_its_boxes(tmp_path, monkeypatch):
    template = _template(3, tmp_path / "template")
    labels = {f"{name}{level}" for name in ADVICE for level in range(1, 5)}
    parts = [template, *(load_xml_file(p) for p in (tmp_path / "template" / "word").glob("header*.xml"))]
    tokens = {token for part in parts for token in word_helper._report3_template_markers(part)} - labels
    roadmap = tmp_path / "roadmap.png"
    Image.new("RGB", (800, 900), "white").save(roadmap)
    output = tmp_path / "out.docx"
    monkeypatch.setattr(word_helper, "convert_docx_to_pdf", lambda docx, pdf: shutil.copyfile(docx, output))
    (tmp_path / "work").mkdir()
    word_helper.generate_third_report_documents(
        tmp_path / "work",
        {},
        "0",
        [],
        [],
        dict.fromkeys(tokens, "نمونه"),
        needed=sorted(label for label in labels if label.endswith("3")),
        unneeded=sorted(label for label in labels if not label.endswith("3")),
        roadmap_images=dict.fromkeys(("surface", "psych", "root"), roadmap),
    )
    _assert_valid_boxes(output, 16)


@pytest.mark.private_docx
@needs_templates
def test_report4_generator_repairs_its_boxes(tmp_path, monkeypatch):
    output = tmp_path / "out.docx"
    monkeypatch.setattr(scl_psshi, "convert_docx_to_pdf", lambda docx, pdf: shutil.copyfile(docx, output))
    counts = scl_psshi.bookmark_scl_object
    order = list(scl_psshi.PSYCH_FACTOR_TO_CHALLENGE)
    scl_psshi.generate_study_skills_report_documents(
        template_path=TEMPLATES / "Report4.docx",
        user_directory=tmp_path / "work",
        student_name="نمونه",
        consultant_name="نمونه",
        institute_name="نمونه",
        phone="0",
        logo_path=None,
        labels={skill: counts[skill]["count"] * 1.5 for skill in scl_psshi.PSSHI_SKILLS},
        psychological_order=order,
        psychological_scores={name: 3 - i / 2 for i, name in enumerate(order)},
        output_docx_name="Report4.docx",
        output_pdf_name="Report4.pdf",
    )
    _assert_valid_boxes(output, 8)


def _assert_valid_boxes(docx: Path, count: int) -> None:
    with zipfile.ZipFile(docx) as archive:
        tree = etree.ElementTree(etree.fromstring(archive.read("word/document.xml")))
    assert len(_content_boxes(tree)) == count
    assert not _cells_with_blocks_missing(tree)


def _box(paragraphs: int, color: str) -> str:
    """A fabricated box as filtering leaves it: hollow callouts around bulleted text."""
    border = "".join(f'<w:{edge} w:val="single" w:sz="6" w:space="0" w:color="{LIGHT}"/>' for edge in OUTLINE)
    hollow = (
        '<w:tbl><w:tblPr><w:tblW w:w="9000" w:type="dxa"/></w:tblPr><w:tblGrid><w:gridCol w:w="9000"/></w:tblGrid>'
        '<w:tr><w:tc><w:tcPr><w:tcW w:w="9000" w:type="dxa"/></w:tcPr></w:tc></w:tr></w:tbl>'
    )
    text = "".join(f"<w:p><w:r><w:t>• مورد نمونه {index}</w:t></w:r></w:p>" for index in range(paragraphs))
    return (
        '<w:tbl><w:tblPr><w:bidiVisual/><w:tblW w:w="10200" w:type="dxa"/><w:tblLayout w:type="fixed"/></w:tblPr>'
        '<w:tblGrid><w:gridCol w:w="10200"/></w:tblGrid><w:tr><w:tc><w:tcPr><w:tcW w:w="10200" w:type="dxa"/>'
        f'<w:tcBorders>{border}<w:right w:val="single" w:sz="36" w:space="0" w:color="{color}"/></w:tcBorders></w:tcPr>'
        f"{hollow}{text}{hollow}</w:tc></w:tr></w:tbl><w:p/>"
    )


@pytest.mark.private_docx
@needs_templates
@needs_libreoffice
@pytest.mark.skipif(shutil.which("pdftoppm") is None, reason="needs pdftoppm")
@pytest.mark.parametrize("paragraphs, pages", [(2, 1), (90, 2)])
def test_stripe_is_drawn_for_short_and_page_spanning_boxes(paragraphs, pages, tmp_path):
    folder = tmp_path / "docx"
    tree = _template(4, folder)
    body = tree.getroot().find(f"{W}body")
    section = body.find(f"{W}sectPr")
    for child in list(body):
        body.remove(child)
    body.extend(etree.fromstring(f'<w:body xmlns:w="{W[1:-1]}">{_box(paragraphs, "FF0000")}</w:body>'))
    body.append(section)
    repair_level_callouts(tree)
    word_helper.save_xml_to_file(tree, folder / "word" / "document.xml")
    docx = tmp_path / "Report.docx"
    word_helper.zip_word_folder(folder, docx)
    subprocess.run(["pdftoppm", "-r", "72", "-png", str(_convert(docx, "pdf")), str(tmp_path / "page")], check=True)

    stripes = []
    for path in sorted(tmp_path.glob("page*.png")):
        red, green, blue = Image.open(path).convert("RGB").split()
        mask = ImageChops.multiply(red.point(lambda v: 255 * (v > 200)), green.point(lambda v: 255 * (v < 90)))
        box = (
            ImageChops.multiply(mask, blue.point(lambda v: 255 * (v < 90))).crop((0, 70, red.width // 4, 780)).getbbox()
        )
        if box:
            stripes.append(box)
    assert len(stripes) >= pages
    assert all(right - left <= 8 for left, _, right, _ in stripes)  # a stripe on the left, not a filled area
