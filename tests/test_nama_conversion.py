"""NAMA-04 legacy conversion on synthetic databases.

The source is a SQLite file shaped like legacy AGB2B (users, stu with ins_id/con_id/access,
capacity_package, quiz_answer); the destination is a SQLite copy with the application
schema plus test-environment noise (test purchases, PSY grants and flags). SQLite proves
the rules, conservation and repeat-run safety, not SQL Server locking or the physical
migration.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

import config
from helper import nama, nama_attempts
from helper.db import nama_conversion as conv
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
    NamaPackageAttempt,
    NamaRequest,
    OwnerConsultant,
    PaymentAttempt,
    PaymentVerification,
    PurchaseOrder,
    QuizAttempt,
    School,
    Student,
    StudentPackageAccess,
    User,
)

AG_QUIZZES = nama_attempts.package_quiz_ids("AG")
SCL_QUIZZES = nama_attempts.package_quiz_ids("SCL")
ACCOUNTS = {1: "ins", 2: "sch", 3: "ocon", 4: "ins", 5: "ins", 6: "con", 7: "ins"}
# account -> (remaining AG, remaining SCL, used AG)
BALANCES = {1: (3, 5, 2), 2: (4, 4, 0), 3: (7, 0, 1), 4: (0, 2, 0), 5: (0, 0, 9), 7: (2, 0, 0)}
# student -> owner, consultant, access, quiz rows {kind: {quiz_id: state}}
STUDENTS = {
    100: (1, 6, {"AG": {"permission": 1, "limit": 1}}, {"AG": {q: 2 for q in AG_QUIZZES}}),
    101: (1, 6, {"SCL": {"permission": 1, "limit": 0}}, {"SCL": {SCL_QUIZZES[0]: 1}}),
    102: (
        2,
        None,
        {"AG": {"permission": 1, "limit": 0}, "SCL": {"permission": 0, "limit": 1}},
        {"SCL": {q: 2 for q in SCL_QUIZZES}},
    ),
    103: (1, None, {}, {}),
    104: (1, None, {"AG": {"permission": 0, "limit": 1}}, {}),
    105: (3, 3, {"AG": {"permission": 0, "limit": 1}}, {"AG": {q: 2 for q in AG_QUIZZES}}),
}


def build_source(path, *, students=STUDENTS, balances=BALANCES, extra_sql=()):
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE users (user_id INTEGER PRIMARY KEY, role TEXT, phone TEXT);
        CREATE TABLE stu (user_id INTEGER PRIMARY KEY, ins_id INTEGER, con_id INTEGER, access TEXT);
        CREATE TABLE capacity_package (capacity_package_id INTEGER PRIMARY KEY, user_id INTEGER, package_name TEXT, allowed INTEGER, used INTEGER);
        CREATE TABLE quiz_answer (user_id INTEGER, quiz_kind TEXT, quiz_id INTEGER, state INTEGER, answers TEXT);
        """
    )
    for uid, role in ACCOUNTS.items():
        db.execute("INSERT INTO users VALUES (?, ?, ?)", (uid, role, f"0911{uid:07d}"))
    for uid, (ag, scl, used) in balances.items():
        db.execute(
            "INSERT INTO capacity_package (user_id, package_name, allowed, used) VALUES (?, 'AG', ?, ?)",
            (uid, ag, used),
        )
        db.execute(
            "INSERT INTO capacity_package (user_id, package_name, allowed, used) VALUES (?, 'SCL', ?, 0)", (uid, scl)
        )
    for uid, (owner, consultant, access, quiz) in students.items():
        db.execute("INSERT INTO users VALUES (?, 'stu', ?)", (uid, f"0912{uid:07d}"))
        db.execute("INSERT INTO stu VALUES (?, ?, ?, ?)", (uid, owner, consultant, json.dumps(access)))
        for kind, states in quiz.items():
            for quiz_id, state in states.items():
                db.execute(
                    "INSERT INTO quiz_answer VALUES (?, ?, ?, ?, '{\"1\": 1}')",
                    (uid, None if kind == "AG" else kind, quiz_id, state),
                )
    for sql in extra_sql:
        db.execute(sql)
    db.commit()
    return db


