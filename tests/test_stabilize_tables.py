from lxml import etree

from helper.office.word_helper import stabilize_tables_after_page_breaks

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = (
    f'xmlns:w="{W}" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"'
)


def _document(body: str):
    return etree.ElementTree(etree.fromstring(f"<w:document {NS}><w:body>{body}</w:body></w:document>"))


ICON = (
    '<mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wp:inline/></w:drawing></mc:Choice>'
    '<mc:Fallback><w:pict/></mc:Fallback></mc:AlternateContent>'
)
TABLE = f"<w:tbl><w:tr><w:tc><w:p><w:r>{ICON}</w:r></w:p></w:tc></w:tr></w:tbl>"


def test_page_break_before_table_becomes_page_break_before_property():
    tree = _document(
        '<w:p><w:pPr><w:pStyle w:val="x"/><w:jc w:val="right"/></w:pPr>'
        '<w:r><w:br w:type="page"/></w:r></w:p>' + TABLE
    )
    stabilize_tables_after_page_breaks(tree)
    paragraph = tree.getroot().find(f"{{{W}}}body/{{{W}}}p")
    assert not [br for br in paragraph.iter(f"{{{W}}}br")]
    names = [etree.QName(child).localname for child in paragraph.find(f"{{{W}}}pPr")]
    assert names == ["pStyle", "pageBreakBefore", "jc"]


def test_inline_icon_wrapper_is_unwrapped_but_other_breaks_stay():
    tree = _document(
        '<w:p><w:r><w:t>text</w:t><w:br w:type="page"/></w:r></w:p>' + TABLE
        + '<w:p><w:r><w:br w:type="page"/></w:r></w:p><w:p><w:r><w:t>not a table</w:t></w:r></w:p>'
    )
    stabilize_tables_after_page_breaks(tree)
    root = tree.getroot()
    assert root.find(".//{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent") is None
    assert root.find(f".//{{{W}}}tc//{{{W}}}drawing") is not None
    breaks = [br for br in root.iter(f"{{{W}}}br") if br.get(f"{{{W}}}type") == "page"]
    assert len(breaks) == 2  # a paragraph with text, and a break not followed by a table, are untouched
