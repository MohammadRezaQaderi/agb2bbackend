"""Server-authoritative NAMA pricing (NAMA-07.1).

Source precedence, decided once per read:

1. The ``nama_price_state`` row exists (the staged ``2027_03_10_create_nama_pricing`` step
   creates the tables and seeds that row unconfigured): the database is the only source. Its active schedule prices NAMA; with none active, checkout is
   closed. ``AG_NAMA_PRICE_TIERS`` / ``AG_NAMA_UNIT_PRICE_TOMAN`` are then ignored (the admin
   panel warns when they are still set), so environment prices can never override or reopen
   what an administrator published or closed.
2. No state row yet (the step has not run): the existing environment configuration applies,
   as before NAMA-07.1.

Schedules are immutable once saved; publishing one is a conditional update of the singleton
state row on the revision the administrator saw (optimistic concurrency), recorded in
``nama_price_activation`` with the previous and new schedule. Orders copy unit prices, totals
and the schedule version when they are created; later price changes never touch them.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy import inspect, select, update
from sqlalchemy.exc import IntegrityError

import config
from helper.db.sqlalchemy import session_scope
from helper.db.sqlalchemy.models import (
    Admin,
    NamaPriceActivation,
    NamaPriceSchedule,
    NamaPriceState,
    NamaPriceTier,
)

MAX_UNIT_PRICE_TOMAN = 2_000_000_000
REQUEST_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,100}$")
_TABLES_CHECK_SECONDS = 60
_tables_seen: dict[int, tuple[bool, float]] = {}


class PricingError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class PricingSnapshot:
    """One consistent read of the active NAMA prices."""

    source: str | None  # "database", "environment" or None (unconfigured)
    tiers: tuple[tuple[int, int], ...] | None
    version: str | None
    schedule_id: int | None = None
    revision: int | None = None


def tables_ready(bind=None) -> bool:
    """Whether the pricing tables exist on this engine. A positive answer is cached per engine
    (tables are never dropped); a negative one is rechecked at most once a minute so the staged
    step takes effect without a restart."""
    if bind is None:
        from helper.db.sqlalchemy.engine import get_engine

        bind = get_engine()
    engine = getattr(bind, "engine", bind)
    key = id(engine)
    seen = _tables_seen.get(key)
    now = time.monotonic()
    if seen is not None and (seen[0] or now - seen[1] < _TABLES_CHECK_SECONDS):
        return seen[0]
    ready = inspect(engine).has_table("nama_price_state")
    _tables_seen[key] = (ready, now)
    return ready


def reset_cache() -> None:
    _tables_seen.clear()


def _environment_tiers() -> tuple[tuple[int, int], ...] | None:
    if config.NAMA_PRICE_TIERS_INVALID:
        return None
    if config.NAMA_PRICE_TIERS:
        return tuple(config.NAMA_PRICE_TIERS)
    if config.NAMA_UNIT_PRICE_TOMAN is not None:
        return ((1, config.NAMA_UNIT_PRICE_TOMAN),)
    return None


def environment_version(tiers: tuple[tuple[int, int], ...]) -> str:
    if len(tiers) == 1 and tiers[0][0] == 1:
        return f"nama-unit-{tiers[0][1]}"
    return "nama-tiers-" + "-".join(f"{minimum}x{price}" for minimum, price in tiers)


def schedule_version(schedule_id: int) -> str:
    return f"nama-schedule-{schedule_id}"


def environment_configured() -> bool:
    return bool(config.NAMA_PRICE_TIERS or config.NAMA_UNIT_PRICE_TOMAN is not None or config.NAMA_PRICE_TIERS_INVALID)


def _schedule_tiers(session, schedule_id: int) -> tuple[tuple[int, int], ...]:
    rows = session.execute(
        select(NamaPriceTier.min_quantity, NamaPriceTier.unit_price_toman)
        .where(NamaPriceTier.schedule_id == schedule_id)
        .order_by(NamaPriceTier.position)
    ).all()
    return tuple((int(minimum), int(price)) for minimum, price in rows)


def _state(session) -> NamaPriceState:
    state = session.get(NamaPriceState, 1)
    if state is None:
        # The migration seeds this row; tolerate a missing one as "unconfigured".
        state = NamaPriceState(id=1, active_schedule_id=None, revision=0)
        session.add(state)
        session.flush()
    return state


def snapshot(session=None) -> PricingSnapshot:
    """The active prices, read once, from the source selected by the precedence rule."""
    if session is None:
        if not tables_ready():
            return _environment_snapshot()
        with session_scope() as own:
            return snapshot(own)
    if not tables_ready(session.get_bind()):
        return _environment_snapshot()
    state = session.get(NamaPriceState, 1)
    if state is None:
        return _environment_snapshot()
    if state.active_schedule_id is None:
        return PricingSnapshot(None, None, None, None, state.revision)
    tiers = _schedule_tiers(session, state.active_schedule_id)
    return PricingSnapshot("database", tiers, schedule_version(state.active_schedule_id), state.active_schedule_id, state.revision)


def _environment_snapshot() -> PricingSnapshot:
    tiers = _environment_tiers()
    return PricingSnapshot("environment" if tiers else None, tiers, environment_version(tiers) if tiers else None)


# --------------------------------------------------------------------------- validation


def validate_tiers(raw: Any) -> tuple[list[dict[str, int]], dict[int, dict[str, str]]]:
    """Normalise ``[{min_quantity, unit_price_toman}]`` and report per-tier errors.

    1..5 tiers; whole numbers only; the first tier starts at 1; minimums strictly increase (no
    overlaps; tiers are contiguous by construction, so there are no gaps: tier N covers
    ``min_N .. min_(N+1) - 1`` and the last one everything above); every minimum is within the
    purchase limit and every price is a positive whole number of toman.
    """
    if not isinstance(raw, list) or not 1 <= len(raw) <= config.NAMA_MAX_PRICE_TIERS:
        raise PricingError("invalid", f"تعداد پله‌ها باید بین ۱ و {config.NAMA_MAX_PRICE_TIERS} باشد.")
    tiers: list[dict[str, int]] = []
    errors: dict[int, dict[str, str]] = {}
    for index, tier in enumerate(raw):
        tier = tier if isinstance(tier, dict) else {}
        minimum, price = tier.get("min_quantity"), tier.get("unit_price_toman")
        problems: dict[str, str] = {}
        if type(minimum) is not int or not 1 <= minimum <= config.NAMA_MAX_PURCHASE_QUANTITY:
            problems["min_quantity"] = "حداقل تعداد باید عدد صحیح مثبت و در محدوده خرید باشد."
        if type(price) is not int or not 0 < price <= MAX_UNIT_PRICE_TOMAN:
            problems["unit_price_toman"] = "قیمت باید عدد صحیح مثبت (تومان) باشد."
        if not problems:
            if index == 0 and minimum != 1:
                problems["min_quantity"] = "پله اول باید از تعداد ۱ شروع شود."
            elif index > 0 and tiers and minimum <= tiers[-1]["min_quantity"]:
                problems["min_quantity"] = "حداقل تعداد هر پله باید از پله قبل بیشتر باشد (هم‌پوشانی)."
        if problems:
            errors[index] = problems
        if type(minimum) is int and type(price) is int:
            tiers.append({"min_quantity": minimum, "unit_price_toman": price})
    return tiers, errors


def require_valid(raw: Any) -> list[dict[str, int]]:
    tiers, errors = validate_tiers(raw)
    if errors:
        raise PricingError("invalid", "جدول قیمت معتبر نیست.")
    return tiers


def tier_ranges(tiers) -> list[dict[str, int | None]]:
    pairs = [(t["min_quantity"], t["unit_price_toman"]) if isinstance(t, dict) else t for t in tiers]
    return [
        {
            "min_quantity": minimum,
            "max_quantity": pairs[index + 1][0] - 1 if index + 1 < len(pairs) else None,
            "unit_price_toman": price,
        }
        for index, (minimum, price) in enumerate(pairs)
    ]


# --------------------------------------------------------------------------- mutations


def save_draft(session, admin_id: int, raw_tiers: Any, note: Any = None) -> int:
    """Store a validated, immutable schedule (not active). Returns its id."""
    tiers = require_valid(raw_tiers)
    if note is not None and (not isinstance(note, str) or len(note.strip()) > 200):
        raise PricingError("invalid", "توضیح باید حداکثر ۲۰۰ نویسه باشد.")
    schedule = NamaPriceSchedule(created_by_admin_id=admin_id, note=(note or "").strip() or None)
    session.add(schedule)
    session.flush()
    for position, tier in enumerate(tiers, start=1):
        session.add(
            NamaPriceTier(
                schedule_id=schedule.id,
                position=position,
                min_quantity=tier["min_quantity"],
                unit_price_toman=tier["unit_price_toman"],
            )
        )
    session.flush()
    return schedule.id


def activate(session, admin_id: int, schedule_id: int | None, expected_revision: Any, request_key: Any) -> dict:
    """Publish ``schedule_id`` (``None`` closes checkout) if the state is still at
    ``expected_revision``. Idempotent per ``request_key``: a replay returns the recorded result
    without changing anything."""
    if not isinstance(request_key, str) or not REQUEST_KEY.match(request_key):
        raise PricingError("invalid", "کلید درخواست معتبر نیست.")
    replay = session.execute(
        select(NamaPriceActivation).where(NamaPriceActivation.request_key == request_key)
    ).scalars().first()
    if replay is not None:
        if replay.new_schedule_id != schedule_id or replay.admin_id != admin_id:
            raise PricingError("conflict", "این کلید درخواست قبلاً برای عملیات دیگری استفاده شده است.")
        return {"revision": replay.revision, "active_schedule_id": replay.new_schedule_id, "replayed": True}
    if type(expected_revision) is not int or expected_revision < 0:
        raise PricingError("invalid", "نسخه فعلی قیمت‌گذاری مشخص نیست.")
    if schedule_id is not None:
        if type(schedule_id) is not int or session.get(NamaPriceSchedule, schedule_id) is None:
            raise PricingError("not_found", "پیش‌نویس قیمت یافت نشد.")
        require_valid([{"min_quantity": m, "unit_price_toman": p} for m, p in _schedule_tiers(session, schedule_id)])
    state = _state(session)
    previous = state.active_schedule_id
    if state.revision == expected_revision and previous == schedule_id:
        raise PricingError("unchanged", "این پیکربندی هم‌اکنون فعال است.")
    new_revision = expected_revision + 1
    result = session.execute(
        update(NamaPriceState)
        .where(NamaPriceState.id == 1, NamaPriceState.revision == expected_revision)
        .values(
            active_schedule_id=schedule_id,
            revision=new_revision,
            updated_time=_now(),
            updated_by_admin_id=admin_id,
        )
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise PricingError("conflict", "قیمت‌گذاری هم‌زمان توسط مدیر دیگری تغییر کرده است؛ صفحه را تازه کنید و دوباره بررسی کنید.")
    session.add(
        NamaPriceActivation(
            request_key=request_key,
            revision=new_revision,
            previous_schedule_id=previous,
            new_schedule_id=schedule_id,
            admin_id=admin_id,
        )
    )
    try:
        session.flush()
    except IntegrityError as error:  # the same revision or key won by a concurrent request
        raise PricingError("conflict", "قیمت‌گذاری هم‌زمان تغییر کرده است؛ دوباره تلاش کنید.") from error
    session.expire_all()
    return {"revision": new_revision, "active_schedule_id": schedule_id, "previous_schedule_id": previous, "replayed": False}


def _now():
    from datetime import datetime

    return datetime.now()


# --------------------------------------------------------------------------- views


def schedule_view(session, schedule: NamaPriceSchedule, names: dict[int, str]) -> dict:
    return {
        "schedule_id": schedule.id,
        "version": schedule_version(schedule.id),
        "tiers": tier_ranges(_schedule_tiers(session, schedule.id)),
        "note": schedule.note,
        "created_by": names.get(schedule.created_by_admin_id),
        "created_time": schedule.created_time,
    }


def overview(session) -> dict:
    """Everything the pricing page shows; read-only."""
    snap = snapshot(session)
    tables = tables_ready(session.get_bind())
    database = tables and session.get(NamaPriceState, 1) is not None
    data: dict[str, Any] = {
        "managed": database,
        "schema_ready": tables,
        "source": snap.source,
        "configured": snap.tiers is not None,
        "version": snap.version,
        "tiers": tier_ranges(snap.tiers) if snap.tiers else [],
        "active_schedule_id": snap.schedule_id,
        "revision": snap.revision if snap.revision is not None else 0,
        "environment_configured": environment_configured(),
        "environment_invalid": bool(config.NAMA_PRICE_TIERS_INVALID),
        "environment_ignored": database and environment_configured(),
        "drafts": [],
        "history": [],
        "activated_by": None,
        "activated_time": None,
    }
    if not tables:
        return data
    names = dict(session.execute(select(Admin.id, Admin.admin_name)).all())
    schedules = session.execute(
        select(NamaPriceSchedule).order_by(NamaPriceSchedule.id.desc()).limit(20)
    ).scalars().all()
    data["drafts"] = [
        {**schedule_view(session, schedule, names), "active": schedule.id == snap.schedule_id} for schedule in schedules
    ]
    activations = session.execute(
        select(NamaPriceActivation).order_by(NamaPriceActivation.revision.desc()).limit(20)
    ).scalars().all()
    data["history"] = [
        {
            "revision": item.revision,
            "previous_schedule_id": item.previous_schedule_id,
            "new_schedule_id": item.new_schedule_id,
            "previous_version": schedule_version(item.previous_schedule_id) if item.previous_schedule_id else None,
            "new_version": schedule_version(item.new_schedule_id) if item.new_schedule_id else None,
            "admin_name": names.get(item.admin_id),
            "time": item.created_time,
        }
        for item in activations
    ]
    state = session.get(NamaPriceState, 1)
    if state is not None:
        data["activated_by"] = names.get(state.updated_by_admin_id) if state.updated_by_admin_id else None
        data["activated_time"] = state.updated_time
    return data
