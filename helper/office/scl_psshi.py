"""DOCX adapter for the SCL PSSHI study-skills report."""

from __future__ import annotations

import hashlib
import logging
import math
import posixpath
import re
import shutil
from copy import deepcopy
from pathlib import Path
from typing import Mapping

from lxml import etree
from PIL import Image, ImageOps

import config
from helper.diagram.scl_report4 import chart_radar
from helper.diagram.scl_report3.report import _register_bundled_iran_font, _shape_svg_text
from helper.office.template_media import TemplateMedia
from helper.office.word_helper import (
    _replace_scl_report3_text_tokens,
    convert_docx_to_pdf,
    stabilize_tables_after_page_breaks,
    unzip_word_file,
    zip_word_folder,
)
from quiz_packages.scl.legacy_v1.scoring import bookmark_scl_object


WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CONTENT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
DRAWING_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
WP_NS = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
PIC_NS = "http://schemas.openxmlformats.org/drawingml/2006/picture"
NS = {"w": WORD_NS, "r": REL_NS}

PSSHI_SKILLS = (
    "timePSSHI", "placePSSHI", "readingPSSHI", "writtingPSSHI",
    "memoryPSSHI", "motivationPSSHI", "examPSSHI",
)
PSSHI_SECTION_TITLES = (
    "۱. مدیریت زمان", "۲. محل درس خواندن", "۳. مهارت مطالعه", "۴. مهارت نوشتن",
    "۵. مشکلات حافظه", "۶. انگیزه", "۷. مهارت امتحان دادن",
)
PSSHI_CHALLENGES = ("anx", "dep", "ocd", "motive", "conf")
PSYCH_FACTOR_TO_CHALLENGE = {
    "anxiety": "anx",
    "depression": "dep",
    "ocd": "ocd",
    "motivation": "motive",
    "self_confident": "conf",
}
PSSHI_RADAR_TARGET = "image4.png"  # reference name; found by content (template_media.json)
_PSSHI_SERVER_LEGEND_SHA256 = "3feabe1bf8dfacdf048f884cbfc8932deb213bdfdf11bbb107fd3d2d7165a7be"
_MARKER_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])(?:timePSSHI[1-4]|placePSSHI[1-4]|readingPSSHI[1-4]|"
    r"writtingPSSHI[1-4]|memoryPSSHI[1-4]|motivationPSSHI[1-4]|examPSSHI[1-4]|"
    r"anx|dep|ocd|motive|conf)(?![A-Za-z0-9_])"
)


def build_psshi_levels(labels: Mapping[str, object]) -> dict[str, int]:
    """Map scored PSSHI item sums to the template's four presentation levels.

    PSSHI answers are already scored 0–4 per item. Existing report bands use
    0–1, 1–2, 2–3 and 3–4; the chart numbers levels in the opposite direction,
    with level 1 strongest. This adapter does not alter or persist source scores.
    """
    result = {}
    for skill in PSSHI_SKILLS:
        if skill not in labels or skill not in bookmark_scl_object:
            raise ValueError(f"Missing authoritative PSSHI result: {skill}")
        count = bookmark_scl_object[skill]["count"]
        if not count:
            raise ValueError(f"PSSHI item count is not configured for {skill}")
        raw = labels[skill]
        if isinstance(raw, bool):
            raise ValueError(f"Invalid PSSHI score for {skill}: {raw!r}")
        try:
            score = float(raw)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid PSSHI score for {skill}: {raw!r}") from exc
        mean = score / count
        if not math.isfinite(mean) or mean < 0 or mean > 4:
            raise ValueError(f"PSSHI score outside the expected 0–4 mean for {skill}: {mean}")
        # A score at an exact band boundary belongs to the band beginning there.
        band = min(int(mean), 3)
        result[skill] = 4 - band
    return result


def select_psshi_challenge(psychological_order, psychological_scores: Mapping[str, object]) -> str:
    """Select the top existing psychological priority with stable tie ordering."""
    expected_factors = tuple(PSYCH_FACTOR_TO_CHALLENGE)
    ordered = tuple(psychological_order)
    if len(ordered) != len(expected_factors) or set(ordered) != set(expected_factors):
        raise ValueError("SCL context must contain the complete ordered five-factor psychological assessment")
    scores = {}
    for factor in expected_factors:
        if factor not in psychological_scores:
            raise ValueError(f"SCL context is missing the psychological score for {factor}")
        try:
            score = float(psychological_scores[factor])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid SCL psychological score for {factor}") from exc
        if not math.isfinite(score) or score < 0:
            raise ValueError(f"Invalid SCL psychological score for {factor}: {score}")
        scores[factor] = score
    maximum = max(scores.values())
    if maximum <= 0:
        raise ValueError("No positive psychological challenge is available for the PSSHI advice section")
    if scores[ordered[0]] != maximum:
        raise ValueError("SCL context psychological order does not match its authoritative factor scores")
    return PSYCH_FACTOR_TO_CHALLENGE[ordered[0]]


