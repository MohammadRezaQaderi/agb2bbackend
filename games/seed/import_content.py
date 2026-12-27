"""Loads seed/content/*.json into game_content_item. Safe to repeat: unchanged items are left alone."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from sqlalchemy import select

from games.models import ContentItem, utcnow

FOLDER = Path(__file__).resolve().parent / "content"
REVIEWER = "ai-review-v1"


def load_files() -> dict[str, list[dict]]:
    return {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted(FOLDER.glob("*.json"))}


def split(item: dict) -> tuple[int, str]:
    """Chapter and payload of an item. Shared banks carry c=0 in the files and live in chapter 1."""
    payload = {key: value for key, value in item.items() if key != "c"}
    return item["c"] or 1, json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def key_of(chapter: int, payload: str) -> str:
    return f"{chapter:02d}-{hashlib.sha256(payload.encode()).hexdigest()[:24]}"


def import_all(content: dict[str, list[dict]]) -> dict[str, int]:
    from helper.db.sqlalchemy.session import session_scope

    report = {"new": 0, "same": 0, "retired": 0}
    with session_scope() as session:
        known = {(row.bank, row.item_key): row for row in session.scalars(select(ContentItem))}
        for bank, items in content.items():
            for item in items:
                chapter, payload = split(item)
                row = known.pop((bank, key_of(chapter, payload)), None)
                if row is None:
                    session.add(ContentItem(bank=bank, item_key=key_of(chapter, payload), chapter=chapter,
                                            payload_json=payload, status="approved", reviewed_by=REVIEWER,
                                            reviewed_at=utcnow()))
                    report["new"] += 1
                else:
                    if row.status == "retired" and row.reviewed_by == REVIEWER:
                        row.status = "approved"
                    report["same"] += 1
        # An edited text is a new item; the old one is retired, never deleted, because rounds may point at it.
        for (bank, _), row in known.items():
            if bank in content and row.reviewed_by == REVIEWER and row.status == "approved":
                row.status = "retired"
                report["retired"] += 1
    return report
