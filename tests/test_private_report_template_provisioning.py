from __future__ import annotations

import hashlib
import stat
import zipfile
from pathlib import Path

import pytest

from scripts.provision_private_report_templates import ProvisioningError, provision_archive


def _archive(path: Path, files: dict[str, bytes]) -> str:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        for name, contents in files.items():
            bundle.writestr(name, contents)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _manifest(files: dict[str, bytes]) -> dict[str, str]:
    return {name: hashlib.sha256(contents).hexdigest() for name, contents in files.items()}


def test_verified_private_bundle_is_staged_with_restricted_permissions(tmp_path):
    files = {"ag/Report1.docx": b"private template bytes", "psy/anx/final_report.docx": b"another template"}
    archive = tmp_path / "templates.zip"
    archive_sha = _archive(archive, files)
    target = tmp_path / "report_templates"

    count = provision_archive(archive, target, archive_sha, _manifest(files))

    assert count == len(files)
    assert {path.relative_to(target).as_posix() for path in target.rglob("*.docx")} == set(files)
    for name, contents in files.items():
        path = target / name
        assert path.read_bytes() == contents
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.stat().st_mode) == 0o700


def test_archive_digest_mismatch_fails_without_staging_files(tmp_path):
    archive = tmp_path / "templates.zip"
    _archive(archive, {"ag/Report1.docx": b"private"})
    target = tmp_path / "report_templates"

    with pytest.raises(ProvisioningError, match="archive checksum does not match"):
        provision_archive(archive, target, "0" * 64, {"ag/Report1.docx": "1" * 64})

    assert not target.exists()


@pytest.mark.parametrize(
    "files, manifest",
    [
        ({"ag/Report1.docx": b"private", "extra.txt": b"unexpected"}, {"ag/Report1.docx": "0" * 64}),
        ({"../Report1.docx": b"private"}, {"../Report1.docx": "0" * 64}),
    ],
)
def test_unexpected_or_unsafe_archive_members_are_rejected(tmp_path, files, manifest):
    archive = tmp_path / "templates.zip"
    archive_sha = _archive(archive, files)

    with pytest.raises(ProvisioningError):
        provision_archive(archive, tmp_path / "report_templates", archive_sha, manifest)

    assert not (tmp_path / "report_templates").exists()


def test_member_digest_mismatch_cleans_partial_staging_directory(tmp_path):
    files = {"ag/Report1.docx": b"tampered template"}
    archive = tmp_path / "templates.zip"
    archive_sha = _archive(archive, files)

    with pytest.raises(ProvisioningError, match="template checksum does not match"):
        provision_archive(archive, tmp_path / "report_templates", archive_sha, {"ag/Report1.docx": "0" * 64})

    assert not (tmp_path / "report_templates").exists()
    assert not list(tmp_path.glob(".private-templates-*"))


def test_existing_destination_is_never_overwritten(tmp_path):
    files = {"ag/Report1.docx": b"private"}
    archive = tmp_path / "templates.zip"
    archive_sha = _archive(archive, files)
    target = tmp_path / "report_templates"
    target.mkdir()
    sentinel = target / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")

    with pytest.raises(ProvisioningError, match="destination already exists"):
        provision_archive(archive, target, archive_sha, _manifest(files))

    assert sentinel.read_text(encoding="utf-8") == "keep"