def _paragraph_text(paragraph) -> str:
    return "".join(node.text or "" for node in paragraph.iter(f"{{{WORD_NS}}}t"))


def _conditional_marker(text: str) -> str | None:
    if text in PSSHI_CHALLENGES:
        return text
    for skill in PSSHI_SKILLS:
        if text in {f"{skill}{level}" for level in range(1, 5)}:
            return text
    return None


def _filter_psshi_blocks(tree: etree._ElementTree, levels: Mapping[str, int], selected_challenge: str) -> None:
    expected_tokens = {f"{skill}{level}" for skill in PSSHI_SKILLS for level in range(1, 5)} | set(PSSHI_CHALLENGES)
    occurrences = {token: 0 for token in expected_tokens}
    kept_pairs = {token: 0 for token in expected_tokens}
    stack: list[tuple[str, bool]] = []
    remove = []
    candidate_rows = set()
    candidate_cells = set()

    for paragraph in tree.getroot().iter(f"{{{WORD_NS}}}p"):
        content = _paragraph_text(paragraph)
        marker = _conditional_marker(content)
        if marker is None:
            if _MARKER_PATTERN.search(content):
                raise ValueError(f"PSSHI conditional marker is not isolated in its Word paragraph: {content!r}")
            if stack and not all(keep for _, keep in stack):
                remove.append(paragraph)
            continue

        occurrences[marker] += 1
        parent = paragraph.getparent()
        while parent is not None and parent.tag != f"{{{WORD_NS}}}tr":
            parent = parent.getparent()
        if parent is not None:
            candidate_rows.add(parent)
        cell = paragraph.getparent()
        while cell is not None and cell.tag != f"{{{WORD_NS}}}tc":
            cell = cell.getparent()
        if cell is not None:
            candidate_cells.add(cell)

        if stack and stack[-1][0] == marker:
            _, selected = stack.pop()
            if selected and all(parent_keep for _, parent_keep in stack):
                kept_pairs[marker] += 1
        else:
            if any(open_marker == marker for open_marker, _ in stack):
                raise ValueError(f"Nested/repeated PSSHI conditional marker is malformed: {marker}")
            if marker in PSSHI_CHALLENGES:
                selected = marker == selected_challenge
            else:
                skill, level_text = marker[:-1], marker[-1]
                selected = levels[skill] == int(level_text)
            stack.append((marker, selected))
        remove.append(paragraph)

    if stack:
        raise ValueError(f"Unclosed PSSHI conditional block: {stack[-1][0]}")

    expected_pairs = {
        token: (8 if token in PSSHI_CHALLENGES else 2)
        for token in expected_tokens
    }
    for token, expected in expected_pairs.items():
        if occurrences[token] != expected * 2:
            raise ValueError(
                f"Unexpected PSSHI template marker count for {token}: "
                f"expected {expected * 2}, found {occurrences[token]}"
            )
        should_keep = (
            token == selected_challenge
            if token in PSSHI_CHALLENGES
            else int(token[-1]) == levels[token[:-1]]
        )
        if kept_pairs[token] != (expected if should_keep else 0):
            raise ValueError(f"PSSHI template did not retain the selected block count for {token}")

    for paragraph in remove:
        parent = paragraph.getparent()
        if parent is not None:
            parent.remove(paragraph)

    # Only prune rows that became empty because their conditional paragraphs were removed.
    for row in candidate_rows:
        if row.getparent() is None:
            continue
        visible_text = "".join(row.itertext()).strip()
        has_visual = any(next(row.iter(f"{{{namespace}}}{tag}"), None) is not None for namespace, tag in (
            (WORD_NS, "drawing"), (WORD_NS, "pict"), (WORD_NS, "object"),
        ))
        if not visible_text and not has_visual:
            row.getparent().remove(row)

    for cell in candidate_cells:
        if cell.getparent() is None:
            continue
        if not cell.xpath("./w:p | ./w:tbl", namespaces=NS):
            etree.SubElement(cell, f"{{{WORD_NS}}}p")

    remaining = []
    for paragraph in tree.getroot().iter(f"{{{WORD_NS}}}p"):
        content = _paragraph_text(paragraph)
        if _conditional_marker(content) or _MARKER_PATTERN.search(content):
            remaining.append(content)
    if remaining:
        raise ValueError(f"PSSHI conditional markers remain after selection: {remaining[:8]}")


