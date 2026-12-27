"""Choosing content for a round: approved items of the chapter, unseen first, then the longest unseen."""

from __future__ import annotations

import json
import random
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from games.models import ContentItem, ContentSeen, utcnow

# bank -> how many items a round of the game takes; "mixed" banks ignore the chapter.
PLAN = {
    "r1": [("passages", 1)], "r2": [("spanWords", 1)], "r3": [("passages", 2)],
    "r4": [("traps", 3), ("fillers", 1)], "f3": [("notifications", 1)], "a2": [("storms", 1)],
    "a3": [("court", 3)], "a4": [("ladderAnxiety", 2)], "e3": [("ladderCourage", 2)],
    "d1": [("negativeThoughts", 7)], "d2": [("energyCards", 8)], "d3": [("brightEndings", 7)],
    "o2": [("leaves", 14)], "o4": [("deliveryTasks", 5), ("mistakes", 1)], "s1": [("chats", 1)],
    "s2": [("messages", 5)], "s3": [("iStatements", 5)], "l1": [("sections", 1)], "l3": [("maps", 1)],
    "e1": [("friend", 5)], "e2": [("stories", 5)], "y3": [("palace", 1)],
}
WHOLE = {"fillers", "notifications", "storms", "mistakes", "palace"}  # one shared item per chapter or for all
LADDERS = {"ladderAnxiety", "ladderCourage"}


class NotEnoughContent(RuntimeError):
    pass


def _load(rows) -> list[dict]:
    return [{"id": row.id, **json.loads(row.payload_json)} for row in rows]


def pick(session: Session, user_id: int, bank: str, chapter: int, count: int, *, endless: bool, rng: random.Random,
         balance_key: str | None = None, step: int | None = None) -> list[dict]:
    chapters = (8, 9, 10) if endless else (chapter,)
    statement = (
        select(ContentItem, ContentSeen.last_seen_at, ContentSeen.seen_count)
        .outerjoin(ContentSeen, (ContentSeen.content_id == ContentItem.id) & (ContentSeen.user_id == user_id))
        .where(ContentItem.bank == bank, ContentItem.status == "approved")
    )
    if bank not in WHOLE:
        statement = statement.where(ContentItem.chapter.in_(chapters))
    rows = session.execute(statement.order_by(ContentItem.item_key)).all()
    if bank in WHOLE:
        return _load([row[0] for row in rows])
    if step is not None:  # ladders: only the two alternatives of this very step
        rows = [row for row in rows if json.loads(row[0].payload_json).get("step") == step]
    if len(rows) < count:
        raise NotEnoughContent(f"{bank}:{chapter}")
    rng.shuffle(rows)
    rows.sort(key=lambda row: row[1] or datetime.min)  # stable: unseen first, in random order
    if balance_key:
        rows = _balanced(rows, count, balance_key)
    return _load([row[0] for row in rows[:count]])


def _balanced(rows, count, key):
    """Keep yes/no answers close to half and half inside one round."""
    yes, no = [], []
    for row in rows:
        (yes if json.loads(row[0].payload_json).get(key) else no).append(row)
    want = min(len(yes), max(count // 2, count - len(no)))
    return yes[:want] + no[:count - want]


def mark_seen(session: Session, user_id: int, content_ids: list[int]) -> None:
    if not content_ids:
        return
    now = utcnow()
    known = {
        row.content_id: row
        for row in session.scalars(
            select(ContentSeen).where(ContentSeen.user_id == user_id, ContentSeen.content_id.in_(content_ids)))
    }
    for content_id in dict.fromkeys(content_ids):
        row = known.get(content_id)
        if row:
            row.seen_count += 1
            row.last_seen_at = now
        else:
            session.add(ContentSeen(user_id=user_id, content_id=content_id, seen_count=1, last_seen_at=now))


def round_content(session: Session, user_id: int, game_id: str, chapter: int, *, endless: bool, seed: int,
                  stage: int = 1) -> dict:
    rng = random.Random(seed)
    pack: dict = {}
    for bank, count in PLAN.get(game_id, ()):
        pack[bank] = pick(session, user_id, bank, chapter, count, endless=endless, rng=rng,
                          balance_key="qa" if bank == "brightEndings" else None,
                          step=stage if bank in LADDERS and not endless else None)
        if not pack[bank]:
            raise NotEnoughContent(bank)
    return pack


def content_ids(pack: dict) -> list[int]:
    return [item["id"] for bank, items in pack.items() if bank not in WHOLE for item in items]


def is_ready(session: Session) -> bool:
    return bool(session.scalar(select(func.count()).select_from(ContentItem).where(ContentItem.status == "approved")))
