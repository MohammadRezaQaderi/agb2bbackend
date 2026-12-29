"""NAMA-02 core: registration grant, policy, allocation, permissions, audit and concurrency.

Runs against an isolated file-based SQLite database with synthetic accounts. SQLite proves
the domain rules and transaction behaviour; it does not prove SQL Server lock semantics
(see docs/nama/NAMA-02-api.md, "SQL Server verification").
"""

from __future__ import annotations

import json
import threading

import pytest
from sqlalchemy import create_engine, func, select

import config
import services.nama_service as service
from helper import nama
from helper.db.sqlalchemy.base import Base
from helper.db.sqlalchemy.models import (
    Capacity,
    CapacityLog,
    CapacityPackage,
    Consultant,
    Institute,
    NamaAssignment,
    NamaConversionRun,
    NamaEntitlement,
    NamaRequest,
    OwnerConsultant,
    QuizAttempt,
    School,
    Student,
    StudentPackageAccess,
    User,
)
from helper.db.sqlalchemy.session import create_session

INS, SCH, OCON, CON, OTHER_INS = 1, 2, 3, 4, 5
STU_INS, STU_SCH, STU_OCON, STU_OTHER = 100, 200, 300, 500
PSY = nama.psy_packages()


@pytest.fixture()
def db(tmp_path, monkeypatch):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'nama.db'}",
        connect_args={"timeout": 30, "check_same_thread": False},
        future=True,
    )
    Base.metadata.create_all(engine)
    monkeypatch.setattr("helper.db.sqlalchemy.engine.get_engine", lambda: engine)
    monkeypatch.setattr("helper.db.sqlalchemy.session.get_engine", lambda: engine)
    monkeypatch.setattr(config, "NAMA_ENABLED", True)
    session = create_session()
    users = [
        (INS, "09110000001", "ins"),
        (SCH, "09110000002", "sch"),
        (OCON, "09110000003", "ocon"),
        (CON, "09110000004", "con"),
        (OTHER_INS, "09110000005", "ins"),
    ]
    for user_id, phone, role in users:
        session.add(User(user_id=user_id, phone=phone, password="x", role=role))
    session.flush()
    session.add_all(
        [
            Institute(user_id=INS, name="Synthetic A"),
            School(user_id=SCH, name="Synthetic S"),
            OwnerConsultant(user_id=OCON, first_name="O", last_name="C"),
            Consultant(user_id=CON, first_name="C", last_name="N", owner_user_id=INS),
            Institute(user_id=OTHER_INS, name="Synthetic B"),
        ]
    )
    students = {
        STU_INS: (INS, CON),
        STU_INS + 1: (INS, CON),
        STU_INS + 2: (INS, None),
        STU_SCH: (SCH, None),
        STU_OCON: (OCON, OCON),
        STU_OTHER: (OTHER_INS, None),
    }
    for stu_id in list(students) + list(range(STU_INS + 3, STU_INS + 15)):
        owner, consultant = students.get(stu_id, (INS, CON))
        session.add(User(user_id=stu_id, phone=f"0912{stu_id:07d}", password="x", role="stu"))
        session.flush()
        session.add(
            Student(
                user_id=stu_id,
                first_name="S",
                last_name=str(stu_id),
                owner_user_id=owner,
                consultant_user_id=consultant,
            )
        )
    # NAMA-04 readiness marker: these databases count as converted and verified.
    session.add(
        NamaConversionRun(
            run_key="0" * 64,
            source_database="AGB2B",
            target_database="AGB2B_COPY",
            source_fingerprint="0" * 64,
            state="verified",
            summary_json="{}",
        )
    )
    session.commit()
    session.close()
    return engine


def q(engine, statement):
    with engine.connect() as connection:
        return connection.execute(statement).all()


def actor(role, user_id):
    return {"user_id": user_id, "role": role}


def charge(count, key="charge-key-0001", phone="09110000001", admin=7):
    return service.admin_charge({"phone": phone, "count": count, "request_key": key}, {"id": admin})


def allocate(stu, who=(INS, "ins"), key=None, **extra):
    return service.allocate(
        {"stu_id": stu, "request_key": key or f"alloc-{who[0]}-{stu}", **extra}, actor(who[1], who[0])
    )


