import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from lxml import etree

from helper.office.word_helper import (
    _copy_file_without_overwrite,
    _keep_report5_factor_headers_together,
    _let_report5_factor_content_split,
    _paginate_report5_safety_sections,
    _preserve_report5_diagnostic_docx,
    _preserve_report5_diagnostic_pdf,
    repair_level_callouts,
)

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = f'xmlns:w="{W}"'
MARKER = "در صورت مشاهده نشانه‌های خطر فوری"


def _document(body: str):
    return etree.ElementTree(etree.fromstring(f"<w:document {NS}><w:body>{body}</w:body></w:document>"))


def _has_property(paragraph, name):
    return paragraph.find(f"{{{W}}}pPr/{{{W}}}{name}") is not None


def test_keeps_factor_goal_paragraph_with_its_safety_callout():
    tree = _document(
        "<w:tbl><w:tr><w:tc>"
        "<w:p><w:r><w:t>هدف این سطح</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>level goal</w:t></w:r></w:p>"
        f"<w:tbl><w:tr><w:tc><w:p><w:r><w:t>{MARKER}</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
        "</w:tc></w:tr></w:tbl>"
    )

    _paginate_report5_safety_sections(tree)

    goal = tree.getroot().xpath(".//w:p[w:r/w:t='level goal']", namespaces={"w": W})[0]
    assert _has_property(goal, "keepNext")
    assert not _has_property(goal, "pageBreakBefore")
    assert MARKER in "".join(tree.getroot().xpath(".//w:t/text()", namespaces={"w": W}))


def test_leaves_front_matter_safety_protocol_and_factor_breaks_unchanged():
    tree = _document(
        f"<w:tbl><w:tr><w:tc><w:p><w:r><w:t>{MARKER}</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
        '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
        "<w:tbl><w:tr><w:tc>"
        "<w:p><w:r><w:t>هدف این سطح</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>level goal</w:t></w:r></w:p>"
        f"<w:tbl><w:tr><w:tc><w:p><w:r><w:t>{MARKER}</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
        "</w:tc></w:tr></w:tbl>"
        '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
    )

    _paginate_report5_safety_sections(tree)

    goal = tree.getroot().xpath(".//w:p[w:r/w:t='level goal']", namespaces={"w": W})[0]
    assert _has_property(goal, "keepNext")
    assert len(tree.getroot().xpath('.//w:br[@w:type="page"]', namespaces={"w": W})) == 2
    assert len(tree.getroot().xpath(".//w:pageBreakBefore", namespaces={"w": W})) == 0


def test_keeps_report5_factor_banner_and_status_rows_together_idempotently():
    tree = _document(
        "<w:tbl><w:tr><w:tc><w:tcPr><w:shd w:fill='F08A24'/></w:tcPr>"
        "<w:p><w:r><w:t>factor banner</w:t></w:r></w:p></w:tc></w:tr>"
        "<w:tr><w:tc><w:tcPr><w:shd w:fill='1F2A44'/></w:tcPr>"
        "<w:p><w:r><w:t>وضعیت: شدید</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>اولویت مداخله: زیاد</w:t></w:r></w:p>"
        "</w:tc></w:tr></w:tbl>"
        "<w:tbl><w:tr><w:tc><w:tcPr><w:shd w:fill='F08A24'/></w:tcPr>"
        "<w:p><w:r><w:t>not a factor status table</w:t></w:r></w:p>"
        "</w:tc></w:tr></w:tbl>"
    )

    _keep_report5_factor_headers_together(tree)
    _keep_report5_factor_headers_together(tree)

    factor = tree.getroot().xpath(".//w:tbl[.//w:t[contains(., 'وضعیت:')]]", namespaces={"w": W})[0]
    paragraphs = factor.xpath("./w:tr[position() <= 2]//w:p", namespaces={"w": W})
    assert len(paragraphs) == 3
    assert all(_has_property(paragraph, "keepNext") for paragraph in paragraphs)
    assert len(factor.xpath(".//w:keepNext", namespaces={"w": W})) == 3
    unrelated = tree.getroot().xpath(".//w:tbl[.//w:t='not a factor status table']//w:p", namespaces={"w": W})[0]
    assert not _has_property(unrelated, "keepNext")
    assert "factor banner" in "".join(tree.getroot().xpath(".//w:t/text()", namespaces={"w": W}))


