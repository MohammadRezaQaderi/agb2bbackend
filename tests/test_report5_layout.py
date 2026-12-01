from lxml import etree

from helper.office.word_helper import (
    _keep_report5_factor_headers_together,
    _paginate_report5_safety_sections,
    _relax_report5_first_factor_page_break,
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
        '<w:p><w:r><w:t>هدف این سطح</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>level goal</w:t></w:r></w:p>'
        f'<w:tbl><w:tr><w:tc><w:p><w:r><w:t>{MARKER}</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        "</w:tc></w:tr></w:tbl>"
    )

    _paginate_report5_safety_sections(tree)

    goal = tree.getroot().xpath(".//w:p[w:r/w:t='level goal']", namespaces={"w": W})[0]
    assert _has_property(goal, "keepNext")
    assert not _has_property(goal, "pageBreakBefore")
    assert MARKER in "".join(tree.getroot().xpath(".//w:t/text()", namespaces={"w": W}))


def test_leaves_front_matter_safety_protocol_and_factor_breaks_unchanged():
    tree = _document(
        f'<w:tbl><w:tr><w:tc><w:p><w:r><w:t>{MARKER}</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
        "<w:tbl><w:tr><w:tc>"
        '<w:p><w:r><w:t>هدف این سطح</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>level goal</w:t></w:r></w:p>'
        f'<w:tbl><w:tr><w:tc><w:p><w:r><w:t>{MARKER}</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        "</w:tc></w:tr></w:tbl>"
        '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
    )

    _paginate_report5_safety_sections(tree)

    goal = tree.getroot().xpath(".//w:p[w:r/w:t='level goal']", namespaces={"w": W})[0]
    assert _has_property(goal, "keepNext")
    assert len(tree.getroot().xpath('.//w:br[@w:type="page"]', namespaces={"w": W})) == 2
    assert len(tree.getroot().xpath(".//w:pageBreakBefore", namespaces={"w": W})) == 0


def test_relaxes_only_the_first_factor_boundary_after_its_content_table():
    tree = _document(
        '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>ضعف روانی وضعیت: خفیف اولویت مداخله: متوسط</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        '<w:p><w:r><w:t>factor 1 introduction</w:t></w:r></w:p>'
        '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>تصویر وضعیت هدف این سطح</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
        '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>factor 2 banner</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'
        '<w:tbl><w:tr><w:tc><w:p><w:r><w:t>factor 3 banner</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
    )

    _relax_report5_first_factor_page_break(tree)

    body = tree.getroot().find(f"{{{W}}}body")
    breaks = body.xpath('./w:p[.//w:br[@w:type="page"]]', namespaces={"w": W})
    assert len(breaks) == 1
    assert "factor 2 banner" in "".join(body.xpath(".//w:t/text()", namespaces={"w": W}))


def test_keeps_report5_factor_banner_and_status_rows_together_idempotently():
    tree = _document(
        "<w:tbl><w:tr><w:tc><w:tcPr><w:shd w:fill='F08A24'/></w:tcPr>"
        '<w:p><w:r><w:t>factor banner</w:t></w:r></w:p></w:tc></w:tr>'
        "<w:tr><w:tc><w:tcPr><w:shd w:fill='1F2A44'/></w:tcPr>"
        '<w:p><w:r><w:t>وضعیت: شدید</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>اولویت مداخله: زیاد</w:t></w:r></w:p>'
        "</w:tc></w:tr></w:tbl>"
        "<w:tbl><w:tr><w:tc><w:tcPr><w:shd w:fill='F08A24'/></w:tcPr>"
        '<w:p><w:r><w:t>not a factor status table</w:t></w:r></w:p>'
        "</w:tc></w:tr></w:tbl>"
    )

    _keep_report5_factor_headers_together(tree)
    _keep_report5_factor_headers_together(tree)

    factor = tree.getroot().xpath(
        ".//w:tbl[.//w:t[contains(., 'وضعیت:')]]", namespaces={"w": W}
    )[0]
    paragraphs = factor.xpath("./w:tr[position() <= 2]//w:p", namespaces={"w": W})
    assert len(paragraphs) == 3
    assert all(_has_property(paragraph, "keepNext") for paragraph in paragraphs)
    assert len(factor.xpath(".//w:keepNext", namespaces={"w": W})) == 3
    unrelated = tree.getroot().xpath(
        ".//w:tbl[.//w:t='not a factor status table']//w:p", namespaces={"w": W}
    )[0]
    assert not _has_property(unrelated, "keepNext")
    assert "factor banner" in "".join(tree.getroot().xpath(".//w:t/text()", namespaces={"w": W}))
