"""NAMA-05B: student lifecycle (edit lock, archive/restore), management list/dashboard, price tiers.

Synthetic SQLite database from the NAMA core fixture. SQLite proves the rules and the
transaction outcome; SQL Server lock behaviour is covered by the physical test plan.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime

import pytest
from sqlalchemy import func, select

import config
from helper import nama, nama_overview
from helper.assessment_pricing import (
    ProductUnavailableError,
    nama_price_schedule_version,
    nama_price_tiers,
    quote_purchase_cart,
)
from helper.db.sqlalchemy.listing import fetch_students_for_request
from helper.db.sqlalchemy.models import (
    ApiLog,
    NamaAssignment,
    NamaEntitlement,
    NamaPackageAttempt,
    Student,
)
from helper.db.sqlalchemy.session import create_session
from helper.student_lifecycle import StudentLifecycleError, assert_student_deletable
from services import management_gateway, purchase_gateway
from services import nama_service as service
from services.consultant import consultant_service
from services.institute import institute_service
from services.school import school_service
from services.student import student_service
from tests.test_nama_core import (  # noqa: F401
    CON,
    INS,
    OCON,
    OTHER_INS,
    SCH,
    STU_INS,
    STU_OCON,
    STU_OTHER,
    STU_SCH,
    actor,
    allocate,
    balance,
    charge,
    data,
    db,
    q,
)

EDIT = {"first_name": "New", "last_name": "Name", "sex": 1, "city": "X", "birth_date": "1390/01/01"}


def edit(service_module, stu, who):
    return service_module.change_student({**EDIT, "student_id": stu, "con_id": CON}, actor(who[1], who[0]))


def name_of(engine, stu):
    return q(engine, select(Student.first_name).where(Student.user_id == stu))[0][0]


def migrated(engine, stu, owner=INS):
    with create_session() as session:
        session.add(NamaAssignment(stu_user_id=stu, owner_user_id=owner, source="legacy_migrated", snapshot_json="{}"))
        session.commit()


# ----------------------------------------------------------------------------- edit lock


def test_profile_can_be_edited_before_allocation(db):  # noqa: F811
    token, _, message = edit(institute_service, STU_INS, (INS, "ins"))
    assert token, message
    assert name_of(db, STU_INS) == "New"


@pytest.mark.parametrize(
    "module, stu, who",
    [
        (institute_service, STU_INS, (INS, "ins")),
        (consultant_service, STU_INS, (CON, "con")),
    ],
)
def test_profile_edit_is_rejected_after_ordinary_allocation(db, module, stu, who):  # noqa: F811
    data(charge(1))
    data(allocate(stu))
    token, _, message = edit(module, stu, who)
    assert token is None
    assert message == "اطلاعات دانش‌آموز پس از فعال‌سازی نما قابل ویرایش نیست."
    assert name_of(db, stu) == "S"


def test_profile_edit_is_rejected_for_migrated_restricted_assignment(db):  # noqa: F811
    migrated(db, STU_SCH, owner=SCH)
    token, _, message = edit(school_service, STU_SCH, (SCH, "sch"))
    assert token is None and "نما" in message
    assert name_of(db, STU_SCH) == "S"


def test_student_self_edit_is_rejected_after_allocation(db):  # noqa: F811
    data(charge(1))
    data(allocate(STU_INS))
    token, _, message = student_service.update_stu_user_profile(
        {"first_name": "Self", "last_name": "Edit"}, {"user_id": STU_INS, "role": "stu"}
    )
    assert token is None and "نما" in message
    assert name_of(db, STU_INS) == "S"


def test_cross_tenant_profile_edit_is_rejected(db):  # noqa: F811
    token, _, message = edit(institute_service, STU_INS, (OTHER_INS, "ins"))
    assert token is None and "دسترسی" in message
    token, _, _ = edit(consultant_service, STU_OTHER, (CON, "con"))
    assert token is None
    assert name_of(db, STU_INS) == "S" and name_of(db, STU_OTHER) == "S"


def test_permanent_deletion_is_refused_after_allocation(db):  # noqa: F811
    data(charge(1))
    data(allocate(STU_INS))
    with create_session() as session:
        with pytest.raises(StudentLifecycleError) as caught:
            assert_student_deletable(session, STU_INS)
        assert caught.value.code == "delete_locked"
        assert_student_deletable(session, STU_INS + 2)  # no NAMA: the guard does not object


def test_assignment_cannot_be_removed_or_issued_twice(db):  # noqa: F811
    data(charge(2))
    data(allocate(STU_INS))
    second = allocate(STU_INS, key="alloc-second-try-1")
    assert second["error_code"] == "already_assigned"
    assert balance(db) == (1, 1, 2)
    # No management action removes or refunds an assignment.
    from routers import actions

    names = set(actions.MANAGEMENT_UPDATE_ACTIONS) | set(actions.MANAGEMENT_DELETE_ACTIONS)
    assert not {name for name in names if "nama" in name and ("remove" in name or "refund" in name)}


def test_concurrent_edit_and_allocation_never_edit_after_issue(db, monkeypatch):  # noqa: F811
    data(charge(1))
    results = {}
    barrier = threading.Barrier(2)
    # The edit's own timestamp, taken under the student row lock. Student.edited_time cannot be
    # used: allocation later writes the student's access JSON, which stamps edited_time again
    # a few milliseconds after the assignment is created.
    edit_stamps = []
    original_update = institute_service.update_student_profile_for_owner

    def recording_update(*, session, student_user_id, **fields):
        original_update(session=session, student_user_id=student_user_id, **fields)
        edit_stamps.append(session.get(Student, student_user_id).edited_time)

    monkeypatch.setattr(institute_service, "update_student_profile_for_owner", recording_update)

    def run_edit():
        barrier.wait()
        results["edit"] = edit(institute_service, STU_INS, (INS, "ins"))

    def run_allocate():
        barrier.wait()
        results["allocate"] = allocate(STU_INS)

    threads = [threading.Thread(target=run_edit), threading.Thread(target=run_allocate)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if "error" in results["allocate"]:
        # SQLite may answer "busy" instead of waiting; nothing is issued then.
        assert results["allocate"]["error_code"] == "busy"
        assert q(db, select(func.count()).select_from(NamaAssignment))[0][0] == 0
        return
    created = q(db, select(NamaAssignment.created_time).where(NamaAssignment.stu_user_id == STU_INS))[0][0]
    if results["edit"][0]:
        assert len(edit_stamps) == 1 and edit_stamps[0] <= created  # the edit committed before the issue
        assert name_of(db, STU_INS) == EDIT["first_name"]
    else:
        assert edit_stamps == []  # refused before writing anything
        assert name_of(db, STU_INS) == "S"


# ----------------------------------------------------------------------------- archive


def archive(stu, who, restore=False):
    handler = management_gateway.restore_student if restore else management_gateway.archive_student
    return handler({"student_id": stu}, actor(who[1], who[0]))


def test_archive_and_restore_authorization(db):  # noqa: F811
    assert archive(STU_INS, (CON, "con"))["tracking_code"] is None
    assert archive(STU_INS, (OTHER_INS, "ins"))["tracking_code"] is None
    assert archive(STU_SCH, (SCH, "sch"))["tracking_code"]
    assert archive(STU_OCON, (OCON, "ocon"))["tracking_code"]


def test_archive_is_idempotent_audited_and_keeps_nama(db):  # noqa: F811
    data(charge(2))
    data(allocate(STU_INS))
    before = balance(db)
    entitlements = q(db, select(func.count()).select_from(NamaEntitlement))[0][0]
    first = archive(STU_INS, (INS, "ins"))
    second = archive(STU_INS, (INS, "ins"))
    assert first["response"]["data"]["changed"] is True
    assert second["response"]["data"]["changed"] is False
    assert balance(db) == before  # nothing refunded
    assert q(db, select(func.count()).select_from(NamaEntitlement))[0][0] == entitlements
    assert q(db, select(func.count()).select_from(NamaAssignment))[0][0] == 1
    audits = q(db, select(ApiLog.func_name, ApiLog.data).where(ApiLog.end_point == "ag_api/student_lifecycle"))
    assert [row[0] for row in audits] == ["archive_student"]
    assert json.loads(audits[0][1])["student_id"] == STU_INS

    restored = archive(STU_INS, (INS, "ins"), restore=True)
    assert restored["response"]["data"]["is_archived"] is False
    assert balance(db) == before  # restoring consumes nothing
    assert q(db, select(NamaAssignment.stu_user_id))[0][0] == STU_INS


def test_archived_student_cannot_receive_nama(db):  # noqa: F811
    data(charge(1))
    archive(STU_INS, (INS, "ins"))
    assert allocate(STU_INS)["error_code"] == "student_archived"
    assert balance(db) == (1, 0, 1)


def test_archive_does_not_touch_permissions(db):  # noqa: F811
    data(charge(1))
    data(allocate(STU_INS))
    service.set_permissions(
        {"stu_id": STU_INS, "updates": [{"package": "AG", "start": 1, "report": 1}]}, actor("ins", INS)
    )
    archive(STU_INS, (INS, "ins"))
    with create_session() as session:
        view = nama.student_view(session, STU_INS)
    ag = next(item for item in view["packages"] if item["package"] == "AG")
    assert (ag["start"], ag["report"]) == (1, 1)


def listed(scope, user_id, **request):
    with create_session() as session:
        rows, _ = fetch_students_for_request(session, scope, user_id, request)
        return rows


def test_list_filters_active_archived_and_all(db):  # noqa: F811
    archive(STU_INS + 2, (INS, "ins"))
    active = {row["user_id"] for row in listed("owner", INS)}
    archived = {row["user_id"] for row in listed("owner", INS, archive_state="archived")}
    everyone = {row["user_id"] for row in listed("owner", INS, archive_state="all")}
    assert STU_INS + 2 not in active and archived == {STU_INS + 2}
    assert everyone == active | archived
    assert {row["user_id"] for row in listed("owner", INS, archived=True)} == archived  # old flag still works


def test_list_rows_carry_batch_nama_summaries(db):  # noqa: F811
    data(charge(1))
    data(allocate(STU_INS))
    rows = {row["user_id"]: row for row in listed("owner", INS)}
    summary = rows[STU_INS]["nama"]
    assert summary["assigned"] and summary["source"] == "ordinary"
    assert set(summary["packages"]) == {"AG", "SCL"}
    assert summary["packages"]["AG"]["allowed"] == 1
    assert summary["psy"]["packages"] == len(nama.psy_packages())
    assert rows[STU_INS + 1]["nama"] == {
        "assigned": False,
        "source": None,
        "packages": {},
        "psy": {
            "packages": 0,
            "allowed": 0,
            "used": 0,
            "remaining": 0,
            "completed": 0,
            "in_progress": 0,
            "start_enabled": 0,
            "report_enabled": 0,
        },
    }
    assigned = {row["user_id"] for row in listed("owner", INS, nama_state="assigned")}
    unassigned = {row["user_id"] for row in listed("owner", INS, nama_state="none")}
    assert assigned == {STU_INS} and STU_INS not in unassigned and STU_INS + 1 in unassigned


def test_list_summary_queries_do_not_grow_with_page_size(db):  # noqa: F811
    from sqlalchemy import event

    data(charge(3))
    for stu in (STU_INS, STU_INS + 1, STU_INS + 3):
        data(allocate(stu))
    statements = []

    def count(*_args):
        statements.append(1)

    event.listen(db, "before_cursor_execute", count)
    try:
        counts = []
        for ids in ([STU_INS], [STU_INS, STU_INS + 1, STU_INS + 3, STU_INS + 4]):
            statements.clear()
            with create_session() as session:
                nama_overview.list_summaries(session, ids)
            counts.append(len(statements))
    finally:
        event.remove(db, "before_cursor_execute", count)
    assert counts[0] == counts[1] == 5


def test_restricted_assignment_summary_shows_only_entitled_packages(db):  # noqa: F811
    with create_session() as session:
        assignment = NamaAssignment(
            stu_user_id=STU_INS, owner_user_id=INS, source="legacy_migrated", snapshot_json="{}"
        )
        session.add(assignment)
        session.flush()
        session.add(
            NamaEntitlement(
                assignment_id=assignment.id, stu_user_id=STU_INS, package_name="AG", attempts_allowed=1, attempts_used=0
            )
        )
        session.commit()
        summary = nama_overview.list_summaries(session, [STU_INS])[STU_INS]
    assert list(summary["packages"]) == ["AG"]
    assert summary["psy"]["packages"] == 0


# ----------------------------------------------------------------------------- dashboard


def _attempt(session, stu, package, number, state, report_status="none"):
    entitlement = (
        session.execute(
            select(NamaEntitlement).where(NamaEntitlement.stu_user_id == stu, NamaEntitlement.package_name == package)
        )
        .scalars()
        .one()
    )
    session.add(
        NamaPackageAttempt(
            stu_user_id=stu,
            package_name=package,
            attempt_no=number,
            storage_kind=package if number == 1 else f"{package}@{number}",
            entitlement_id=entitlement.id,
            origin="nama",
            state=state,
            started_at=datetime.now(),
            report_status=report_status,
        )
    )


def test_dashboard_is_role_scoped_and_separates_students_from_attempts(db):  # noqa: F811
    data(charge(3))
    data(allocate(STU_INS))
    data(allocate(STU_INS + 2))
    psy = nama.psy_packages()[0]
    with create_session() as session:
        _attempt(session, STU_INS, "AG", 1, "completed", "ready")
        _attempt(session, STU_INS, psy, 1, "completed", "ready")
        _attempt(session, STU_INS, psy, 2, "in_progress")
        session.commit()
    archive(STU_INS + 2, (INS, "ins"))

    ins = data(service.get_dashboard({}, actor("ins", INS)))
    total_ins_students = q(db, select(func.count()).select_from(Student).where(Student.owner_user_id == INS))[0][0]
    assert ins["students"]["active"] == total_ins_students - 1  # archived excluded
    assert ins["students"]["archived"] == 1
    assert ins["students"]["with_nama"] == 1
    assert ins["students"]["without_nama"] == ins["students"]["active"] - 1
    assert ins["attempts"] == {"completed": 2, "in_progress": 1, "reports_ready": 2, "reports_historical": 0}
    assert ins["components"]["AG"] == {"entitled": 1, "access": 0, "completed": 1, "in_progress": 0, "not_started": 0}
    assert ins["components"]["SCL"]["not_started"] == 1
    assert ins["components"]["PSY"]["entitled"] == 1
    psy_rows = len(nama.psy_packages())
    assert ins["components"]["PSY"]["packages"] == psy_rows
    assert ins["components"]["PSY"]["attempts_allowed"] == 4 * psy_rows
    assert ins["nama_available"] == 1 and ins["consultants"] == 1

    con = data(service.get_dashboard({}, actor("con", CON)))
    assert "nama_available" not in con and "consultants" not in con
    assert (
        con["students"]["active"]
        == q(
            db,
            select(func.count())
            .select_from(Student)
            .where(Student.consultant_user_id == CON, Student.is_archived == 0),
        )[0][0]
    )

    other = data(service.get_dashboard({}, actor("ins", OTHER_INS)))
    assert other["students"]["with_nama"] == 0 and other["attempts"]["completed"] == 0


def test_dashboard_shows_the_single_balance_whatever_the_policy(db):  # noqa: F811
    data(charge(3))
    service.admin_set_policy({"phone": "09110000001", "ag": 0, "scl": 0}, {"id": 7})
    assert data(service.get_dashboard({}, actor("ins", INS)))["nama_available"] == 3


def test_migrated_assignment_is_not_counted_as_consumption(db):  # noqa: F811
    data(charge(2))
    with create_session() as session:
        nama.create_legacy_migrated_assignment(session, STU_INS, INS, {"AG": 1}, evidence="synthetic")
        session.commit()
    view = data(service.get_balance({}, actor("ins", INS)))
    assert (view["granted"], view["allocated"], view["remaining"]) == (2, 0, 2)
    assert data(service.get_dashboard({}, actor("ins", INS)))["students"]["with_nama"] == 1
    # Still protected: no second allocation, no edit.
    assert allocate(STU_INS)["error_code"] == "already_assigned"
    token, _, _ = edit(institute_service, STU_INS, (INS, "ins"))
    assert token is None


# ----------------------------------------------------------------------------- price tiers


@pytest.fixture()
def nama_prices(monkeypatch):
    # Environment pricing: the behaviour before the staged pricing step has run.
    monkeypatch.setattr("helper.nama_pricing.tables_ready", lambda bind=None: False)
    monkeypatch.setattr(config, "NAMA_ENABLED", True)
    monkeypatch.setattr(config, "NAMA_UNIT_PRICE_TOMAN", None)
    monkeypatch.setattr(config, "NAMA_PRICE_TIERS", None)
    monkeypatch.setattr(config, "NAMA_PRICE_TIERS_INVALID", False)

    def use(raw):
        tiers, invalid = config._nama_price_tiers(raw)
        monkeypatch.setattr(config, "NAMA_PRICE_TIERS", tiers)
        monkeypatch.setattr(config, "NAMA_PRICE_TIERS_INVALID", invalid)

    return use


@pytest.mark.parametrize(
    "raw",
    [
        "2:100",  # must start at 1
        "1:100,1:90",  # not increasing
        "1:100,10:90,5:80",
        "1:0",
        "1:-5",
        "1:100,x:90",
        "1:100,2:99,3:98,4:97,5:96,6:95",  # more than five
        "1:12.5",
        "1:100;2:90",
    ],
)
def test_invalid_tier_configuration_closes_checkout(nama_prices, raw):
    nama_prices(raw)
    assert nama_price_tiers() is None
    with pytest.raises(ProductUnavailableError):
        quote_purchase_cart([{"category": "NAMA", "product_id": "NAMA", "quantity": 1}])
    response = purchase_gateway.create_purchase_order_action(
        {"items": [{"category": "NAMA", "product_id": "NAMA", "quantity": 1}]}, {"user_id": 101, "role": "ins"}
    )
    assert response["tracking_code"] is None


def test_invalid_tiers_are_not_rescued_by_unit_price(nama_prices, monkeypatch):
    monkeypatch.setattr(config, "NAMA_UNIT_PRICE_TOMAN", 1000)
    nama_prices("1:100,1:90")
    assert nama_price_tiers() is None


def quote(quantity):
    return quote_purchase_cart([{"category": "NAMA", "product_id": "NAMA", "quantity": quantity}])


def test_tier_boundaries_select_the_unit_price(nama_prices):
    nama_prices("1:1000, 10:900, 50:800, 100:700, 500:600")
    expected = {1: 1000, 9: 1000, 10: 900, 49: 900, 50: 800, 99: 800, 100: 700, 499: 700, 500: 600, 100_000: 600}
    for quantity, unit in expected.items():
        result = quote(quantity)
        assert result["items"][0]["unit_price_toman"] == unit
        assert result["total_amount_toman"] == unit * quantity
    assert [tier["min_quantity"] for tier in quote(1)["tiers"]] == [1, 10, 50, 100, 500]
    assert nama_price_schedule_version() == "nama-tiers-1x1000-10x900-50x800-100x700-500x600"
    with pytest.raises(ValueError):
        quote(100_001)
    with pytest.raises(ValueError):
        quote(0)


def test_single_unit_price_is_one_tier(nama_prices, monkeypatch):
    monkeypatch.setattr(config, "NAMA_UNIT_PRICE_TOMAN", 450_000)
    assert nama_price_tiers() == ((1, 450_000),)
    assert quote(3)["total_amount_toman"] == 1_350_000
    assert nama_price_schedule_version() == "nama-unit-450000"


def test_no_checkout_when_pricing_is_unavailable(nama_prices):
    assert nama_price_tiers() is None
    with pytest.raises(ProductUnavailableError):
        quote(1)


def test_tier_count_boundary(nama_prices):
    nama_prices("1:5,2:4,3:3,4:2,5:1")
    assert len(nama_price_tiers()) == 5
    assert quote(5)["items"][0]["unit_price_toman"] == 1


@pytest.fixture()
def purchase_session():
    from tests import test_purchase_orders

    # The purchase-order fixture is a generator function; drive it directly for this module.
    generator = test_purchase_orders.session.__wrapped__()
    yield next(generator)
    generator.close()


def test_order_charges_the_server_tier_price(purchase_session, nama_prices):
    from services import purchase_orders
    from tests.test_purchase_orders import purchaser

    nama_prices("1:1000,10:900")
    order = purchase_orders.create_purchase_order(
        purchase_session, purchaser(), [{"category": "NAMA", "product_id": "NAMA", "quantity": 12}], "tier-order-0001"
    )
    assert order.total_amount_toman == 12 * 900
    assert order.price_schedule_version == "nama-tiers-1x1000-10x900"


def test_dashboard_trend_activity_and_historical_reports(db):  # noqa: F811
    from helper.db.sqlalchemy.models import RedisLog

    data(charge(2))
    data(allocate(STU_INS))
    with create_session() as session:
        _attempt(session, STU_INS, "AG", 1, "completed", "ready")
        session.flush()
        row = (
            session.execute(select(NamaPackageAttempt).where(NamaPackageAttempt.stu_user_id == STU_INS)).scalars().one()
        )
        row.completed_at = row.report_updated_at = datetime.now()
        # A migrated student whose old AG report job finished (no NAMA report status).
        nama.create_legacy_migrated_assignment(session, STU_INS + 1, INS, {"AG": 1}, evidence="synthetic")
        session.flush()
        entitlement = (
            session.execute(select(NamaEntitlement).where(NamaEntitlement.stu_user_id == STU_INS + 1)).scalars().one()
        )
        session.add(
            NamaPackageAttempt(
                stu_user_id=STU_INS + 1,
                package_name="AG",
                attempt_no=1,
                storage_kind="AG",
                entitlement_id=entitlement.id,
                origin="legacy_adopted",
                state="completed",
                report_status="none",
            )
        )
        session.add(RedisLog(user_id=STU_INS + 1, kind="AG", status=1, result="started"))
        session.add(RedisLog(user_id=STU_INS + 1, kind="AG", status=2, result="done"))
        session.commit()

    view = data(service.get_dashboard({"range_days": 7}, actor("ins", INS)))
    assert view["attempts"]["reports_historical"] == 1
    days = view["trend"]["days"]
    assert view["trend"]["range_days"] == 7 and len(days) == 7
    assert days[-1]["completed"] == 1 and days[-1]["reports_ready"] == 1 and days[-1]["allocations"] == 1
    assert sum(day["allocations"] for day in days) == 1  # the migrated assignment is not an allocation
    kinds = [event["type"] for event in view["activity"]]
    assert {"allocated", "completed", "report_ready"} <= set(kinds)
    assert all(set(event) == {"type", "time", "stu_id", "student", "package"} for event in view["activity"])
    assert len(view["activity"]) <= 10
    assert data(service.get_dashboard({"range_days": 99}, actor("ins", INS)))["trend"]["range_days"] == 30

    other = data(service.get_dashboard({}, actor("ins", OTHER_INS)))
    assert other["activity"] == [] and other["attempts"]["reports_historical"] == 0  # tenant isolation


def test_dashboard_for_an_account_without_students(db):  # noqa: F811
    view = data(service.get_dashboard({}, actor("ocon", OCON)))
    assert view["students"]["active"] == 1  # the fixture's own OCON student
    with create_session() as session:
        session.execute(Student.__table__.update().where(Student.consultant_user_id == OCON).values(is_archived=1))
        session.commit()
    view = data(service.get_dashboard({}, actor("ocon", OCON)))
    assert view["students"] == {"defined": 1, "active": 0, "archived": 1, "with_nama": 0, "without_nama": 0}
    assert view["activity"] == [] and all(day["completed"] == 0 for day in view["trend"]["days"])
    assert "consultants" not in view and "nama_available" in view