EMPTY_CALLOUT = (
    "<w:tbl><w:tblPr><w:tblW w:w='9000' w:type='dxa'/></w:tblPr>"
    "<w:tblGrid><w:gridCol w:w='9000'/></w:tblGrid>"
    "<w:tr><w:tc><w:tcPr><w:shd w:val='clear' w:color='auto' w:fill='FDF1E7'/></w:tcPr></w:tc></w:tr></w:tbl>"
)


def _factor_header(title="fabricated factor"):
    def cell(fill, text, span=1):
        grid = f"<w:gridSpan w:val='{span}'/>" if span > 1 else ""
        return (
            f"<w:tc><w:tcPr><w:tcW w:w='{3400 * span}' w:type='dxa'/>{grid}"
            f"<w:shd w:val='clear' w:color='auto' w:fill='{fill}'/></w:tcPr>"
            f"<w:p><w:r><w:rPr><w:color w:val='FFFFFF'/></w:rPr><w:t>{text}</w:t></w:r></w:p></w:tc>"
        )

    return (
        "<w:tbl><w:tblPr><w:bidiVisual/><w:tblW w:w='10200' w:type='dxa'/><w:tblLayout w:type='fixed'/></w:tblPr>"
        "<w:tblGrid><w:gridCol w:w='3400'/><w:gridCol w:w='3400'/><w:gridCol w:w='3400'/></w:tblGrid>"
        f"<w:tr>{cell('F08A24', 'icon')}{cell('F08A24', title, 2)}</w:tr>"
        f"<w:tr>{cell('1F2A44', 'وضعیت: متوسط')}{cell('1F2A44', 'اولویت مداخله: زیاد')}"
        f"{cell('1F2A44', 'نمره: ۵ از ۱۰')}</w:tr></w:tbl>"
    )


def _factor_content(lead=EMPTY_CALLOUT, trail=EMPTY_CALLOUT):
    return (
        "<w:tbl><w:tblPr><w:bidiVisual/><w:tblW w:w='10200' w:type='dxa'/></w:tblPr>"
        "<w:tblGrid><w:gridCol w:w='10200'/></w:tblGrid><w:tr><w:tc><w:tcPr><w:tcW w:w='10200' w:type='dxa'/></w:tcPr>"
        f"{lead}<w:p><w:pPr><w:keepNext/></w:pPr><w:r><w:t>تصویر وضعیت</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>fabricated situation text</w:t></w:r></w:p>"
        "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>dialogue sample</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
        "<w:p><w:pPr><w:keepNext/></w:pPr><w:r><w:t>هدف این سطح</w:t></w:r></w:p>"
        f"<w:p><w:r><w:t>fabricated level goal</w:t></w:r></w:p>{trail}"
        "</w:tc></w:tr></w:tbl>"
    )


def _factor_section(title="fabricated factor", **content):
    return (
        _factor_header(title)
        + "<w:p><w:r><w:t>fabricated factor label</w:t></w:r></w:p>"
        + _factor_content(**content)
        + '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
    )


def _invalid_cells(root):
    invalid = []
    for cell in root.iter(f"{{{W}}}tc"):
        blocks = [child for child in cell if child.tag != f"{{{W}}}tcPr"]
        if not blocks or blocks[-1].tag != f"{{{W}}}p":
            invalid.append(cell)
    return invalid


