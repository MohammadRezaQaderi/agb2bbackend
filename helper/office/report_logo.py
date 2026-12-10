"""Put the organization's logo into the logo slot of the six report templates.

Every template ships with the platform logo in one slot: an ordinary picture in a
header, a footer or the document body. Only that slot's image relationships are
pointed at a new PNG part. The drawing itself is not edited, so its position and
size cannot change. The new picture has the drawing's proportions and the template
logo's background, with the organization's logo centred, undistorted, in the area
the template logo's artwork occupied, so it cannot run into neighbouring graphics.

A slot is recognised by the content of the template's own logo plus the kind of
part it sits in, because Word renumbers media files whenever a template is saved.
Without a usable logo the template is left exactly as it is.
"""

from __future__ import annotations

import logging
import posixpath
from pathlib import Path
from typing import NamedTuple

from lxml import etree
from PIL import Image, ImageChops, ImageOps

import config
from helper.office.template_media import file_md5

_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_CONTENT = "http://schemas.openxmlformats.org/package/2006/content-types"
_WP = "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"

_FORMATS = ("PNG", "JPEG", "GIF", "BMP", "WEBP")
_MAX_BYTES = 20 * 1024 * 1024
_MAX_PIXELS = 40_000_000
_MAX_RATIO = 25
_MAX_CANVAS = 1000  # px on the longer side; the slots are at most 2 cm wide


class LogoSlot(NamedTuple):
    parts: str  # glob of the owning parts below word/
    md5: str  # the template's own logo picture


_VERTICAL_LOGO = "3e1bf60ace84166299921de55bd18caf"
_SMALL_LOGO = "1aac072bee70505f3b8ac137fd91f97b"
LOGO_SLOTS = {
    "ag/Report1.docx": LogoSlot("header*.xml", _VERTICAL_LOGO),
    "ag/Report2.docx": LogoSlot("header*.xml", _VERTICAL_LOGO),
    "scl/Report3.docx": LogoSlot("footer*.xml", "a3c5ef928232769a6db67e9867d93f70"),
    "scl/Report4.docx": LogoSlot("footer*.xml", _SMALL_LOGO),
    "scl/Report5.docx": LogoSlot("footer1.xml", _SMALL_LOGO),
    "scl/Report6.docx": LogoSlot("header*.xml", _SMALL_LOGO),
}

# The updated SCL templates keep their decorative borders as distinct footer
# relationships. These mappings document and validate the approved template
# media roles; organization-logo replacement must never touch these images.
SCL_TEMPLATE_BRAND_MEDIA = {
    "scl/Report3.docx": {
        "footer1.xml": {"bottom_right_border": "image4.png", "top_left_border": "image5.png",
                         "logo": "image6.png"},
        "footer4.xml": {"bottom_right_border": "image4.png", "top_left_border": "image5.png",
                         "logo": "image6.png"},
    },
    "scl/Report5.docx": {
        "footer1.xml": {"bottom_right_border": "image18.png", "top_left_border": "image19.png",
                         "logo": "image20.png"},
    },
}


def load_logo(logo_path: Path | str | None) -> Image.Image | None:
    """First usable logo of the organization's own and the configured default."""
    for source, candidate in (("organization", logo_path), ("default", config.DEFAULT_REPORT_LOGO_PATH)):
        if not candidate:
            continue
        try:
            return _read_logo(Path(candidate))
        except Exception as exc:  # any unreadable logo must not fail the report
            # The message may contain the path, so only the error type is logged.
            logging.warning("The %s logo is not usable (%s); using the fallback", source, type(exc).__name__)
    return None


def _read_logo(path: Path) -> Image.Image:
    if not path.is_file():
        raise FileNotFoundError(path)
    if not 0 < path.stat().st_size <= _MAX_BYTES:
        raise ValueError("logo file is empty or too large")
    with Image.open(path, formats=_FORMATS) as opened:
        if opened.width * opened.height > _MAX_PIXELS:
            raise ValueError("logo has too many pixels")
        if max(opened.size) > _MAX_RATIO * min(opened.size):
            raise ValueError("logo is only a thin line")
        logo = ImageOps.exif_transpose(opened)
        if logo.mode == "CMYK":
            logo = logo.convert("RGB")
        return logo.convert("RGBA")