def _relax_orphan_skill_page_breaks(tree: etree._ElementTree) -> None:
    """Let the next section follow the short advice blocks on the known orphan pages."""
    body = tree.getroot().find(f"{{{WORD_NS}}}body")
    if body is None:
        raise ValueError("PSSHI document.xml has no Word body")
    targets = ("۳. مهارت مطالعه", "۷. مهارت امتحان دادن")
    removed = set()
    children = list(body)
    for title in targets:
        matching_tables = [
            child for child in children
            if child.tag == f"{{{WORD_NS}}}tbl" and title in "".join(child.itertext())
        ]
        if len(matching_tables) != 1:
            raise ValueError(f"Expected one PSSHI section table titled {title!r}; found {len(matching_tables)}")
        index = children.index(matching_tables[0]) + 1
        if index >= len(children):
            raise ValueError(f"PSSHI section {title!r} has no following page-break paragraph")
        following = children[index]
        page_break = (
            following.tag == f"{{{WORD_NS}}}p"
            and bool(following.xpath('.//w:br[@w:type="page"]', namespaces=NS))
        )
        if not page_break:
            raise ValueError(f"PSSHI page-break layout changed after section {title!r}")
        body.remove(following)
        removed.add(title)
    if removed != set(targets):
        raise ValueError("PSSHI orphan-page layout adjustment did not match its expected sections")


def _separate_psshi_skill_banner_rows(tree: etree._ElementTree) -> None:
    """Isolate each banner and two-cell introduction from conditional advice rows.

    LibreOffice mislays the introduction row's two grid-spanned cells after
    conditional filtering when the selected single-cell advice row remains in
    the same table. Keeping the banner and introduction together in a lead
    table preserves their original grid, shading and drawings while isolating
    the filtered advice rows in the following table.
    """
    body = tree.getroot().find(f"{{{WORD_NS}}}body")
    if body is None:
        raise ValueError("PSSHI document.xml has no Word body")

    targets = set(PSSHI_SECTION_TITLES)
    matches = {}
    for table in body.iter(f"{{{WORD_NS}}}tbl"):
        rows = table.findall(f"{{{WORD_NS}}}tr")
        if len(rows) < 3:
            continue
        first_row_text = "".join(rows[0].itertext())
        title = next((title for title in PSSHI_SECTION_TITLES if title in first_row_text), None)
        if title:
            if title in matches:
                raise ValueError(f"Duplicate PSSHI skill banner table for {title!r}")
            matches[title] = (table, rows[:2])

    if set(matches) != targets:
        missing = sorted(targets - set(matches))
        extra = sorted(set(matches) - targets)
        raise ValueError(f"PSSHI skill banner tables changed (missing={missing}, extra={extra})")

    for title in PSSHI_SECTION_TITLES:
        content_table, lead_rows = matches[title]
        parent = content_table.getparent()
        if parent is None:
            raise ValueError(f"PSSHI skill table for {title!r} is detached")

        banner_table = etree.Element(content_table.tag, nsmap=content_table.nsmap)
        for child in content_table:
            if child.tag in {f"{{{WORD_NS}}}tblPr", f"{{{WORD_NS}}}tblGrid"}:
                banner_table.append(deepcopy(child))
        for row in lead_rows:
            banner_table.append(deepcopy(row))

        for row in lead_rows:
            content_table.remove(row)
        separator = etree.Element(f"{{{WORD_NS}}}p")
        ppr = etree.SubElement(separator, f"{{{WORD_NS}}}pPr")
        etree.SubElement(ppr, f"{{{WORD_NS}}}spacing", {
            f"{{{WORD_NS}}}before": "0", f"{{{WORD_NS}}}after": "0",
            f"{{{WORD_NS}}}line": "20", f"{{{WORD_NS}}}lineRule": "exact",
        })
        content_table.addprevious(banner_table)
        content_table.addprevious(separator)