def test_level_callout_repair_drops_empty_callouts_and_closes_cells_idempotently():
    tree = _document(_factor_section(trail=EMPTY_CALLOUT + EMPTY_CALLOUT))
    root = tree.getroot()
    assert _invalid_cells(root)

    repair_level_callouts(tree)
    once = etree.tostring(root)
    repair_level_callouts(tree)

    assert etree.tostring(root) == once
    assert not _invalid_cells(root)
    assert not root.xpath(".//w:tc[not(*[not(self::w:tcPr)])]", namespaces={"w": W})
    texts = "".join(root.xpath(".//w:t/text()", namespaces={"w": W}))
    for kept in ("dialogue sample", "fabricated level goal", "وضعیت: متوسط", "اولویت مداخله: زیاد"):
        assert kept in texts
    content = root.xpath("./w:body/w:tbl", namespaces={"w": W})[1]
    assert len(content.xpath(".//w:tbl", namespaces={"w": W})) == 1  # only the dialogue sample remains


def test_level_callout_repair_keeps_safety_callout_and_adds_closing_paragraph():
    safety = (
        "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>پروتکل ایمنی</w:t></w:r></w:p>"
        f"<w:p><w:r><w:t>{MARKER}</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
    )
    tree = _document(_factor_section(trail=safety))

    repair_level_callouts(tree)
    _paginate_report5_safety_sections(tree)

    content = tree.getroot().xpath("./w:body/w:tbl", namespaces={"w": W})[1]
    cell = content.find(f"{{{W}}}tr/{{{W}}}tc")
    blocks = [child for child in cell if child.tag != f"{{{W}}}tcPr"]
    assert MARKER in "".join(blocks[-2].itertext())
    assert blocks[-1].tag == f"{{{W}}}p" and not "".join(blocks[-1].itertext())
    goal = tree.getroot().xpath(".//w:p[w:r/w:t='fabricated level goal']", namespaces={"w": W})[0]
    assert _has_property(goal, "keepNext")


def test_factor_content_first_paragraph_releases_only_its_own_keep_next():
    tree = _document(
        _factor_section()
        + "<w:tbl><w:tr><w:tc><w:p><w:pPr><w:keepNext/></w:pPr><w:r><w:t>unrelated table</w:t></w:r></w:p>"
        "</w:tc></w:tr></w:tbl>"
    )

    _let_report5_factor_content_split(tree)
    _let_report5_factor_content_split(tree)

    root = tree.getroot()
    heading = root.xpath(".//w:p[w:r/w:t='تصویر وضعیت']", namespaces={"w": W})[0]
    goal_heading = root.xpath(".//w:p[w:r/w:t='هدف این سطح']", namespaces={"w": W})[0]
    unrelated = root.xpath(".//w:p[w:r/w:t='unrelated table']", namespaces={"w": W})[0]
    assert not _has_property(heading, "keepNext")
    assert _has_property(goal_heading, "keepNext")
    assert _has_property(unrelated, "keepNext")


TEMPLATE = Path(__file__).resolve().parents[1] / "report_templates" / "scl" / "Report5.docx"