def data(response):
    assert "error" not in response, response
    return response["response"]["data"]


def balance(engine, owner=INS):
    row = q(
        engine,
        select(CapacityPackage.allowed, CapacityPackage.used, CapacityPackage.total_allowed).where(
            CapacityPackage.user_id == owner, CapacityPackage.package_name == "NAMA"
        ),
    )
    return tuple(row[0]) if row else None


# ----------------------------------------------------------------------------- registration


@pytest.mark.parametrize("role", ["ins", "sch", "ocon"])
def test_signup_grants_exactly_one_nama_and_no_package_balances(db, monkeypatch, role):
    import services.auth.auth_service as auth_service

    monkeypatch.setattr(auth_service, "OtpGateway", lambda _redis: type("G", (), {"issue": lambda *a: True})())
    monkeypatch.setattr(auth_service, "encrypt_password", lambda password: "synthetic-hash")
    token, _, message = auth_service.sign_up(
        None,
        {
            "phone": "09131234567",
            "password": "Abcdef1!x",
            "re_password": "Abcdef1!x",
            "role": role,
            "name": "New",
            "first_name": "N",
            "last_name": "W",
        },
    )
    assert token, message
    (user_id,) = q(db, select(User.user_id).where(User.phone == "09131234567"))[0]
    rows = q(
        db, select(CapacityPackage.package_name, CapacityPackage.allowed).where(CapacityPackage.user_id == user_id)
    )
    assert rows == [("NAMA", 1)]
    logs = q(db, select(CapacityLog.package_name, CapacityLog.change).where(CapacityLog.user_id == user_id))
    assert logs == [("NAMA", 1)]
    with create_session() as session:
        assert nama.grant_registration(session, user_id) is False  # repeated processing grants nothing
        session.commit()
    assert balance(db, user_id) == (1, 0, 1)


def test_signup_keeps_legacy_package_grant_while_nama_is_off(db, monkeypatch):
    import services.auth.auth_service as auth_service

    monkeypatch.setattr(config, "NAMA_ENABLED", False)
    monkeypatch.setattr(auth_service, "OtpGateway", lambda _redis: type("G", (), {"issue": lambda *a: True})())
    monkeypatch.setattr(auth_service, "encrypt_password", lambda password: "synthetic-hash")
    auth_service.sign_up(
        None,
        {"phone": "09131234568", "password": "Abcdef1!x", "re_password": "Abcdef1!x", "role": "ins", "name": "Old"},
    )
    (user_id,) = q(db, select(User.user_id).where(User.phone == "09131234568"))[0]
    names = {row[0] for row in q(db, select(CapacityPackage.package_name).where(CapacityPackage.user_id == user_id))}
    assert "NAMA" not in names and {"AG", "SCL"} <= names


@pytest.mark.parametrize("user_id", [CON, STU_INS])
def test_con_and_stu_never_receive_nama(db, user_id):
    with create_session() as session:
        assert nama.grant_registration(session, user_id) is False
        session.commit()
    assert balance(db, user_id) is None


def test_registering_a_student_consumes_nothing(db, monkeypatch):
    data(charge(3))
    from helper.db.sqlalchemy.queries.accounts import create_student_account

    with create_session() as session:
        create_student_account(
            session=session,
            phone="09141234567",
            encrypted_password="x",
            request_data={
                "con_id": CON,
                "first_name": "A",
                "last_name": "B",
                "sex": 1,
                "city": "X",
                "birth_date": "1390",
                "education_level": "first",
            },
            user_info=actor("ins", INS),
        )
        session.commit()
    assert balance(db) == (3, 0, 3)


# ----------------------------------------------------------------------------- policy


def test_default_policy_allows_everything_including_future_packages(db):
    with create_session() as session:
        policy = nama.get_policy(session, INS)
    assert policy["ag"] and policy["scl"] and policy["psy_default"] and policy["psy"] == {}
    assert nama.effective_scope(policy) == {"AG": 1, "SCL": 1, **{name: 4 for name in PSY}}


