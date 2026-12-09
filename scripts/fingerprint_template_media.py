"""Record content fingerprints of the replaceable pictures in the report templates.

Run from the repository root after a template's replaceable pictures change:
    python scripts/fingerprint_template_media.py [template_root]

``template_root`` defaults to ./report_templates. The slot names below are the
names the report code uses; their pictures are read from the templates at the
time of running, so run this against templates whose pictures match those
names (normally the templates the code was written against).
"""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from helper.diagram.ag_report1 import MEDIA_TARGETS as AG_REPORT1_TARGETS  # noqa: E402
from helper.diagram.ag_report2.report import MEDIA_TARGETS as AG_REPORT2_TARGETS  # noqa: E402
from helper.office import scl_psshi  # noqa: E402
from helper.office.scl_reports import (  # noqa: E402
    SCL_REPORT3_IMAGE_MAP,
    SCL_REPORT3_OCD_COUNT_TARGETS,
    SCL_REPORT3_OCD_SUBTYPE_TARGETS,
)
from helper.office.template_media import FINGERPRINT_FILE  # noqa: E402

SLOTS = {
    "ag/Report1.docx": [*AG_REPORT1_TARGETS, "image14.jpeg"],
    "ag/Report2.docx": [*AG_REPORT2_TARGETS, "image15.jpeg"],
    "scl/Report3.docx": [
        *(target for choices in SCL_REPORT3_IMAGE_MAP.values() for target, _ in choices),
        *SCL_REPORT3_OCD_SUBTYPE_TARGETS.values(),
        *SCL_REPORT3_OCD_COUNT_TARGETS.values(),
        "image4.png",
        "image5.png",
    ],
    "scl/Report4.docx": [scl_psshi.PSSHI_RADAR_TARGET],
    "scl/Report5.docx": ["image2.png"],
}


def main(template_root: Path) -> None:
    table = {}
    for key, names in SLOTS.items():
        with zipfile.ZipFile(template_root / key) as archive:
            media = {
                name.rsplit("/", 1)[-1]: hashlib.md5(archive.read(name)).hexdigest()
                for name in archive.namelist() if name.startswith("word/media/")
            }
        missing = sorted(set(names) - set(media))
        if missing:
            raise SystemExit(f"{key}: slots not found in the template: {missing}")
        table[key] = {name: media[name] for name in sorted(set(names))}
        hashes = list(table[key].values())
        if len(hashes) != len(set(hashes)):
            raise SystemExit(f"{key}: two slots share one picture, so content lookup would be ambiguous")
    FINGERPRINT_FILE.write_text(json.dumps(table, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {FINGERPRINT_FILE} ({sum(len(v) for v in table.values())} slots)")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "report_templates")