def replace_organization_logo(
        docx_folder: Path | str, template_key: str, logo_path: Path | str | None,
) -> bool:
    """Apply available institution border sidecars and its logo to a DOCX copy.

    Optional border assets sit beside the institution logo and use
    ``<logo-stem>_bottom_right.png`` and ``<logo-stem>_top_left.png``. Missing
    sidecars leave the template's own border artwork unchanged.
    """
    validate_scl_template_brand_media(docx_folder, template_key)
    _replace_scl_border_sidecars(docx_folder, template_key, logo_path)
    logo = load_logo(logo_path)
    if logo is None:
        return False

    word = Path(docx_folder) / "word"
    slot = LOGO_SLOTS[template_key]
    changed: list[tuple[Path, etree._ElementTree]] = []
    old_media: set[Path] = set()
    canvases: dict[float, str] = {}
    for part in sorted(word.glob(slot.parts)):
        rels_path = word / "_rels" / f"{part.name}.rels"
        if not rels_path.is_file():
            continue
        rels = etree.parse(str(rels_path))
        edited = False
        for relation in rels.getroot().findall(f"{{{_PKG_REL}}}Relationship"):
            if relation.get("TargetMode") == "External" or not relation.get("Type", "").endswith("/image"):
                continue
            media = _target_path(docx_folder, relation.get("Target"))
            if not media.is_file() or file_md5(media) != slot.md5:
                continue
            aspect = _drawing_aspect(part, relation.get("Id"))
            if aspect is None:
                continue
            if aspect not in canvases:
                canvases[aspect] = f"organization_logo_{len(canvases) + 1}.png"
                _compose(logo, media, aspect).save(word / "media" / canvases[aspect], format="PNG", optimize=True)
            old_media.add(media)
            relation.set("Target", f"media/{canvases[aspect]}")
            edited = True
        if edited:
            changed.append((rels_path, rels))

    if not changed:
        logging.warning("%s has no recognisable logo slot; leaving the template logo in place", template_key)
        return False
    for rels_path, rels in changed:
        rels.write(str(rels_path), xml_declaration=True, encoding="UTF-8", standalone=True)
    _declare_png(Path(docx_folder))
    _drop_unreferenced(Path(docx_folder), old_media)
    return True


def _replace_scl_border_sidecars(
        docx_folder: Path | str, template_key: str, logo_path: Path | str | None,
) -> None:
    media_roles = SCL_TEMPLATE_BRAND_MEDIA.get(template_key)
    if not media_roles or not logo_path:
        return
    logo_source = Path(logo_path)
    sidecars = {
        "bottom_right_border": logo_source.with_name(f"{logo_source.stem}_bottom_right.png"),
        "top_left_border": logo_source.with_name(f"{logo_source.stem}_top_left.png"),
    }
    word = Path(docx_folder) / "word"
    for role, source in sidecars.items():
        if not source.is_file():
            continue
        targets = {
            part_media[role]
            for part_media in media_roles.values()
            if role in part_media
        }
        for target_name in sorted(targets):
            _replace_brand_image(word / "media" / target_name, source)


