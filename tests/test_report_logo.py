"""Organization logo replacement in the six report templates (synthetic logos only)."""

import logging
import os
import posixpath
import shutil
import subprocess
import zipfile
import io
import hashlib
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from lxml import etree
from PIL import Image, ImageChops

import config
from helper.db.sqlalchemy.queries import scheduler_reports
from helper.office import report_logo, scl_reports, word_helper
from helper.office.report_logo import LOGO_SLOTS, load_logo, replace_organization_logo
from helper.office.report_logo import SCL_TEMPLATE_BRAND_MEDIA, validate_scl_template_brand_media
from helper.office.template_media import file_md5

TEMPLATES = Path(__file__).resolve().parents[1] / "report_templates"
RED, BLUE = (200, 0, 0, 255), (0, 0, 200, 255)
# Parts that show the logo in each template.
SLOT_PARTS = {
    "ag/Report1.docx": {f"header{n}.xml" for n in (1, 5, 9, 13, 17, 21, 25, 29)},
    "ag/Report2.docx": {f"header{n}.xml" for n in (1, 4, 8, 12)},
    "scl/Report3.docx": {"footer1.xml", "footer4.xml"},
    "scl/Report4.docx": {"footer1.xml"},
    "scl/Report5.docx": {"footer1.xml"},
    "scl/Report6.docx": {"header1.xml"},
}
needs_templates = pytest.mark.skipif(
    not all((TEMPLATES / key).is_file() for key in LOGO_SLOTS),
    reason="needs the report templates",
)


@pytest.fixture(autouse=True)
def no_default_logo(monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_REPORT_LOGO_PATH", None)


def _logo(path: Path, size=(300, 300), color=RED, **save) -> Path:
    image = Image.new("RGBA", size, color)
    (image.convert("RGB") if path.suffix in {".jpg", ".jpeg"} else image).save(path, **save)
    return path


def _brand_assets(folder: Path, institution: str, template_key: str, color) -> Path:
    logo = _logo(folder / f"{institution}.png", color=color)
    media_roles = SCL_TEMPLATE_BRAND_MEDIA[template_key]
    first_part = next(iter(media_roles.values()))
    template = TEMPLATES / template_key
    with zipfile.ZipFile(template) as archive:
        for role, filename in first_part.items():
            if role == "logo":
                continue
            width, height = Image.open(io.BytesIO(archive.read(f"word/media/{filename}"))).size
            border_color = (0, 180, 0, 255) if role == "bottom_right_border" else (0, 0, 200, 255)
            border = Image.new("RGBA", (width, height), border_color)
            suffix = "bottom_right" if role == "bottom_right_border" else "top_left"
            border.save(folder / f"{institution}_{suffix}.png")
    return logo


def _generate_scl_package(template_key: str, folder: Path, logo, monkeypatch) -> Path:
    folder.mkdir()
    output = folder.parent / f"{folder.name}.docx"
    monkeypatch.setattr(word_helper, "convert_docx_to_pdf", lambda docx, pdf: shutil.copyfile(docx, output))
    if template_key == "scl/Report5.docx":
        word_helper.generate_fifth_report_documents(folder, {}, [], [], "synthetic", [], [], logo_path=logo)
    else:
        tree_folder = folder / "template-source"
        word_helper.unzip_word_file(TEMPLATES / template_key, tree_folder)
        document = word_helper.load_xml_file(tree_folder / "word" / "document.xml")
        parts = [
            document,
            *(word_helper.load_xml_file(path) for path in (tree_folder / "word").glob("footer*.xml")),
            *(word_helper.load_xml_file(path) for path in (tree_folder / "word").glob("header*.xml")),
        ]
        tokens = {
            token
            for part in parts
            for token in word_helper._report3_template_markers(part)
        }
        roadmap = folder / "roadmap.png"
        Image.new("RGB", (800, 900), "white").save(roadmap)
        word_helper.generate_third_report_documents(
            folder,
            dict.fromkeys(tokens, "نمونه"),
            "synthetic",
            [],
            [],
            {},
            [],
            [],
            roadmap_images=dict.fromkeys(("surface", "psych", "root"), roadmap),
            logo_path=logo,
        )
    return output


def _package_media(docx: Path, media_name: str) -> bytes:
    with zipfile.ZipFile(docx) as archive:
        return archive.read(f"word/media/{media_name}")


def _unpack(key: str, folder: Path) -> Path:
    word_helper.unzip_word_file(TEMPLATES / key, folder)
    return folder


def _files(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): file_md5(p) for p in folder.rglob("*") if p.is_file()}