def test_full_allocation_grants_ag_scl_and_four_attempts_per_psy_with_flags_off(db):
    data(charge(2))
    result = data(allocate(STU_INS))
    assert result["packages"] == {"AG": 1, "SCL": 1, **{name: 4 for name in PSY}}
    assert balance(db) == (1, 1, 2)
    flags = q(
        db,
        select(StudentPackageAccess.permission, StudentPackageAccess.limit).where(
            StudentPackageAccess.stu_user_id == STU_INS
        ),
    )
    assert len(flags) == 2 + len(PSY) and set(flags) == {(0, 0)}
    (snapshot,) = q(
        db, select(NamaAssignment.snapshot_json, NamaAssignment.source).where(NamaAssignment.stu_user_id == STU_INS)
    )
    assert json.loads(snapshot[0])["future_psy_attempts"] == 4 and snapshot[1] == "ordinary"


def test_individual_restrictions_shape_the_snapshot(db):
    data(charge(1))
    data(service.admin_set_policy({"phone": "09110000001", "ag": 0, "psy": {PSY[0]: 0}}, {"id": 7}))
    result = data(allocate(STU_INS))
    assert "AG" not in result["packages"] and PSY[0] not in result["packages"]
    assert result["packages"]["SCL"] == 1 and result["packages"][PSY[1]] == 4


def test_policy_update_validates_registry_and_values_and_audits_old_and_new(db):
    bad = service.admin_set_policy({"phone": "09110000001", "psy": {"PSY_NOT_REAL": 0}}, {"id": 7})
    assert bad["error_code"] == "invalid"
    bad = service.admin_set_policy({"phone": "09110000001", "scl": 5}, {"id": 7})
    assert bad["error_code"] == "invalid"
    changed = data(service.admin_set_policy({"phone": "09110000001", "scl": 0}, {"id": 7}))
    assert changed["old"]["scl"] is True and changed["new"]["scl"] is False
    (audit,) = q(db, select(NamaRequest.result_json).where(NamaRequest.action == "policy_update"))
    assert json.loads(audit[0])["new"]["scl"] is False
    assert balance(db) is None  # a policy change never creates or moves inventory


def test_policy_that_permits_nothing_rejects_without_consuming(db):
    data(charge(1))
    data(service.admin_set_policy({"phone": "09110000001", "ag": 0, "scl": 0, "psy_default": 0}, {"id": 7}))
    assert allocate(STU_INS)["error_code"] == "nothing_permitted"
    assert balance(db) == (1, 0, 1)


def test_owner_seven_then_five_scl_example(db):
    data(charge(12))
    first = [STU_INS + 3 + i for i in range(7)]
    later = [STU_INS + 10 + i for i in range(5)]
    for stu in first:
        data(allocate(stu))
    data(service.admin_set_policy({"phone": "09110000001", "scl": 0}, {"id": 7}))
    for stu in later:
        data(allocate(stu))
    data(service.admin_set_policy({"phone": "09110000001", "scl": 1}, {"id": 7}))

    def has_scl(stu):
        return bool(
            q(
                db,
                select(NamaEntitlement.id).where(
                    NamaEntitlement.stu_user_id == stu, NamaEntitlement.package_name == "SCL"
                ),
            )
        )

    assert all(has_scl(stu) for stu in first)
    assert not any(has_scl(stu) for stu in later)
    blocked = service.set_permissions(
        {"stu_id": later[0], "updates": [{"package": "SCL", "start": 1}]}, actor("ins", INS)
    )
    assert blocked["error_code"] == "not_entitled"
    assert balance(db) == (0, 12, 12)


# ----------------------------------------------------------------------------- allocation rules


def test_allocation_requires_a_valid_request_key(db):
    data(charge(1))
    assert service.allocate({"stu_id": STU_INS}, actor("ins", INS))["error_code"] == "key_required"
    assert service.allocate({"stu_id": STU_INS, "request_key": "x"}, actor("ins", INS))["error_code"] == "invalid"


def test_replayed_allocation_returns_first_result_and_consumes_once(db):
    data(charge(2))
    first = data(allocate(STU_INS, key="same-key-1234"))
    again = data(allocate(STU_INS, key="same-key-1234"))
    assert again["assignment_id"] == first["assignment_id"] and again["replayed"] is True
    assert balance(db) == (1, 1, 2)


