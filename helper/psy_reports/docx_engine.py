"""Structure-aware DOCX filling for PSY report templates.

PSY templates mark optional content with paired marker paragraphs, e.g. a
paragraph containing only ``Anxsum2`` before and after the level-2 block. The
block may hold text, images and tables, and may sit inside table cells or text
boxes. Kept blocks lose only their two marker paragraphs; dropped blocks are
removed together with everything between the markers.
"""

from __future__ import annotations

import re
import zipfile
from collections import defaultdict
from collections.abc import Iterable, Mapping
from pathlib import Path

from lxml import etree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = f"{{{W_NS}}}"
_TEXT_PARTS = re.compile(r"word/(document|header\d*|footer\d*)\.xml")
_VARIABLE = re.compile(r"\[[A-Z][A-Z0-9_]*\]")


class TemplateError(ValueError):
    """The template does not match what the report spec expects."""


def _local(element) -> str:
    return etree.QName(element).localname if isinstance(element.tag, str) else ""


def _owner_paragraph(element):
    node = element.getparent()
    while node is not None and node.tag != f"{W}p":
        node = node.getparent()
    return node


def own_text(paragraph) -> str:
    """Paragraph text excluding text boxes nested inside it."""
    return "".join(
        node.text or ""
        for node in paragraph.iter(f"{W}t")
        if _owner_paragraph(node) is paragraph
    )


def _is_attached(element, root) -> bool:
    node = element
    while node is not None:
        if node is root:
            return True
        node = node.getparent()
    return False


def _ensure_container_paragraph(container) -> None:
    if _local(container) in {"tc", "txbxContent", "body"} and container.find(f"{W}p") is None:
        paragraph = etree.SubElement(container, f"{W}p")
        if _local(container) == "body":
            section = container.find(f"{W}sectPr")
            if section is not None:
                section.addprevious(paragraph)


def _path(element) -> list:
    path = []
    node = element
    while node is not None:
        path.append(node)
        node = node.getparent()
    return list(reversed(path))


def _remove_range(start, end) -> None:
    start_path, end_path = _path(start), _path(end)
    depth = 0
    while (
        depth < min(len(start_path), len(end_path))
        and start_path[depth] is end_path[depth]
    ):
        depth += 1
    common = start_path[depth - 1]
    if _local(common) == "tr":
        raise TemplateError("marker pair spans table cells of one row")
    first = start_path[depth] if depth < len(start_path) else start
    last = end_path[depth] if depth < len(end_path) else end
    children = list(common)
    for child in children[children.index(first): children.index(last) + 1]:
        common.remove(child)
    _ensure_container_paragraph(common)


def _remove_paragraph(paragraph) -> None:
    parent = paragraph.getparent()
    parent.remove(paragraph)
    _ensure_container_paragraph(parent)