def build_destination(path):
    engine = create_engine(f"sqlite:///{path}", future=True)
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        for uid, role in ACCOUNTS.items():
            session.add(User(user_id=uid, phone=f"0911{uid:07d}", password="x", role=role))
        session.flush()
        session.add_all(
            [
                Institute(user_id=1, name="A"),
                School(user_id=2, name="S"),
                OwnerConsultant(user_id=3, first_name="O", last_name="C"),
                Institute(user_id=4, name="B"),
                Institute(user_id=5, name="C"),
                Consultant(user_id=6, first_name="C", last_name="N", owner_user_id=1),
                Institute(user_id=7, name="D"),
            ]
        )
        for uid, (ag, scl, used) in BALANCES.items():
            parent = Capacity(user_id=uid)
            session.add(parent)
            session.flush()
            noise = 10 if uid == 1 else 0  # a test purchase credited AG on the copy
            for name, allowed, spent in (("AG", ag + noise, used), ("SCL", scl, 0), ("PSY_ANX", 1, 0)):
                session.add(
                    CapacityPackage(
                        capacity_id=parent.capacity_id,
                        user_id=uid,
                        package_name=name,
                        allowed=allowed,
                        used=spent,
                        total_allowed=allowed + spent,
                    )
                )
        for uid, (owner, consultant, access, quiz) in STUDENTS.items():
            session.add(User(user_id=uid, phone=f"0912{uid:07d}", password="x", role="stu"))
            session.flush()
            session.add(
                Student(
                    user_id=uid,
                    first_name="S",
                    last_name=str(uid),
                    owner_user_id=owner,
                    consultant_user_id=consultant,
                    access=json.dumps(access),
                    education_level="first",
                )
            )
            for name, info in access.items():
                session.add(
                    StudentPackageAccess(
                        stu_user_id=uid,
                        owner_user_id=owner,
                        consultant_user_id=consultant,
                        package_name=name,
                        permission=info["permission"],
                        limit=info["limit"],
                    )
                )
            for kind, states in quiz.items():
                for quiz_id, state in states.items():
                    session.add(
                        QuizAttempt(
                            user_id=uid,
                            quiz_kind=kind,
                            quiz_id=quiz_id,
                            definition_version="v",
                            scoring_version="v",
                            state=state,
                        )
                    )
        # Test-environment noise on the copy.
        session.add(
            StudentPackageAccess(stu_user_id=100, owner_user_id=1, package_name="PSY_ANX", permission=1, limit=1)
        )
        session.add(StudentPackageAccess(stu_user_id=103, owner_user_id=1, package_name="AG", permission=1, limit=0))
        session.add(
            PurchaseOrder(
                order_id="test-order-pending",
                purchaser_user_id=1,
                purchaser_role="ins",
                purchaser_profile_id=1,
                idempotency_key="k1",
                request_fingerprint="f",
                currency="IRT",
                total_amount_toman=10,
                price_schedule_version="legacy-package-catalog",
                state="pending",
            )
        )
        session.add(
            PurchaseOrder(
                order_id="test-order-paid",
                purchaser_user_id=1,
                purchaser_role="ins",
                purchaser_profile_id=1,
                idempotency_key="k2",
                request_fingerprint="f",
                currency="IRT",
                total_amount_toman=10,
                price_schedule_version="legacy-package-catalog",
                state="paid",
            )
        )
        session.flush()
        session.add(
            PaymentAttempt(
                attempt_id="a1",
                order_id="test-order-pending",
                attempt_number=1,
                idempotency_key="pa1",
                provider="mock",
                state="initialized",
                amount_toman=10,
                currency="IRT",
            )
        )
        session.commit()
    return engine


@pytest.fixture()
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(nama_attempts, "_ready", False)
    source = build_source(tmp_path / "agb2b.db")
    engine = build_destination(tmp_path / "copy.db")
    yield SimpleNamespace(source=source, engine=engine, tmp=tmp_path)
    source.close()


def snapshot(world):
    return conv.read_source(conv.ReadOnlySource(world.source))


def plan_of(world, session):
    return conv.build_plan(snapshot(world), session, source_database="AGB2B", target_database="AGB2B_COPY")


def convert(world):
    with Session(world.engine) as session:
        plan = plan_of(world, session)
        assert not plan.blocking, plan.blocking
        assert conv.apply_plan(session, plan, plan.run_key) == "applied"
        session.commit()
    with Session(world.engine) as session:
        problems = conv.verify(session, snapshot(world))
        session.commit()
    return plan, problems


def count(engine, model):
    with Session(engine) as session:
        return session.execute(select(func.count()).select_from(model)).scalar_one()


# ----------------------------------------------------------------------------- preflight


