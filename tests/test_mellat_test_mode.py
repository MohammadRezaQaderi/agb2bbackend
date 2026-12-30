"""The restricted real-payment test, through the real routes with a fake bank.

Also collected by tests/sqlserver/payment_lifecycle_localdb.py. All numbers are synthetic.
"""

import json
import logging
from concurrent.futures import ThreadPoolExecutor

import pytest
import test_payment_lifecycle as lifecycle
from sqlalchemy import select
from test_payment_lifecycle import books, shop  # noqa: F401 - shop is a fixture

import config
from helper import mellat_test_mode
from helper.db.sqlalchemy.models import ApiLog, CapacityPackage, PurchaseOrder, PurchaseOrderItem, User
from helper.db.sqlalchemy.session import session_scope
from scripts import mellat_test_status

NAMA = {"category": "NAMA", "product_id": "NAMA", "quantity": 1}
DENIED = "پرداخت آزمایشی برای این حساب در دسترس نیست."
SITE = "https://testproject1.baazmoon.com"
ALLOWED = "09120000041"
VALID = {
    "MELLAT_TEST_MODE": "1",
    "MELLAT_TEST_PHONES": ALLOWED,
    "MELLAT_CALLBACK_URL": f"{SITE}/ag_api/payment/mellat/callback",
    "MELLAT_RETURN_URL": f"{SITE}/payment/result",
    "DB_DATABASE": "AGB2B_COPY",
    "NAMA_ENABLED": True,
    "NAMA_PRICE_TIERS": ((1, 150_000),),
    "IS_PRODUCTION": False,
    "ENV_IS_EXPLICIT": True,
}


@pytest.fixture
def site(shop, monkeypatch):  # noqa: F811
    """Account 41 is allowed, 42 is not."""
    for name, value in VALID.items():
        monkeypatch.setattr(config, name, value)
    shop.bank.requests = []
    issue = shop.bank.bpPayRequest

    def record(**kwargs):
        shop.bank.requests.append(kwargs)
        return issue(**kwargs)

    monkeypatch.setattr(shop.bank, "bpPayRequest", record)
    return shop


def quote(shop, item=NAMA, user_id=41, **extra):  # noqa: F811
    return shop.call("ag_quote_purchase_cart", {"items": [item], **extra}, user_id, "select_request")


def create(shop, item=NAMA, key="order-1", user_id=41, **extra):  # noqa: F811
    return shop.call("ag_create_purchase_order", {"items": [item], "idempotency_key": key, **extra}, user_id)


def refusal(answer):
    assert not answer.get("tracking_code"), answer
    return answer["error"]


def everything_is_denied(shop, user_id, order_id):  # noqa: F811
    assert refusal(quote(shop, user_id=user_id)) == DENIED
    assert refusal(create(shop, key="denied", user_id=user_id)) == DENIED
    assert refusal(shop.start(order_id, key="denied", user_id=user_id)) == DENIED
    single = {"product_id": "PSY_EQ_IQ", "quantity": 10}
    assert refusal(shop.call("ag_quote_assessment_price", single, user_id, "select_request")) == DENIED


def normal_order(shop, monkeypatch, user_id=41, key="before"):  # noqa: F811
    """Made before the test began, at the published price."""
    with monkeypatch.context() as patch:
        patch.setattr(config, "MELLAT_TEST_MODE", "")
        patch.setattr(config, "MELLAT_ENABLED", False)
        data = create(shop, key=key, user_id=user_id)["response"]["data"]
    assert data["total_amount_toman"] == 150_000
    return data["order_id"]


# --------------------------------------------------------------------------- price


def test_quote_order_and_bank_carry_the_same_fixed_total(site):
    quoted = quote(site)["response"]["data"]
    assert (quoted["total_amount_toman"], quoted["test_quantity"], quoted["payment_enabled"]) == (10_000, 1, True)
    order = create(site)["response"]["data"]
    assert order["total_amount_toman"] == 10_000
    payment = site.start(order["order_id"])["response"]["data"]
    assert (payment["amount_toman"], payment["amount_rial"]) == (10_000, 100_000)
    assert [request["amount"] for request in site.bank.requests] == [100_000]
    with session_scope() as session:
        line = session.scalars(select(PurchaseOrderItem)).one()
        assert (line.quantity, line.unit_price_toman, line.line_total_toman) == (1, 10_000, 10_000)
        assert line.price_source == "mellat_test_price"