def test_conflicting_key_reuse_is_rejected(db):
    data(charge(2))
    data(allocate(STU_INS, key="same-key-1234"))
    assert allocate(STU_INS + 1, key="same-key-1234")["error_code"] == "key_conflict"
    assert balance(db) == (1, 1, 2)


def test_insufficient_inventory_and_duplicate_student(db):
    assert allocate(STU_INS)["error_code"] == "insufficient"
    data(charge(2))
    data(allocate(STU_INS))
    assert allocate(STU_INS, key="another-key-99")["error_code"] == "already_assigned"
    assert balance(db) == (1, 1, 2)


@pytest.mark.parametrize(
    "who, stu",
    [((INS, "ins"), STU_OTHER), ((INS, "ins"), STU_SCH), ((SCH, "sch"), STU_INS), ((OCON, "ocon"), STU_INS)],
)
def test_cross_tenant_allocation_is_rejected(db, who, stu):
    for phone in ("09110000001", "09110000002", "09110000003"):
        data(charge(1, key=f"charge-{phone}", phone=phone))
    assert allocate(stu, who=who)["error_code"] == "student_not_found"


@pytest.mark.parametrize("who", [(CON, "con"), (STU_INS, "stu")])
def test_con_and_stu_cannot_allocate(db, who):
    data(charge(1))
    assert allocate(STU_INS, who=who)["error_code"] == "forbidden"


def test_sch_and_ocon_allocate_their_own_students(db):
    data(charge(1, key="charge-sch-0001", phone="09110000002"))
    data(charge(1, key="charge-ocon-001", phone="09110000003"))
    data(allocate(STU_SCH, who=(SCH, "sch")))
    data(allocate(STU_OCON, who=(OCON, "ocon")))
    assert balance(db, SCH) == (0, 1, 1) and balance(db, OCON) == (0, 1, 1)


def test_student_with_unreconciled_legacy_access_is_not_allocated(db):
    data(charge(1))
    with create_session() as session:
        session.add(
            QuizAttempt(
                user_id=STU_INS,
                quiz_kind="AG",
                quiz_id=1,
                definition_version="v",
                scoring_version="v",
                state=2,
                owner_user_id=INS,
                consultant_user_id=CON,
            )
        )
        session.commit()
    assert allocate(STU_INS)["error_code"] == "legacy_unreconciled"
    assert balance(db) == (1, 0, 1)


def test_failure_mid_allocation_rolls_back_everything(db, monkeypatch):
    data(charge(1))

    def boom(*_args, **_kwargs):
        raise RuntimeError("injected")

    monkeypatch.setattr(nama, "_set_flags", boom)
    with pytest.raises(RuntimeError):
        allocate(STU_INS)
    assert balance(db) == (1, 0, 1)
    assert q(db, select(func.count()).select_from(NamaAssignment))[0][0] == 0
    assert q(db, select(func.count()).select_from(NamaEntitlement))[0][0] == 0
    assert q(db, select(func.count()).select_from(NamaRequest).where(NamaRequest.action == "allocate"))[0][0] == 0
    monkeypatch.undo()
    monkeypatch.setattr("helper.db.sqlalchemy.engine.get_engine", lambda: db)
    monkeypatch.setattr("helper.db.sqlalchemy.session.get_engine", lambda: db)
    monkeypatch.setattr(config, "NAMA_ENABLED", True)
    data(allocate(STU_INS))  # the same key works after a failed attempt


def test_actions_are_closed_until_cutover(db, monkeypatch):
    monkeypatch.setattr(config, "NAMA_ENABLED", False)
    assert charge(1)["error_code"] == "disabled"
    assert allocate(STU_INS)["error_code"] == "disabled"


# ----------------------------------------------------------------------------- permissions


