"""Purchase and Mellat callback through the real routes, with a fake bank and a temporary database.

SQLite runs every transaction as BEGIN IMMEDIATE here. That serializes writers much like the order
row lock on SQL Server does, but it is not evidence of SQL Server's own locking behaviour.
"""

import json
import logging
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, func, select, text
from sqlalchemy.pool import NullPool

import config
import helper.db.sqlalchemy.engine as engine_module
import helper.db.sqlalchemy.session as session_module
from helper import nama_pricing
from helper.db.sqlalchemy.base import Base
from helper.db.sqlalchemy.models import (
    ApiLog,
    CapacityAllocation,
    CapacityLog,
    CapacityPackage,
    Institute,
    PaymentAttempt,
    PaymentVerification,
    PurchaseOrder,
    School,
    Token,
    User,
)
from helper.db.sqlalchemy.session import session_scope
from routers import actions, payments
from scripts import mellat_payments
from services import mellat_gateway, purchase_gateway, purchase_orders

AG = {"category": "AG", "product_id": "AG", "quantity": 20}
SCL = {"category": "SCL", "product_id": "SCL", "quantity": 10}
NAMA = {"category": "NAMA", "product_id": "NAMA", "quantity": 5}
TOKENS = {41: "synthetic-a", 42: "synthetic-b"}


class Crash(BaseException):
    """The process dies here: not an Exception, so no handler can tidy up after it."""


class FakeBank:
    """Remembers what the merchant account would hold. Each step can be told how to answer."""

    def __init__(self):
        self.calls = []
        self.settled = set()
        self.verified = set()
        self.on = {}
        self.issued = 0
        self.lock = threading.Lock()
        self.service = self

    def _answer(self, step, reference, done):
        with self.lock:
            self.calls.append(step)
            behaviour = self.on.get(step)
            behaviour = behaviour.pop(0) if isinstance(behaviour, list) and behaviour else behaviour
            if behaviour == "unreachable":
                raise ConnectionError("synthetic outage")
            if isinstance(behaviour, str) and behaviour.isdigit():
                return behaviour
            if reference in done:
                return {"verify": "43", "settle": "45"}[step]
            done.add(reference)
            if behaviour == "answer lost":
                raise ConnectionError("synthetic timeout after the bank did the work")
            return "0"

    def bpPayRequest(self, **_kwargs):
        self.issued += 1
        return f"0,REF{self.issued}"

    def bpVerifyRequest(self, **kwargs):
        return self._answer("verify", kwargs["saleReferenceId"], self.verified)

    def bpSettleRequest(self, **kwargs):
        return self._answer("settle", kwargs["saleReferenceId"], self.settled)


class Shop:
    def __init__(self, client, bank):
        self.client = client
        self.bank = bank

    def call(self, action, data, user_id=41, endpoint="insert_request"):
        body = {"action_type": action, "request_data": {**data, "user_id": user_id, "token": TOKENS[user_id]}}
        return self.client.post(f"/ag_api/{endpoint}", json=body).json()

    def order(self, *items, key="order-1", user_id=41):
        answer = self.call("ag_create_purchase_order", {"items": list(items), "idempotency_key": key}, user_id)
        return answer["response"]["data"]["order_id"]

    def start(self, order_id, key="pay-1", user_id=41):
        return self.call("ag_start_purchase_payment", {"order_id": order_id, "idempotency_key": key}, user_id)

    def read(self, order_id, user_id=41):
        return self.call("ag_get_purchase_order", {"order_id": order_id}, user_id, "select_request")

    def started(self, *items, **kwargs):
        """An order whose purchaser has been sent to the bank: (order_id, attempt pk, RefId)."""
        order_id = self.order(*items, **kwargs)
        assert self.start(order_id, user_id=kwargs.get("user_id", 41))["tracking_code"]
        with session_scope() as session:
            attempt = session.scalars(select(PaymentAttempt).where(PaymentAttempt.order_id == order_id)).one()
            return order_id, attempt.id, attempt.provider_payment_id

    def callback(self, attempt_pk, ref_id, reference="700001", code="0"):
        """What the bank makes the browser post; returns (payment_status, order_id)."""
        form = {"RefId": ref_id, "ResCode": code, "SaleOrderId": str(attempt_pk)}
        if reference:
            form["SaleReferenceId"] = reference
        answer = self.client.post("/ag_api/payment/mellat/callback", data=form, follow_redirects=False)
        assert answer.status_code == 303
        query = parse_qs(urlsplit(answer.headers["location"]).query)
        return query["payment_status"][0], query.get("order_id", [None])[0]


def reports():
    """Steps recorded for the operator, oldest first."""
    with session_scope() as session:
        return session.scalars(
            select(ApiLog.func_name).where(ApiLog.end_point == "payment/mellat").order_by(ApiLog.id)
        ).all()


def events():
    """(step, bank code) of every event in api_logs, oldest first."""
    with session_scope() as session:
        rows = session.execute(
            select(ApiLog.func_name, ApiLog.data).where(ApiLog.end_point == "payment/mellat").order_by(ApiLog.id)
        ).all()
        return [(step, json.loads(data)["bank_code"]) for step, data in rows]


def next_steps():
    return [row["next"].split(":")[0] for row in mellat_payments.unfinished_payments()]


def books():
    """Everything a payment may change."""
    with session_scope() as session:
        return {
            "orders": dict(session.execute(select(PurchaseOrder.order_id, PurchaseOrder.state)).all()),
            "attempts": dict(session.execute(select(PaymentAttempt.id, PaymentAttempt.state)).all()),
            "capacity": dict(
                session.execute(
                    select(CapacityPackage.package_name, CapacityPackage.allowed).where(CapacityPackage.allowed != 0)
                ).all()
            ),
            "logs": session.scalar(select(func.count()).select_from(CapacityLog)),
            "allocations": session.scalar(select(func.count()).select_from(CapacityAllocation)),
            "verifications": session.scalars(select(PaymentVerification.provider_reference)).all(),
        }


def open_shop(engine, monkeypatch):
    """The real routes on ``engine``, whose purchase tables are empty, with a fake bank."""
    monkeypatch.setattr(session_module, "get_engine", lambda: engine)
    monkeypatch.setattr(engine_module, "get_engine", lambda: engine)
    nama_pricing.reset_cache()
    # SQL Server numbers the profiles itself; SQLite can't, because they are not the primary key.
    by_hand = engine.dialect.name == "sqlite"
    with session_scope() as session:
        session.add_all(
            [
                User(user_id=41, phone="09120000041", password="unused", role="ins"),
                User(user_id=42, phone="09120000042", password="unused", role="sch"),
            ]
        )
        session.flush()
        session.add_all(
            [
                Institute(user_id=41, name="Synthetic institute", **({"ins_id": 1041} if by_hand else {})),
                School(user_id=42, name="Synthetic school", **({"sch_id": 1042} if by_hand else {})),
                *(Token(token=token, user_id=user_id) for user_id, token in TOKENS.items()),
            ]
        )
    bank = FakeBank()
    monkeypatch.setattr(mellat_gateway, "_client", lambda: bank)
    for name, value in {
        "MELLAT_ENABLED": True,
        "MELLAT_USERNAME": "synthetic",
        "MELLAT_PASSWORD": "synthetic",
        "MELLAT_TERMINAL_ID": "1",
        "MELLAT_CALLBACK_URL": "https://api.example.test/ag_api/payment/mellat/callback",
        "MELLAT_RETURN_URL": "https://app.example.test/payment/result",
        "DB_DATABASE": "SYNTHETIC",  # on the real test database only the restricted test may use the bank
        "NAMA_ENABLED": False,
        "NAMA_PRICE_TIERS": ((1, 1000),),
    }.items():
        monkeypatch.setattr(config, name, value)
    app = FastAPI()
    app.include_router(actions.router)
    app.include_router(payments.router)
    return Shop(TestClient(app), bank)


