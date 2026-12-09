"""Verify and stage a private, versioned report-template archive for CI."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from typing import Mapping


MANIFEST_PATH = Path(__file__).with_name("private_report_template_manifest.json")
MAX_ARCHIVE_BYTES = 250 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 150 * 1024 * 1024
CHUNK_SIZE = 1024 * 1024


class ProvisioningError(Exception):
    """The private template bundle did not match the reviewed manifest."""


def load_manifest(path: Path = MANIFEST_PATH) -> dict[str, str]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProvisioningError("checksum manifest is unavailable") from exc
    if not isinstance(value, dict) or not value:
        raise ProvisioningError("checksum manifest is invalid")
    if any(
        not isinstance(name, str)
        or not isinstance(digest, str)
        or len(digest) != 64
        or any(char not in "0123456789abcdef" for char in digest)
        or "\\" in name
        or name.startswith("/")
        or ":" in name
        or any(part in {"", ".", ".."} for part in PurePosixPath(name).parts)
        or PurePosixPath(name).suffix.lower() != ".docx"
        for name, digest in value.items()
    ):
        raise ProvisioningError("checksum manifest is invalid")
    return value


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validated_members(archive: zipfile.ZipFile, manifest: Mapping[str, str]):
    expected_directories = {
        parent.as_posix()
        for name in manifest
        for parent in PurePosixPath(name).parents
        if parent.as_posix() != "."
    }
    members = {}
    total_size = 0
    for info in archive.infolist():
        name = info.filename
        if "\\" in name or name.startswith("/") or ":" in name:
            raise ProvisioningError("archive paths are invalid")
        path = PurePosixPath(name.rstrip("/"))
        if not path.parts or any(part in {"", ".", ".."} for part in path.parts):
            raise ProvisioningError("archive paths are invalid")
        if info.is_dir():
            if path.as_posix() not in expected_directories:
                raise ProvisioningError("archive inventory differs from manifest")
            continue
        mode = (info.external_attr >> 16) & 0xFFFF
        file_type = stat.S_IFMT(mode)
        if file_type not in {0, stat.S_IFREG} or info.flag_bits & 0x1:
            raise ProvisioningError("archive contains an unsupported file entry")
        if name not in manifest or name in members:
            raise ProvisioningError("archive inventory differs from manifest")
        if path.suffix.lower() != ".docx":
            raise ProvisioningError("archive inventory differs from manifest")
        members[name] = info
        total_size += info.file_size
        if total_size > MAX_UNCOMPRESSED_BYTES:
            raise ProvisioningError("archive exceeds the permitted size")
    if set(members) != set(manifest):
        raise ProvisioningError("archive inventory differs from manifest")
    return members


def provision_archive(
    archive_path: Path,
    target: Path,
    expected_archive_sha256: str,
    manifest: Mapping[str, str] | None = None,
) -> int:
    """Verify an exact archive and atomically stage its files at ``target``."""
    archive_path = Path(archive_path)
    target = Path(target)
    expected = manifest if manifest is not None else load_manifest()
    if len(expected_archive_sha256) != 64 or any(
        char not in "0123456789abcdef" for char in expected_archive_sha256
    ):
        raise ProvisioningError("archive checksum configuration is invalid")
    try:
        if not archive_path.is_file() or archive_path.stat().st_size > MAX_ARCHIVE_BYTES:
            raise ProvisioningError("archive is unavailable or exceeds the permitted size")
        if _sha256_file(archive_path) != expected_archive_sha256:
            raise ProvisioningError("archive checksum does not match")
        if target.exists() or target.is_symlink():
            raise ProvisioningError("template destination already exists")
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=".private-templates-", dir=target.parent))
        os.chmod(staging, 0o700)
        try:
            with zipfile.ZipFile(archive_path) as bundle:
                members = _validated_members(bundle, expected)
                for name, info in members.items():
                    destination = staging.joinpath(*PurePosixPath(name).parts)
                    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    digest = hashlib.sha256()
                    with bundle.open(info) as source, destination.open("xb") as output:
                        for chunk in iter(lambda: source.read(CHUNK_SIZE), b""):
                            digest.update(chunk)
                            output.write(chunk)
                    if digest.hexdigest() != expected[name]:
                        raise ProvisioningError("template checksum does not match")
                    os.chmod(destination, 0o600)
            os.replace(staging, target)
        except Exception:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise ProvisioningError("private template provisioning failed") from exc
    return len(expected)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--archive-sha256", required=True)
    args = parser.parse_args()
    try:
        count = provision_archive(args.archive, args.target, args.archive_sha256)
    except ProvisioningError:
        print("Private report template provisioning failed integrity or configuration checks.")
        return 1
    print(f"Verified and staged {count} private report templates.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