def test_start_and_report_are_independent_and_toggles_consume_nothing(db):
    data(charge(1))
    data(allocate(STU_INS))
    for start, report in [(1, 0), (0, 1), (1, 1), (0, 0), (1, 1)]:
        data(
            service.set_permissions(
                {"stu_id": STU_INS, "updates": [{"package": "AG", "start": start, "report": report}]}, actor("ins", INS)
            )
        )
        flags = q(
            db,
            select(StudentPackageAccess.permission, StudentPackageAccess.limit).where(
                StudentPackageAccess.stu_user_id == STU_INS, StudentPackageAccess.package_name == "AG"
            ),
        )
        assert flags == [(start, report)]
    data(service.set_permissions({"stu_id": STU_INS, "updates": [{"package": "AG", "report": 0}]}, actor("ins", INS)))
    assert q(
        db,
        select(StudentPackageAccess.permission).where(
            StudentPackageAccess.stu_user_id == STU_INS, StudentPackageAccess.package_name == "AG"
        ),
    ) == [(1,)]
    assert balance(db) == (0, 1, 1)
    assert len(q(db, select(CapacityLog.id).where(CapacityLog.user_id == INS))) == 2  # charge + allocation only


def test_con_manages_assigned_students_only(db):
    data(charge(2))
    data(allocate(STU_INS))
    data(allocate(STU_INS + 2))  # owned by INS but not assigned to CON
    ok = service.set_permissions({"stu_id": STU_INS, "updates": [{"package": "SCL", "start": 1}]}, actor("con", CON))
    data(ok)
    denied = service.set_permissions(
        {"stu_id": STU_INS + 2, "updates": [{"package": "SCL", "start": 1}]}, actor("con", CON)
    )
    assert denied["error_code"] == "student_not_found"
    assert data(service.get_student({"stu_id": STU_INS}, actor("con", CON)))["assignment"]["source"] == "ordinary"


@pytest.mark.parametrize("who", [(STU_INS, "stu"), (OTHER_INS, "ins"), (SCH, "sch")])
def test_students_and_other_tenants_cannot_change_permissions(db, who):
    data(charge(1))
    data(allocate(STU_INS))
    response = service.set_permissions(
        {"stu_id": STU_INS, "updates": [{"package": "AG", "start": 1}]}, actor(who[1], who[0])
    )
    assert response["error_code"] in {"forbidden", "student_not_found"}


def test_legacy_access_endpoint_uses_nama_rules_and_allows_con(db):
    import services.management_gateway as gateway

    data(charge(1))
    data(allocate(STU_INS))
    response = gateway.change_student_access(
        {"stu_id": STU_INS, "kind": "AG", "permission": 1, "limit": 1}, actor("con", CON)
    )
    data(response)
    batch = gateway.change_student_access_batch(
        {"updates": [{"stu_id": STU_INS, "kind": "PSY_NOT_REAL", "permission": 1, "limit": 0}]}, actor("ins", INS)
    )
    assert batch["error_code"] == "not_entitled"
    assert balance(db) == (0, 1, 1)


def test_student_reads_own_quota_and_exhausted_quota_blocks_new_attempt(db):
    data(charge(1))
    data(allocate(STU_INS))
    data(service.set_permissions({"stu_id": STU_INS, "updates": [{"package": PSY[0], "start": 1}]}, actor("ins", INS)))
    with create_session() as session:
        assert [nama.reserve_attempt(session, STU_INS, PSY[0]) for _ in range(4)] == [1, 2, 3, 4]
        with pytest.raises(nama.NamaError) as exhausted:
            nama.reserve_attempt(session, STU_INS, PSY[0])
        assert exhausted.value.code == "quota_exhausted"
        with pytest.raises(nama.NamaError) as missing:
            nama.reserve_attempt(session, STU_INS, "PSY_NOT_REAL")
        assert missing.value.code == "not_entitled"
        session.commit()
    view = data(service.student_get_entitlements({}, actor("stu", STU_INS)))
    item = next(p for p in view["packages"] if p["package"] == PSY[0])
    assert item == {**item, "attempts_used": 4, "attempts_remaining": 0, "start": 1, "can_start": 0}
    assert service.student_get_entitlements({}, actor("ins", INS))["error_code"] == "forbidden"


def test_reports_stay_available_to_managers_when_start_is_off(db):
    from helper.db.sqlalchemy.queries.report_downloads import get_report_download_status

    data(charge(1))
    data(allocate(STU_INS))
    with create_session() as session:
        status = get_report_download_status(session, f"0912{STU_INS:07d}", "AG", 1, require_report_permission=False)
    assert status["status"] == "quiz_incomplete"  # past the access gate although start is off
    with create_session() as session:
        status = get_report_download_status(session, f"0912{STU_INS:07d}", "AG", 1, require_report_permission=True)
    assert status["status"] == "access_denied"  # the student still needs report-view