@pytest.fixture
def shop(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'shop.db'}", poolclass=NullPool, connect_args={"timeout": 10})

    @event.listens_for(engine, "connect")
    def _manual_transactions(connection, _record):
        connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _serialize(connection):
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    Base.metadata.create_all(engine)
    yield open_shop(engine, monkeypatch)
    nama_pricing.reset_cache()
    engine.dispose()


PAID_AG = {"capacity": {"AG": 20}, "logs": 1, "allocations": 1, "verifications": ["700001"]}
UNTOUCHED = {"capacity": {}, "logs": 0, "allocations": 0, "verifications": []}
CLAIMED = {**UNTOUCHED, "verifications": ["claim:1:700001"]}  # the bank has not confirmed it


def assert_books(expected, order_id, state):
    now = books()
    assert {key: now[key] for key in expected} == expected
    assert now["orders"][order_id] == state


# --------------------------------------------------------------------------- normal payment


@pytest.mark.parametrize(
    ("nama", "items", "capacity"),
    [(False, (AG, SCL), {"AG": 20, "SCL": 10}), (True, (NAMA,), {"NAMA": 5})],
)
def test_paid_order_allocates_once_however_often_the_callback_repeats(shop, monkeypatch, nama, items, capacity):
    monkeypatch.setattr(config, "NAMA_ENABLED", nama)
    order_id, attempt, ref = shop.started(*items)
    assert [shop.callback(attempt, ref) for _ in range(3)] == [("paid", order_id)] * 3
    assert shop.bank.calls == ["verify", "settle"]
    assert books()["capacity"] == capacity
    assert shop.read(order_id)["response"]["data"]["state"] == "paid"
    assert reports() == []


def test_concurrent_callbacks_allocate_once(shop):
    order_id, attempt, ref = shop.started(AG)
    barrier = threading.Barrier(6)

    def deliver(_index):
        barrier.wait(timeout=10)
        return shop.callback(attempt, ref)

    with ThreadPoolExecutor(6) as pool:
        answers = list(pool.map(deliver, range(6)))
    assert ("paid", order_id) in answers
    assert {status for status, _ in answers} <= {"paid", "verification_pending", "settlement_pending"}
    assert_books(PAID_AG, order_id, "paid")


def test_another_reference_cannot_be_added_to_a_paid_order(shop):
    order_id, attempt, ref = shop.started(AG)
    shop.callback(attempt, ref)
    assert shop.callback(attempt, ref, reference="700002") == ("conflict", order_id)
    assert_books(PAID_AG, order_id, "paid")


# --------------------------------------------------------------------------- NAMA cutover


@pytest.mark.parametrize(("before", "item"), [(False, AG), (True, NAMA)])
def test_flag_change_before_the_callback_never_settles(shop, monkeypatch, before, item):
    monkeypatch.setattr(config, "NAMA_ENABLED", before)
    order_id, attempt, ref = shop.started(item)
    monkeypatch.setattr(config, "NAMA_ENABLED", not before)
    assert shop.callback(attempt, ref) == ("verification_pending", order_id)
    assert shop.bank.calls == []
    assert_books(CLAIMED, order_id, "pending")
    assert reports() == ["check_products"]
    # Nothing was given up: with the flag back, the same callback completes the order.
    monkeypatch.setattr(config, "NAMA_ENABLED", before)
    assert shop.callback(attempt, ref) == ("paid", order_id)


def test_payment_settled_before_the_cutover_is_held_and_not_converted(shop, monkeypatch):
    order_id, attempt, ref = shop.started(AG)
    with monkeypatch.context() as patch:
        patch.setattr(purchase_orders, "_locked_capacity", lambda *_args: 1 / 0)
        shop.callback(attempt, ref)
    monkeypatch.setattr(config, "NAMA_ENABLED", True)
    for status in (
        shop.callback(attempt, ref)[0],
        shop.call("ag_resume_purchase_payment", {"order_id": order_id})["response"]["data"]["payment_status"],
    ):
        assert status == "settlement_pending"
    assert_books({**UNTOUCHED, "verifications": ["700001"]}, order_id, "pending")
    assert mellat_payments.unfinished_payments()[0]["step"] == "settled, not allocated"


def test_order_paid_before_the_cutover_stays_paid(shop, monkeypatch):
    order_id, attempt, ref = shop.started(AG)
    shop.callback(attempt, ref)
    monkeypatch.setattr(config, "NAMA_ENABLED", True)
    assert shop.callback(attempt, ref) == ("paid", order_id)
    assert_books(PAID_AG, order_id, "paid")


# --------------------------------------------------------------------------- failures and recovery


def test_failed_allocation_keeps_the_payment_and_resumes_without_the_bank(shop, monkeypatch):
    order_id, attempt, ref = shop.started(AG)
    with monkeypatch.context() as patch:
        patch.setattr(purchase_orders, "_locked_capacity", lambda *_args: 1 / 0)
        assert shop.callback(attempt, ref) == ("settlement_pending", order_id)
    assert_books({**UNTOUCHED, "verifications": ["700001"]}, order_id, "pending")
    assert books()["attempts"][attempt] == "verified"
    assert reports() == ["allocate"]
    assert shop.read(order_id)["response"]["data"]["payment_confirmed"] is True

    shop.bank.calls.clear()
    answer = shop.call("ag_resume_purchase_payment", {"order_id": order_id})["response"]["data"]
    assert (answer["payment_status"], answer["state"]) == ("paid", "paid")
    assert shop.bank.calls == []
    assert_books(PAID_AG, order_id, "paid")


def test_settlement_outage_resumes_from_the_recorded_confirmation(shop):
    order_id, attempt, ref = shop.started(AG)
    shop.bank.on["settle"] = ["unreachable"]
    assert shop.callback(attempt, ref) == ("settlement_pending", order_id)
    assert books()["attempts"][attempt] == "initialized"
    shop.bank.on.clear()
    assert mellat_payments.main(["--resume", order_id]) == 0
    assert shop.bank.calls == ["verify", "settle", "settle"]  # not confirmed a second time
    assert_books(PAID_AG, order_id, "paid")