def test_paid_test_purchase_adds_only_the_approved_quantity(site):
    order_id, attempt, ref = site.started(NAMA)
    assert [site.callback(attempt, ref) for _ in range(3)] == [("paid", order_id)] * 3
    assert books()["capacity"] == {"NAMA": 1}
    assert site.bank.calls == ["verify", "settle"]


@pytest.mark.parametrize(
    "item",
    [
        {**NAMA, "quantity": 0},
        {**NAMA, "quantity": -1},
        {**NAMA, "quantity": 2},
        {**NAMA, "quantity": 100_000},
        {**NAMA, "quantity": "1"},
        {**NAMA, "quantity": 1.0},
        {**NAMA, "quantity": True},
        lifecycle.AG,
        {**NAMA, "category": "AG"},
    ],
)
def test_nothing_but_the_approved_purchase_is_sold(site, item):
    for answer in (quote(site, item), create(site, item)):
        assert refusal(answer) == "در پرداخت آزمایشی فقط خرید 1 نما ممکن است."
    assert quote(site, item)["test_quantity"] == 1
    assert books()["orders"] == {}


def test_a_price_or_a_second_line_in_the_request_changes_nothing(site):
    cheap = {**NAMA, "unit_price_toman": 1, "line_total_toman": 5, "price_source": "nama_price_config"}
    data = create(site, cheap, total_amount_toman=5, phone="09120000099")["response"]["data"]
    assert data["total_amount_toman"] == 10_000
    twice = site.call("ag_create_purchase_order", {"items": [NAMA, NAMA], "idempotency_key": "twice"})
    assert "فقط خرید 1 نما" in refusal(twice)


# --------------------------------------------------------------------------- accounts


def test_other_accounts_are_denied_everywhere(site, monkeypatch):
    order_id = normal_order(site, monkeypatch, user_id=42)
    before = books()
    everything_is_denied(site, 42, order_id)
    assert books() == before
    assert site.bank.requests == []
    catalog = site.call("ag_get_assessment_price_catalog", {}, 42, "select_request")
    assert catalog["response"]["data"]["payment_enabled"] is False


def test_the_phone_is_the_accounts_own_and_not_the_requests(site):
    claimed = {"phone": ALLOWED, "user_phone": ALLOWED, "user_info": {"phone": ALLOWED}}
    assert refusal(quote(site, user_id=42, **claimed)) == DENIED
    assert refusal(create(site, user_id=42, **claimed)) == DENIED
    # Nor can account 42's session name account 41 as the purchaser.
    body = {"items": [NAMA], "idempotency_key": "x", "user_id": 41, "token": lifecycle.TOKENS[42]}
    answer = site.client.post(
        "/ag_api/insert_request", json={"action_type": "ag_create_purchase_order", "request_data": body}
    ).json()
    assert not answer.get("tracking_code")
    assert books()["orders"] == {}


def test_an_allowed_account_cannot_be_used_by_another(site):
    order_id = site.order(NAMA)
    assert refusal(site.start(order_id, user_id=42))
    assert site.bank.requests == []


@pytest.mark.parametrize(
    "listed",
    ["09120000041", "+989120000041", "989120000041", "00989120000041", "9120000041", "۰۹۱۲۰۰۰۰۰۴۱", "٠٩١٢٠٠٠٠٠٤١",
     " 0912 000-0041 ", "09120000098,+98 912 000 0041, 09120000099"],
)  # fmt: skip
def test_phone_formats_mean_the_same_account(site, monkeypatch, listed):
    monkeypatch.setattr(config, "MELLAT_TEST_PHONES", listed)
    assert quote(site)["tracking_code"]
    assert refusal(quote(site, user_id=42)) == DENIED


def test_a_stored_phone_in_another_format_is_recognised(site):
    with session_scope() as session:
        session.get(User, 41).phone = "989120000041"
    assert quote(site)["tracking_code"]