# ----------------------------------------------------------------------------- legacy representation


def test_legacy_conversion_rule_is_max_of_remaining_ag_and_scl():
    assert nama.legacy_nama_units(3, 5) == 5
    assert nama.legacy_nama_units(10, 5) == 10
    assert nama.legacy_nama_units(20, 0) == 20
    assert nama.legacy_nama_units(0, 0) == 0


def _packages_of(engine, stu):
    return {row[0] for row in q(engine, select(NamaEntitlement.package_name).where(NamaEntitlement.stu_user_id == stu))}


def test_owner_example_one_balance_policy_applies_to_every_later_allocation(db):
    """Buy 10, allocate 7, buy 10 (13 left), prohibit AG, allocate one more (12 left)."""
    data(charge(10, key="buy-first-ten"))
    first_seven = list(range(STU_INS + 3, STU_INS + 10))
    for stu in first_seven:
        data(allocate(stu))
    view = data(service.get_balance({}, actor("ins", INS)))
    assert (view["granted"], view["allocated"], view["remaining"]) == (10, 7, 3)
    data(charge(10, key="buy-second-ten"))
    view = data(service.get_balance({}, actor("ins", INS)))
    assert (view["granted"], view["allocated"], view["remaining"]) == (20, 7, 13)
    assert set(view) == {"granted", "allocated", "remaining", "policy"}  # no restricted pools

    data(service.admin_set_policy({"phone": "09110000001", "ag": 0}, {"id": 7}))
    assert data(service.get_balance({}, actor("ins", INS)))["remaining"] == 13  # policy never touches inventory
    data(allocate(STU_INS + 10))
    view = data(service.get_balance({}, actor("ins", INS)))
    assert (view["allocated"], view["remaining"]) == (8, 12)
    assert "AG" not in _packages_of(db, STU_INS + 10) and "SCL" in _packages_of(db, STU_INS + 10)
    for stu in first_seven:  # earlier students keep what they were given, including AG
        assert {"AG", "SCL"} <= _packages_of(db, stu)

    data(service.admin_set_policy({"phone": "09110000001", "ag": 1}, {"id": 7}))
    data(allocate(STU_INS + 11))
    assert "AG" in _packages_of(db, STU_INS + 11)
    assert "AG" not in _packages_of(db, STU_INS + 10)  # still as issued


def test_charging_works_whatever_the_policy(db):
    data(
        service.admin_set_policy(
            {"phone": "09110000001", "ag": 0, "scl": 0, "psy_default": 0, "psy": {name: 0 for name in PSY}}, {"id": 7}
        )
    )
    data(charge(4, key="charge-under-empty-policy"))
    assert data(service.get_balance({}, actor("ins", INS)))["remaining"] == 4
    assert allocate(STU_INS)["error_code"] == "nothing_permitted"
    assert data(service.get_balance({}, actor("ins", INS)))["remaining"] == 4  # nothing consumed


def test_allocation_takes_no_lot_or_credit_parameter(db):
    import inspect

    data(charge(1))
    assert list(inspect.signature(nama.allocate).parameters) == ["session", "request", "actor", "stu_user_id"]
    result = data(allocate(STU_INS, legacy_credit_id=99))  # an old client field is simply ignored
    assert result["source"] == "ordinary"


def test_legacy_migrated_assignment_keeps_used_attempts_and_writes_no_ledger(db):
    with create_session() as session:
        nama.create_legacy_migrated_assignment(session, STU_INS, INS, {"AG": 1, "SCL": 0}, evidence="synthetic")
        session.commit()
    rows = q(db, select(NamaEntitlement.package_name, NamaEntitlement.attempts_allowed, NamaEntitlement.attempts_used))
    assert sorted(rows) == [("AG", 1, 1), ("SCL", 1, 0)]
    assert q(db, select(NamaAssignment.source)) == [("legacy_migrated",)]
    assert q(db, select(func.count()).select_from(CapacityLog))[0][0] == 0
    with create_session() as session, pytest.raises(nama.NamaError):
        nama.create_legacy_migrated_assignment(session, STU_INS + 1, INS, {"PSY_ANX": 0}, evidence="x")