def test_verification_outage_can_be_asked_again_by_the_purchaser(shop):
    order_id, attempt, ref = shop.started(AG)
    shop.bank.on["verify"] = ["unreachable"]
    assert shop.callback(attempt, ref) == ("verification_pending", order_id)
    assert_books(CLAIMED, order_id, "pending")
    shop.bank.on["verify"] = ["unreachable"]
    assert resume(shop, order_id)["payment_status"] == "verification_pending"
    assert_books(CLAIMED, order_id, "pending")
    shop.bank.on.clear()
    assert resume(shop, order_id)["payment_status"] == "paid"
    assert_books(PAID_AG, order_id, "paid")


@pytest.mark.parametrize(
    ("step", "status", "state", "code"),
    [("verify", "verification_pending", ["claim:1:700001"], "43"), ("settle", "settlement_pending", ["700001"], "45")],
)
def test_lost_bank_answer_is_left_for_an_operator(shop, step, status, state, code):
    """The bank did the work but its answer was lost: a repeat gets a non-zero code, which is not success."""
    order_id, attempt, ref = shop.started(AG)
    shop.bank.on[step] = ["answer lost"]
    assert shop.callback(attempt, ref) == (status, order_id)
    shop.bank.on.clear()
    assert shop.callback(attempt, ref) == (status, order_id)
    assert_books({**UNTOUCHED, "verifications": state}, order_id, "pending")
    assert events() == [(f"bank_{step}", None), (f"bank_{step}", code)]
    assert next_steps() == ["OPERATOR REVIEW"]
    shop.callback(attempt, ref, reference=None, code="17")  # the browser can't hide the review
    assert next_steps() == ["OPERATOR REVIEW"]
    # Asking again, by callback or by hand, neither guesses success nor adds capacity.
    assert mellat_payments.main(["--resume", order_id]) == 1
    assert shop.callback(attempt, ref) == (status, order_id)
    assert books()["allocations"] == 0


@pytest.mark.parametrize("step", ["verify", "settle"])
def test_refusal_by_the_bank_never_allocates(shop, step):
    order_id, attempt, ref = shop.started(AG)
    shop.bank.on[step] = "61"
    shop.callback(attempt, ref)
    assert books()["allocations"] == 0
    assert books()["orders"][order_id] == "pending"


@pytest.mark.parametrize(
    ("target", "when", "after_repeat"),
    [
        ("record_payment_progress", False, "verification_pending"),  # confirmed, not recorded
        ("settle_payment", None, "paid"),  # confirmation recorded, settlement not requested
        ("record_payment_progress", True, "settlement_pending"),  # settled, not recorded
        ("finalize_verified_payment_with_retry", None, "paid"),  # settlement recorded
    ],
)
def test_crash_between_steps(shop, monkeypatch, target, when, after_repeat):
    order_id, attempt, ref = shop.started(AG)
    original = getattr(purchase_gateway, target)

    def dying(*args, **kwargs):
        if when is None or kwargs["settled"] is when:
            raise Crash
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(purchase_gateway, target, dying)
        with pytest.raises(Crash):
            purchase_gateway.process_mellat_callback(
                ref_id=ref, res_code="0", sale_order_id=str(attempt), sale_reference_id="700001"
            )
    assert books()["allocations"] == 0
    assert shop.callback(attempt, ref) == (after_repeat, order_id)
    assert books()["allocations"] == (1 if after_repeat == "paid" else 0)


def test_crash_inside_the_allocation_leaves_no_partial_capacity(shop, monkeypatch):
    order_id, attempt, ref = shop.started(AG, SCL)
    original, seen = purchase_orders._locked_capacity, []

    def dying(session, user_id, product_id):
        seen.append(product_id)
        if len(seen) == 2:
            raise Crash
        return original(session, user_id, product_id)

    with monkeypatch.context() as patch:
        patch.setattr(purchase_orders, "_locked_capacity", dying)
        with pytest.raises(Crash):
            purchase_gateway.process_mellat_callback(
                ref_id=ref, res_code="0", sale_order_id=str(attempt), sale_reference_id="700001"
            )
    assert_books({**UNTOUCHED, "verifications": ["700001"]}, order_id, "pending")
    assert shop.callback(attempt, ref) == ("paid", order_id)
    assert books()["capacity"] == {"AG": 20, "SCL": 10}


def test_confirmed_order_cannot_be_paid_again_or_canceled(shop, monkeypatch):
    order_id, attempt, ref = shop.started(AG)
    with monkeypatch.context() as patch:
        patch.setattr(purchase_orders, "_locked_capacity", lambda *_args: 1 / 0)
        shop.callback(attempt, ref)
    for key in ("pay-1", "pay-2"):
        assert shop.start(order_id, key=key)["tracking_code"] is None
    assert shop.bank.issued == 1
    with session_scope() as session, pytest.raises(purchase_orders.OrderConflictError):
        purchase_orders.transition_unpaid_order(
            session, order_id, {"user_id": 41, "role": "ins"}, purchase_orders.OrderState.CANCELED
        )
    assert shop.callback(attempt, ref, reference="700002") == ("conflict", order_id)
    assert shop.callback(attempt, ref, reference=None, code="17") == ("settlement_pending", order_id)


# --------------------------------------------------------------------------- unpaid and foreign callbacks


def test_unpaid_return_keeps_the_same_attempt_payable(shop):
    order_id, attempt, ref = shop.started(AG)
    assert shop.callback(attempt, ref, reference=None, code="17") == ("not_paid", order_id)
    assert shop.bank.calls == []
    assert_books(UNTOUCHED, order_id, "pending")
    for key in ("pay-1", "pay-2"):
        assert link(shop.start(order_id, key=key)).endswith(ref)
    assert shop.bank.issued == 1
    assert shop.callback(attempt, ref) == ("paid", order_id)


def test_expired_order_cannot_be_started(shop):
    order_id = shop.order(AG)
    with session_scope() as session:
        session.scalars(select(PurchaseOrder)).one().expires_at = datetime(2026, 1, 1)
    assert shop.start(order_id)["tracking_code"] is None
    assert (shop.bank.issued, books()["orders"][order_id]) == (0, "draft")


def test_payment_for_a_canceled_order_is_reported_and_not_settled(shop):
    order_id, attempt, ref = shop.started(AG)
    with session_scope() as session:
        session.scalars(select(PurchaseOrder)).one().state = "canceled"
        session.get(PaymentAttempt, attempt).state = "canceled"
    assert shop.callback(attempt, ref) == ("conflict", order_id)
    assert shop.bank.calls == []
    assert reports() == ["callback_conflict"]


def test_forged_callback_reaches_neither_the_bank_nor_the_order(shop):
    _order_id, attempt, _ref = shop.started(AG)
    assert shop.callback(attempt, "REF999") == ("invalid_callback", None)
    assert shop.bank.calls == []
    assert reports() == []


# --------------------------------------------------------------------------- order list and ownership