def test_preflight_reports_exact_totals_without_identifiers(world):
    with Session(world.engine) as session:
        plan = plan_of(world, session)
        session.rollback()
    report = plan.report()
    assert report["ready_to_apply"] is True
    assert report["remaining_ag"] == 3 + 4 + 7 + 2 and report["remaining_scl"] == 5 + 4 + 2
    assert report["nama_units_total"] == 5 + 4 + 7 + 2 + 2  # sum of max(ag, scl)
    assert "restricted_credit_units" not in report
    assert report["students_by_scope"] == {"AG": 2, "AG+SCL": 1, "SCL": 1}
    assert report["student_package_attempts"] == {"completed": 3, "none": 1, "unfinished": 1}
    assert report["issues"] == [{"code": "report_only_without_activation", "blocking": False, "count": 1}]
    assert report["payments"]["orders_to_cancel"] == 1 and report["payments"]["attempts_to_cancel"] == 1
    assert "stu_id" not in json.dumps(report) and "user_id" not in json.dumps(report)
    # Read only: nothing changed on either side.
    assert count(world.engine, NamaRequest) == 0 and count(world.engine, NamaConversionRun) == 0


@pytest.mark.parametrize("ag, scl, expected", [(3, 5, 5), (5, 5, 5), (7, 0, 7), (0, 2, 2), (0, 0, 0)])
def test_conversion_rule_is_max_of_remaining(ag, scl, expected):
    assert nama.legacy_nama_units(ag, scl) == expected


# ----------------------------------------------------------------------------- apply and verify


def test_conversion_conserves_rights_and_preserves_students(world):
    plan, problems = convert(world)
    assert problems == []
    with Session(world.engine) as session:
        # Exactly max(AG, SCL) unused units per account, all in the one NAMA balance.
        balances = {
            row.user_id: (row.total_allowed, row.allowed, row.used)
            for row in session.execute(select(CapacityPackage).where(CapacityPackage.package_name == "NAMA")).scalars()
        }
        assert balances == {1: (5, 5, 0), 2: (4, 4, 0), 3: (7, 7, 0), 4: (2, 2, 0), 7: (2, 2, 0)}
        # One conversion request per account; no signup grant for migrated accounts.
        actions = session.execute(select(NamaRequest.action, func.count()).group_by(NamaRequest.action)).all()
        assert actions == [("legacy_conversion", 5)]
        # Old balances (legacy, test purchase, test PSY grant) are voided with a ledger row each.
        assert (
            session.execute(
                select(func.sum(CapacityPackage.allowed)).where(CapacityPackage.package_name != "NAMA")
            ).scalar_one()
            == 0
        )
        void_total = session.execute(select(func.sum(CapacityLog.change)).where(CapacityLog.change < 0)).scalar_one()
        assert void_total == -sum(allowed for _, allowed in plan.voids)
        used = dict(
            session.execute(
                select(CapacityPackage.user_id, CapacityPackage.used).where(CapacityPackage.package_name == "AG")
            ).all()
        )
        assert used[5] == 9  # historical consumption untouched
        assignments = {
            a.stu_user_id: (a.source, a.owner_user_id) for a in session.execute(select(NamaAssignment)).scalars()
        }
        assert assignments == {
            100: ("legacy_migrated", 1),
            101: ("legacy_migrated", 1),
            102: ("legacy_migrated", 2),
            105: ("legacy_migrated", 3),
        }
        entitlements = {
            (e.stu_user_id, e.package_name): (e.attempts_allowed, e.attempts_used)
            for e in session.execute(select(NamaEntitlement)).scalars()
        }
        assert entitlements == {
            (100, "AG"): (1, 1),
            (101, "SCL"): (1, 1),
            (102, "AG"): (1, 0),
            (102, "SCL"): (1, 1),
            (105, "AG"): (1, 1),
        }
        attempts = {
            (a.stu_user_id, a.package_name): (a.state, a.origin)
            for a in session.execute(select(NamaPackageAttempt)).scalars()
        }
        assert attempts == {
            (100, "AG"): ("completed", "legacy_adopted"),
            (101, "SCL"): ("in_progress", "legacy_adopted"),
            (102, "SCL"): ("completed", "legacy_adopted"),
            (105, "AG"): ("completed", "legacy_adopted"),
        }
        flags = {
            (f.stu_user_id, f.package_name): (f.permission, f.limit)
            for f in session.execute(select(StudentPackageAccess)).scalars()
        }
        assert flags[(105, "AG")] == (0, 1)  # completed, start off, report kept
        assert flags[(103, "AG")] == (0, 0)  # test activation on the copy reverted to the source
        assert flags[(100, "PSY_ANX")] == (0, 0)  # test PSY flag cleared
        orders = dict(session.execute(select(PurchaseOrder.order_id, PurchaseOrder.state)).all())
        assert orders == {
            "test-order-pending": "canceled",
            "test-order-paid": "paid",
        }  # paid kept as audit, credit voided
        assert session.execute(select(PaymentAttempt.state)).scalar_one() == "canceled"
        run = session.execute(select(NamaConversionRun)).scalars().one()
        assert run.state == "verified" and run.run_key == plan.run_key
        balance = nama.balance_view(session, 1)
        assert (balance["granted"], balance["allocated"], balance["remaining"]) == (5, 0, 5)
    assert nama_attempts.readiness(world.engine) is None


