"""SQLAlchemy models of the game_ tables. Times are UTC, so the shared TimestampMixin is not used."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    BigInteger, Boolean, Date, DateTime, ForeignKey, Integer, Numeric, SmallInteger, String, Unicode, UnicodeText,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

BigId = BigInteger().with_variant(Integer, "sqlite")


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class GameBase(DeclarativeBase):
    """Own metadata: nothing here can touch Hedayat's tables."""


class Profile(GameBase):
    __tablename__ = "game_profile"

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    nickname: Mapped[str | None] = mapped_column(Unicode(40))
    xp: Mapped[int] = mapped_column(Integer, default=0)
    level_no: Mapped[int] = mapped_column(Integer, default=1)
    coins: Mapped[int] = mapped_column(Integer, default=0)
    week_key: Mapped[str | None] = mapped_column(String(10))
    week_active_days: Mapped[int] = mapped_column(SmallInteger, default=0)
    streak_weeks: Mapped[int] = mapped_column(Integer, default=0)
    avatar_json: Mapped[str] = mapped_column(UnicodeText, default="{}")
    settings_json: Mapped[str] = mapped_column(UnicodeText, default="{}")
    onboarded_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_time: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    edited_time: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Progress(GameBase):
    __tablename__ = "game_progress"
    __table_args__ = (UniqueConstraint("user_id", "game_id", name="uq_game_progress_user_game"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    game_id: Mapped[str] = mapped_column(String(8))
    stage: Mapped[int] = mapped_column(Integer, default=1)
    max_stage: Mapped[int] = mapped_column(Integer, default=1)
    streak: Mapped[int] = mapped_column(SmallInteger, default=0)
    fails: Mapped[int] = mapped_column(SmallInteger, default=0)
    micro: Mapped[Decimal] = mapped_column(Numeric(4, 2), default=0)
    stars_total: Mapped[int] = mapped_column(Integer, default=0)
    points_total: Mapped[int] = mapped_column(Integer, default=0)
    best_score: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    rounds_count: Mapped[int] = mapped_column(Integer, default=0)
    stage_stars_json: Mapped[str] = mapped_column(UnicodeText, default="{}")
    extra_json: Mapped[str] = mapped_column(UnicodeText, default="{}")
    resume_round_id: Mapped[int | None] = mapped_column(BigInteger)
    resume_json: Mapped[str | None] = mapped_column(UnicodeText)
    resume_expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_played_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_time: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    edited_time: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Round(GameBase):
    __tablename__ = "game_round"
    __table_args__ = (UniqueConstraint("user_id", "client_round_id", name="uq_game_round_client"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    game_id: Mapped[str] = mapped_column(String(8))
    client_round_id: Mapped[str] = mapped_column(String(64))
    stage: Mapped[int] = mapped_column(Integer)
    chapter: Mapped[int] = mapped_column(SmallInteger)
    seed: Mapped[int] = mapped_column(BigInteger)
    params_json: Mapped[str] = mapped_column(UnicodeText)
    status: Mapped[str] = mapped_column(String(12), default="open")
    outcome: Mapped[str | None] = mapped_column(String(12))
    accuracy: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    score: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))
    stars: Mapped[int | None] = mapped_column(SmallInteger)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    metrics_json: Mapped[str | None] = mapped_column(UnicodeText)
    reaction_json: Mapped[str | None] = mapped_column(UnicodeText)
    response_json: Mapped[str | None] = mapped_column(UnicodeText)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)


class Reward(GameBase):
    __tablename__ = "game_reward_ledger"
    __table_args__ = (UniqueConstraint("user_id", "reward_key", name="uq_game_reward_key"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    reward_key: Mapped[str] = mapped_column(String(120))
    reason: Mapped[str] = mapped_column(String(30))
    xp_delta: Mapped[int] = mapped_column(Integer, default=0)
    coin_delta: Mapped[int] = mapped_column(Integer, default=0)
    round_id: Mapped[int | None] = mapped_column(ForeignKey("game_round.id"))
    created_time: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Badge(GameBase):
    __tablename__ = "game_badge"
    __table_args__ = (UniqueConstraint("user_id", "badge_code", name="uq_game_badge"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    badge_code: Mapped[str] = mapped_column(String(40))
    earned_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Inventory(GameBase):
    __tablename__ = "game_inventory"
    __table_args__ = (UniqueConstraint("user_id", "item_code", name="uq_game_inventory"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    item_code: Mapped[str] = mapped_column(String(40))
    acquired_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ContentItem(GameBase):
    __tablename__ = "game_content_item"
    __table_args__ = (UniqueConstraint("bank", "item_key", name="uq_game_content_key"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    bank: Mapped[str] = mapped_column(String(40))
    item_key: Mapped[str] = mapped_column(String(80))
    chapter: Mapped[int] = mapped_column(SmallInteger)
    payload_json: Mapped[str] = mapped_column(UnicodeText)
    status: Mapped[str] = mapped_column(String(12), default="draft")
    version_no: Mapped[int] = mapped_column(Integer, default=1)
    reviewed_by: Mapped[str | None] = mapped_column(Unicode(120))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_time: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    edited_time: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class ContentSeen(GameBase):
    __tablename__ = "game_content_seen"

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    content_id: Mapped[int] = mapped_column(ForeignKey("game_content_item.id"), primary_key=True, autoincrement=False)
    seen_count: Mapped[int] = mapped_column(Integer, default=1)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class DailyPlan(GameBase):
    __tablename__ = "game_daily_plan"
    __table_args__ = (UniqueConstraint("user_id", "local_day", name="uq_game_daily_plan"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    local_day: Mapped[date] = mapped_column(Date)
    quests_json: Mapped[str] = mapped_column(UnicodeText)
    active_seconds: Mapped[int] = mapped_column(Integer, default=0)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime)


class Approval(GameBase):
    __tablename__ = "game_approval"
    __table_args__ = (UniqueConstraint("user_id", "game_id", "chapter", name="uq_game_approval"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    game_id: Mapped[str] = mapped_column(String(8))
    chapter: Mapped[int] = mapped_column(SmallInteger)
    requested_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    approved_by: Mapped[int | None] = mapped_column(Integer)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)


class Assignment(GameBase):
    __tablename__ = "game_assignment"
    __table_args__ = (UniqueConstraint("user_id", "game_id", name="uq_game_assignment"),)

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    game_id: Mapped[str] = mapped_column(String(8))
    assigned_by: Mapped[int] = mapped_column(Integer)
    assigned_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime)


class PrivateNote(GameBase):
    __tablename__ = "game_private_note"

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    game_id: Mapped[str] = mapped_column(String(8))
    note_kind: Mapped[str] = mapped_column(String(30))
    body: Mapped[str] = mapped_column(Unicode(2000))
    shared_with_user_id: Mapped[int | None] = mapped_column(Integer)  # the counselor the student chose to show it to
    created_time: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime)


class Challenge(GameBase):
    __tablename__ = "game_challenge"

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    code: Mapped[str] = mapped_column(String(6), unique=True)
    owner_user_id: Mapped[int] = mapped_column(Integer)
    game_id: Mapped[str] = mapped_column(String(8))
    stage: Mapped[int] = mapped_column(Integer)
    seed: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    created_time: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ChallengeEntry(GameBase):
    __tablename__ = "game_challenge_entry"

    challenge_id: Mapped[int] = mapped_column(ForeignKey("game_challenge.id"), primary_key=True, autoincrement=False)
    user_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    round_id: Mapped[int] = mapped_column(ForeignKey("game_round.id"))
    score: Mapped[Decimal] = mapped_column(Numeric(12, 2))


class Access(GameBase):
    __tablename__ = "game_access"

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    plan_code: Mapped[str] = mapped_column(String(20), default="free")
    source: Mapped[str] = mapped_column(String(40))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime)
    edited_time: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class Event(GameBase):
    __tablename__ = "game_event"

    id: Mapped[int] = mapped_column(BigId, primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer)
    event_name: Mapped[str] = mapped_column(String(40))
    game_id: Mapped[str | None] = mapped_column(String(8))
    props_json: Mapped[str | None] = mapped_column(Unicode(1000))
    occurred_at: Mapped[datetime] = mapped_column(DateTime)
    created_time: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