# ----------------------------------------------------------------------------- future packages


def test_future_package_sync_is_idempotent_and_respects_snapshots(db, monkeypatch):
    data(charge(2))
    data(allocate(STU_INS))
    data(service.admin_set_policy({"phone": "09110000001", "psy_default": 0}, {"id": 7}))
    data(allocate(STU_INS + 1))  # captured "no future packages"
    with create_session() as session:
        nama.create_legacy_migrated_assignment(session, STU_INS + 2, INS, {"AG": 1}, evidence="synthetic")
        session.commit()
    data(service.set_permissions({"stu_id": STU_INS, "updates": [{"package": PSY[0], "start": 1}]}, actor("ins", INS)))

    monkeypatch.setattr(nama, "PSY_PACKAGE_NAMES", (*PSY, "PSY_FUTURE_TEST"))
    with create_session() as session:
        planned = nama.sync_future_packages(session, apply=False)
        assert [item["stu_id"] for item in planned["granted"]] == [STU_INS]
        applied = nama.sync_future_packages(session, apply=True)
        session.commit()
    assert [item["package"] for item in applied["granted"]] == ["PSY_FUTURE_TEST"]
    with create_session() as session:
        assert nama.sync_future_packages(session, apply=True)["granted"] == []
        session.commit()
    row = q(
        db,
        select(NamaEntitlement.attempts_allowed, NamaEntitlement.origin).where(
            NamaEntitlement.package_name == "PSY_FUTURE_TEST"
        ),
    )
    assert row == [(4, "future_sync")]
    flags = q(
        db,
        select(StudentPackageAccess.permission, StudentPackageAccess.limit).where(
            StudentPackageAccess.package_name == "PSY_FUTURE_TEST"
        ),
    )
    assert flags == [(0, 0)]
    assert q(
        db,
        select(StudentPackageAccess.permission).where(
            StudentPackageAccess.stu_user_id == STU_INS, StudentPackageAccess.package_name == PSY[0]
        ),
    ) == [(1,)]


# ----------------------------------------------------------------------------- audit and concurrency


def test_admin_charge_replay_validation_and_ledger_conservation(db):
    data(charge(5, key="charge-key-A001"))
    replay = data(charge(5, key="charge-key-A001"))
    assert replay["replayed"] is True
    assert charge(6, key="charge-key-A001")["error_code"] == "key_conflict"
    assert charge(0, key="charge-key-A002")["error_code"] == "invalid"
    assert charge("2x", key="charge-key-A003")["error_code"] == "invalid"
    assert charge(1, key="charge-key-A004", phone="09110000004")["error_code"] == "account_not_found"
    assert service.admin_charge({"phone": "09110000001", "count": 1}, {"id": 7})["error_code"] == "key_required"
    data(allocate(STU_INS))
    data(allocate(STU_INS + 1))
    with create_session() as session:
        totals = nama.ledger_totals(session, INS)
    allowed, used, total = balance(db)
    assert (
        totals
        == {"allowed": allowed, "used": used, "total_allowed": total}
        == {"allowed": 3, "used": 2, "total_allowed": 5}
    )
    assert allowed + used == total
    history = data(service.get_history({}, actor("ins", INS)))["entries"]
    assert [entry["action"] for entry in history] == ["allocate", "allocate", "admin_charge"]
    assert {entry["stu_id"] for entry in history[:2]} == {STU_INS, STU_INS + 1}
    assert (
        data(service.admin_get_history({"phone": "09110000001", "limit": 1}, {"id": 7}))["entries"][0]["change"] == -1
    )
    assert service.get_balance({}, actor("con", CON))["error_code"] == "forbidden"