class DocxTemplate:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        with zipfile.ZipFile(self.path) as archive:
            self._entries = [(info, archive.read(info.filename)) for info in archive.infolist()]
        self._trees = {
            info.filename: etree.fromstring(data)
            for info, data in self._entries
            if _TEXT_PARTS.fullmatch(info.filename)
        }
        self._replaced_media: dict[str, bytes] = {}
        self._overrides: dict[str, bytes] = {}   # rewritten package parts (rels, content types)
        self._added: dict[str, bytes] = {}       # new package parts (media)

    @property
    def document(self):
        return self._trees["word/document.xml"]

    def _paragraphs(self) -> Iterable:
        for tree in self._trees.values():
            yield from tree.iter(f"{W}p")

    def marker_pairs(self, families: Iterable[str], exact: Iterable[str] = ()) -> dict[str, list[tuple]]:
        """Pairs for numbered families (``Anxsum`` → Anxsum1…) and exact labels (``E-H``, ``COMBO-NONE``)."""
        alternatives = [rf"(?:{'|'.join(map(re.escape, families))})\d+"] if families else []
        alternatives += [re.escape(label) for label in exact]
        pattern = re.compile("|".join(alternatives) or r"(?!)")
        found: dict[str, list] = defaultdict(list)
        for paragraph in self._paragraphs():
            text = own_text(paragraph).strip()
            if pattern.fullmatch(text):
                found[text].append(paragraph)
        pairs = {}
        for label, paragraphs in found.items():
            if len(paragraphs) % 2:
                raise TemplateError(f"{self.path.name}: unpaired marker {label}")
            pairs[label] = list(zip(paragraphs[::2], paragraphs[1::2]))
        return pairs

    def apply_blocks(self, families: Iterable[str], keep: set[str], exact: Iterable[str] = ()) -> None:
        """Keep blocks whose label is in ``keep``; drop every other family block."""
        families, exact = tuple(families), tuple(exact)
        pairs = self.marker_pairs(families, exact)
        unknown = keep - set(pairs)
        if unknown:
            raise TemplateError(f"{self.path.name}: kept labels not in template: {sorted(unknown)}")
        roots = {id(p): tree for tree in self._trees.values() for p in tree.iter(f"{W}p")}
        for label, label_pairs in pairs.items():
            if label in keep:
                continue
            for start, end in label_pairs:
                root = roots[id(start)]
                if _is_attached(start, root) and _is_attached(end, root):
                    _remove_range(start, end)
        for label in keep:
            for start, end in pairs[label]:
                root = roots[id(start)]
                for marker in (start, end):
                    if _is_attached(marker, root):
                        _remove_paragraph(marker)
        left = self.marker_pairs(families, exact)
        if left:
            raise TemplateError(f"{self.path.name}: markers left after filling: {sorted(left)}")

    def append_to_labels(self, values: Mapping[str, str]) -> None:
        """Append a value to the first paragraph whose whole text is each field label."""
        seen = set()
        for paragraph in self._paragraphs():
            label = own_text(paragraph).strip()
            if label not in values or label in seen:
                continue
            runs = [run for run in paragraph.iter(f"{W}r") if _owner_paragraph(run) is paragraph]
            run = etree.SubElement(paragraph, f"{W}r")
            if runs and runs[-1].find(f"{W}rPr") is not None:
                run.append(etree.fromstring(etree.tostring(runs[-1].find(f"{W}rPr"))))
            text = etree.SubElement(run, f"{W}t")
            text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
            text.text = f" {values[label]}"
            seen.add(label)
        missing = set(values) - seen
        if missing:
            raise TemplateError(f"{self.path.name}: field labels not found: {sorted(missing)}")

    def fill_dotted_fields(self, values: Mapping[str, str]) -> None:
        """Replace «label: .........» placeholders (label and dots in one paragraph) with the value."""
        seen = set()
        for paragraph in self._paragraphs():
            text = own_text(paragraph).strip()
            for label, value in values.items():
                rest = text[len(label):].strip() if text.startswith(label) else ""
                if label in seen or not rest or set(rest) - {".", "…"}:
                    continue
                nodes = [n for n in paragraph.iter(f"{W}t") if _owner_paragraph(n) is paragraph]
                nodes[0].text = f"{label} {value}"
                nodes[0].set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                for node in nodes[1:]:
                    node.text = ""
                seen.add(label)
        missing = set(values) - seen
        if missing:
            raise TemplateError(f"{self.path.name}: dotted fields not found: {sorted(missing)}")

    def correct_wording(self, sentences: Mapping[str, str]) -> None:
        """Replace whole paragraphs of a supplied template. Fails if the template holds neither
        the old nor the corrected sentence, so a changed template can't bring the old one back unseen."""
        for old, new in sentences.items():
            paragraphs = [p for p in self._paragraphs() if own_text(p).strip() == old]
            if not paragraphs and not any(own_text(p).strip() == new for p in self._paragraphs()):
                raise TemplateError(f"{self.path.name}: sentence to correct was not found: {old[:40]}…")
            for paragraph in paragraphs:
                nodes = [n for n in paragraph.iter(f"{W}t") if _owner_paragraph(n) is paragraph]
                nodes[0].text = new
                for node in nodes[1:]:
                    node.text = ""

    def replace_variables(self, values: Mapping[str, str]) -> None:
        from helper.office.word_helper import _replace_scl_report3_text_tokens

        for name, tree in self._trees.items():
            self._trees[name] = _replace_scl_report3_text_tokens(
                etree.ElementTree(tree), {k: str(v) for k, v in values.items()}
            ).getroot()
        left = sorted({
            match
            for paragraph in self._paragraphs()
            for match in _VARIABLE.findall(own_text(paragraph))
        })
        if left:
            raise TemplateError(f"{self.path.name}: variables left unfilled: {left}")

    def replace_media(self, media_name: str, data: bytes) -> None:
        target = f"word/media/{media_name}"
        if not any(info.filename == target for info, _ in self._entries):
            raise TemplateError(f"{self.path.name}: media not found: {media_name}")
        self._replaced_media[target] = data

    def set_drawing_image(self, drawing_name: str, data: bytes) -> None:
        """Point one named drawing (wp:docPr name) at a new PNG, even if it shared media with others."""
        rels_name = "word/_rels/document.xml.rels"
        rels = etree.fromstring(self._entry(rels_name))
        rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
        image_type = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
        found = 0
        for drawing in self.document.iter(f"{W}drawing"):
            doc_pr = next((n for n in drawing.iter() if _local(n) == "docPr"), None)
            if doc_pr is None or doc_pr.get("name") != drawing_name:
                continue
            blip = next(n for n in drawing.iter() if _local(n) == "blip")
            used = {r.get("Id") for r in rels}
            number = len(used) + 1
            while f"rIdPsy{number}" in used:
                number += 1
            rel_id = f"rIdPsy{number}"
            target = f"media/psy_{drawing_name}.png"
            etree.SubElement(rels, f"{{{rel_ns}}}Relationship", Id=rel_id, Type=image_type, Target=target)
            blip.set("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed", rel_id)
            self._added[f"word/{target}"] = data
            found += 1
        if not found:
            raise TemplateError(f"{self.path.name}: drawing not found: {drawing_name}")
        self._overrides[rels_name] = etree.tostring(rels, xml_declaration=True, encoding="UTF-8", standalone=True)
        self._ensure_png_content_type()

    def _entry(self, name: str) -> bytes:
        if name in self._overrides:
            return self._overrides[name]
        return next(data for info, data in self._entries if info.filename == name)

    def _ensure_png_content_type(self) -> None:
        name = "[Content_Types].xml"
        types = etree.fromstring(self._entry(name))
        if not any(n.get("Extension", "").lower() == "png" for n in types):
            ns = "http://schemas.openxmlformats.org/package/2006/content-types"
            etree.SubElement(types, f"{{{ns}}}Default", Extension="png", ContentType="image/png")
            self._overrides[name] = etree.tostring(types, xml_declaration=True, encoding="UTF-8", standalone=True)

    def save(self, destination: Path | str) -> Path:
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
            for info, data in self._entries:
                if info.filename in self._trees:
                    data = etree.tostring(self._trees[info.filename], xml_declaration=True,
                                          encoding="UTF-8", standalone=True)
                data = self._replaced_media.get(info.filename, data)
                data = self._overrides.get(info.filename, data)
                archive.writestr(info, data)
            for name, data in self._added.items():
                archive.writestr(name, data)
        return destination