def test_migrated_students_keep_their_state_and_get_no_psy(world, monkeypatch):
    convert(world)
    monkeypatch.setattr("helper.db.sqlalchemy.engine.get_engine", lambda: world.engine)
    monkeypatch.setattr("helper.db.sqlalchemy.session.get_engine", lambda: world.engine)
    monkeypatch.setattr(config, "NAMA_ENABLED", True)
    import services.nama_service as service

    student = lambda uid: {"user_id": uid, "role": "stu", "phone": f"0912{uid:07d}"}  # noqa: E731
    assert service.student_start_attempt({"package": "AG"}, student(100))["error_code"] == "quota_exhausted"
    resumed = service.student_start_attempt({"package": "SCL"}, student(101))
    assert resumed["response"]["data"]["resumed"] is True
    assert service.student_start_attempt({"package": "PSY_ANX"}, student(100))["error_code"] == "not_entitled"
    allocation = service.allocate({"stu_id": 103, "request_key": "alloc-103-key"}, {"user_id": 1, "role": "ins"})
    assert "error" not in allocation  # converted units are ordinary NAMA under the current policy
    with Session(world.engine) as session:
        assert nama.balance_view(session, 1)["remaining"] == 4
        # Migrated students hold limited historical assignments, not inventory, and no debit.
        assert (
            session.execute(select(NamaAssignment.source).where(NamaAssignment.stu_user_id == 100)).scalar_one()
            == "legacy_migrated"
        )
    with Session(world.engine) as session:
        assert nama.report_access(session, 105, {"AG": {"permission": 0, "limit": 1}})["AG"]["limit"] == 1


def test_rerun_is_a_no_op(world):
    plan, _ = convert(world)
    before = [
        count(world.engine, model)
        for model in (NamaRequest, NamaAssignment, NamaEntitlement, NamaPackageAttempt, CapacityLog)
    ]
    with Session(world.engine) as session:
        again = plan_of(world, session)
        assert not again.blocking
        assert conv.apply_plan(session, again, plan.run_key) == "already_applied"
        session.commit()
    after = [
        count(world.engine, model)
        for model in (NamaRequest, NamaAssignment, NamaEntitlement, NamaPackageAttempt, CapacityLog)
    ]
    assert after == before


def test_stale_plan_is_rejected(world):
    with Session(world.engine) as session:
        plan = plan_of(world, session)
        session.rollback()
    world.source.execute("UPDATE capacity_package SET allowed = allowed - 1 WHERE user_id = 2 AND package_name = 'AG'")
    world.source.commit()
    with Session(world.engine) as session, pytest.raises(conv.ConversionError, match="changed since preflight"):
        conv.apply_plan(session, plan_of(world, session), plan.run_key)
    assert count(world.engine, NamaRequest) == 0


def test_interrupted_apply_rolls_back_completely(world, monkeypatch):
    calls = {"n": 0}
    real = nama_attempts.adopt_legacy_attempt

    def flaky(session, entitlement):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("connection lost")
        return real(session, entitlement)

    monkeypatch.setattr(nama_attempts, "adopt_legacy_attempt", flaky)
    with Session(world.engine) as session:
        plan = plan_of(world, session)
        with pytest.raises(RuntimeError):
            conv.apply_plan(session, plan, plan.run_key)
        session.rollback()
    for model in (NamaRequest, NamaAssignment, NamaEntitlement, NamaPackageAttempt, NamaConversionRun):
        assert count(world.engine, model) == 0
    with Session(world.engine) as session:
        assert session.execute(select(func.sum(CapacityPackage.allowed))).scalar_one() > 0
    monkeypatch.setattr(nama_attempts, "adopt_legacy_attempt", real)
    assert convert(world)[1] == []  # the rerun after the failure completes normally