# --------------------------------------------------------------------------- closed unless everything is valid


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        *(("MELLAT_TEST_PHONES", value) for value in (
            "", " ", ",", f"{ALLOWED},", f"{ALLOWED},,09120000042", f"{ALLOWED},123", "0912000004", "091200000411",
            f"{ALLOWED};09120000042", f"{ALLOWED} 09120000042", "*", "true", "02112345678",
            f"{ALLOWED},09120000042,09120000043,09120000044",
        )),
        *(("MELLAT_TEST_MODE", value) for value in ("", "0", "false", "off", "ture", "2")),
        ("DB_DATABASE", "AGB2B"),
        ("DB_DATABASE", "AGB2B_COPY2"),
        ("IS_PRODUCTION", True),
        ("ENV_IS_EXPLICIT", False),
        ("NAMA_ENABLED", False),
        ("MELLAT_CALLBACK_URL", "https://hedayat.example.test/ag_api/payment/mellat/callback"),
        ("MELLAT_CALLBACK_URL", ""),
        ("MELLAT_RETURN_URL", "https://testproject1.baazmoon.com.example.test/payment/result"),
        ("MELLAT_RETURN_URL", ""),
    ],
)  # fmt: skip
def test_any_missing_or_invalid_setting_closes_payment_for_everyone(site, monkeypatch, setting, value):
    order_id = site.order(NAMA)
    monkeypatch.setattr(config, setting, value)
    if setting == "DB_DATABASE":
        assert "AG_DB_DATABASE" in mellat_test_mode.problems()
    everything_is_denied(site, 41, order_id)
    everything_is_denied(site, 42, order_id)
    assert site.bank.requests == []


def test_production_without_the_test_is_unchanged(site, monkeypatch):
    test_order = site.order(NAMA, key="test-order")
    for name, value in {"MELLAT_TEST_MODE": "", "DB_DATABASE": "AGB2B", "IS_PRODUCTION": True}.items():
        monkeypatch.setattr(config, name, value)
    # Numbers left behind mean nothing there.
    for user_id in (41, 42):
        data = quote(site, user_id=user_id)["response"]["data"]
        assert (data["total_amount_toman"], data.get("test_quantity")) == (150_000, None)
    assert refusal(site.start(test_order)) == "این سفارش آزمایشی است و قابل پرداخت نیست."
    order_id, _attempt, _ref = site.started(NAMA, key="normal", user_id=42)
    assert site.read(order_id, 42)["response"]["data"]["total_amount_toman"] == 150_000
    assert [request["amount"] for request in site.bank.requests] == [1_500_000]


def test_the_test_site_without_mellat_is_unchanged(site, monkeypatch):
    monkeypatch.setattr(config, "MELLAT_TEST_MODE", "")
    monkeypatch.setattr(config, "MELLAT_ENABLED", False)
    data = quote(site, user_id=42)["response"]["data"]
    assert (data["total_amount_toman"], data["payment_enabled"]) == (150_000, False)


def test_prices_can_be_checked_before_mellat_is_enabled(site, monkeypatch):
    monkeypatch.setattr(config, "MELLAT_ENABLED", False)
    data = quote(site)["response"]["data"]
    assert (data["total_amount_toman"], data["payment_enabled"]) == (10_000, False)
    assert refusal(site.start(site.order(NAMA)))
    assert site.bank.requests == []


# --------------------------------------------------------------------------- existing orders and payments


def test_existing_orders_are_neither_repriced_nor_payable(site, monkeypatch):
    order_id = normal_order(site, monkeypatch)
    assert refusal(site.start(order_id)) == "این سفارش با شرایط پرداخت آزمایشی ثبت نشده است و قابل پرداخت نیست."
    # Repeating its request returns it as it was.
    assert create(site, key="before")["response"]["data"]["total_amount_toman"] == 150_000
    assert site.read(order_id)["response"]["data"]["total_amount_toman"] == 150_000
    assert site.bank.requests == []
    assert site.started(NAMA, key="after")  # and it is not in the way of the test