def _logo_targets(folder: Path) -> dict[str, str]:
    return {
        rels.name.removesuffix(".rels"): relation.get("Target")
        for rels in (folder / "word" / "_rels").glob("*.rels")
        for relation in etree.parse(str(rels)).getroot()
        if "organization_logo" in relation.get("Target")
    }


def _ink_box(picture: Path, color) -> tuple[int, int, int, int]:
    """Bounds of the pixels that are clearly the logo's colour."""
    red, green, blue, alpha = Image.open(picture).convert("RGBA").split()
    mask = (red if color is RED else blue).point(lambda value: 255 if value > 150 else 0)
    mask = ImageChops.multiply(mask, green.point(lambda value: 255 if value < 80 else 0))
    mask = ImageChops.multiply(mask, alpha.point(lambda value: 255 if value > 128 else 0))
    return mask.getbbox()


@pytest.mark.private_docx
@needs_templates
@pytest.mark.parametrize("key", LOGO_SLOTS)
def test_only_the_logo_slot_changes(key, tmp_path):
    folder = _unpack(key, tmp_path / "docx")
    before = _files(folder)

    assert replace_organization_logo(folder, key, _logo(tmp_path / "logo.png"))

    after = _files(folder)
    assert set(_logo_targets(folder)) == SLOT_PARTS[key]
    assert set(after) - set(before) == {"word/media/organization_logo_1.png"}
    removed = set(before) - set(after)
    assert [before[name] for name in removed] == [LOGO_SLOTS[key].md5]  # the template logo, nothing else
    # No drawing, text, chart or other relationship part was touched, so position and size are unchanged.
    changed = {name for name in set(before) & set(after) if before[name] != after[name]}
    assert changed == {f"word/_rels/{part}.rels" for part in SLOT_PARTS[key]}


@pytest.mark.private_docx
@needs_templates
@pytest.mark.parametrize("key", ["scl/Report3.docx", "scl/Report5.docx"])
def test_scl_template_brand_relationships_keep_borders_separate_from_logo(key, tmp_path):
    folder = _unpack(key, tmp_path / "docx")
    validate_scl_template_brand_media(folder, key)
    expected = SCL_TEMPLATE_BRAND_MEDIA[key]
    before = {
        (part, role): file_md5(folder / "word" / "media" / media)
        for part, roles in expected.items()
        for role, media in roles.items()
    }
    assert replace_organization_logo(folder, key, _logo(tmp_path / "logo.png"))
    after = {
        (part, role): file_md5(folder / "word" / "media" / media)
        for part, roles in expected.items()
        for role, media in roles.items()
        if role != "logo"
    }
    assert after == {slot: digest for slot, digest in before.items() if slot[1] != "logo"}


