import hashlib

import pytest

from helper.office import template_media
from helper.office.template_media import TemplateMedia, TemplateMediaError
from helper.office.word_helper import replace_template_images


def _folder(tmp_path, files):
    media = tmp_path / "word" / "media"
    media.mkdir(parents=True)
    for name, data in files.items():
        (media / name).write_bytes(data)
    return tmp_path


@pytest.fixture
def fingerprints(monkeypatch):
    table = {"x/Report.docx": {"image26.png": hashlib.md5(b"face").hexdigest()}}
    monkeypatch.setattr(template_media, "_fingerprints", lambda: table)
    return table


def test_renamed_picture_is_found_with_its_fallback_copy(tmp_path, fingerprints):
    folder = _folder(tmp_path, {"image23.png": b"face", "image320.png": b"face", "image26.png": b"other"})
    assert TemplateMedia(folder, "x/Report.docx").resolve("image26.png") == ["image23.png", "image320.png"]


def test_missing_picture_raises_a_clear_error(tmp_path, fingerprints):
    folder = _folder(tmp_path, {"image26.png": b"replaced by designer"})
    with pytest.raises(TemplateMediaError, match="image26.png"):
        TemplateMedia(folder, "x/Report.docx").resolve("image26.png")


def test_unknown_slots_keep_name_based_behaviour(tmp_path, fingerprints):
    folder = _folder(tmp_path, {"image2.png": b"chart"})
    assert TemplateMedia(folder, "x/Report.docx").resolve("image2.png") == ["image2.png"]


def test_replace_template_images_writes_every_copy_and_leaves_the_old_name(tmp_path, fingerprints):
    folder = _folder(tmp_path, {"image23.png": b"face", "image320.png": b"face", "image26.png": b"other"})
    new = tmp_path / "new.png"
    new.write_bytes(b"generated")
    replace_template_images(folder, "x/Report.docx", ["image26.png"], [new])
    media = folder / "word" / "media"
    assert (media / "image23.png").read_bytes() == b"generated"
    assert (media / "image320.png").read_bytes() == b"generated"
    assert (media / "image26.png").read_bytes() == b"other"


def test_committed_table_covers_every_report_template():
    table = template_media._fingerprints()
    assert set(table) == {
        "ag/Report1.docx",
        "ag/Report2.docx",
        "scl/Report3.docx",
        "scl/Report4.docx",
        "scl/Report5.docx",
    }
    for slots in table.values():
        assert len(set(slots.values())) == len(slots)  # one picture per slot