def test_purchaser_finds_only_their_own_orders(shop):
    first, attempt, ref = shop.started(AG, key="order-1")
    shop.callback(attempt, ref)
    second = shop.order(SCL, key="order-2")
    foreign = shop.order(AG, key="order-1", user_id=42)

    def listed(user_id=41, **data):
        return shop.call("ag_list_purchase_orders", data, user_id, "select_request")

    everything = listed()["response"]["data"]
    assert [order["order_id"] for order in everything["orders"]] == [second, first]
    assert set(everything["orders"][0]) == {
        "order_id",
        "state",
        "currency",
        "total_amount_toman",
        "created_time",
        "expires_at",
        "paid_at",
        "payment_confirmed",
        "payment_uncertain",
        "payment_open",
        "items",
    }
    assert [order["order_id"] for order in listed(open_only=True)["response"]["data"]["orders"]] == [second]
    page = listed(page=1, page_size=1)["response"]["data"]
    assert (len(page["orders"]), page["has_more"]) == (1, True)
    assert listed(page=2, page_size=1)["response"]["data"]["has_more"] is False
    assert [order["order_id"] for order in listed(42)["response"]["data"]["orders"]] == [foreign]
    for bad in ({"page": 0}, {"page_size": 51}, {"page": "1"}, {"open_only": 1}, {"page": True}):
        assert listed(**bad)["tracking_code"] is None


def test_another_account_cannot_read_pay_or_resume_the_order(shop, monkeypatch):
    order_id, attempt, ref = shop.started(AG)
    with monkeypatch.context() as patch:
        patch.setattr(purchase_orders, "_locked_capacity", lambda *_args: 1 / 0)
        shop.callback(attempt, ref)
    before = books()
    answers = [
        shop.read(order_id, 42),
        shop.start(order_id, user_id=42),
        shop.call("ag_resume_purchase_payment", {"order_id": order_id}, 42),
    ]
    assert [answer["error"] for answer in answers] == ["به این سفارش دسترسی ندارید."] * 3
    assert books() == before


def test_operator_list_shows_how_far_each_payment_got(shop, capsys):
    order_id, attempt, ref = shop.started(AG)
    assert [row["step"] for row in mellat_payments.unfinished_payments()] == [
        "bank page open, the account can only continue this order"
    ]
    assert mellat_payments.main(["--resume", order_id]) == 1
    shop.bank.on["settle"] = "61"
    shop.callback(attempt, ref)
    assert mellat_payments.main([]) == 0
    assert "confirmed, settlement not recorded" in capsys.readouterr().out
    shop.bank.on.clear()
    shop.callback(attempt, ref)
    assert mellat_payments.unfinished_payments() == []


def test_events_carry_the_code_and_correlation_but_no_secrets(shop):
    order_id, attempt, ref = shop.started(AG)
    shop.bank.on["verify"] = "61"
    shop.callback(attempt, ref)
    with session_scope() as session:
        row = session.scalars(select(ApiLog)).one()
        assert (row.user_id, row.func_name, row.phone) == (41, "bank_verify", None)
        assert row.created_time is not None
        assert json.loads(row.data) == {"order_id": order_id, "bank_order_id": attempt, "bank_code": "61"}
        stored = row.data + row.error_p
    for private in ("synthetic", "700001", ref):
        assert private not in stored


@pytest.mark.parametrize(
    ("raw", "logged"),
    [
        ("43", "43"),
        (" -1 ", "-1"),
        ("", "empty"),
        (None, "empty"),
        ("password=x", "unreadable"),
        ("6037" * 4, "unreadable"),
    ],
)
def test_only_a_plain_bank_code_is_logged(raw, logged):
    assert mellat_gateway.loggable_code(raw) == logged


def test_unpaid_return_and_refused_start_are_recorded(shop, monkeypatch):
    order_id, attempt, ref = shop.started(AG)
    shop.callback(attempt, ref, reference=None, code="17")
    assert events() == [("callback_not_paid", "17")]
    assert next_steps() == ["WAIT"]
    release(order_id)
    assert next_steps() == ["NONE"]

    second = shop.order(SCL, key="order-2")
    monkeypatch.setattr(shop.bank, "bpPayRequest", lambda **_kwargs: "421")
    assert shop.start(second)["tracking_code"] is None
    assert events()[1:] == [("operator_not_paid", None), ("bank_start", "421")]
    assert books()["orders"][second] == "draft"


@pytest.mark.parametrize("code", ["61", None])
def test_failing_database_log_neither_changes_the_payment_nor_loses_the_code(shop, monkeypatch, caplog, code):
    order_id, attempt, ref = shop.started(AG)

    def full(**_kwargs):
        raise RuntimeError("synthetic: log storage is full")

    monkeypatch.setattr("helper.service_errors.create_api_log", full)
    shop.bank.on["settle"] = [code or "unreachable"]
    with caplog.at_level(logging.ERROR):
        assert shop.callback(attempt, ref) == ("settlement_pending", order_id)
    assert events() == []
    assert f"Payment stopped at bank_settle: order {order_id}, bank order {attempt}, bank code {code}" in caplog.text
    assert "700001" not in caplog.text
    # The recorded confirmation does not depend on the log: the order still completes.
    shop.bank.on.clear()
    assert shop.callback(attempt, ref) == ("paid", order_id)
    assert_books(PAID_AG, order_id, "paid")


def test_concurrent_retries_settle_and_allocate_once(shop):
    order_id, attempt, ref = shop.started(AG)
    shop.bank.on["settle"] = ["unreachable"]
    shop.callback(attempt, ref)
    assert next_steps() == ["RESUME"]
    shop.bank.on.clear()
    barrier = threading.Barrier(6)

    def retry(index):
        barrier.wait(timeout=10)
        if index % 2:
            return shop.callback(attempt, ref)[0]
        return purchase_gateway.resume_payment(order_id)

    with ThreadPoolExecutor(6) as pool:
        answers = list(pool.map(retry, range(6)))
    assert "paid" in answers
    assert set(answers) <= {"paid", "settlement_pending"}
    assert_books(PAID_AG, order_id, "paid")
    assert next_steps() == []


# --------------------------------------------------------------------------- uncertain payments

UNCERTAIN = "نامشخص است"
CONFIRMED = "تأیید شده"


def resume(shop, order_id, user_id=41):
    return shop.call("ag_resume_purchase_payment", {"order_id": order_id}, user_id)["response"]["data"]


def states(shop, order_id):
    """(state, confirmed, uncertain) from the order itself, which must agree with the list."""
    order = shop.read(order_id)["response"]["data"]
    listed = shop.call("ag_list_purchase_orders", {}, 41, "select_request")["response"]["data"]["orders"]
    listed = next(row for row in listed if row["order_id"] == order_id)
    answers = [(row["state"], row["payment_confirmed"], row["payment_uncertain"]) for row in (order, listed)]
    assert answers[0] == answers[1]
    return answers[0]


def unclear(shop, step="verify", behaviour="answer lost", **kwargs):
    order_id, attempt, ref = shop.started(AG, **kwargs)
    shop.bank.on[step] = [behaviour]
    shop.callback(attempt, ref)
    shop.bank.on.clear()
    return order_id, attempt, ref