def test_reconciled_accounts_map_to_their_keeper(world):
    with world.engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE account_reconciliation_archive (archive_id INTEGER PRIMARY KEY, source_user_id INT, keeper_user_id INT, "
                "source_table TEXT, source_key TEXT, record_type TEXT, payload_json TEXT, preview_sha256 TEXT)"
            )
        )
        connection.execute(
            text("INSERT INTO account_reconciliation_archive VALUES (1, 70, 1, 'users', '70', 'merge', '{}', 'x')")
        )
    world.source.execute("INSERT INTO users VALUES (70, 'ins', '09110000070')")
    world.source.execute("INSERT INTO capacity_package (user_id, package_name, allowed, used) VALUES (70, 'AG', 4, 0)")
    world.source.commit()
    with Session(world.engine) as session:
        plan = plan_of(world, session)
        session.rollback()
    assert plan.rights[1] == {"AG": 7, "SCL": 5}
    assert plan.credits[1] == 7


@pytest.mark.parametrize(
    "sql, code",
    [
        (
            "UPDATE capacity_package SET allowed = -1 WHERE user_id = 2 AND package_name = 'AG'",
            "negative_source_capacity",
        ),
        (
            "INSERT INTO capacity_package (user_id, package_name, allowed, used) VALUES (1, 'PSY_ANX', 3, 0)",
            "unexpected_source_psy_capacity",
        ),
        (
            "INSERT INTO capacity_package (user_id, package_name, allowed, used) VALUES (2, 'AG', 1, 0)",
            "duplicate_source_capacity",
        ),
        (
            "INSERT INTO capacity_package (user_id, package_name, allowed, used) VALUES (6, 'AG', 2, 0)",
            "capacity_on_ineligible_role",
        ),
        (
            "INSERT INTO capacity_package (user_id, package_name, allowed, used) VALUES (99, 'AG', 2, 0)",
            "source_account_missing_in_destination",
        ),
        ("INSERT INTO quiz_answer VALUES (100, 'PSY_ANX', 1, 2, '{}')", "unexpected_source_psy_assessment"),
        ("UPDATE stu SET access = 'not json' WHERE user_id = 103", "invalid_source_access_json"),
        ("UPDATE quiz_answer SET state = 1 WHERE user_id = 102 AND quiz_id = 1", "quiz_state_differs"),
        ("UPDATE stu SET ins_id = 4 WHERE user_id = 100", "student_owner_differs"),
        ("CREATE TABLE purchase_order (order_id TEXT)", None),
    ],
)
def test_ambiguous_or_unexpected_legacy_data_blocks_the_conversion(world, sql, code):
    world.source.execute(sql)
    if code is None:
        world.source.execute("INSERT INTO purchase_order VALUES ('real?')")
        code = "source_has_payments"
    world.source.commit()
    with Session(world.engine) as session:
        plan = plan_of(world, session)
        assert code in {issue["code"] for issue in plan.blocking}
        with pytest.raises(conv.ConversionError, match="blocking"):
            conv.apply_plan(session, plan, plan.run_key)
        session.rollback()


def test_payment_confirmed_but_not_allocated_blocks_the_conversion(world):
    """Canceling such an order would hide money the bank has taken."""
    with Session(world.engine) as session:
        attempt = session.execute(select(PaymentAttempt)).scalars().one()
        session.add(
            PaymentVerification(
                payment_attempt_id=attempt.id,
                order_id=attempt.order_id,
                provider="mock",
                provider_reference="synthetic",
                outcome="succeeded",
                amount_toman=10,
                currency="IRT",
                verified=True,
                verified_at=datetime(2026, 12, 1),
            )
        )
        session.flush()
        assert plan_of(world, session).blocking == [
            {"code": "confirmed_payment_not_allocated", "blocking": True, "orders": 1}
        ]
        session.rollback()


def test_students_new_since_the_copy_block_the_conversion(world):
    world.source.execute("INSERT INTO users VALUES (106, 'stu', '09120000106')")
    world.source.execute('INSERT INTO stu VALUES (106, 1, NULL, \'{"AG": {"permission": 1, "limit": 0}}\')')
    world.source.commit()
    with Session(world.engine) as session:
        codes = {issue["code"] for issue in plan_of(world, session).blocking}
    assert codes == {"student_missing_in_destination"}