@pytest.mark.private_docx
@needs_templates
@pytest.mark.parametrize("key", ["scl/Report3.docx", "scl/Report5.docx"])
def test_generated_scl_packages_apply_institution_border_and_logo_assets_without_leakage(
        key, tmp_path, monkeypatch,
):
    media_roles = SCL_TEMPLATE_BRAND_MEDIA[key]
    source_template = TEMPLATES / key
    colors = {"one": RED, "two": BLUE}
    expected_border_colors = {
        "bottom_right_border": (0, 180, 0, 255),
        "top_left_border": (0, 0, 200, 255),
    }

    with zipfile.ZipFile(source_template) as template_zip:
        base_media = set(template_zip.namelist())
        first_part_roles = next(iter(media_roles.values()))
        border_names = {first_part_roles[role] for role in expected_border_colors}
        logo_name = first_part_roles["logo"]
        unrelated_name = next(
            name.rsplit("/", 1)[-1]
            for name in sorted(base_media)
            if name.startswith("word/media/")
            and name.endswith(".png")
            and name.rsplit("/", 1)[-1] not in border_names | {logo_name}
        )
        unrelated_digest = hashlib.md5(template_zip.read(f"word/media/{unrelated_name}")).hexdigest()
        border_sizes = {
            role: Image.open(io.BytesIO(template_zip.read(f"word/media/{first_part_roles[role]}"))).size
            for role in expected_border_colors
        }

    generated = {}
    for institution, logo_color in colors.items():
        assets_dir = tmp_path / f"assets-{institution}"
        assets_dir.mkdir()
        logo = _brand_assets(assets_dir, institution, key, logo_color)
        generated[institution] = _generate_scl_package(
            key, tmp_path / f"output-{institution}", logo, monkeypatch
        )

        with zipfile.ZipFile(generated[institution]) as archive:
            for part_name, roles in media_roles.items():
                rels_name = f"word/_rels/{part_name}.rels"
                rels = etree.fromstring(archive.read(rels_name))
                for role, expected_color in expected_border_colors.items():
                    media_name = roles[role]
                    image = Image.open(io.BytesIO(archive.read(f"word/media/{media_name}"))).convert("RGBA")
                    assert image.size == border_sizes[role]
                    assert image.getpixel((image.width // 2, image.height // 2)) == expected_color
                logo_relation = next(
                    rel for rel in rels
                    if rel.get("Type", "").endswith("/image")
                    and "organization_logo" in rel.get("Target", "")
                )
                logo_bytes = archive.read(f"word/{logo_relation.get('Target')}")
                logo_image = Image.open(io.BytesIO(logo_bytes)).convert("RGBA")
                r, g, b, alpha = logo_image.getpixel((logo_image.width // 2, logo_image.height // 2))
                assert alpha and ((r > 150 and g < 80) if logo_color == RED else (b > 150 and r < 80))
            assert hashlib.md5(archive.read(f"word/media/{unrelated_name}")).hexdigest() == unrelated_digest

    assert generated["one"] != generated["two"]


@pytest.mark.private_docx
@needs_templates
@pytest.mark.parametrize("key", ["scl/Report3.docx", "scl/Report5.docx"])
def test_generated_scl_package_keeps_default_branding_without_custom_assets(key, tmp_path, monkeypatch):
    output = _generate_scl_package(key, tmp_path / "default-output", None, monkeypatch)
    template = TEMPLATES / key
    roles = SCL_TEMPLATE_BRAND_MEDIA[key]
    with zipfile.ZipFile(output) as generated, zipfile.ZipFile(template) as original:
        for part_roles in roles.values():
            for media_name in part_roles.values():
                assert generated.read(f"word/media/{media_name}") == original.read(f"word/media/{media_name}")
        assert not any("organization_logo" in name for name in generated.namelist())


@pytest.mark.private_docx
@needs_templates
@pytest.mark.parametrize("key", LOGO_SLOTS)
def test_generated_package_is_valid(key, tmp_path):
    folder = _unpack(key, tmp_path / "docx")
    replace_organization_logo(folder, key, _logo(tmp_path / "logo.png"))
    docx = tmp_path / "Report.docx"
    word_helper.zip_word_folder(folder, docx)

    with zipfile.ZipFile(docx) as archive:
        assert archive.testzip() is None
        names = set(archive.namelist())
        types = etree.fromstring(archive.read("[Content_Types].xml"))
        assert [t.get("ContentType") for t in types if t.get("Extension") == "png"] == ["image/png"]
        for name in (n for n in names if n.endswith(".rels") and n.startswith("word/")):
            relations = etree.fromstring(archive.read(name))
            assert len({r.get("Id") for r in relations}) == len(relations)
            for relation in relations:
                if relation.get("TargetMode") != "External":
                    assert posixpath.normpath(f"word/{relation.get('Target')}").replace("word//", "") in names


@pytest.mark.private_docx
@needs_templates
@pytest.mark.parametrize("key", LOGO_SLOTS)
@pytest.mark.parametrize("size", [(900, 300), (300, 900), (400, 400), (40, 20), (3000, 1500)])
def test_logo_keeps_its_proportions_inside_the_slot(key, size, tmp_path):
    folder = _unpack(key, tmp_path / "docx")
    replace_organization_logo(folder, key, _logo(tmp_path / "logo.png", size))

    picture = folder / "word" / "media" / "organization_logo_1.png"
    left, top, right, bottom = _ink_box(picture, RED)
    assert (right - left) / (bottom - top) == pytest.approx(size[0] / size[1], rel=0.08)
    with Image.open(picture) as image:
        assert max(image.size) <= report_logo._MAX_CANVAS
        assert 0 <= left < right <= image.width and 0 <= top < bottom <= image.height
        part = folder / "word" / next(iter(SLOT_PARTS[key]))
        relation = next(
            r.get("Id")
            for r in etree.parse(str(part.parent / "_rels" / f"{part.name}.rels")).getroot()
            if "organization_logo" in r.get("Target")
        )
        assert image.width / image.height == pytest.approx(report_logo._drawing_aspect(part, relation), rel=0.05)


@pytest.mark.private_docx
@needs_templates
def test_transparent_jpeg_and_webp_logos(tmp_path):
    transparent = Image.new("RGBA", (400, 400), (0, 0, 0, 0))
    transparent.paste(RED, (100, 100, 300, 300))
    transparent.save(tmp_path / "transparent.png")
    for key, corner in (("ag/Report1.docx", (255, 255, 255, 255)), ("scl/Report3.docx", (255, 255, 255, 255))):
        folder = _unpack(key, tmp_path / key.replace("/", "_"))
        replace_organization_logo(folder, key, tmp_path / "transparent.png")
        image = Image.open(folder / "word" / "media" / "organization_logo_1.png")
        assert image.getpixel((0, 0)) == corner  # never black; same background as the template's own logo
        assert image.getpixel((image.width // 4, image.height // 2))[:3] != (0, 0, 0)

    _logo(tmp_path / "logo.jpg")
    _logo(tmp_path / "logo.webp")
    Image.new("CMYK", (50, 50), (0, 255, 255, 0)).save(tmp_path / "cmyk.jpg")
    for name in ("logo.jpg", "logo.webp", "cmyk.jpg"):
        red, green, _, alpha = load_logo(tmp_path / name).getpixel((20, 20))
        assert red > 150 and green < 60 and alpha == 255


def _unusable_logos(folder: Path) -> dict[str, object]:
    good = _logo(folder / "good.png")
    (folder / "empty.png").write_bytes(b"")
    (folder / "corrupt.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"broken" * 50)
    (folder / "truncated.png").write_bytes(good.read_bytes()[:-60])
    (folder / "vector.png").write_text("<svg xmlns='http://www.w3.org/2000/svg'/>")
    _logo(folder / "line.png", (2000, 2))
    return {
        "missing": folder / "nope.png",
        "directory": folder,
        "null byte": "a\0b.png",
        **{name: folder / f"{name}.png" for name in ("empty", "corrupt", "truncated", "vector", "line")},
    }


@pytest.mark.private_docx
@needs_templates
def test_absent_or_unusable_logo_leaves_the_template_untouched(tmp_path, caplog):
    folder = _unpack("scl/Report5.docx", tmp_path / "docx")
    before = _files(folder)
    assert not replace_organization_logo(folder, "scl/Report5.docx", None)
    assert not replace_organization_logo(folder, "scl/Report5.docx", "")
    assert not caplog.records  # having no logo is normal

    (tmp_path / "secret-dir").mkdir()
    for name, path in _unusable_logos(tmp_path / "secret-dir").items():
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            assert not replace_organization_logo(folder, "scl/Report5.docx", path), name
        assert len(caplog.records) == 1 and "secret-dir" not in caplog.text, name
    assert _files(folder) == before


def test_oversized_logos_are_rejected(tmp_path, monkeypatch):
    logo = _logo(tmp_path / "logo.png")
    monkeypatch.setattr(report_logo, "_MAX_PIXELS", 100)
    assert load_logo(logo) is None
    monkeypatch.undo()
    monkeypatch.setattr(config, "DEFAULT_REPORT_LOGO_PATH", None)
    monkeypatch.setattr(report_logo, "_MAX_BYTES", 10)
    assert load_logo(logo) is None


def test_configured_default_is_used_only_without_a_usable_own_logo(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DEFAULT_REPORT_LOGO_PATH", _logo(tmp_path / "default.png", color=BLUE))
    assert load_logo(_logo(tmp_path / "own.png")).getpixel((5, 5)) == RED
    assert load_logo(None).getpixel((5, 5)) == BLUE
    assert load_logo(tmp_path / "nope.png").getpixel((5, 5)) == BLUE


@pytest.mark.private_docx
@needs_templates
def test_unknown_template_logo_keeps_the_document(tmp_path, monkeypatch, caplog):
    folder = _unpack("scl/Report6.docx", tmp_path / "docx")
    before = _files(folder)
    monkeypatch.setitem(LOGO_SLOTS, "scl/Report6.docx", LOGO_SLOTS["scl/Report6.docx"]._replace(md5="0" * 32))
    assert not replace_organization_logo(folder, "scl/Report6.docx", _logo(tmp_path / "logo.png"))
    assert _files(folder) == before and "no recognisable logo slot" in caplog.text


@pytest.mark.private_docx
@needs_templates
def test_template_logo_file_survives_when_another_picture_uses_it(tmp_path):
    folder = _unpack("scl/Report5.docx", tmp_path / "docx")
    rels = folder / "word" / "_rels" / "document.xml.rels"
    tree = etree.parse(str(rels))
    etree.SubElement(
        tree.getroot(),
        f"{{{report_logo._PKG_REL}}}Relationship",
        Id="rIdOther",
        Type=f"{report_logo._REL}/image",
        Target="media/image20.png",
    )
    tree.write(str(rels))
    assert replace_organization_logo(folder, "scl/Report5.docx", _logo(tmp_path / "logo.png"))
    assert file_md5(folder / "word" / "media" / "image20.png") == LOGO_SLOTS["scl/Report5.docx"].md5
    assert "document.xml" not in _logo_targets(folder)


PREFIXES = (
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


def _generate(report: int, folder: Path, logo, monkeypatch) -> Path:
    """Run the real Report5/6 generator with fabricated data; return its DOCX."""
    folder.mkdir()
    output = folder.parent / f"{folder.name}.docx"
    monkeypatch.setattr(word_helper, "convert_docx_to_pdf", lambda docx, pdf: shutil.copyfile(docx, output))
    info = {key: "نمونه" for key in ("studentname", "instname", "conname", "#name", "#con_name", "#inst_name")}
    for prefix in PREFIXES:
        info.update({f"{prefix}statefast": "خفیف", f"{prefix}interfast": "کم", f"{prefix}scorefast": "۴"})
    needed = [f"{prefix}fast2" for prefix in PREFIXES]
    unneeded = [f"{prefix}fast{level}" for prefix in PREFIXES for level in (1, 3, 4)]
    if report == 5:
        word_helper.generate_fifth_report_documents(folder, info, [], [], "0", needed, unneeded, logo_path=logo)
    else:
        word_helper.generate_sixth_report_documents(folder, info, "0", needed, unneeded, logo_path=logo)
    return output


@pytest.mark.private_docx
@needs_templates
@pytest.mark.parametrize("report", [5, 6])
def test_logos_do_not_leak_between_organizations(report, tmp_path, monkeypatch):
    logos = {
        "a": _logo(tmp_path / "a.png", color=RED),
        "b": _logo(tmp_path / "b.png", color=BLUE),
        "none": None,
        "broken": tmp_path / "nope.png",
    }
    seen = {}
    for name, logo in logos.items():
        with zipfile.ZipFile(_generate(report, tmp_path / name, logo, monkeypatch)) as archive:
            media = [n for n in archive.namelist() if "organization_logo" in n]
            if media:
                (tmp_path / "picture.png").write_bytes(archive.read(media[0]))
                image = Image.open(tmp_path / "picture.png")
                seen[name] = image.getpixel((image.width // 2, image.height // 2))
    assert seen == {"a": RED, "b": BLUE}


def test_ag_generators_separate_the_logo_from_the_charts():
    images, logo = word_helper._split_logo("image14.jpeg", ["image7.png", "image14.jpeg"], ["chart", "logo"])
    assert (images, logo) == ([("image7.png", "chart")], "logo")
    assert word_helper._split_logo("image14.jpeg", ["image7.png"], ["chart"]) == ([("image7.png", "chart")], None)


def test_scl_renderers_hand_over_the_organization_logo(tmp_path, monkeypatch):
    passed = {}
    for name in ("third", "forth", "fifth", "sixth"):
        monkeypatch.setattr(
            scl_reports,
            f"generate_{name}_report_documents",
            lambda name=name, **kwargs: passed.__setitem__(name, kwargs["logo_path"]),
        )
    monkeypatch.setattr(scl_reports, "render_r5_scores_chart", lambda *args: tmp_path / "chart.png")
    monkeypatch.setattr(scl_reports, "SCL_REPORT3_IMAGE_MAP", {})
    visuals = {key: tmp_path / key for key in ("image5.png", "roadmap_surface", "roadmap_psych", "roadmap_root")}
    monkeypatch.setattr(scl_reports, "render_r3_visuals", lambda *args, **kwargs: visuals)
    monkeypatch.setattr(scl_reports, "report3_ocd_media_for_active_subtypes", lambda *args: ())
    context = MagicMock(image_selections={}, report5_user_info={}, report3_user_info={}, report3_text_replacements={})
    context.student.logo_path = "org-logo.png"
    for spec in scl_reports.SCL_REPORT_REGISTRY.values():
        spec.renderer(context, tmp_path, tmp_path)
    assert passed == dict.fromkeys(("third", "forth", "fifth", "sixth"), "org-logo.png")


@pytest.mark.parametrize(
    "role, logos, expected",
    [
        ("ins", {"institute_logo": "ins.png", "ocon_logo": "other.png"}, "ins.png"),
        ("sch", {"school_logo": "sch.png", "ocon_logo": "other.png"}, "sch.png"),
        ("ocon", {"ocon_logo": "ocon.png", "institute_logo": "other.png"}, "ocon.png"),
        ("ins", {"institute_logo": None, "ocon_logo": "other.png"}, None),
        ("ocon", {"ocon_logo": None, "institute_logo": "other.png"}, None),
    ],
)
def test_scheduler_uses_only_the_owners_own_logo(role, logos, expected, monkeypatch):
    import scheduler.scheduler as scheduler_module

    student = {"owner_role": role, "phone": "0", **logos}
    monkeypatch.setattr(scheduler_module, "session_scope", MagicMock())
    monkeypatch.setattr(scheduler_module, "get_scheduler_student_context", lambda **kwargs: student)
    worker = object.__new__(scheduler_module.AGReportScheduler)  # no Redis connection

    logo_path = worker._get_student_info("1")[-1]

    assert logo_path == (os.path.join(scheduler_module.INS_PIC_DIR, expected) if expected else None)


def test_student_context_query_reads_every_owner_logo():
    session = MagicMock()
    scheduler_reports.get_scheduler_student_context(session, 1)
    columns = session.execute.call_args.args[0].selected_columns
    assert {name: columns[name].element.table.name for name in ("institute_logo", "school_logo", "ocon_logo")} == {
        "institute_logo": "ins",
        "school_logo": "sch",
        "ocon_logo": "ocon",
    }


def _soffice() -> str | None:
    for candidate in (
        os.environ.get("AG_LIBREOFFICE_PATH"),
        shutil.which("soffice"),
        "/opt/libreoffice26.8/program/soffice",
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


@pytest.mark.private_docx
@needs_templates
@pytest.mark.skipif(_soffice() is None or shutil.which("pdftoppm") is None, reason="needs LibreOffice and pdftoppm")
@pytest.mark.parametrize("key", ["scl/Report4.docx", "scl/Report5.docx", "scl/Report6.docx"])
def test_logo_is_visible_at_the_top_left_of_the_pdf(key, tmp_path):
    folder = _unpack(key, tmp_path / "docx")
    replace_organization_logo(folder, key, _logo(tmp_path / "logo.png", color=RED))
    docx = tmp_path / "Report.docx"
    word_helper.zip_word_folder(folder, docx)
    subprocess.run(
        [
            _soffice(),
            f"-env:UserInstallation={(tmp_path / 'profile').as_uri()}",
            "--headless",
            "--convert-to",
            "pdf",
            "--outdir",
            str(tmp_path),
            str(docx),
        ],
        check=True,
        capture_output=True,
        timeout=240,
    )
    subprocess.run(
        [
            "pdftoppm",
            "-r",
            "50",
            "-f",
            "2",
            "-l",
            "2",
            "-png",
            "-singlefile",
            str(tmp_path / "Report.pdf"),
            str(tmp_path / "page"),
        ],
        check=True,
    )
    page = Image.open(tmp_path / "page.png")
    page.crop((0, 0, page.width // 4, page.height // 10)).save(tmp_path / "corner.png")
    left, top, right, bottom = _ink_box(tmp_path / "corner.png", RED)
    millimetres = 25.4 / 50
    assert 8 <= (right - left) * millimetres <= 15
    assert (right - left) / (bottom - top) == pytest.approx(1, abs=0.12)