def age_payments(minutes=31):
    with session_scope() as session:
        for row in session.scalars(select(PaymentVerification)):
            row.edited_time -= timedelta(minutes=minutes)


def review(finding, order_id, *extra, apply=True):
    who = ["--operator", "Synthetic Operator", "--note", "seen in the panel"]
    return mellat_payments.main([f"--{finding}", order_id, *who, *extra, *(["--apply"] if apply else [])])


def release(order_id):
    """An operator looked it up half an hour later and found no payment."""
    earlier = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=31)
    with session_scope() as session:
        for table in (PaymentAttempt, PaymentVerification):
            for row in session.scalars(select(table).where(table.order_id == order_id)):
                row.edited_time = earlier
    assert review("not-paid", order_id) == 0


PANEL = ("--bank-reference", "700001")


def panel(order_id):
    with session_scope() as session:
        total = session.scalar(select(PurchaseOrder.total_amount_toman).where(PurchaseOrder.order_id == order_id))
    return (*PANEL, "--amount-rial", str(total * 10))


@pytest.mark.parametrize(
    ("step", "behaviour", "expected", "message"),
    [
        ("verify", "answer lost", ("pending", False, True), UNCERTAIN),
        ("verify", "unreachable", ("pending", False, True), UNCERTAIN),
        ("verify", "43", ("pending", False, True), UNCERTAIN),
        ("verify", "61", ("pending", False, True), UNCERTAIN),
        ("settle", "answer lost", ("pending", True, False), CONFIRMED),
        ("settle", "45", ("pending", True, False), CONFIRMED),
    ],
)
def test_unclear_payment_blocks_every_new_payment_of_the_account(shop, step, behaviour, expected, message):
    # Other tabs: two orders, one released after its bank page was opened, exist before this becomes unclear.
    drafted = shop.order(SCL, key="tab-3")
    linked, _attempt, _ref = shop.started(SCL, key="tab-2")
    release(linked)
    order_id, _attempt, _ref = unclear(shop, step, behaviour)
    assert states(shop, order_id) == expected
    issued, before = shop.bank.issued, books()

    refused = [
        shop.call("ag_create_purchase_order", {"items": [SCL], "idempotency_key": "after"}),
        shop.start(drafted),
        shop.start(linked),  # not even the link it already had
        shop.start(linked, key="pay-2"),
        shop.start(order_id),
        shop.start(order_id, key="pay-2"),
    ]
    for answer in refused:
        assert answer["tracking_code"] is None
        assert message in answer["error"] and "دوباره پرداخت نکنید" in answer["error"]
    assert shop.bank.issued == issued
    assert books() == before
    assert before["allocations"] == 0


def test_signing_in_again_does_not_lift_the_block(shop, monkeypatch):
    unclear(shop)
    with session_scope() as session:
        session.query(Token).filter(Token.user_id == 41).delete()
        session.add(Token(token="synthetic-new-session", user_id=41))
    monkeypatch.setitem(TOKENS, 41, "synthetic-new-session")
    answer = shop.call("ag_create_purchase_order", {"items": [SCL], "idempotency_key": "new-session"})
    assert UNCERTAIN in answer["error"]


def test_repeating_the_create_request_returns_the_same_order(shop):
    order_id, _attempt, _ref = unclear(shop)
    assert shop.order(AG, key="order-1") == order_id
    assert states(shop, order_id) == ("pending", False, True)


def test_another_account_is_neither_blocked_nor_shown_the_payment(shop):
    order_id, _attempt, _ref = unclear(shop)
    foreign, attempt, ref = shop.started(SCL, key="own", user_id=42)
    assert shop.callback(attempt, ref, reference="700009") == ("paid", foreign)
    assert shop.read(order_id, 42)["tracking_code"] is None
    before, calls = books(), list(shop.bank.calls)
    assert shop.call("ag_resume_purchase_payment", {"order_id": order_id}, 42)["tracking_code"] is None
    assert (books(), shop.bank.calls) == (before, calls)


def test_an_unproven_reference_never_occupies_another_payment(shop):
    """A purchaser can post any reference for their own attempt; that must not block its real owner."""
    order_id, attempt, ref = shop.started(AG)
    shop.bank.on["verify"] = ["61"]
    shop.callback(attempt, ref, reference="700009")
    foreign, attempt, ref = shop.started(SCL, key="own", user_id=42)
    assert shop.callback(attempt, ref, reference="700009") == ("paid", foreign)
    assert states(shop, order_id) == ("pending", False, True)


@pytest.mark.parametrize("reference", ["۷۰۰۰۰۱", "7" * 51, "7:1"])
def test_unreadable_reference_is_not_a_claim(shop, reference):
    order_id, attempt, ref = shop.started(AG)
    assert shop.callback(attempt, ref, reference=reference) == ("not_paid", order_id)
    assert_books(UNTOUCHED, order_id, "pending")


def test_drafts_and_released_orders_do_not_block(shop):
    shop.order(SCL, key="draft")
    first, _attempt, _ref = shop.started(AG)
    release(first)
    assert states(shop, first) == ("pending", False, False)
    second, attempt, ref = shop.started(SCL, key="order-2")
    assert shop.callback(attempt, ref) == ("paid", second)


def test_the_claim_survives_a_crash_while_the_bank_is_asked(shop, monkeypatch):
    draft = shop.order(SCL, key="tab-2")
    order_id, attempt, ref = shop.started(AG)

    def dying(*_args):
        raise Crash

    with monkeypatch.context() as patch:
        patch.setattr(purchase_gateway, "verify_payment", dying)
        with pytest.raises(Crash):
            purchase_gateway.process_mellat_callback(
                ref_id=ref, res_code="0", sale_order_id=str(attempt), sale_reference_id="700001"
            )
    assert states(shop, order_id) == ("pending", False, True)
    assert next_steps() == ["OPERATOR REVIEW"]  # although nothing could be logged
    assert UNCERTAIN in shop.start(draft)["error"]


def test_the_bank_is_not_asked_when_the_claim_cannot_be_recorded(shop, monkeypatch):
    order_id, attempt, ref = shop.started(AG)
    with monkeypatch.context() as patch:
        patch.setattr(purchase_gateway, "record_payment_claim", lambda *_args: 1 / 0)
        assert shop.callback(attempt, ref) == ("verification_pending", order_id)
    assert shop.bank.calls == []
    assert shop.callback(attempt, ref) == ("paid", order_id)


def test_starts_racing_an_unclear_callback_never_pay_after_it(shop):
    """A released payment turns out to be paid while four tabs start new ones."""
    drafts = [shop.order(SCL, key=f"tab-{index}") for index in range(4)]
    order_id, attempt, ref = shop.started(AG)
    release(order_id)
    shop.bank.on["verify"] = "61"
    barrier = threading.Barrier(5)

    def go(draft):
        barrier.wait(timeout=10)
        return shop.callback(attempt, ref) if draft is None else shop.start(draft)

    with ThreadPoolExecutor(5) as pool:
        answers = list(pool.map(go, [None, *drafts]))
    assert answers[0] == ("verification_pending", order_id)
    assert sum(bool(answer["tracking_code"]) for answer in answers[1:]) <= 1
    assert shop.bank.issued <= 2
    for draft in drafts:
        assert UNCERTAIN in shop.start(draft)["error"]
    assert_books({"allocations": 0, "capacity": {}}, order_id, "pending")