def _archive_table(world, *rows):
    with world.engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE account_reconciliation_archive (archive_id INTEGER PRIMARY KEY, source_user_id INT, "
                "keeper_user_id INT, source_table TEXT, source_key TEXT, record_type TEXT, payload_json TEXT, "
                "preview_sha256 TEXT)"
            )
        )
        for row in rows:
            connection.execute(text("INSERT INTO account_reconciliation_archive VALUES " + row))


def test_legacy_wcon_owner_capacity_is_converted_like_ocon(world):
    """Legacy AGB2B calls the owner consultant role wCon; the rebuild normalizes it to ocon."""
    world.source.execute("UPDATE users SET role = 'wCon' WHERE user_id = 3")
    world.source.commit()
    with Session(world.engine) as session:
        plan = plan_of(world, session)
        session.rollback()
    assert not plan.blocking, plan.blocking
    assert plan.credits[3] == 7


def test_consultant_capacity_still_blocks_after_the_role_fix(world):
    world.source.execute("INSERT INTO capacity_package (user_id, package_name, allowed, used) VALUES (6, 'AG', 2, 0)")
    world.source.commit()
    with Session(world.engine) as session:
        codes = {issue["code"] for issue in plan_of(world, session).blocking}
    assert codes == {"capacity_on_ineligible_role"}


def test_reviewed_retirement_capacity_is_archived_not_missing(world):
    payload_ag = json.dumps({"package_name": "AG", "allowed": 1, "used": 0})
    payload_scl = json.dumps({"package_name": "SCL", "allowed": 1, "used": 0})
    _archive_table(
        world,
        f"(1, 90, NULL, 'capacity_package', '1', 'retirement_capacity_package', '{payload_ag}', 'x')",
        f"(2, 90, NULL, 'capacity_package', '2', 'retirement_capacity_package', '{payload_scl}', 'x')",
    )
    world.source.execute("INSERT INTO users VALUES (90, 'sch', '09110000090')")
    for name in ("AG", "SCL"):
        world.source.execute(
            f"INSERT INTO capacity_package (user_id, package_name, allowed, used) VALUES (90, '{name}', 1, 0)"
        )
    world.source.commit()
    with Session(world.engine) as session:
        plan = plan_of(world, session)
        session.rollback()
    assert not plan.blocking, plan.blocking
    assert 90 not in plan.credits
    assert sum(issue["code"] == "retired_account_capacity_archived" for issue in plan.issues) == 2


def test_retirement_evidence_must_match_the_source_balance(world):
    payload = json.dumps({"package_name": "AG", "allowed": 1, "used": 0})
    _archive_table(world, f"(1, 90, NULL, 'capacity_package', '1', 'retirement_capacity_package', '{payload}', 'x')")
    world.source.execute("INSERT INTO users VALUES (90, 'sch', '09110000090')")
    world.source.execute("INSERT INTO capacity_package (user_id, package_name, allowed, used) VALUES (90, 'AG', 3, 0)")
    world.source.execute("INSERT INTO capacity_package (user_id, package_name, allowed, used) VALUES (91, 'AG', 1, 0)")
    world.source.commit()
    with Session(world.engine) as session:
        blocking = [issue for issue in plan_of(world, session).blocking]
    assert {issue["user_id"] for issue in blocking} == {90, 91}
    assert {issue["code"] for issue in blocking} == {"source_account_missing_in_destination"}


def test_empty_legacy_quiz_rows_mirror_the_quiz_migration(world):
    """Rows without answers are the quiz migration's reviewed 'skipped' rows: never attempts."""
    world.source.execute(f"INSERT INTO quiz_answer VALUES (104, NULL, {AG_QUIZZES[0]}, 1, NULL)")
    world.source.execute(f"INSERT INTO quiz_answer VALUES (103, 'SCL', {SCL_QUIZZES[0]}, 0, '{{}}')")
    world.source.commit()
    with Session(world.engine) as session:
        plan = plan_of(world, session)
        session.rollback()
    assert not plan.blocking, plan.blocking
    assert 104 not in plan.students and 103 not in plan.students  # no activation and no real attempt
    assert sum(issue["code"] == "empty_legacy_quiz_row_not_migrated" for issue in plan.issues) == 2


def test_long_and_real_answers_are_attempts(world):
    long_answers = json.dumps({str(i): "x" * 10 for i in range(40)})
    world.source.execute(f"INSERT INTO quiz_answer VALUES (104, NULL, {AG_QUIZZES[0]}, 1, ?)", (long_answers,))
    world.source.commit()
    with Session(world.engine) as session:
        codes = {issue["code"] for issue in plan_of(world, session).blocking}
    assert codes == {"quiz_state_differs"}  # the destination has no such attempt