def _replace_brand_image(target: Path, source: Path) -> None:
    """Fit a custom border into the exact template canvas without distorting it."""
    with Image.open(target) as opened_target:
        target_size = opened_target.size
        target_format = opened_target.format or target.suffix.lstrip(".").upper()
        target_mode = opened_target.mode
    with Image.open(source) as opened_source:
        border = ImageOps.exif_transpose(opened_source).convert("RGBA")
    border.thumbnail(target_size, Image.Resampling.LANCZOS)
    if target_mode == "RGBA":
        canvas = Image.new("RGBA", target_size, (255, 255, 255, 0))
        canvas.alpha_composite(border, ((target_size[0] - border.width) // 2,
                                       (target_size[1] - border.height) // 2))
    else:
        canvas = Image.new("RGB", target_size, "white")
        canvas.paste(border, ((target_size[0] - border.width) // 2,
                              (target_size[1] - border.height) // 2), border.getchannel("A"))
    canvas.save(target, format=target_format)


def validate_scl_template_brand_media(docx_folder: Path | str, template_key: str) -> None:
    """Verify footer border/logo relationships before any SCL media is replaced."""
    expected_parts = SCL_TEMPLATE_BRAND_MEDIA.get(template_key)
    if expected_parts is None:
        return

    word = Path(docx_folder) / "word"
    for part_name, media_roles in expected_parts.items():
        part = word / part_name
        rels_path = word / "_rels" / f"{part_name}.rels"
        if not part.is_file() or not rels_path.is_file():
            raise ValueError(f"{template_key} is missing branded footer part {part_name}")
        part_tree = etree.parse(str(part))
        rels_tree = etree.parse(str(rels_path))
        rels_by_target = {}
        for relation in rels_tree.getroot().findall(f"{{{_PKG_REL}}}Relationship"):
            if relation.get("TargetMode") == "External" or not relation.get("Type", "").endswith("/image"):
                continue
            target = relation.get("Target", "")
            target = target.replace("\\", "/")
            resolved_target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(
                f"word/{target}"
            )
            for role, expected_media in media_roles.items():
                if resolved_target == f"word/media/{expected_media}":
                    rels_by_target[expected_media] = relation.get("Id")

        for role, media_name in media_roles.items():
            relation_id = rels_by_target.get(media_name)
            media_path = word / "media" / media_name
            if relation_id is None or not media_path.is_file():
                raise ValueError(f"{template_key} {part_name} has no {role} relationship to {media_name}")
            if not any(
                blip.get(f"{{{_REL}}}embed") == relation_id
                for blip in part_tree.iter(f"{{{_A}}}blip")
            ):
                raise ValueError(f"{template_key} {part_name} does not use {media_name} for {role}")


def _target_path(docx_folder: Path | str, target: str) -> Path:
    """Media path of a relationship owned by a part directly below word/."""
    inside = target.lstrip("/") if target.startswith("/") else posixpath.normpath(f"word/{target}")
    return Path(docx_folder) / inside


def _drawing_aspect(part: Path, relation_id: str) -> float | None:
    """Width/height of the drawing showing the relationship, or None if it is not a drawing."""
    for blip in etree.parse(str(part)).iter(f"{{{_A}}}blip"):
        if blip.get(f"{{{_REL}}}embed") != relation_id:
            continue
        for ancestor in blip.iterancestors(f"{{{_WP}}}inline", f"{{{_WP}}}anchor"):
            extent = ancestor.find(f"{{{_WP}}}extent")
            return round(int(extent.get("cx")) / int(extent.get("cy")), 2)
    return None


def _compose(logo: Image.Image, template_logo: Path, aspect: float) -> Image.Image:
    """Put the logo where the template logo's artwork was, on the same background."""
    with Image.open(template_logo) as opened:
        template = opened.convert("RGBA")
    background = template.getpixel((0, 0))
    left, top, right, bottom = _artwork_box(template, background)

    # Smallest canvas that shows the logo at its own resolution, within the limit.
    width = max(logo.width / (right - left), logo.height * aspect / (bottom - top))
    scale = min(1.0, _MAX_CANVAS / max(width, width / aspect))
    size = (max(1, round(width * scale)), max(1, round(width / aspect * scale)))
    area = (max(1, int((right - left) * size[0])), max(1, int((bottom - top) * size[1])))
    fitted = ImageOps.contain(logo, area, Image.Resampling.LANCZOS)
    canvas = Image.new("RGBA", size, background)
    canvas.alpha_composite(fitted, (
        int(left * size[0]) + (area[0] - fitted.width) // 2,
        int(top * size[1]) + (area[1] - fitted.height) // 2,
    ))
    return canvas


def _artwork_box(template: Image.Image, background: tuple[int, ...]) -> tuple[float, float, float, float]:
    """Bounds of the visible artwork as fractions of the picture (ignoring JPEG noise)."""
    white = Image.new("RGBA", template.size, "white")
    flat = Image.alpha_composite(white, template).convert("L")
    empty = Image.alpha_composite(white, Image.new("RGBA", template.size, background)).convert("L")
    box = ImageChops.difference(flat, empty).point(lambda value: 255 if value > 24 else 0).getbbox()
    if box is None:
        return 0.0, 0.0, 1.0, 1.0
    return (box[0] / template.width, box[1] / template.height,
            box[2] / template.width, box[3] / template.height)


def _declare_png(docx_folder: Path) -> None:
    path = docx_folder / "[Content_Types].xml"
    types = etree.parse(str(path))
    root = types.getroot()
    if any(item.get("Extension", "").lower() == "png" for item in root.findall(f"{{{_CONTENT}}}Default")):
        return
    root.insert(0, etree.Element(f"{{{_CONTENT}}}Default", Extension="png", ContentType="image/png"))
    types.write(str(path), xml_declaration=True, encoding="UTF-8", standalone=True)


def _drop_unreferenced(docx_folder: Path, media: set[Path]) -> None:
    """Delete the template logo unless some other picture still uses the same file."""
    used = {
        _target_path(docx_folder, relation.get("Target"))
        for rels in (docx_folder / "word" / "_rels").glob("*.rels")
        for relation in etree.parse(str(rels)).getroot()
        if relation.get("TargetMode") != "External"
    }
    for path in media - used:
        path.unlink()