# --------------------------------------------------------------------------- one open bank page per account

OPEN = "صفحه پرداخت سفارش دیگری"


def link(answer):
    return answer["response"]["data"]["redirect_url"]


def is_open(shop, order_id):
    assert states(shop, order_id) == ("pending", False, False)
    order = shop.read(order_id)["response"]["data"]
    listed = shop.call("ag_list_purchase_orders", {"open_only": True}, 41, "select_request")["response"]["data"]
    assert [row["payment_open"] for row in listed["orders"] if row["order_id"] == order_id] == [order["payment_open"]]
    return order["payment_open"]


def age_links(**ago):
    with session_scope() as session:
        for row in session.scalars(select(PaymentAttempt)):
            row.edited_time = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(**ago)
        for row in session.scalars(select(PurchaseOrder)):
            row.expires_at = datetime(2026, 1, 1)


def test_a_second_bank_page_cannot_be_opened_however_old_the_first_is(shop):
    draft = shop.order(SCL, key="tab-2")
    order_id, _attempt, _ref = shop.started(AG)
    for _ in range(2):
        assert is_open(shop, order_id)
        assert OPEN in shop.start(draft)["error"]
        assert OPEN in shop.call("ag_create_purchase_order", {"items": [SCL], "idempotency_key": "new"})["error"]
        age_links(days=400)
    assert shop.bank.issued == 1
    assert books()["orders"][draft] == "draft"


def test_only_one_of_many_concurrent_starts_gets_a_bank_page(shop):
    drafts = [shop.order(SCL, key=f"tab-{index}") for index in range(5)]
    barrier = threading.Barrier(5)

    def go(draft):
        barrier.wait(timeout=10)
        return shop.start(draft)

    with ThreadPoolExecutor(5) as pool:
        answers = list(pool.map(go, drafts))
    assert sum(bool(answer["tracking_code"]) for answer in answers) == 1
    assert all(OPEN in answer["error"] for answer in answers if not answer["tracking_code"])
    assert shop.bank.issued == 1


def test_the_open_payment_can_be_continued_from_another_tab_even_after_the_order_expired(shop):
    order_id, attempt, ref = shop.started(AG)
    assert link(shop.start(order_id, key="another-tab")).endswith(ref)
    age_links(days=2)
    assert link(shop.start(order_id, key="after-expiry")).endswith(ref)
    assert (shop.bank.issued, books()["attempts"]) == (1, {attempt: "initialized"})
    assert shop.callback(attempt, ref) == ("paid", order_id)
    assert_books(PAID_AG, order_id, "paid")


def test_concurrent_starts_of_one_order_share_its_bank_page(shop):
    order_id = shop.order(AG)
    with ThreadPoolExecutor(5) as pool:
        links = {link(answer) for answer in pool.map(lambda key: shop.start(order_id, key=f"tab-{key}"), range(5))}
    assert (len(links), shop.bank.issued) == (1, 1)


def forge_unpaid(shop, attempt, ref, code="17"):
    """Anyone who has seen the bank link can post this; it carries no session and no proof."""
    return shop.callback(attempt, ref, reference=None, code=code)


def test_a_forged_cancellation_changes_nothing(shop):
    draft = shop.order(SCL, key="tab-2")
    order_id, attempt, ref = shop.started(AG)
    before = books()
    for _ in range(3):
        assert forge_unpaid(shop, attempt, ref) == ("not_paid", order_id)
        assert is_open(shop, order_id)
        assert OPEN in shop.start(draft)["error"]
        assert OPEN in shop.call("ag_create_purchase_order", {"items": [SCL], "idempotency_key": "new"})["error"]
        age_links(days=2)
    assert (books(), shop.bank.issued, shop.bank.calls) == (before, 1, [])
    assert next_steps() == ["OPERATOR REVIEW"]
    # The same order continues with the same link, and its payment counts.
    assert link(shop.start(order_id, key="another-tab")).endswith(ref)
    assert shop.callback(attempt, ref) == ("paid", order_id)
    assert forge_unpaid(shop, attempt, ref) == ("conflict", order_id)
    assert_books(PAID_AG, order_id, "paid")


def test_a_forged_cancellation_does_not_shorten_the_operators_wait(shop):
    order_id, attempt, ref = shop.started(AG)
    forge_unpaid(shop, attempt, ref)
    assert review("not-paid", order_id) == 1
    assert is_open(shop, order_id)