def _soffice():
    for candidate in (
        os.environ.get("AG_LIBREOFFICE_PATH"),
        shutil.which("soffice"),
        "/opt/libreoffice26.8/program/soffice",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


@pytest.mark.private_docx
@pytest.mark.skipif(_soffice() is None or not TEMPLATE.is_file(), reason="needs LibreOffice and the Report5 template")
def test_libreoffice_builds_every_factor_header_table_after_repair(tmp_path):
    """Fabricated reproducer of the real failure: without the repair LibreOffice
    lays these header cells out as plain paragraphs (banner lost, status stacked)."""
    sections = "".join(
        _factor_section(f"fabricated factor {index}", lead=lead, trail=trail)
        for index, (lead, trail) in enumerate(
            [(EMPTY_CALLOUT, EMPTY_CALLOUT), ("", EMPTY_CALLOUT), (EMPTY_CALLOUT * 2, EMPTY_CALLOUT * 3)]
        )
    )
    docx = tmp_path / "Report5Fabricated.docx"
    with zipfile.ZipFile(TEMPLATE) as source, zipfile.ZipFile(docx, "w", zipfile.ZIP_DEFLATED) as target:
        for item in source.infolist():
            data = source.read(item.filename)
            if item.filename == "word/document.xml":
                root = etree.fromstring(data)
                body = root.find(f"{{{W}}}body")
                section = body.find(f"{{{W}}}sectPr")
                for child in list(body):
                    body.remove(child)
                for child in etree.fromstring(f"<w:body {NS}>{sections}</w:body>"):
                    body.append(child)
                body.append(section)
                tree = etree.ElementTree(root)
                repair_level_callouts(tree)
                _let_report5_factor_content_split(tree)
                data = etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)
            target.writestr(item, data)

    profile = tmp_path / "profile"
    subprocess.run(
        [
            _soffice(),
            f"-env:UserInstallation={profile.as_uri()}",
            "--headless",
            "--convert-to",
            "odt",
            "--outdir",
            str(tmp_path),
            str(docx),
        ],
        check=True,
        capture_output=True,
        timeout=240,
    )
    with zipfile.ZipFile(tmp_path / "Report5Fabricated.odt") as odt:
        content = etree.fromstring(odt.read("content.xml"))
    text_ns = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"
    status = [p for p in content.iter(f"{{{text_ns}}}p") if "".join(p.itertext()).startswith("وضعیت:")]
    assert len(status) == 3
    for paragraph in status:
        assert any(etree.QName(a).localname == "table-cell" for a in paragraph.iterancestors())


def test_report5_diagnostic_docx_preservation_is_disabled_by_default(tmp_path, monkeypatch):
    source = tmp_path / "Report5SYNTHETIC.docx"
    source.write_bytes(b"exact generated DOCX bytes")
    diagnostic_dir = tmp_path / "private-diagnostics"
    monkeypatch.delenv("AG_REPORT5_DIAGNOSTIC_PRESERVE_DOCX", raising=False)
    monkeypatch.setenv("AG_REPORT5_DIAGNOSTIC_DIR", str(diagnostic_dir))

    assert _preserve_report5_diagnostic_docx(source) is None
    assert not diagnostic_dir.exists()
    assert source.read_bytes() == b"exact generated DOCX bytes"


def test_report5_diagnostic_docx_and_pdf_are_captured_uniquely(tmp_path, monkeypatch):
    source_docx = tmp_path / "Report5SYNTHETIC.docx"
    source_pdf = tmp_path / "Report5.pdf"
    source_docx.write_bytes(b"exact generated DOCX bytes")
    source_pdf.write_bytes(b"%PDF-matching generated PDF")
    diagnostic_dir = tmp_path / "private-diagnostics"
    monkeypatch.setenv("AG_REPORT5_DIAGNOSTIC_PRESERVE_DOCX", "1")
    monkeypatch.setenv("AG_REPORT5_DIAGNOSTIC_DIR", str(diagnostic_dir))

    first = _preserve_report5_diagnostic_docx(source_docx)
    assert first is not None
    assert first.read_bytes() == source_docx.read_bytes()
    matching_pdf = _preserve_report5_diagnostic_pdf(source_pdf, first)
    assert matching_pdf == first.with_suffix(".pdf")
    assert matching_pdf.read_bytes() == source_pdf.read_bytes()

    second = _preserve_report5_diagnostic_docx(source_docx)
    assert second is not None and second != first
    assert first.read_bytes() == b"exact generated DOCX bytes"
    assert len(list(diagnostic_dir.glob("*.docx"))) == 2
    assert len(list(diagnostic_dir.glob("*.pdf"))) == 1


def test_diagnostic_copy_refuses_to_overwrite_existing_file(tmp_path):
    source = tmp_path / "source.docx"
    destination = tmp_path / "diagnostics" / "existing.docx"
    source.write_bytes(b"new bytes")
    destination.parent.mkdir()
    destination.write_bytes(b"existing bytes")

    with pytest.raises(FileExistsError):
        _copy_file_without_overwrite(source, destination)

    assert destination.read_bytes() == b"existing bytes"