@pytest.mark.parametrize(
    "change",
    [
        {"MELLAT_TEST_PHONES": "09120000099"},
        {"MELLAT_TEST_PHONES": ""},
        {"MELLAT_TEST_MODE": "0"},
    ],
)
def test_a_payment_in_progress_completes_after_the_account_or_the_test_is_removed(site, monkeypatch, change):
    order_id, attempt, ref = site.started(NAMA)
    site.bank.on["verify"] = ["unreachable"]
    for name, value in change.items():
        monkeypatch.setattr(config, name, value)
    assert site.callback(attempt, ref) == ("verification_pending", order_id)
    assert site.read(order_id)["response"]["data"]["payment_uncertain"] is True
    site.bank.on.clear()
    answer = site.call("ag_resume_purchase_payment", {"order_id": order_id})
    assert answer["response"]["data"]["payment_status"] == "paid"
    assert books()["capacity"] == {"NAMA": 1}


def test_a_removed_account_gets_no_link_but_its_late_payment_counts(site, monkeypatch):
    order_id, attempt, ref = site.started(NAMA)
    monkeypatch.setattr(config, "MELLAT_TEST_PHONES", "09120000099")
    assert refusal(site.start(order_id)) == DENIED
    lifecycle.release(order_id)
    assert site.callback(attempt, ref) == ("paid", order_id)
    assert books()["capacity"] == {"NAMA": 1}


def test_an_operator_can_resolve_a_removed_accounts_payment(site, monkeypatch):
    order_id, attempt, ref = site.started(NAMA)
    site.bank.on["verify"] = "unreachable"
    site.callback(attempt, ref)
    monkeypatch.setattr(config, "MELLAT_TEST_MODE", "0")
    assert lifecycle.review("settled", order_id, *lifecycle.panel(order_id)) == 0
    assert books()["orders"][order_id] == "paid"


# --------------------------------------------------------------------------- buying again


def test_every_paid_order_adds_one_and_costs_the_same(site):
    paid = []
    for number in range(1, 4):
        order_id, attempt, ref = site.started(NAMA, key=f"purchase-{number}")
        assert site.callback(attempt, ref, reference=f"70000{number}") == ("paid", order_id)
        paid.append((order_id, attempt, ref, f"70000{number}"))
        assert books()["capacity"] == {"NAMA": number}
    assert [request["amount"] for request in site.bank.requests] == [100_000] * 3
    # Everything of every purchase again: the callback, the order and payment requests, and resume.
    for number, (order_id, attempt, ref, reference) in enumerate(paid, 1):
        assert site.callback(attempt, ref, reference=reference) == ("paid", order_id)
        assert create(site, key=f"purchase-{number}")["response"]["data"]["order_id"] == order_id
        refusal(site.start(order_id))
        resumed = site.call("ag_resume_purchase_payment", {"order_id": order_id})["response"]["data"]
        assert resumed["payment_status"] == "paid"
    now = books()
    assert (now["capacity"], now["logs"], now["allocations"]) == ({"NAMA": 3}, 3, 3)
    assert len(site.bank.requests) == 3
    assert site.bank.calls == ["verify", "settle"] * 3


def test_concurrent_callbacks_of_a_repeated_purchase_add_one(site):
    first = site.started(NAMA, key="first")
    site.callback(first[1], first[2])
    order_id, attempt, ref = site.started(NAMA, key="second")
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda _index: site.callback(attempt, ref, reference="700002"), range(4)))
    assert site.callback(attempt, ref, reference="700002") == ("paid", order_id)
    assert books()["capacity"] == {"NAMA": 2}


