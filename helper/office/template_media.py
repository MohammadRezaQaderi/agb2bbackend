"""Find report-template pictures by their content instead of their file name.

The report code refers to each replaceable picture by the media name it had in
the template when the code was written (e.g. ``image26.png``). Word renumbers
media whenever a template is re-saved, so a fixed name can end up pointing at
another picture or at nothing. ``template_media.json`` records an MD5
fingerprint of each such picture; at generation time the fingerprint is looked
up among the deployed template's media, and every file holding that picture
(Word's VML fallback copies included) is replaced.

Regenerate the table after deliberately changing a replaceable picture:
    python scripts/fingerprint_template_media.py
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

FINGERPRINT_FILE = Path(__file__).with_name("template_media.json")


class TemplateMediaError(FileNotFoundError):
    """A replaceable picture is no longer present in the deployed template."""


@lru_cache(maxsize=1)
def _fingerprints() -> dict[str, dict[str, str]]:
    return json.loads(FINGERPRINT_FILE.read_text(encoding="utf-8"))


def file_md5(path: Path | str) -> str:
    return hashlib.md5(Path(path).read_bytes()).hexdigest()


class TemplateMedia:
    """Media of one unzipped DOCX, indexed by content; build once per document."""

    def __init__(self, docx_folder: Path | str, template_key: str):
        self.template_key = template_key
        self.media_dir = Path(docx_folder) / "word" / "media"
        self._by_hash: dict[str, list[str]] = defaultdict(list)
        if self.media_dir.is_dir():
            for path in sorted(self.media_dir.iterdir()):
                if path.is_file():
                    self._by_hash[file_md5(path)].append(path.name)
        self._known = _fingerprints().get(template_key, {})

    def resolve(self, reference_name: str) -> list[str]:
        """Current media file names holding the picture the code calls ``reference_name``."""
        fingerprint = self._known.get(reference_name)
        if fingerprint is None:  # not a fingerprinted slot: keep the name-based behaviour
            return [reference_name]
        names = self._by_hash.get(fingerprint)
        if not names:
            raise TemplateMediaError(
                f"{self.template_key}: the picture for slot {reference_name} is not in the template any more. "
                "If it was replaced on purpose, run scripts/fingerprint_template_media.py."
            )
        return list(names)