def test_forged_cancellations_racing_new_orders_from_several_browsers_free_nothing(shop, monkeypatch):
    """An account has one token, shared by its browsers and replaced after signing out."""
    drafts = [shop.order(SCL, key=f"tab-{index}") for index in range(4)]
    order_id, attempt, ref = shop.started(AG)

    def race():
        barrier = threading.Barrier(8)

        def go(index):
            browser = Shop(TestClient(shop.client.app), shop.bank)
            barrier.wait(timeout=10)
            return forge_unpaid(browser, attempt, ref) if index % 2 else browser.start(drafts[index // 2])

        with ThreadPoolExecutor(8) as pool:
            answers = list(pool.map(go, range(8)))
        assert answers[1::2] == [("not_paid", order_id)] * 4
        assert all(answer["tracking_code"] is None and OPEN in answer["error"] for answer in answers[::2])
        assert shop.bank.issued == 1
        assert is_open(shop, order_id)

    race()
    with session_scope() as session:
        session.query(Token).filter(Token.user_id == 41).delete()
        session.add(Token(token="synthetic-new-session", user_id=41))
    monkeypatch.setitem(TOKENS, 41, "synthetic-new-session")
    race()


def test_a_forged_cancellation_racing_the_real_payment_does_not_lose_it(shop):
    order_id, attempt, ref = shop.started(AG)
    barrier = threading.Barrier(6)

    def go(index):
        barrier.wait(timeout=10)
        return forge_unpaid(shop, attempt, ref) if index else shop.callback(attempt, ref)

    with ThreadPoolExecutor(6) as pool:
        assert list(pool.map(go, range(6)))[0] == ("paid", order_id)
    assert_books(PAID_AG, order_id, "paid")


def test_a_forged_reference_neither_blocks_the_operator_nor_loses_the_payment(shop):
    """The posted reference was wrong. The panel's own one is accepted with the bank order id."""
    order_id, attempt, ref = shop.started(AG)
    shop.bank.on["verify"] = ["61"]
    shop.callback(attempt, ref, reference="999999")
    extra = panel(order_id)
    before = books()
    assert review("paid", order_id, *extra) == 1
    assert review("paid", order_id, *extra, "--bank-order-id", str(attempt + 1)) == 1
    assert books() == before
    assert review("paid", order_id, *extra, "--bank-order-id", str(attempt)) == 0
    assert_books(PAID_AG, order_id, "paid")


@pytest.mark.parametrize(
    ("code", "reference"),
    [
        ("17", None),
        ("17", "700001"),
        ("34", None),
        ("11", "700001"),
        ("", None),
        ("017", None),
        ("0", None),
        ("0", "7" * 51),
    ],
)
def test_other_returns_do_not_prove_that_nothing_was_paid(shop, code, reference):
    draft = shop.order(SCL, key="tab-2")
    order_id, attempt, ref = shop.started(AG)
    assert shop.callback(attempt, ref, reference=reference, code=code) == ("not_paid", order_id)
    assert is_open(shop, order_id)
    assert OPEN in shop.start(draft)["error"]
    age_links(minutes=31)
    assert "proves nothing" in mellat_payments.unfinished_payments()[0]["next"]


def test_a_late_payment_after_an_operators_release_is_completed_as_well(shop, capsys):
    """The residual risk: a release can't revoke the bank link, so both pages can be paid."""
    draft = shop.order(SCL, key="tab-2")
    first, attempt, ref = shop.started(AG)
    release(first)
    assert "Whether the old bank link can still be paid is not known" in capsys.readouterr().out
    assert shop.start(draft)["tracking_code"]
    assert shop.callback(attempt, ref) == ("paid", first)
    second = next(pk for pk in books()["attempts"] if pk != attempt)
    assert shop.callback(second, "REF2", reference="700002") == ("paid", draft)
    assert books()["capacity"] == {"AG": 20, "SCL": 10}


def test_a_released_order_is_not_sent_to_the_bank_again(shop):
    order_id, _attempt, _ref = shop.started(AG)
    release(order_id)
    for key in ("pay-1", "pay-2"):
        assert "سفارش تازه" in shop.start(order_id, key=key)["error"]
    assert (shop.bank.issued, is_open(shop, order_id)) == (1, False)


def test_an_open_page_does_not_block_another_account(shop):
    shop.started(AG)
    foreign, _attempt, _ref = shop.started(AG, user_id=42)
    assert foreign


# --------------------------------------------------------------------------- the purchaser never returned


def test_never_returned_and_not_paid_frees_the_account_but_keeps_a_late_payment(shop):
    draft = shop.order(SCL, key="tab-2")
    order_id, attempt, ref = shop.started(AG)
    assert next_steps() == ["WAIT"]
    assert review("not-paid", order_id) == 1
    age_links(minutes=31)
    assert next_steps() == ["OPERATOR REVIEW"]
    assert mellat_payments.main(["--resume", order_id]) == 1
    assert review("not-paid", order_id) == 0
    assert (next_steps(), is_open(shop, order_id)) == (["NONE"], False)
    assert review("not-paid", order_id) == 1  # already closed
    assert shop.start(order_id)["tracking_code"] is None  # expired
    assert shop.start(draft)["tracking_code"] is None  # expired as well
    assert shop.started(SCL, key="order-3")[0]
    assert shop.callback(attempt, ref) == ("paid", order_id)
    assert_books(PAID_AG, order_id, "paid")


def test_opening_the_page_again_restarts_the_waiting_time(shop):
    order_id, _attempt, _ref = shop.started(AG)
    age_links(minutes=31)
    assert shop.start(order_id)["tracking_code"]
    assert review("not-paid", order_id) == 1


@pytest.mark.parametrize(
    ("finding", "calls"), [("paid", ["verify", "settle"]), ("verified", ["settle"]), ("settled", [])]
)
def test_never_returned_but_paid_is_completed_from_the_panel_reference(shop, finding, calls):
    order_id, attempt, ref = shop.started(AG)
    extra = (*panel(order_id), "--bank-order-id", str(attempt))
    before = books()
    assert review(finding, order_id, *extra, apply=False) == 0
    assert books() == before
    assert review(finding, order_id, *extra) == 0
    assert shop.bank.calls == calls
    assert_books(PAID_AG, order_id, "paid")
    assert shop.callback(attempt, ref) == ("paid", order_id)
    assert_books(PAID_AG, order_id, "paid")


@pytest.mark.parametrize("code", ["43", "61", "unreachable"])
def test_a_panel_reference_the_bank_does_not_confirm_stays_uncertain(shop, code):
    order_id, attempt, _ref = shop.started(AG)
    shop.bank.on["verify"] = code
    assert review("paid", order_id, *panel(order_id), "--bank-order-id", str(attempt)) == 1
    assert states(shop, order_id) == ("pending", False, True)
    assert books()["allocations"] == 0
    assert review("paid", order_id, *panel(order_id), "--bank-order-id", str(attempt)) == 1
    assert states(shop, order_id) == ("pending", False, True)


@pytest.mark.parametrize("finding", ["paid", "verified", "settled"])
def test_panel_data_must_belong_to_the_open_payment(shop, finding):
    order_id, attempt, _ref = shop.started(AG)
    good = {"--bank-reference": "700001", "--amount-rial": panel(order_id)[-1], "--bank-order-id": str(attempt)}
    before = books()
    for name, wrong in (
        ("--bank-order-id", str(attempt + 1)),
        ("--bank-order-id", None),
        ("--amount-rial", "1"),
        ("--bank-reference", None),
    ):
        values = {**good, name: wrong}
        extra = [part for key, value in values.items() if value is not None for part in (key, value)]
        assert review(finding, order_id, *extra) == 1
    assert books() == before
    assert (shop.bank.calls, is_open(shop, order_id)) == ([], True)


# --------------------------------------------------------------------------- operator findings


@pytest.mark.parametrize("step", ["verify", "settle"])
def test_operator_confirms_a_settled_payment_once(shop, step, capsys):
    draft = shop.order(SCL, key="tab-2")
    order_id, attempt, ref = unclear(shop, step)
    before = books()
    assert review("settled", order_id, *panel(order_id), apply=False) == 0
    assert "nothing changed" in capsys.readouterr().out
    assert books() == before

    shop.bank.calls.clear()
    assert review("settled", order_id, *panel(order_id)) == 0
    assert shop.bank.calls == []
    assert_books(PAID_AG, order_id, "paid")
    assert review("settled", order_id, *panel(order_id)) == 1
    assert shop.callback(attempt, ref) == ("paid", order_id)
    assert_books(PAID_AG, order_id, "paid")
    assert shop.start(draft)["tracking_code"]
    with session_scope() as session:
        audit = session.scalars(select(ApiLog).where(ApiLog.func_name == "operator_settled")).one()
        assert (audit.user_id, audit.error_p) == (41, "seen in the panel")
        assert json.loads(audit.data)["operator"] == "Synthetic Operator"
        assert "700001" not in audit.data


def test_operator_confirms_a_verified_payment_and_the_bank_settles_it(shop):
    order_id, _attempt, _ref = unclear(shop)
    shop.bank.calls.clear()
    shop.bank.on["settle"] = ["unreachable"]
    assert review("verified", order_id, *panel(order_id)) == 1
    assert states(shop, order_id) == ("pending", True, False)
    assert mellat_payments.main(["--resume", order_id]) == 0
    assert shop.bank.calls == ["settle", "settle"]
    assert_books(PAID_AG, order_id, "paid")


@pytest.mark.parametrize("step", ["verify", "settle"])
def test_operator_finds_it_was_not_paid_and_the_account_can_pay_again(shop, step):
    order_id, attempt, ref = unclear(shop, step, "61")
    assert review("not-paid", order_id) == 1  # an answer may still be on its way
    assert states(shop, order_id) != ("pending", False, False)
    age_payments()
    assert review("not-paid", order_id) == 0
    assert states(shop, order_id) == ("pending", False, False)
    assert next_steps() == ["NONE"]
    # Reloading the old return page can neither revive the payment nor block the account again.
    shop.bank.calls.clear()
    assert shop.callback(attempt, ref) == ("conflict", order_id)
    assert shop.bank.calls == []
    assert shop.call("ag_resume_purchase_payment", {"order_id": order_id})["tracking_code"] is None
    second, attempt, ref = shop.started(SCL, key="order-2")
    assert shop.callback(attempt, ref, reference="700002") == ("paid", second)
    assert books()["capacity"] == {"SCL": 10}


@pytest.mark.parametrize("step", ["verify", "settle"])
def test_another_payment_on_a_released_link_is_not_lost(shop, step):
    """What the operator closed was one payment, perhaps a forged one. The link itself may still work."""
    order_id, attempt, ref = unclear(shop, step, "61")
    release(order_id)
    shop.bank.on["verify"] = ["unreachable"]
    assert shop.callback(attempt, ref, reference="700005") == ("verification_pending", order_id)
    assert states(shop, order_id) == ("pending", False, True)
    assert UNCERTAIN in shop.call("ag_create_purchase_order", {"items": [SCL], "idempotency_key": "n"})["error"]
    assert shop.callback(attempt, ref, reference="700005") == ("paid", order_id)
    assert_books({**PAID_AG, "verifications": ["700005"]}, order_id, "paid")


def test_asking_the_bank_again_restarts_the_waiting_time(shop):
    order_id, attempt, ref = unclear(shop)
    age_payments()
    shop.bank.on["verify"] = ["unreachable"]
    shop.callback(attempt, ref)
    assert review("not-paid", order_id) == 1


@pytest.mark.parametrize(
    "extra",
    [
        (),
        PANEL,
        (*PANEL, "--amount-rial", "1"),
        ("--bank-reference", "700002", "--amount-rial", "right"),
    ],
)
@pytest.mark.parametrize("finding", ["settled", "verified"])
def test_operator_finding_must_match_the_order(shop, finding, extra):
    order_id, _attempt, _ref = unclear(shop)
    extra = [panel(order_id)[-1] if value == "right" else value for value in extra]
    before = books()
    assert review(finding, order_id, *extra) == 1
    assert books() == before
    assert reports() == ["bank_verify"]


def test_operator_finding_needs_a_name_a_note_and_an_unclear_payment(shop):
    order_id, attempt, ref = shop.started(AG)
    assert review("not-paid", shop.order(AG, key="order-1")) == 1  # the purchaser may still be paying
    shop.bank.on["verify"] = ["61"]
    shop.callback(attempt, ref)
    age_payments()
    assert mellat_payments.main(["--not-paid", order_id, "--apply"]) == 1
    assert mellat_payments.main(["--not-paid", order_id, "--operator", "x", "--note", " ", "--apply"]) == 1
    assert states(shop, order_id) == ("pending", False, True)


def test_a_recorded_settlement_cannot_be_declared_unpaid(shop, monkeypatch):
    order_id, attempt, ref = shop.started(AG)
    with monkeypatch.context() as patch:
        patch.setattr(purchase_orders, "_locked_capacity", lambda *_args: 1 / 0)
        shop.callback(attempt, ref)
    age_payments()
    assert review("not-paid", order_id) == 1
    assert mellat_payments.main(["--resume", order_id]) == 0


def test_operator_and_callback_finish_the_same_payment_once(shop):
    order_id, attempt, ref = unclear(shop)
    extra = panel(order_id)
    barrier = threading.Barrier(6)

    def go(index):
        barrier.wait(timeout=10)
        return review("settled", order_id, *extra) if index % 2 else shop.callback(attempt, ref)

    with ThreadPoolExecutor(6) as pool:
        list(pool.map(go, range(6)))
    assert_books(PAID_AG, order_id, "paid")


# --------------------------------------------------------------------------- cleanup assessment


def test_cleanup_assessment_reads_totals_and_changes_nothing(shop):
    """The queries that need no SQL Server catalog, on one paid and one unpaid order."""
    _order_id, attempt, ref = shop.started(AG)
    shop.callback(attempt, ref)
    shop.order(SCL, key="order-2")
    script = (Path(__file__).resolve().parents[1] / "docs" / "payment_cleanup_assessment.sql").read_text()
    queries = [part for part in script.split("\nGO\n") if not re.search(r"sys\.|@@|NOEXEC", part)]
    assert len(queries) == 11
    before = books()
    results = []
    with session_scope() as session:
        for query in queries:
            results.append(session.execute(text(query.replace("dbo.", ""))).mappings().all())
    assert books() == before
    sizes = {row["table_name"]: row["row_count"] for row in results[0]}
    assert (sizes["purchase_order"], sizes["payment_verification"], sizes["payment"]) == (2, 1, 0)
    by_state = {
        row["state"]: (row["orders"], row["with_allocated_capacity"], row["confirmed_by_bank"]) for row in results[2]
    }
    assert by_state == {"draft": (1, 0, 0), "paid": (1, 1, 1)}
    assert [(row["product_id"], row["units"], row["with_ledger_line"]) for row in results[4]] == [("AG", 20, 1)]
    balances = {row["package_name"]: row["allowed"] for row in results[6]}
    ledger = {row["package_name"]: row["net_change"] for row in results[7]}
    assert balances["AG"] == ledger["AG"] == 20


def test_cleanup_assessment_contains_only_reads():
    script = (Path(__file__).resolve().parents[1] / "docs" / "payment_cleanup_assessment.sql").read_text()
    code = "\n".join(line.split("--")[0] for line in script.splitlines()).upper()
    words = set(re.findall(r"[A-Z_]+", code))
    # SQL Server refuses to sum a subquery or a BIT column; SQLite accepts both.
    assert not re.search(r"SUM\(\s*CASE WHEN EXISTS|SUM\(\[?(PERMISSION|LIMIT)\b", code)
    # The database check comes before the first read, and stops every later batch.
    guard = code.split("\nGO\n")[0]
    assert "IF DB_NAME() <> N'AGB2B_COPY'" in guard and "SET NOEXEC ON" in guard and "FROM" not in guard
    assert not words & {"DELETE", "UPDATE", "INSERT", "TRUNCATE", "DROP", "ALTER", "CREATE", "MERGE", "EXEC", "INTO"}