def _race(calls):
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def run(index, call):
        barrier.wait()
        results[index] = call()

    threads = [threading.Thread(target=run, args=(index, call)) for index, call in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def test_concurrent_allocation_of_the_last_unit(db):
    data(charge(1))
    results = _race([lambda stu=stu: allocate(stu) for stu in (STU_INS, STU_INS + 1, STU_INS + 3)])
    assert sum("error" not in result for result in results) == 1
    assert balance(db) == (0, 1, 1)
    assert q(db, select(func.count()).select_from(NamaAssignment))[0][0] == 1


def test_concurrent_allocation_to_the_same_student(db):
    data(charge(3))
    results = _race([lambda index=index: allocate(STU_INS, key=f"race-key-{index:04d}") for index in range(3)])
    assert sum("error" not in result for result in results) == 1
    assert {result.get("error_code") for result in results if "error" in result} <= {"already_assigned", "busy"}
    assert balance(db) == (2, 1, 3)
    assert q(db, select(func.count()).select_from(NamaEntitlement))[0][0] == 2 + len(PSY)


def test_concurrent_policy_update_and_allocation_stay_consistent(db):
    data(charge(4))
    calls = [lambda: allocate(STU_INS), lambda: service.admin_set_policy({"phone": "09110000001", "scl": 0}, {"id": 7})]
    _race(calls)
    (snapshot,) = q(db, select(NamaAssignment.snapshot_json))[0]
    snapshot = json.loads(snapshot)
    has_scl = bool(q(db, select(NamaEntitlement.id).where(NamaEntitlement.package_name == "SCL")))
    assert has_scl == bool(snapshot["packages"]["SCL"]) == snapshot["policy"]["scl"]


def test_capacity_parent_is_reused(db):
    with create_session() as session:
        session.add(Capacity(user_id=INS))
        session.commit()
    data(charge(1))
    assert q(db, select(func.count()).select_from(Capacity).where(Capacity.user_id == INS))[0][0] == 1


def test_nama_schema_is_staged_outside_the_regular_migration_list(monkeypatch):
    from helper.db import live_migration, nama_migration

    names = {migration.name for migration in nama_migration.NAMA_MIGRATIONS}
    assert not names & {migration.name for migration in live_migration.MIGRATIONS}
    ddl = " ".join(nama_migration.TABLES.values())
    for constraint in (
        "uq_nama_assignment_student",
        "uq_nama_request_actor_key",
        "uq_nama_entitlement_student_package",
        "ck_nama_entitlement_attempts",
    ):
        assert constraint in ddl
    assert "ALTER TABLE" not in ddl
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B")
    with pytest.raises(RuntimeError, match="authorised copy"):
        nama_migration.run(dry_run=True)


def test_sync_script_adds_a_registered_package_once_per_eligible_student(db, monkeypatch, capsys):
    """What the operator runs after deploying PSY_PARENTS: list, apply, apply again."""
    from scripts import nama_sync_packages

    data(charge(3))
    monkeypatch.setattr(nama, "PSY_PACKAGE_NAMES", tuple(name for name in PSY if name != "PSY_PARENTS"))
    data(allocate(STU_INS))
    data(allocate(STU_INS + 1))
    monkeypatch.undo()
    monkeypatch.setattr("helper.db.sqlalchemy.engine.get_engine", lambda: db)
    monkeypatch.setattr("helper.db.sqlalchemy.session.get_engine", lambda: db)
    monkeypatch.setattr(config, "NAMA_ENABLED", True)
    data(allocate(STU_INS + 2))  # allocated after the deployment: nothing left to add

    count = select(func.count()).select_from(NamaEntitlement)
    before = q(db, count)[0][0]
    ledger = q(db, select(func.count()).select_from(CapacityLog))
    assert nama_sync_packages.run(apply=False, batch=1) == {"checked": 3, "granted": 2}
    assert q(db, count)[0][0] == before
    assert nama_sync_packages.run(apply=True, batch=1) == {"checked": 3, "granted": 2}
    assert nama_sync_packages.run(apply=True, batch=1) == {"checked": 3, "granted": 0}
    assert q(db, count)[0][0] == before + 2
    assert q(db, select(func.count()).select_from(CapacityLog)) == ledger  # no unit is charged
    added = q(
        db,
        select(NamaEntitlement.stu_user_id, NamaEntitlement.attempts_allowed, NamaEntitlement.origin).where(
            NamaEntitlement.package_name == "PSY_PARENTS"
        ),
    )
    assert sorted(added) == [
        (STU_INS, 4, "future_sync"),
        (STU_INS + 1, 4, "future_sync"),
        (STU_INS + 2, 4, "allocation"),
    ]