@pytest.mark.parametrize("unresolved", ["open", "canceled", "uncertain", "unclear code", "confirmed"])
def test_the_next_purchase_waits_until_the_previous_one_is_resolved(site, unresolved):
    spare = site.order(NAMA, key="spare")
    order_id, attempt, ref = site.started(NAMA)
    site.bank.on.update(
        {
            "uncertain": {"verify": "unreachable"},
            "unclear code": {"verify": "43"},
            "confirmed": {"settle": "unreachable"},
        }.get(unresolved, {})
    )
    if unresolved == "canceled":
        site.callback(attempt, ref, reference=None, code="17")
    elif unresolved != "open":
        site.callback(attempt, ref)
    refusal(create(site, key="next"))
    refusal(site.start(spare))
    assert len(site.bank.requests) == 1
    assert books()["capacity"] == {}
    site.bank.on.clear()
    if unresolved == "unclear code":
        assert lifecycle.review("settled", order_id, *lifecycle.panel(order_id)) == 0
    assert site.callback(attempt, ref) == ("paid", order_id)
    assert books()["capacity"] == {"NAMA": 1}
    # Resolved: an order made earlier can be paid now, and a new one can be made.
    assert site.start(spare)["tracking_code"]
    assert len(site.bank.requests) == 2


def test_after_an_operator_release_a_new_purchase_is_possible(site):
    order_id, attempt, ref = site.started(NAMA)
    lifecycle.release(order_id)
    second, second_attempt, second_ref = site.started(NAMA, key="second")
    assert site.callback(second_attempt, second_ref) == ("paid", second)
    # The released link was paid after all: another 10,000 toman were taken, so it adds its own.
    assert site.callback(attempt, ref, reference="700002") == ("paid", order_id)
    assert books()["capacity"] == {"NAMA": 2}


def test_accounts_do_not_share_payments_or_capacity(site, monkeypatch):
    monkeypatch.setattr(config, "MELLAT_TEST_PHONES", f"{ALLOWED},09120000042")
    order_id = site.started(NAMA)[0]  # left open
    other, attempt, ref = site.started(NAMA, user_id=42)
    assert site.callback(attempt, ref) == ("paid", other)
    assert refusal(site.read(order_id, user_id=42))
    assert site.read(order_id)["response"]["data"]["state"] == "pending"
    with session_scope() as session:
        owners = session.execute(
            select(CapacityPackage.user_id, CapacityPackage.allowed).where(CapacityPackage.allowed != 0)
        ).all()
    assert [tuple(row) for row in owners] == [(42, 1)]


def test_tabs_share_one_payment(site):
    orders = [site.order(NAMA, key=f"tab-{number}") for number in range(4)]
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(site.start, orders))
    assert sum(bool(answer.get("tracking_code")) for answer in answers) == 1
    assert len(site.bank.requests) == 1
    winner = next(order for order, answer in zip(orders, answers, strict=True) if answer.get("tracking_code"))
    again = site.start(winner, key="another-tab")
    assert again["response"]["data"]["redirect_url"].endswith("REF1")
    assert len(site.bank.requests) == 1


# --------------------------------------------------------------------------- numbers stay private


def test_numbers_reach_no_log_answer_or_database_record(site, monkeypatch, caplog, capsys):
    caplog.set_level(logging.DEBUG)
    secret = "09120000098"
    monkeypatch.setattr(config, "MELLAT_TEST_PHONES", f"{ALLOWED},{secret}")
    answers = [quote(site), quote(site, user_id=42), create(site), create(site, user_id=42)]
    mellat_test_mode.log_status()
    assert mellat_test_status.main() == 1  # one listed number has no account
    monkeypatch.setattr(config, "MELLAT_TEST_PHONES", f"{ALLOWED},{secret},bad")
    answers.append(quote(site))
    mellat_test_mode.log_status()
    assert mellat_test_status.main() == 1
    with session_scope() as session:
        stored = [str((row.func_name, row.data, row.error_p)) for row in session.scalars(select(ApiLog))]
        stored += [order.price_schedule_version for order in session.scalars(select(PurchaseOrder))]
    printed = capsys.readouterr()
    everything = json.dumps(answers, ensure_ascii=False) + caplog.text + printed.out + printed.err + str(stored)
    for number in (ALLOWED, secret):
        assert number[1:] not in everything
    assert "AG_MELLAT_TEST_PHONES" in caplog.text


def test_status_is_ready_only_when_every_account_can_buy(site, monkeypatch, capsys):
    assert mellat_test_status.main() == 0
    out = capsys.readouterr().out
    assert "1 listed, 1 found (ins)" in out and "MELLAT_TEST READY" in out
    with session_scope() as session:
        session.get(User, 41).role = "stu"
    assert mellat_test_status.main() == 1