def test_empty_quiz_rows_are_part_of_the_source_fingerprint(world):
    before = snapshot(world).fingerprint
    world.source.execute(f"INSERT INTO quiz_answer VALUES (104, NULL, {AG_QUIZZES[0]}, 1, NULL)")
    world.source.commit()
    assert snapshot(world).fingerprint != before


def test_existing_nama_state_on_the_destination_blocks(world):
    with Session(world.engine) as session:
        nama.credit(session, 1, 1)  # e.g. a signup grant made while testing NAMA
        session.commit()
    with Session(world.engine) as session:
        assert "nama_state_present" in {issue["code"] for issue in plan_of(world, session).blocking}


def test_verify_catches_tampering_and_a_changed_source(world):
    convert(world)
    with Session(world.engine) as session:
        session.execute(
            text(
                "UPDATE capacity_package SET allowed = allowed + 1, total_allowed = total_allowed + 1 "
                "WHERE user_id = 2 AND package_name = 'NAMA'"
            )
        )
        session.commit()
    world.source.execute("UPDATE capacity_package SET allowed = 6 WHERE user_id = 3 AND package_name = 'AG'")
    world.source.commit()
    with Session(world.engine) as session:
        codes = {p["code"] for p in conv.verify(session, snapshot(world), mark=False)}
    assert {"source_changed_since_apply", "nama_total_differs"} <= codes


def test_readiness_needs_a_verified_conversion(world, monkeypatch):
    monkeypatch.setattr(nama_attempts, "_ready", False)
    assert nama_attempts.readiness(world.engine) == "not_converted"
    with Session(world.engine) as session:
        plan = plan_of(world, session)
        conv.apply_plan(session, plan, plan.run_key)
        session.commit()
    assert nama_attempts.readiness(world.engine) == "not_converted"  # applied is not enough
    monkeypatch.setattr(config, "NAMA_ENABLED", True)
    with pytest.raises(RuntimeError, match="not NAMA-ready"):
        nama_attempts.require_ready(lambda: world.engine)
    with Session(world.engine) as session:
        assert conv.verify(session, snapshot(world)) == []
        session.commit()
    nama_attempts.require_ready(lambda: world.engine)


# ----------------------------------------------------------------------------- guards


def test_source_is_read_only(world):
    source = conv.ReadOnlySource(world.source)
    for sql in (
        "UPDATE users SET role = 'x'",
        "DELETE FROM users",
        "SELECT * INTO copy_users FROM users",
        "SELECT 1; DROP TABLE users",
        "INSERT INTO users VALUES (1, 'x', 'y')",
        "EXEC sp_who",
    ):
        with pytest.raises(conv.ConversionError, match="read only"):
            source.rows(sql)
    assert source.rows("SELECT COUNT(*) FROM users")[0][0] > 0


class FakeConn:
    def __init__(self, name, server="SRV"):
        self.name, self.server = name, server

    def cursor(self):
        return SimpleNamespace(execute=lambda sql: SimpleNamespace(fetchone=lambda: (self.name, self.server)))

    def rollback(self):
        pass


@pytest.mark.parametrize(
    "source, target, env, server, message",
    [
        ("AGB2B", "AGB2B", "AGB2B", "SRV", "AGB2B_COPY"),
        ("AGB2B_COPY", "AGB2B_COPY", "AGB2B_COPY", "SRV", "source must be"),
        ("AGB2B_SOURCE_SNAPSHOT", "AGB2B_SOURCE_SNAPSHOT", "AGB2B_SOURCE_SNAPSHOT", "SRV", "AGB2B_COPY"),
        ("AGB2B", "SomeOtherDb", "SomeOtherDb", "SRV", "AGB2B_COPY"),
        ("AGB2B", "AGB2B_COPY", "AGB2B", "SRV", "AG_DB_DATABASE"),
        ("AGB2B", "AGB2B_COPY", "AGB2B_COPY", "OTHER", "another server"),
    ],
)
def test_identity_guards(monkeypatch, source, target, env, server, message):
    monkeypatch.setenv("AG_DB_DATABASE", env)
    with pytest.raises(conv.ConversionError, match=message):
        conv.check_identity(
            FakeConn(source), FakeConn(target), source_database=source, target_database=target, server=server
        )


def test_identity_guard_accepts_the_named_pair(monkeypatch):
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    conv.check_identity(
        FakeConn("AGB2B"), FakeConn("AGB2B_COPY"), source_database="AGB2B", target_database="AGB2B_COPY", server="srv"
    )


