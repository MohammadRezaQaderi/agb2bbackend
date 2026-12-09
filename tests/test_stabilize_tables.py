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


def _body(tree):
    return tree.getroot().find(f"{{{W}}}body")


def _is_spacer(element) -> bool:
    return (
        element.tag == f"{{{W}}}p"
        and element.find(f"{{{W}}}r") is None
        and element.find(f"{{{W}}}pPr/{{{W}}}keepNext") is not None
        and element.find(f"{{{W}}}pPr/{{{W}}}spacing").get(f"{{{W}}}line") == "20"
    )


ICON = (
    '<mc:AlternateContent><mc:Choice Requires="wps"><w:drawing><wp:inline/></w:drawing></mc:Choice>'
    "<mc:Fallback><w:pict/></mc:Fallback></mc:AlternateContent>"
)
TABLE = f"<w:tbl><w:tr><w:tc><w:p><w:r>{ICON}</w:r></w:p></w:tc></w:tr></w:tbl>"
BREAK = '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'


def test_spacer_goes_between_page_break_paragraph_and_table():
    tree = _document(BREAK + TABLE)
    stabilize_tables_after_page_breaks(tree)
    first, spacer, table = list(_body(tree))
    assert first.find(f".//{{{W}}}br") is not None  # the break itself is left as Word wrote it
    assert _is_spacer(spacer)
    assert table.tag == f"{{{W}}}tbl"


def test_spacer_goes_between_adjacent_tables_and_after_page_break_before_paragraph():
    tree = _document(TABLE + TABLE + "<w:p><w:pPr><w:pageBreakBefore/></w:pPr><w:r/></w:p>" + TABLE)
    stabilize_tables_after_page_breaks(tree)
    kinds = ["spacer" if _is_spacer(e) else etree.QName(e).localname for e in _body(tree)]
    assert kinds == ["tbl", "spacer", "tbl", "p", "spacer", "tbl"]


def test_tables_after_text_or_break_with_text_are_untouched_and_icons_unwrapped():
    tree = _document(
        '<w:p><w:r><w:t>text</w:t><w:br w:type="page"/></w:r></w:p>'
        + TABLE
        + "<w:p><w:r><w:t>intro</w:t></w:r></w:p>"
        + TABLE
        + BREAK
        + "<w:p><w:r><w:t>not a table</w:t></w:r></w:p>"
    )
    stabilize_tables_after_page_breaks(tree)
    root = tree.getroot()
    assert not [e for e in _body(tree) if _is_spacer(e)]
    assert root.find(".//{http://schemas.openxmlformats.org/markup-compatibility/2006}AlternateContent") is None
    assert root.find(f".//{{{W}}}tc//{{{W}}}drawing") is not None
