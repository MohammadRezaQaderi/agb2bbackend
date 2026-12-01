from lxml import etree

from helper.office.scl_psshi import (
    MC_NS,
    PSSHI_SECTION_TITLES,
    _repair_psshi_level_legend,
    _separate_psshi_skill_banner_rows,
)
from helper.office.word_helper import stabilize_tables_after_page_breaks


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"


def test_psshi_banner_table_precedes_separator_and_content_table():
    body = etree.Element(f"{{{W}}}body")
    original_text = []
    for title in PSSHI_SECTION_TITLES:
        table = etree.SubElement(body, f"{{{W}}}tbl")
        properties = etree.SubElement(table, f"{{{W}}}tblPr")
        etree.SubElement(properties, f"{{{W}}}bidiVisual")
        grid = etree.SubElement(table, f"{{{W}}}tblGrid")
        etree.SubElement(grid, f"{{{W}}}gridCol", {f"{{{W}}}w": "1000"})
        for text, fill in ((title, "8A52C9"), ("two-column introduction", "F7F8FB"), ("selected advice", "F0EAF8")):
            row = etree.SubElement(table, f"{{{W}}}tr")
            cell = etree.SubElement(row, f"{{{W}}}tc")
            cell_properties = etree.SubElement(cell, f"{{{W}}}tcPr")
            etree.SubElement(cell_properties, f"{{{W}}}shd", {f"{{{W}}}fill": fill})
            paragraph = etree.SubElement(cell, f"{{{W}}}p")
            run = etree.SubElement(paragraph, f"{{{W}}}r")
            etree.SubElement(run, f"{{{W}}}t").text = text
            original_text.append(text)

    tree = etree.ElementTree(etree.Element(f"{{{W}}}document"))
    tree.getroot().append(body)
    _separate_psshi_skill_banner_rows(tree)
    stabilize_tables_after_page_breaks(tree)

    children = list(body)
    tables = [node for node in children if node.tag == f"{{{W}}}tbl"]
    assert len(tables) == 14
    assert ["".join(node.itertext()) for node in tree.iter(f"{{{W}}}t")] == original_text
    for index, title in enumerate(PSSHI_SECTION_TITLES):
        lead, content = tables[index * 2:index * 2 + 2]
        assert lead.tag == content.tag == f"{{{W}}}tbl"
        separator_nodes = children[children.index(lead) + 1:children.index(content)]
        assert separator_nodes and all(node.tag == f"{{{W}}}p" for node in separator_nodes)
        assert "".join(lead.itertext()) == title + "two-column introduction"
        assert "".join(content.itertext()) == "selected advice"
        assert etree.tostring(lead.find(f"{{{W}}}tblPr")) == etree.tostring(content.find(f"{{{W}}}tblPr"))
        assert etree.tostring(lead.find(f"{{{W}}}tblGrid")) == etree.tostring(content.find(f"{{{W}}}tblGrid"))
        assert lead.find(f".//{{{W}}}shd").get(f"{{{W}}}fill") == "8A52C9"
        assert content.find(f".//{{{W}}}shd").get(f"{{{W}}}fill") == "F0EAF8"


def test_psshi_level_legend_keeps_fallback_labels_in_original_order_and_page_flow():
    labels = ("مطلوب", "نیاز به توجه", "نیاز به تقویت", "نیاز جدی")
    fills = ("3BB273", "F2C14E", "F28C38", "E04848")
    body = etree.Element(f"{{{W}}}body")
    legend = etree.SubElement(body, f"{{{W}}}p")
    drawing_run = etree.SubElement(legend, f"{{{W}}}r")
    alternate = etree.SubElement(drawing_run, f"{{{MC_NS}}}AlternateContent")
    choice = etree.SubElement(alternate, f"{{{MC_NS}}}Choice", Requires="wps")
    drawing = etree.SubElement(choice, f"{{{W}}}drawing")
    inline = etree.SubElement(drawing, f"{{{WP}}}inline")
    etree.SubElement(inline, f"{{{WP}}}extent", cx="6076443", cy="360000")
    fallback = etree.SubElement(alternate, f"{{{MC_NS}}}Fallback")
    pict = etree.SubElement(fallback, f"{{{W}}}pict")
    textbox = etree.SubElement(pict, f"{{{W}}}txbxContent")
    for label in labels:
        paragraph = etree.SubElement(textbox, f"{{{W}}}p")
        ppr = etree.SubElement(paragraph, f"{{{W}}}pPr")
        etree.SubElement(ppr, f"{{{W}}}jc", {f"{{{W}}}val": "center"})
        run = etree.SubElement(paragraph, f"{{{W}}}r")
        rpr = etree.SubElement(run, f"{{{W}}}rPr")
        etree.SubElement(rpr, f"{{{W}}}b")
        etree.SubElement(rpr, f"{{{W}}}color", {f"{{{W}}}val": "FFFFFF"})
        etree.SubElement(rpr, f"{{{W}}}sz", {f"{{{W}}}val": "17"})
        etree.SubElement(run, f"{{{W}}}t").text = label
    page_break_run = etree.SubElement(legend, f"{{{W}}}r")
    etree.SubElement(page_break_run, f"{{{W}}}br", {f"{{{W}}}type": "page"})

    tree = etree.ElementTree(etree.Element(f"{{{W}}}document"))
    tree.getroot().append(body)
    _repair_psshi_level_legend(tree)

    table, break_paragraph = list(body)
    assert table.tag == f"{{{W}}}tbl"
    assert break_paragraph.tag == f"{{{W}}}p"
    assert break_paragraph.xpath('.//w:br[@w:type="page"]', namespaces={"w": W})
    cells = table.xpath("./w:tr/w:tc", namespaces={"w": W})
    assert ["".join(cell.xpath(".//w:t/text()", namespaces={"w": W})) for cell in cells] == list(labels)
    assert [cell.xpath("./w:tcPr/w:shd/@w:fill", namespaces={"w": W})[0] for cell in cells] == list(fills)
    assert all(cell.xpath(".//w:rPr/w:b", namespaces={"w": W}) for cell in cells)
    assert all(cell.xpath(".//w:rPr/w:color[@w:val='FFFFFF']", namespaces={"w": W}) for cell in cells)
    assert all(cell.xpath(".//w:rPr/w:sz[@w:val='17']", namespaces={"w": W}) for cell in cells)