GUID = "6F9619FF-8B86-D011-B42D-00C04FC964FF"


class SnapshotConn(FakeConn):
    """Answers the identity, read-only and restore-history queries of the snapshot check."""

    def __init__(self, name, *, read_only=1, restored=(GUID, "AGB2B")):
        super().__init__(name)
        self.read_only, self.restored = read_only, restored

    def cursor(self):
        def execute(sql):
            if "is_read_only" in sql:
                row = (self.read_only,)
            elif "restorehistory" in sql:
                row = None if self.restored is None else ("{" + self.restored[0] + "}", self.restored[1])
            else:
                row = (self.name, self.server)
            return SimpleNamespace(fetchone=lambda: row)

        return SimpleNamespace(execute=execute)


def _snapshot_check(source, target=None, guid=GUID.lower()):
    conv.check_identity(
        source,
        target or SnapshotConn("AGB2B_COPY"),
        source_database="AGB2B_SOURCE_SNAPSHOT",
        target_database="AGB2B_COPY",
        server="srv",
        source_backup_set_guid=guid,
    )


def test_snapshot_source_from_the_same_backup_is_accepted(monkeypatch):
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    _snapshot_check(SnapshotConn("AGB2B_SOURCE_SNAPSHOT"))


@pytest.mark.parametrize(
    "source, target, guid, message",
    [
        (SnapshotConn("AGB2B_SOURCE_SNAPSHOT", read_only=0), None, GUID, "READ_ONLY"),
        (SnapshotConn("AGB2B_SOURCE_SNAPSHOT"), None, None, "source-backup-set-guid"),
        (SnapshotConn("AGB2B_SOURCE_SNAPSHOT", restored=None), None, GUID, "no SQL Server restore history"),
        (
            SnapshotConn("AGB2B_SOURCE_SNAPSHOT", restored=("11111111-1111-1111-1111-111111111111", "AGB2B")),
            None,
            GUID,
            "snapshot was not restored",
        ),
        (SnapshotConn("AGB2B_SOURCE_SNAPSHOT", restored=(GUID, "OtherDb")), None, GUID, "snapshot was not restored"),
        (
            SnapshotConn("AGB2B_SOURCE_SNAPSHOT"),
            SnapshotConn("AGB2B_COPY", restored=("22222222-2222-2222-2222-222222222222", "AGB2B")),
            GUID,
            "destination was not restored",
        ),
    ],
)
def test_snapshot_source_must_prove_it_is_the_copied_state(monkeypatch, source, target, guid, message):
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    with pytest.raises(conv.ConversionError, match=message):
        _snapshot_check(source, target, guid)


def test_live_source_needs_no_snapshot_proof(monkeypatch):
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    conv.check_identity(
        SnapshotConn("AGB2B", read_only=0, restored=None),
        FakeConn("AGB2B_COPY"),
        source_database="AGB2B",
        target_database="AGB2B_COPY",
        server="srv",
    )


def test_operator_entry_point_refuses_unsafe_settings(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "NAMA_ENABLED", True)
    with pytest.raises(conv.ConversionError, match="AG_NAMA_ENABLED"):
        conv.main(
            ["--target-database", "AGB2B_COPY", "--expected-server", "s", "--plan-file", str(tmp_path / "p.json")]
        )
    monkeypatch.setattr(config, "NAMA_ENABLED", False)
    monkeypatch.setattr(config, "MELLAT_ENABLED", False)
    with pytest.raises(conv.ConversionError, match="outside the repository"):
        conv.main(["--target-database", "AGB2B_COPY", "--expected-server", "s", "--plan-file", "docs/plan.json"])


def test_later_attempt_keys_never_show_up_as_products(world):
    from helper.db.sqlalchemy.queries.reports import list_quiz_attempts_for_users
    from helper.quiz.attempt_kind import split_storage_kind

    with Session(world.engine) as session:
        session.add(
            QuizAttempt(
                user_id=100, quiz_kind="PSY_ANX@2", quiz_id=1, definition_version="v", scoring_version="v", state=1
            )
        )
        session.flush()
        kinds = {row["quiz_kind"] for row in list_quiz_attempts_for_users(session, [100])}
        session.rollback()
    assert kinds == {"AG"}
    assert all("@" not in name for name in nama.registry_packages())
    assert split_storage_kind("PSY_ANX@2")[0] in nama.registry_packages()