def _repair_psshi_level_legend(
    tree: etree._ElementTree,
    template_folder: Path | str | None = None,
) -> None:
    """Normalize the verified four-level legend structures in generated DOCX copies.

    Legacy grouped drawings are converted to native cells. The Windows
    template's verified picture and an already-normalized native table are
    validated and left unchanged.
    """
    body = tree.getroot().find(f"{{{WORD_NS}}}body")
    if body is None:
        raise ValueError("PSSHI document.xml has no Word body")

    labels = ("مطلوب", "نیاز به توجه", "نیاز به تقویت", "نیاز جدی")
    fills = ("3BB273", "F2C14E", "F28C38", "E04848")

    def normalized_cell_text(cell) -> str:
        # Word may include directional controls around RTL labels.
        return "".join(
            char for char in "".join(cell.itertext())
            if char not in "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
        ).strip()

    native_candidates = []
    for table in body.findall(f"{{{WORD_NS}}}tbl"):
        rows = table.findall(f"{{{WORD_NS}}}tr")
        for row in rows:
            cells = row.findall(f"{{{WORD_NS}}}tc")
            if len(cells) != 4:
                continue
            cell_labels = [normalized_cell_text(cell) for cell in cells]
            if all(any(label in cell_text for cell_text in cell_labels) for label in labels):
                native_candidates.append((table, rows, row, cells, cell_labels))

    if native_candidates:
        if len(native_candidates) != 1:
            raise ValueError(
                "PSSHI legend is ambiguous: found "
                f"{len(native_candidates)} native four-cell legend rows"
            )
        table, rows, row, cells, cell_labels = native_candidates[0]
        if len(rows) != 1 or row is not rows[0] or tuple(cell_labels) != labels:
            raise ValueError(
                "Unsupported native PSSHI legend structure: expected one row with "
                f"four ordered labels; found rows={len(rows)}, labels={cell_labels!r}"
            )
        native_fills = [
            cell.find(f"{{{WORD_NS}}}tcPr/{{{WORD_NS}}}shd").get(f"{{{WORD_NS}}}fill")
            if cell.find(f"{{{WORD_NS}}}tcPr/{{{WORD_NS}}}shd") is not None
            else None
            for cell in cells
        ]
        if tuple(native_fills) != fills:
            raise ValueError(
                "Unsupported native PSSHI legend formatting: expected fills "
                f"{fills!r}, found {tuple(native_fills)!r}"
            )
        following = table.getnext()
        if (
            following is None
            or following.tag != f"{{{WORD_NS}}}p"
            or not any(
                br.get(f"{{{WORD_NS}}}type") == "page"
                for br in following.iter(f"{{{WORD_NS}}}br")
            )
        ):
            raise ValueError("Native PSSHI legend is missing its following page-break paragraph")
        # Already normalized: preserve the existing table and formatting as-is.
        return

    # The current Windows template stores page 2's complete legend in a direct
    # DrawingML picture. It has no AlternateContent fallback to extract. Keep
    # that asset untouched, but verify its exact placement, relationship and
    # bytes so another unrelated picture is never mistaken for the legend.
    direct_candidates = []
    for paragraph in body.findall(f"{{{WORD_NS}}}p"):
        if paragraph.find(f".//{{{MC_NS}}}AlternateContent") is not None:
            continue
        for drawing in paragraph.findall(f".//{{{WORD_NS}}}drawing"):
            inline = drawing.find(f"{{{WP_NS}}}inline")
            doc_properties = inline.find(f"{{{WP_NS}}}docPr") if inline is not None else None
            extent = inline.find(f"{{{WP_NS}}}extent") if inline is not None else None
            if (
                doc_properties is not None
                and doc_properties.get("name") == "Picture 3"
                and extent is not None
                and extent.get("cx") == "6077585"
                and extent.get("cy") == "361950"
            ):
                direct_candidates.append((paragraph, drawing, inline))

    if direct_candidates:
        if len(direct_candidates) != 1:
            raise ValueError(
                "PSSHI legend is ambiguous: found "
                f"{len(direct_candidates)} direct Picture 3 candidates"
            )
        paragraph, drawing, inline = direct_candidates[0]
        if paragraph.getparent() is not body:
            raise ValueError("Direct PSSHI legend picture is not in a body paragraph")
        if len(paragraph.findall(f".//{{{WORD_NS}}}drawing")) != 1:
            raise ValueError("Direct PSSHI legend paragraph has multiple drawings")
        if not any(
            br.get(f"{{{WORD_NS}}}type") == "page"
            for br in paragraph.iter(f"{{{WORD_NS}}}br")
        ):
            raise ValueError("Direct PSSHI legend paragraph is missing its following page break")
        blips = inline.findall(f".//{{{DRAWING_NS}}}blip")
        if len(blips) != 1 or not blips[0].get(f"{{{REL_NS}}}embed"):
            raise ValueError("Direct PSSHI legend must have exactly one embedded picture relationship")
        if template_folder is None:
            raise ValueError("Cannot validate the direct PSSHI legend without its template media folder")

        folder = Path(template_folder)
        rels_path = folder / "word" / "_rels" / "document.xml.rels"
        if not rels_path.is_file():
            raise FileNotFoundError("Direct PSSHI legend validation requires document.xml.rels")
        rels_tree = etree.parse(str(rels_path), etree.XMLParser(remove_blank_text=False))
        rid = blips[0].get(f"{{{REL_NS}}}embed")
        rel_matches = [
            relation for relation in rels_tree.getroot()
            if relation.get("Id") == rid
        ]
        if len(rel_matches) != 1:
            raise ValueError(
                f"Direct PSSHI legend relationship {rid!r} is missing or ambiguous"
            )
        relation = rel_matches[0]
        if not relation.get("Type", "").endswith("/image"):
            raise ValueError("Direct PSSHI legend relationship is not an image")
        media_target = posixpath.normpath(posixpath.join("word", relation.get("Target", "")))
        if not media_target.startswith("word/media/"):
            raise ValueError(f"Direct PSSHI legend has an unexpected media target: {media_target!r}")
        media_path = folder / media_target
        if not media_path.is_file():
            raise FileNotFoundError(f"Direct PSSHI legend media is missing: {media_target}")
        media_hash = hashlib.sha256(media_path.read_bytes()).hexdigest()
        if media_hash != _PSSHI_SERVER_LEGEND_SHA256:
            raise ValueError(
                "Unsupported direct PSSHI legend image: expected verified Windows legend "
                f"SHA256 {_PSSHI_SERVER_LEGEND_SHA256}, found {media_hash}"
            )
        # This is the verified four-color label image; preserve it in place.
        return

    matches = []
    for alternate in tree.getroot().iter(f"{{{MC_NS}}}AlternateContent"):
        fallback = alternate.find(f"{{{MC_NS}}}Fallback")
        choice = alternate.find(f"{{{MC_NS}}}Choice")
        if fallback is None or choice is None:
            continue
        fallback_paragraphs = [
            paragraph for paragraph in fallback.iter(f"{{{WORD_NS}}}p")
            if any(label in _paragraph_text(paragraph) for label in labels)
        ]
        fallback_text = "".join(_paragraph_text(paragraph) for paragraph in fallback_paragraphs)
        if not all(label in fallback_text for label in labels):
            continue
        drawings = choice.findall(f"{{{WORD_NS}}}drawing")
        if len(drawings) != 1:
            continue
        inline = drawings[0].find(f"{{{WP_NS}}}inline")
        extent = inline.find(f"{{{WP_NS}}}extent") if inline is not None else None
        if extent is None:
            continue
        matches.append((alternate, fallback_paragraphs, extent))

    if len(matches) != 1:
        raise ValueError(
            "Unsupported PSSHI legend structure: expected one four-level "
            f"alternate, verified direct image or validated native four-cell table; "
            f"found alternates={len(matches)}, native_candidates={len(native_candidates)}, "
            f"direct_picture_candidates={len(direct_candidates)}"
        )

    alternate, fallback_paragraphs, extent = matches[0]
    if len(fallback_paragraphs) != 4:
        raise ValueError(f"PSSHI legend label structure changed; found {len(fallback_paragraphs)} labels")
    legend_paragraph = alternate
    while legend_paragraph is not None and legend_paragraph.tag != f"{{{WORD_NS}}}p":
        legend_paragraph = legend_paragraph.getparent()
    if legend_paragraph is None or legend_paragraph.getparent() is not body:
        raise ValueError("PSSHI legend drawing is not in a body paragraph")
    if not any(
        br.get(f"{{{WORD_NS}}}type") == "page"
        for br in legend_paragraph.iter(f"{{{WORD_NS}}}br")
    ):
        raise ValueError("PSSHI legend paragraph no longer carries its following page break")

    width_twips = int(extent.get("cx")) // 635
    height_twips = int(extent.get("cy")) // 635
    cell_widths = [width_twips // 4] * 4
    cell_widths[-1] += width_twips - sum(cell_widths)
    w = f"{{{WORD_NS}}}"
    table = etree.Element(f"{w}tbl")
    properties = etree.SubElement(table, f"{w}tblPr")
    etree.SubElement(properties, f"{w}tblW", {f"{w}w": str(width_twips), f"{w}type": "dxa"})
    etree.SubElement(properties, f"{w}jc", {f"{w}val": "center"})
    etree.SubElement(properties, f"{w}tblLayout", {f"{w}type": "fixed"})
    margins = etree.SubElement(properties, f"{w}tblCellMar")
    for side in ("top", "bottom", "left", "right"):
        etree.SubElement(margins, f"{w}{side}", {f"{w}w": "0", f"{w}type": "dxa"})
    grid = etree.SubElement(table, f"{w}tblGrid")
    for cell_width in cell_widths:
        etree.SubElement(grid, f"{w}gridCol", {f"{w}w": str(cell_width)})

    row = etree.SubElement(table, f"{w}tr")
    row_properties = etree.SubElement(row, f"{w}trPr")
    etree.SubElement(row_properties, f"{w}trHeight", {f"{w}val": str(height_twips), f"{w}hRule": "exact"})
    etree.SubElement(row_properties, f"{w}cantSplit")
    for fill, cell_width, paragraph in zip(fills, cell_widths, fallback_paragraphs):
        cell = etree.SubElement(row, f"{w}tc")
        cell_properties = etree.SubElement(cell, f"{w}tcPr")
        etree.SubElement(cell_properties, f"{w}tcW", {f"{w}w": str(cell_width), f"{w}type": "dxa"})
        etree.SubElement(cell_properties, f"{w}shd", {f"{w}val": "clear", f"{w}color": "auto", f"{w}fill": fill})
        borders = etree.SubElement(cell_properties, f"{w}tcBorders")
        for side in ("left", "right"):
            etree.SubElement(borders, f"{w}{side}", {
                f"{w}val": "single", f"{w}sz": "12", f"{w}space": "0", f"{w}color": "FFFFFF",
            })
        etree.SubElement(cell_properties, f"{w}vAlign", {f"{w}val": "center"})
        cell.append(deepcopy(paragraph))

    # Keep the original page-break paragraph after the new block table.
    drawing_runs = [
        run for run in legend_paragraph.findall(f"{w}r")
        if run.find(f".//{{{MC_NS}}}AlternateContent") is not None
        or run.find(f".//{w}drawing") is not None
        or run.find(f".//{w}pict") is not None
    ]
    if len(drawing_runs) != 1:
        raise ValueError(f"Expected one PSSHI legend drawing run; found {len(drawing_runs)}")
    legend_paragraph.remove(drawing_runs[0])
    body.insert(body.index(legend_paragraph), table)


def _resolve_logo(identity_logo: str | None) -> Path | None:
    candidates = [Path(identity_logo)] if identity_logo else []
    if config.DEFAULT_REPORT_LOGO_PATH:
        candidates.append(Path(config.DEFAULT_REPORT_LOGO_PATH))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    logging.warning("No usable organization logo is available; leaving the PSSHI header logo cell empty")
    return None


def _add_header_logo(folder: Path, logo_path: Path | None) -> None:
    if logo_path is None:
        return
    header_path = folder / "word" / "header1.xml"
    if not header_path.is_file():
        raise FileNotFoundError("PSSHI template is missing word/header1.xml")
    parser = etree.XMLParser(remove_blank_text=False)
    header_tree = etree.parse(str(header_path), parser)
    root = header_tree.getroot()
    cells = root.xpath(".//w:tbl/w:tr[1]/w:tc", namespaces=NS)
    if len(cells) != 3:
        raise ValueError(f"PSSHI header logo target changed: expected 3 cells, found {len(cells)}")
    cell = cells[2]
    if "".join(cell.xpath(".//w:t/text()", namespaces=NS)).strip() or cell.xpath(".//w:drawing", namespaces=NS):
        raise ValueError("PSSHI header logo cell is no longer empty; refusing to overwrite its content")
    paragraphs = cell.xpath("./w:p", namespaces=NS)
    if not paragraphs:
        raise ValueError("PSSHI header logo cell has no paragraph anchor")

    rels_path = folder / "word" / "_rels" / "header1.xml.rels"
    rels_path.parent.mkdir(parents=True, exist_ok=True)
    if rels_path.is_file():
        rels_tree = etree.parse(str(rels_path), parser)
        rels_root = rels_tree.getroot()
    else:
        rels_root = etree.Element(f"{{{PKG_REL_NS}}}Relationships", nsmap={None: PKG_REL_NS})
        rels_tree = etree.ElementTree(rels_root)
    relation_ids = [int(value[3:]) for value in rels_root.xpath("./*[starts-with(@Id, 'rId')]/@Id") if value[3:].isdigit()]
    relation_id = f"rId{max(relation_ids, default=0) + 1}"

    media_dir = folder / "word" / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    media_name = "psshi_organization_logo.png"
    media_path = media_dir / media_name
    with Image.open(logo_path) as opened:
        logo = ImageOps.exif_transpose(opened).convert("RGBA")
        logo.save(media_path, format="PNG")
        logo_width, logo_height = logo.size

    etree.SubElement(
        rels_root,
        f"{{{PKG_REL_NS}}}Relationship",
        Id=relation_id,
        Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image",
        Target=f"media/{media_name}",
    )
    rels_tree.write(str(rels_path), xml_declaration=True, encoding="UTF-8", standalone=True)

    content_types_path = folder / "[Content_Types].xml"
    content_tree = etree.parse(str(content_types_path), parser)
    content_root = content_tree.getroot()
    has_png_type = content_root.xpath("./*[local-name()='Default' and @Extension='png']")
    if not has_png_type:
        etree.SubElement(
            content_root,
            f"{{{CONTENT_NS}}}Default",
            Extension="png",
            ContentType="image/png",
        )
    content_tree.write(str(content_types_path), xml_declaration=True, encoding="UTF-8", standalone=True)

    cell_width_twips = cell.xpath("./w:tcPr/w:tcW/@w:w", namespaces=NS)
    max_width = min(int(cell_width_twips[0]) * 635, 0.52 * 914400) if cell_width_twips else 0.52 * 914400
    max_height = 0.5 * 914400
    scale = min(max_width / logo_width, max_height / logo_height)
    cx, cy = int(logo_width * scale), int(logo_height * scale)

    q = lambda namespace, local: f"{{{namespace}}}{local}"
    inline = etree.Element(q(WP_NS, "inline"), distT="0", distB="0", distL="0", distR="0")
    etree.SubElement(inline, q(WP_NS, "extent"), cx=str(cx), cy=str(cy))
    etree.SubElement(inline, q(WP_NS, "effectExtent"), l="0", t="0", r="0", b="0")
    doc_ids = [int(value) for value in root.xpath(".//wp:docPr/@id", namespaces={**NS, "wp": WP_NS}) if value.isdigit()]
    etree.SubElement(inline, q(WP_NS, "docPr"), id=str(max(doc_ids, default=0) + 1), name="Study Skills Organization Logo")
    frame = etree.SubElement(inline, q(WP_NS, "cNvGraphicFramePr"))
    etree.SubElement(frame, q(DRAWING_NS, "graphicFrameLocks"), noChangeAspect="1")
    graphic = etree.SubElement(inline, q(DRAWING_NS, "graphic"))
    graphic_data = etree.SubElement(graphic, q(DRAWING_NS, "graphicData"), uri=PIC_NS)
    pic = etree.SubElement(graphic_data, q(PIC_NS, "pic"))
    non_visual = etree.SubElement(pic, q(PIC_NS, "nvPicPr"))
    etree.SubElement(non_visual, q(PIC_NS, "cNvPr"), id="0", name=media_name)
    etree.SubElement(non_visual, q(PIC_NS, "cNvPicPr"))
    fill = etree.SubElement(pic, q(PIC_NS, "blipFill"))
    etree.SubElement(fill, q(DRAWING_NS, "blip"), {q(REL_NS, "embed"): relation_id})
    stretch = etree.SubElement(fill, q(DRAWING_NS, "stretch"))
    etree.SubElement(stretch, q(DRAWING_NS, "fillRect"))
    shape = etree.SubElement(pic, q(PIC_NS, "spPr"))
    transform = etree.SubElement(shape, q(DRAWING_NS, "xfrm"))
    etree.SubElement(transform, q(DRAWING_NS, "off"), x="0", y="0")
    etree.SubElement(transform, q(DRAWING_NS, "ext"), cx=str(cx), cy=str(cy))
    geometry = etree.SubElement(shape, q(DRAWING_NS, "prstGeom"), prst="rect")
    etree.SubElement(geometry, q(DRAWING_NS, "avLst"))
    run = etree.SubElement(paragraphs[0], q(WORD_NS, "r"))
    drawing = etree.SubElement(run, q(WORD_NS, "drawing"))
    drawing.append(inline)
    header_tree.write(str(header_path), xml_declaration=True, encoding="UTF-8", standalone=True)


def _render_radar(levels: Mapping[str, int], template_folder: Path, output_path: Path) -> None:
    # Word renumbers media on save, so find the sample radar by its content.
    candidates = TemplateMedia(template_folder, "scl/Report4.docx").resolve(PSSHI_RADAR_TARGET)
    document_rels_path = template_folder / "word" / "_rels" / "document.xml.rels"
    document_tree = etree.parse(str(document_rels_path))
    rels = document_tree.getroot()
    matching = []
    radar_name = None
    for rel in rels:
        target = rel.get("Target", "")
        resolved = posixpath.normpath(posixpath.join("word", target))
        for candidate in candidates:
            if resolved == f"word/media/{candidate}":
                matching.append(rel.get("Id"))
                radar_name = candidate
    if len(matching) != 1:
        raise ValueError(
            f"PSSHI radar picture must be referenced exactly once (media {candidates}); "
            f"found {matching}"
        )
    document_path = template_folder / "word" / "document.xml"
    document_tree = etree.parse(str(document_path))
    referenced = document_tree.xpath(
        ".//a:blip[@r:embed=$rid]",
        namespaces={
            "a": DRAWING_NS,
            "r": REL_NS,
        },
        rid=matching[0],
    )
    if not referenced:
        raise ValueError(f"PSSHI radar media {radar_name} is not referenced by document.xml")

    target = template_folder / "word" / "media" / radar_name
    if not target.is_file():
        raise FileNotFoundError(f"PSSHI radar media target is missing: {target}")
    with Image.open(target) as background:
        target_width, target_height = background.size
    _register_bundled_iran_font()
    try:
        import cairosvg
    except ImportError as exc:
        raise RuntimeError("CairoSVG is required to render the PSSHI radar") from exc
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cairosvg.svg2png(
        bytestring=_shape_svg_text(chart_radar.radar(dict(levels))),
        write_to=str(output_path),
        output_width=target_width,
        output_height=target_height,
    )
    with Image.open(output_path) as rendered:
        if rendered.size != (target_width, target_height):
            raise RuntimeError("Rendered PSSHI radar dimensions do not match the DOCX image target")
        if max(rendered.convert("RGB").getextrema()[index][1] - rendered.convert("RGB").getextrema()[index][0] for index in range(3)) < 2:
            raise RuntimeError("Rendered PSSHI radar appears blank")
    shutil.copyfile(output_path, target)


def generate_study_skills_report_documents(
    *,
    template_path: Path | str,
    user_directory: Path | str,
    student_name: str,
    consultant_name: str,
    institute_name: str,
    phone: str,
    logo_path: str | None,
    labels: Mapping[str, object],
    psychological_order,
    psychological_scores: Mapping[str, object],
    output_docx_name: str,
    output_pdf_name: str,
) -> Path:
    """Build the PSSHI-backed official Report4 from one SCL context snapshot."""
    template_path = Path(template_path)
    if not template_path.is_file():
        raise FileNotFoundError(f"SCL PSSHI template is missing: {template_path}")
    output_dir = Path(user_directory)
    output_dir.mkdir(parents=True, exist_ok=True)
    levels = build_psshi_levels(labels)
    selected_challenge = select_psshi_challenge(psychological_order, psychological_scores)
    resolved_logo = _resolve_logo(logo_path)

    folder = output_dir / "StudySkillsTree"
    unzip_word_file(template_path, folder)
    document_path = folder / "word" / "document.xml"
    document_tree = etree.parse(str(document_path), etree.XMLParser(remove_blank_text=False))
    _filter_psshi_blocks(document_tree, levels, selected_challenge)
    _relax_orphan_skill_page_breaks(document_tree)
    _repair_psshi_level_legend(document_tree, folder)
    _separate_psshi_skill_banner_rows(document_tree)
    stabilize_tables_after_page_breaks(document_tree)
    replacements = {
        "#name": student_name,
        "#con_name": consultant_name,
        "#inst_name": institute_name,
        "studentname": student_name,
        "conname": consultant_name,
        "instname": institute_name,
    }
    document_tree = _replace_scl_report3_text_tokens(document_tree, replacements)
    document_tree.write(str(document_path), xml_declaration=True, encoding="UTF-8", standalone=True)

    headers = sorted((folder / "word").glob("header*.xml"))
    if not headers:
        raise FileNotFoundError("PSSHI template has no Word header part")
    for header_path in headers:
        header_tree = etree.parse(str(header_path), etree.XMLParser(remove_blank_text=False))
        header_tree = _replace_scl_report3_text_tokens(header_tree, replacements)
        header_tree.write(str(header_path), xml_declaration=True, encoding="UTF-8", standalone=True)
    _add_header_logo(folder, resolved_logo)

    # The template's existing drawing relationship, not a guessed image ID, is the target.
    radar_media = output_dir / "psshi_radar.png"
    _render_radar(levels, folder, radar_media)
    radar_media.unlink(missing_ok=True)

    for part in [document_path, *headers]:
        tree = etree.parse(str(part))
        content = "".join(tree.getroot().itertext())
        unresolved = sorted(set(_MARKER_PATTERN.findall(content)))
        identity_tokens = [token for token in replacements if token in content]
        if unresolved:
            raise ValueError(f"Unresolved PSSHI conditional markers in {part.name}: {unresolved[:8]}")
        if identity_tokens:
            raise ValueError(f"Unresolved PSSHI identity placeholders in {part.name}: {identity_tokens}")

    destination_docx = output_dir / output_docx_name
    destination_pdf = output_dir / output_pdf_name
    zip_word_folder(folder, destination_docx, remove_folder=False)
    convert_docx_to_pdf(destination_docx, destination_pdf)
    return destination_pdf
