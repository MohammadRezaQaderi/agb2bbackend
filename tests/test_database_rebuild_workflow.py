from __future__ import annotations

import ast
import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import UnicodeText, create_engine
from sqlalchemy.orm import Session

from helper.db import architecture_migration, live_migration, rebuild_database
from helper.db.capacity_repair import (
    PACKAGE_REPAIR_MAP,
    PARENT_REPAIR_MAP,
    PackageRow,
    ParentRow,
    expected_duplicate_groups,
    validate_reviewed_snapshot,
)
from helper.db.db_creator import DEFAULT_TABLES, TABLE_DEFINITIONS
from helper.db.live_migration import MIGRATIONS
from helper.db.rebuild_guards import verify_rebuild_connection
from helper.db.sqlalchemy.models import Base, Student, User
from helper.db.sqlalchemy.queries.auth import AmbiguousPhoneIdentity, get_user_auth_by_phone, get_user_identity_by_phone

ROOT = Path(__file__).resolve().parents[1]


def test_authentication_and_otp_identity_queries_fail_closed_for_duplicate_phones():
    engine = create_engine("sqlite://")
    User.__table__.create(engine)
    with Session(engine) as session:
        session.add_all(
            [
                User(user_id=1, phone="09120000000", password="hash-a", role="ins"),
                User(user_id=2, phone="09120000000", password="hash-b", role="sch"),
            ]
        )
        session.commit()
        with pytest.raises(AmbiguousPhoneIdentity):
            get_user_auth_by_phone(session, "09120000000")
        with pytest.raises(AmbiguousPhoneIdentity):
            get_user_identity_by_phone(session, "09120000000")
        assert get_user_auth_by_phone(session, "09990000000") is None
        session.add(User(user_id=3, phone="09990000000", password="hash-c", role="ins"))
        session.commit()
        assert get_user_identity_by_phone(session, "09990000000")["user_id"] == 3


def test_rebuild_order_and_purchase_schema_marker_are_stable():
    migration_names = [migration.name for migration in MIGRATIONS]
    assert migration_names.index("2026_12_04_grant_psy_capacity_to_ins_ocon") < migration_names.index(
        "2026_12_05_grant_psy_capacity_to_sch"
    )
    assert len(migration_names) == len(set(migration_names))
    schema_only = [migration.name for migration in live_migration.migrations_for_run(stop_before_grants=True)]
    assert schema_only == [name for name in migration_names if name not in live_migration.INITIAL_GRANT_MIGRATIONS]
    assert not set(schema_only).intersection(live_migration.INITIAL_GRANT_MIGRATIONS)
    with pytest.raises(RuntimeError, match="before initial PSY capacity grants"):
        live_migration.validate_rehearsal_grant_order(
            "AGB2B_REHEARSAL_COPY", stop_before_grants=False, dry_run=False, applied=set()
        )
    live_migration.validate_rehearsal_grant_order(
        "AGB2B_REHEARSAL_COPY",
        stop_before_grants=False,
        dry_run=False,
        applied={rebuild_database.ACCOUNT_RECONCILIATION},
    )
    assert rebuild_database.PAYMENT and rebuild_database.PRODUCT
    markers = rebuild_database.expected_migration_markers()
    assert rebuild_database.PREPARED in markers
    assert rebuild_database.ACCOUNT_RECONCILIATION in markers
    assert rebuild_database.COMPLETE in markers
    assert rebuild_database.COMPLETE not in rebuild_database.expected_migration_markers(require_complete=False)


def test_rebuild_requires_exact_nonproduction_target():
    assert rebuild_database.validate_target("AGB2B_REHEARSAL_COPY", "AGB2B_REHEARSAL_COPY") == "AGB2B_REHEARSAL_COPY"
    assert rebuild_database.validate_target("AGB2B_COPY", "AGB2B_COPY") == "AGB2B_COPY"
    for protected in ("AGB2B", "AGB2B_REHEARSAL_OTHER"):
        with pytest.raises(RuntimeError, match="explicitly authorized"):
            rebuild_database.validate_target(protected, protected)
    with pytest.raises(RuntimeError, match="AG_DB_DATABASE"):
        rebuild_database.validate_target("AGB2B_REHEARSAL_COPY", "AGB2B_COPY")
    with pytest.raises(RuntimeError, match="AG_DB_DATABASE"):
        rebuild_database.validate_target("AGB2B_COPY", "AGB2B_REHEARSAL_COPY")


def test_final_copy_connection_requires_actual_copy_identity_and_snapshot_isolation(monkeypatch):
    class FakeCursor:
        def __init__(self, row):
            self.row = row

        def execute(self, _sql):
            return self

        def fetchone(self):
            return self.row

    class FakeConnection:
        def __init__(self, row):
            self.row = row

        def cursor(self):
            return FakeCursor(self.row)

        def close(self):
            pass

    class FakePyodbc:
        row = ("SQL-COPY", "AGB2B_COPY", 1)

        @classmethod
        def connect(cls, *_args, **_kwargs):
            return FakeConnection(cls.row)

    monkeypatch.setitem(__import__("sys").modules, "pyodbc", FakePyodbc)
    monkeypatch.setitem(
        __import__("sys").modules,
        "config",
        SimpleNamespace(DB_CONN_STRING="offline", MELLAT_ENABLED=False),
    )
    monkeypatch.setattr(rebuild_database, "TARGET", "AGB2B_COPY")
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    monkeypatch.setenv("AG_FINAL_COPY_MODE", "1")
    monkeypatch.setenv("AG_REBUILD_EXPECTED_DATABASE", "AGB2B_COPY")
    monkeypatch.setenv("AG_REBUILD_EXPECTED_SERVER", "sql-copy")
    monkeypatch.setenv("AG_REBUILD_EXPECTED_GENERATION", "a" * 64)
    monkeypatch.setattr("helper.db.rebuild_guards.verify_rebuild_connection", lambda _conn: None)
    assert rebuild_database.connect("sql-copy")
    FakePyodbc.row = ("SQL-COPY", "AGB2B_COPY", 0)
    with pytest.raises(RuntimeError, match="SNAPSHOT isolation"):
        rebuild_database.connect("sql-copy")
    FakePyodbc.row = ("SQL-COPY", "AGB2B", 1)
    with pytest.raises(RuntimeError, match="explicitly authorized COPY target"):
        rebuild_database.connect("sql-copy")


def _final_copy_args(tmp_path):
    manifest = tmp_path / "runtime.json"
    manifest.write_text("{}", encoding="utf-8")
    (tmp_path / "policy.json").write_text("{}", encoding="utf-8")
    return SimpleNamespace(
        runtime_manifest=str(manifest),
        approval_policy=str(tmp_path / "policy.json"),
        preview_file=str(tmp_path / "preview.json"),
        approval_template=str(tmp_path / "approval.json"),
        expected_server="sql-copy",
        legacy_rehearsal_compatibility=True,
        confirm_offline_and_verified_backup=True,
        expected_attempts=None,
        expected_answers=None,
        expected_skipped=None,
        expected_duplicates=None,
    )


class _FakeRunnerConnection:
    def cursor(self):
        return object()

    def close(self):
        pass


def test_final_copy_runner_orders_approval_before_grants_and_verifies_completion(monkeypatch, tmp_path):
    monkeypatch.setattr(rebuild_database, "TARGET", "AGB2B_COPY")
    state = set()
    calls = []
    conn = _FakeRunnerConnection()
    monkeypatch.setattr(rebuild_database, "markers", lambda _cur: set(state))
    monkeypatch.setattr(rebuild_database, "connect", lambda _server: conn)

    def prepare(_args, _conn, current):
        calls.append("prepare")
        state.update(rebuild_database.pre_grant_checkpoint_markers() - {rebuild_database.ACCOUNT_RECONCILIATION})
        return conn

    def approve(_args, _conn):
        calls.append("account_approval")
        state.add(rebuild_database.ACCOUNT_RECONCILIATION)
        return True

    def continue_work(
        _args, _conn, *, grants_already_applied=False, partial_grant_resume=False, partial_grant_validated=False
    ):
        calls.append(("continue", grants_already_applied))
        state.update(rebuild_database.expected_migration_markers())

    run_scripts = []
    monkeypatch.setattr(rebuild_database, "_preflight_and_prepare_final_copy", prepare)
    monkeypatch.setattr(rebuild_database, "_account_approval_ready", approve)
    monkeypatch.setattr(rebuild_database, "continue_after_account_reconciliation", continue_work)
    monkeypatch.setattr(rebuild_database, "quiz_plan", lambda _cur: (12, 34, 1, 2))
    monkeypatch.setattr(rebuild_database, "verify", lambda *_args, **_kwargs: calls.append("verify"))
    monkeypatch.setattr(
        rebuild_database,
        "run_script",
        lambda _server, name, *args: run_scripts.append((name, args)),
    )
    monkeypatch.setenv("AG_REBUILD_EXPECTED_GENERATION", "a" * 64)
    monkeypatch.setattr(rebuild_database, "_fingerprint", lambda _cur, _sql: (1,))
    monkeypatch.setattr(rebuild_database, "_QUIZ_VERIFIED", {})
    rebuild_database.run_final_copy(_final_copy_args(tmp_path), conn)
    assert calls == ["prepare", "account_approval", ("continue", False), "verify"]
    assert run_scripts == [
        (
            "migrate_quiz_answers.py",
            (
                "--verify-only",
                "--expected-attempts",
                "12",
                "--expected-answers",
                "34",
                "--expected-skipped",
                "1",
                "--expected-duplicates",
                "2",
                "--batch-size",
                "500",
            ),
        ),
        ("sqlserver_purchase_smoke.py", ("--expected-server", "sql-copy")),
    ]


def test_final_copy_pauses_before_grants_when_preview_is_not_approved(monkeypatch, tmp_path):
    monkeypatch.setenv("AG_REBUILD_EXPECTED_GENERATION", "a" * 64)
    monkeypatch.setattr(rebuild_database, "TARGET", "AGB2B_COPY")
    state = set()
    monkeypatch.setattr(rebuild_database, "markers", lambda _cur: set(state))

    def prepare(_args, _conn, _current):
        state.update(rebuild_database.pre_grant_checkpoint_markers() - {rebuild_database.ACCOUNT_RECONCILIATION})
        return _FakeRunnerConnection()

    monkeypatch.setattr(rebuild_database, "_preflight_and_prepare_final_copy", prepare)
    monkeypatch.setattr(rebuild_database, "_account_approval_ready", lambda *_args: False)
    monkeypatch.setattr(rebuild_database, "connect", lambda _server: _FakeRunnerConnection())
    monkeypatch.setattr(
        rebuild_database,
        "continue_after_account_reconciliation",
        lambda *_args, **_kwargs: pytest.fail("grants must not run before explicit approval"),
    )
    rebuild_database.run_final_copy(_final_copy_args(tmp_path), _FakeRunnerConnection())


def test_final_copy_resume_after_grants_does_not_repeat_grants_and_completed_rerun_is_verify_only(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("AG_REBUILD_EXPECTED_GENERATION", "a" * 64)
    monkeypatch.setattr(rebuild_database, "TARGET", "AGB2B_COPY")
    state = set(rebuild_database.post_grant_checkpoint_markers())
    calls = []
    conn = _FakeRunnerConnection()
    monkeypatch.setattr(rebuild_database, "markers", lambda _cur: set(state))
    monkeypatch.setattr(rebuild_database, "connect", lambda _server: conn)
    monkeypatch.setattr(rebuild_database, "quiz_plan", lambda _cur: (12, 34, 1, 2))
    monkeypatch.setattr(rebuild_database, "verify", lambda *_args, **_kwargs: calls.append("verify"))
    monkeypatch.setattr(
        rebuild_database,
        "continue_after_account_reconciliation",
        lambda _args,
        _conn,
        *,
        grants_already_applied=False,
        partial_grant_resume=False,
        partial_grant_validated=False: calls.append(("continue", grants_already_applied))
        or state.update(rebuild_database.expected_migration_markers()),
    )
    scripts = []
    monkeypatch.setattr(rebuild_database, "run_script", lambda _server, name, *args: scripts.append(name))
    monkeypatch.setattr(rebuild_database, "_fingerprint", lambda _cur, _sql: (1,))
    monkeypatch.setattr(rebuild_database, "_QUIZ_VERIFIED", {})
    args = _final_copy_args(tmp_path)
    rebuild_database.run_final_copy(args, conn)
    assert calls[0] == ("continue", True)
    assert "live_migration.py" not in scripts
    assert scripts.count("migrate_quiz_answers.py") == 1

    calls.clear()
    scripts.clear()
    rebuild_database.run_final_copy(args, conn)
    assert calls == ["verify"]
    assert scripts == ["migrate_quiz_answers.py", "sqlserver_purchase_smoke.py"]


def test_final_copy_marker_order_rejects_later_stage_without_its_committed_prerequisites():
    base = set(rebuild_database.pre_grant_checkpoint_markers() - {rebuild_database.ACCOUNT_RECONCILIATION})
    rebuild_database.validate_final_copy_marker_order(base)
    with pytest.raises(RuntimeError, match="before account reconciliation"):
        rebuild_database.validate_final_copy_marker_order(base | {rebuild_database.GRANTS[0]})
    pregrant = base | {rebuild_database.ACCOUNT_RECONCILIATION}
    rebuild_database.validate_final_copy_marker_order(pregrant | set(rebuild_database.GRANTS))
    with pytest.raises(RuntimeError, match="before both PSY grants"):
        rebuild_database.validate_final_copy_marker_order(
            pregrant | {rebuild_database.GRANTS[0], rebuild_database.SETTING_REPAIR}
        )
    with pytest.raises(RuntimeError, match="before setting repair"):
        rebuild_database.validate_final_copy_marker_order(
            pregrant | set(rebuild_database.GRANTS) | {rebuild_database.PRODUCT}
        )


def test_purchase_smoke_child_uses_module_entrypoint_and_explicit_copy_environment(monkeypatch):
    seen = {}
    monkeypatch.setattr(rebuild_database, "TARGET", "AGB2B_COPY")
    monkeypatch.setattr(rebuild_database, "connect", lambda _server: _FakeRunnerConnection())
    monkeypatch.setattr(
        rebuild_database.subprocess, "run", lambda command, **kwargs: seen.update(command=command, **kwargs)
    )
    rebuild_database.run_script("sql-copy", "sqlserver_purchase_smoke.py", "--expected-server", "sql-copy")
    assert seen["command"][:4] == [
        rebuild_database.sys.executable,
        "-u",
        "-m",
        "helper.db.sqlserver_purchase_smoke",
    ]
    assert seen["env"]["AG_DB_DATABASE"] == "AGB2B_COPY"
    assert seen["env"]["AG_REBUILD_EXPECTED_DATABASE"] == "AGB2B_COPY"
    assert seen["env"]["AG_REBUILD_EXPECTED_SERVER"] == "sql-copy"
    assert seen["env"]["AG_MELLAT_ENABLED"] == "false"


def test_child_connection_guard_checks_actual_server_and_database(monkeypatch):
    class FakeConnection:
        def __init__(self, server, database):
            self.server = server
            self.database = database

        def cursor(self):
            return self

        def execute(self, _sql):
            return self

        def fetchone(self):
            return self.server, self.database

    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_REHEARSAL_COPY")
    monkeypatch.setenv("AG_REBUILD_EXPECTED_DATABASE", "AGB2B_REHEARSAL_COPY")
    monkeypatch.setenv("AG_REBUILD_EXPECTED_SERVER", "sql-test-01")
    verify_rebuild_connection(FakeConnection("SQL-TEST-01", "AGB2B_REHEARSAL_COPY"))
    with pytest.raises(RuntimeError, match="actual SQL Server/database"):
        verify_rebuild_connection(FakeConnection("sql-test-02", "AGB2B_REHEARSAL_COPY"))
    with pytest.raises(RuntimeError, match="actual SQL Server/database"):
        verify_rebuild_connection(FakeConnection("sql-test-01", "AGB2B_COPY"))
    monkeypatch.setenv("AG_DB_DATABASE", "agb2b")
    monkeypatch.delenv("AG_REBUILD_EXPECTED_DATABASE")
    monkeypatch.delenv("AG_REBUILD_EXPECTED_SERVER")
    monkeypatch.delenv("AG_FINAL_COPY_MODE", raising=False)
    with pytest.raises(RuntimeError, match="production AGB2B"):
        verify_rebuild_connection(FakeConnection("sql-test-01", "AGB2B"))


def test_capacity_index_verifier_checks_key_order_filter_uniqueness_and_enabled_state():
    expected = {
        "unique": True,
        "enabled": True,
        "filter": "user_idisnotnullandpackage_nameisnotnull",
        "keys": ((1, "user_id"), (2, "package_name")),
    }
    assert rebuild_database.validate_index_definition(
        expected,
        keys=("user_id", "package_name"),
        filter_expression="user_id IS NOT NULL AND package_name IS NOT NULL",
    )
    for changed in (
        {**expected, "keys": ((1, "package_name"), (2, "user_id"))},
        {**expected, "filter": "user_idisnotnull"},
        {**expected, "unique": False},
        {**expected, "enabled": False},
    ):
        assert not rebuild_database.validate_index_definition(
            changed,
            keys=("user_id", "package_name"),
            filter_expression="user_id IS NOT NULL AND package_name IS NOT NULL",
        )


def test_purchase_schema_manifest_captures_types_and_nullability_from_canonical_ddl():
    sql = (ROOT / "helper/db/migrations/2026_12_02_purchase_orders.sql").read_text(encoding="utf-8-sig")
    manifest = rebuild_database.purchase_column_manifest(sql)
    assert set(manifest) == set(rebuild_database.TABLES)
    assert {table: len(columns) for table, columns in manifest.items()} == {
        "purchase_order": 16,
        "purchase_order_item": 13,
        "payment_attempt": 15,
        "payment_verification": 13,
        "capacity_allocation": 11,
    }
    assert {
        table: sum(type_name == "datetime2" for type_name, _size, _nullable in columns.values())
        for table, columns in manifest.items()
    } == {
        "purchase_order": 5,
        "purchase_order_item": 2,
        "payment_attempt": 4,
        "payment_verification": 3,
        "capacity_allocation": 2,
    }
    assert manifest["payment_verification"]["verified"] == ("bit", None, False)
    assert manifest["payment_attempt"]["provider"] == ("varchar", "50", True)
    assert manifest["capacity_allocation"]["quantity"] == ("int", None, False)
    constraints = rebuild_database.purchase_constraint_manifest(sql)
    assert constraints["fk_payment_verification_attempt_order"] == (
        "FOREIGN_KEY_CONSTRAINT",
        "payment_verification",
        ("order_id", "payment_attempt_id"),
        "payment_attempt",
        ("order_id", "id"),
    )
    assert constraints["uq_capacity_allocation_order_item"] == (
        "UNIQUE_CONSTRAINT",
        "capacity_allocation",
        ("order_item_id",),
    )
    assert constraints["ck_capacity_allocation_quantity_positive"] == (
        "CHECK_CONSTRAINT",
        "capacity_allocation",
        rebuild_database.normalize_purchase_expression("quantity>0"),
    )
    assert constraints["df_purchase_order_created"] == (
        "DEFAULT_CONSTRAINT",
        "purchase_order",
        "created_time",
        rebuild_database.normalize_purchase_expression("SYSUTCDATETIME()"),
    )
    indexes = rebuild_database.purchase_index_manifest(sql)
    assert indexes["ix_purchase_order_purchaser_created"] == (
        "purchase_order",
        False,
        (("purchaser_user_id", False), ("created_time", True)),
        False,
        None,
    )
    assert indexes["uq_payment_attempt_provider_payment"][1:] == (
        True,
        (("provider", False), ("provider_payment_id", False)),
        True,
        rebuild_database.normalize_purchase_expression("provider IS NOT NULL AND provider_payment_id IS NOT NULL"),
    )
    assert rebuild_database.normalize_purchase_expression(
        "([purchaser_role]='ins' OR [purchaser_role]='sch' OR [purchaser_role]='ocon')"
    ) == rebuild_database.normalize_purchase_expression("[purchaser_role] IN ('ins','sch','ocon')")
    assert rebuild_database.purchase_column_manifest(
        "CREATE TABLE [dbo].[sample] (\n [at] DATETIME2(3) NOT NULL,\n [defaulted] DATETIME2 NULL\n);"
    )["sample"] == {"at": ("datetime2", "3", False), "defaulted": ("datetime2", "7", True)}


def test_purchase_foreign_key_catalog_uses_unqualified_name_and_checks_real_catalog_rows():
    expected = rebuild_database.purchase_constraint_manifest(
        "CREATE TABLE [dbo].[purchase_order] (\n"
        "[purchaser_user_id] INT NOT NULL,\n"
        "CONSTRAINT [fk_purchase_order_purchaser] FOREIGN KEY ([purchaser_user_id]) "
        "REFERENCES [dbo].[users]([user_id])\n);"
    )["fk_purchase_order_purchaser"]
    catalog_rows = [
        (
            "dbo",
            "purchase_order",
            "purchaser_user_id",
            "dbo",
            "users",
            "user_id",
            1,
            False,
            False,
            0,
            0,
            False,
        )
    ]

    class CatalogCursor:
        def execute(self, query, *params):
            assert "WHERE fk.name=? AND fk.parent_object_id=OBJECT_ID(?)" in query
            self.params = params
            return self

        def fetchall(self):
            # SQL Server catalog names are unqualified; the parent is scoped by
            # OBJECT_ID(N'dbo.<table>') in the second parameter.
            return catalog_rows if self.params == ("fk_purchase_order_purchaser", "dbo.purchase_order") else []

    cursor = CatalogCursor()
    rows = rebuild_database.purchase_foreign_key_catalog_rows(cursor, "fk_purchase_order_purchaser", "purchase_order")
    assert cursor.params == ("fk_purchase_order_purchaser", "dbo.purchase_order")
    assert rows == catalog_rows
    assert rebuild_database.valid_purchase_foreign_key_rows(rows, expected, "purchase_order")
    assert not rebuild_database.valid_purchase_foreign_key_rows(
        [(*catalog_rows[0][:7], True, *catalog_rows[0][8:])], expected, "purchase_order"
    )


def test_purchase_default_constraint_is_bound_to_the_expected_column():
    sql = (ROOT / "helper/db/migrations/2026_12_02_purchase_orders.sql").read_text(encoding="utf-8-sig")
    expected = rebuild_database.purchase_constraint_manifest(sql)["df_purchase_order_created"]
    assert expected == (
        "DEFAULT_CONSTRAINT",
        "purchase_order",
        "created_time",
        rebuild_database.normalize_purchase_expression("SYSUTCDATETIME()"),
    )
    assert rebuild_database.valid_purchase_default(
        ("purchase_order", "created_time", "sysutcdatetime()"),
        expected[1],
        expected[2],
        expected[3],
    )
    assert not rebuild_database.valid_purchase_default(
        ("purchase_order", "edited_time", "sysutcdatetime()"),
        expected[1],
        expected[2],
        expected[3],
    )


def test_all_seven_purchase_indexes_verify_filter_presence_and_catalog_attributes():
    sql = (ROOT / "helper/db/migrations/2026_12_02_purchase_orders.sql").read_text(encoding="utf-8-sig")
    manifest = rebuild_database.purchase_index_manifest(sql)
    assert set(manifest) == {
        "ix_purchase_order_purchaser_created",
        "ix_purchase_order_state_expires",
        "ix_purchase_order_item_order",
        "uq_payment_attempt_provider_payment",
        "ix_payment_attempt_order_state",
        "ix_payment_verification_order",
        "ix_capacity_allocation_order",
    }
    assert sum(expected[3] for expected in manifest.values()) == 1
    assert sum(not expected[3] for expected in manifest.values()) == 6

    def catalog_rows(expected):
        _table, unique, keys, filter_present, filter_definition = expected
        rows = [
            (unique, False, filter_present, filter_definition, column, ordinal, False, descending)
            for ordinal, (column, descending) in enumerate(keys, 1)
        ]
        if filter_present:
            rows = [
                (
                    unique,
                    False,
                    True,
                    "([provider] IS NOT NULL AND [provider_payment_id] IS NOT NULL)",
                    column,
                    ordinal,
                    False,
                    descending,
                )
                for ordinal, (column, descending) in enumerate(keys, 1)
            ]
        return rows

    for name, expected in manifest.items():
        assert rebuild_database.purchase_index_mismatches(name, expected, catalog_rows(expected)) == {}

    descending_name = "ix_purchase_order_purchaser_created"
    expected = manifest[descending_name]
    wrong_direction = [list(row) for row in catalog_rows(expected)]
    wrong_direction[1][7] = False
    differences = rebuild_database.purchase_index_mismatches(
        descending_name, expected, [tuple(row) for row in wrong_direction]
    )
    assert differences["keys"]["expected"] != differences["keys"]["actual"]
    wrong_order = [list(row) for row in catalog_rows(expected)]
    wrong_order[0][5], wrong_order[1][5] = wrong_order[1][5], wrong_order[0][5]
    differences = rebuild_database.purchase_index_mismatches(
        descending_name, expected, [tuple(row) for row in wrong_order]
    )
    assert differences["keys"]["expected"] != differences["keys"]["actual"]

    filtered_name = "uq_payment_attempt_provider_payment"
    filtered_expected = manifest[filtered_name]
    bad_filter = [list(row) for row in catalog_rows(filtered_expected)]
    bad_filter[0][3] = "([provider] IS NOT NULL)"
    differences = rebuild_database.purchase_index_mismatches(
        filtered_name, filtered_expected, [tuple(row) for row in bad_filter]
    )
    assert differences["filter"]["expected"] != differences["filter"]["actual"]

    for column, replacement, attribute in (
        (0, False, "unique"),
        (1, True, "enabled"),
        (2, False, "filter_present"),
    ):
        changed = [list(row) for row in catalog_rows(filtered_expected)]
        changed[0][column] = replacement
        actual = rebuild_database.purchase_index_mismatches(
            filtered_name, filtered_expected, [tuple(row) for row in changed]
        )
        assert attribute in actual

    with_included = [
        *catalog_rows(expected),
        (False, False, False, None, "included_col", 0, True, False),
    ]
    assert (
        rebuild_database.purchase_index_mismatches(descending_name, expected, with_included)["included_columns"][
            "actual"
        ]
        is True
    )

    no_filter_name = "ix_purchase_order_state_expires"
    differences = rebuild_database.purchase_index_mismatches(no_filter_name, manifest[no_filter_name], [])
    assert set(differences) == {"unique", "enabled", "filter_present", "keys", "included_columns"}


def test_purchase_check_normalization_is_token_aware_and_preserves_semantics():
    normalize = rebuild_database.normalize_purchase_expression
    actual_sql_server_category = "([category]='PSY' OR [category]='SCL' OR [category]='AG')"
    expected_category = "[category] IN ('AG','SCL','PSY')"
    assert normalize(actual_sql_server_category) == normalize(expected_category)
    assert normalize("category='PSY' OR (category='AG' OR category='SCL')") == normalize(
        "category IN ('SCL','PSY','AG')"
    )

    source = (ROOT / "helper/db/migrations/2026_12_02_purchase_orders.sql").read_text(encoding="utf-8-sig")
    checks = {
        name: signature[2]
        for name, signature in rebuild_database.purchase_constraint_manifest(source).items()
        if signature[0] == "CHECK_CONSTRAINT"
    }
    assert len(checks) == 14
    raw_checks = {}
    for match in re.finditer(r"CONSTRAINT\s+\[([^]]+)\]\s+CHECK\s*\(", source, re.I):
        depth = 1
        end = match.end()
        while end < len(source) and depth:
            if source[end] == "(":
                depth += 1
            elif source[end] == ")":
                depth -= 1
            end += 1
        raw_checks[match.group(1)] = source[match.end() : end - 1]
    assert raw_checks.keys() == checks.keys()
    for expression in raw_checks.values():
        assert normalize(f"({expression})") == normalize(expression)

    assert normalize("order_id='A' OR order_id='B'") == normalize("order_id IN ('B','A')")
    assert normalize("category IN ('AG','SCL','PSY')") != normalize("category IN ('AG','SCL','PSY','OTHER')")
    assert normalize("category='AG' OR category='SCL'") != normalize("category='ag' OR category='SCL'")
    assert normalize("category='AG'") != normalize("Category='AG'")
    assert normalize("a=1 OR b=2 AND c=3") != normalize("(a=1 OR b=2) AND c=3")
    assert normalize("category='OR' OR category='SCL'") != normalize("category='or' OR category='SCL'")
    with pytest.raises(ValueError, match="Unsupported"):
        normalize("category LIKE 'A%'")


def test_purchase_column_verifier_reports_exact_missing_extra_and_type_drift():
    sql = (ROOT / "helper/db/migrations/2026_12_02_purchase_orders.sql").read_text(encoding="utf-8-sig")
    manifest = rebuild_database.purchase_column_manifest(sql)

    class ColumnCursor:
        def __init__(self, rows):
            self.rows_by_table = rows

        def execute(self, _sql, table):
            self.rows = self.rows_by_table[table.removeprefix("dbo.")]
            return self

        def fetchall(self):
            return list(self.rows)

    def to_catalog_rows(columns):
        rows = {}
        for table, expected in columns.items():
            table_rows = []
            for name, (type_name, size, nullable) in expected.items():
                if type_name in {"nvarchar", "nchar"}:
                    length = -1 if size == "max" else int(size) * 2
                elif type_name in {"varchar", "char", "varbinary"}:
                    length = -1 if size == "max" else int(size)
                elif type_name == "datetime2":
                    length = 8
                else:
                    length = {"int": 4, "bigint": 8, "bit": 1}[type_name]
                precision = 0
                scale = int(size) if type_name == "datetime2" else 0
                table_rows.append((name, type_name, length, precision, scale, nullable))
            rows[table] = table_rows
        return rows

    correct = to_catalog_rows(manifest)
    rebuild_database.verify_purchase_columns(ColumnCursor(correct), sql)
    changed = {table: list(rows) for table, rows in correct.items()}
    changed["purchase_order"] = [row for row in changed["purchase_order"] if row[0] != "paid_at"]
    changed["purchase_order"].append(("unexpected_col", "int", 4, 10, 0, False))
    changed["purchase_order_item"] = [row for row in changed["purchase_order_item"] if row[0] != "edited_time"]
    with pytest.raises(
        RuntimeError,
        match=r"dbo.purchase_order: missing=\['paid_at'\].*dbo.purchase_order_item: missing=\['edited_time'\]",
    ):
        rebuild_database.verify_purchase_columns(ColumnCursor(changed), sql)
    incompatible = {table: list(rows) for table, rows in correct.items()}
    incompatible["purchase_order"] = [
        (*row[:4], 6, *row[5:]) if row[0] == "paid_at" else row for row in incompatible["purchase_order"]
    ]
    with pytest.raises(RuntimeError, match="incompatible=.*paid_at"):
        rebuild_database.verify_purchase_columns(ColumnCursor(incompatible), sql)


def test_fresh_schema_parity_manifest_matches_all_creator_tables_and_legacy_exceptions():
    manifest = rebuild_database.fresh_schema_column_manifest()
    assert set(manifest) == set(DEFAULT_TABLES)
    assert manifest["stu"]["is_archived"] == ("bit", None, False, False)
    assert manifest["payment"]["price"] == ("int", None, True, False)
    assert rebuild_database.LEGACY_SCHEMA_EXCEPTIONS == {
        "quiz_answer",
        "capacity_old",
        "schema_migrations",
        "rebuild_capacity_evidence",
        "rebuild_capacity_baseline",
        "rebuild_legacy_evidence",
        "reviewed_setting_repair_evidence",
        "account_reconciliation_archive",
        "account_reconciliation_evidence",
    }


def test_sqlserver_max_column_signatures_match_declared_schema():
    manifest = rebuild_database.fresh_schema_column_manifest()
    assert manifest["stu"]["access"] == ("nvarchar", "max", True, False)
    assert rebuild_database.physical_column_signature("nvarchar", -1, 0, 0, True) == manifest["stu"]["access"][:3]
    assert rebuild_database.physical_column_signature("nvarchar", -1, 0, 0, True) == ("nvarchar", "max", True)
    assert rebuild_database.physical_column_signature("nvarchar", 100, 0, 0, False) == ("nvarchar", "50", False)
    assert isinstance(Student.__table__.c.access.type, UnicodeText)


def test_fresh_identity_columns_match_the_supplied_sqlserver_catalog():
    manifest = rebuild_database.fresh_schema_column_manifest()
    physical_identity_columns = {
        ("ins", "ins_id"),
        ("sch", "sch_id"),
        ("ocon", "ocon_id"),
        ("con", "con_id"),
        ("stu", "stu_id"),
        ("result_state", "result_state_id"),
    }
    for table, column in physical_identity_columns:
        # Catalog evidence reports int, is_nullable=0, is_identity=1.
        assert manifest[table][column] == ("int", None, False, True)
        assert (
            rebuild_database.physical_creator_column_signature("int", 4, 10, 0, False, True) == manifest[table][column]
        )
        assert (
            rebuild_database.physical_creator_column_signature("int", 4, 10, 0, False, False) != manifest[table][column]
        )


def test_product_schema_uses_canonical_empty_table_ddl_and_preserves_existing_rows():
    from helper.db.db_creator import TABLE_DEFINITIONS

    ddl = rebuild_database.product_table_ddl()
    assert (
        ddl.replace("CREATE TABLE [dbo].[product]", "CREATE TABLE product", 1) == TABLE_DEFINITIONS["product"].strip()
    )
    assert "INSERT" not in ddl.upper()
    assert "product_id INT IDENTITY(1, 1) PRIMARY KEY" in ddl


def test_required_user_nulls_are_recoverable_only_from_nonempty_legacy_mirrors():
    assert architecture_migration.validate_required_value_preflight("users", "phone", 2, 2) == 0
    assert architecture_migration.validate_required_value_preflight("users", "password", 1, 1) == 0
    with pytest.raises(RuntimeError, match="without a safe legacy value"):
        architecture_migration.validate_required_value_preflight("users", "password", 2, 1)
    with pytest.raises(RuntimeError, match="conflicting legacy mirror values"):
        architecture_migration.validate_required_value_preflight("users", "phone", 1, 1, 1)


def test_existing_setting_null_or_blank_package_names_stop_without_defaulting():
    architecture_migration.validate_existing_package_name_values(0, 0)
    with pytest.raises(RuntimeError, match="cannot be inferred safely"):
        architecture_migration.validate_existing_package_name_values(1, 0)
    with pytest.raises(RuntimeError, match="cannot be inferred safely"):
        architecture_migration.validate_existing_package_name_values(0, 2)


def test_required_fields_retain_nonnull_creator_contract():
    manifest = rebuild_database.fresh_schema_column_manifest()
    assert manifest["users"]["phone"] == ("nvarchar", "12", False, False)
    assert manifest["users"]["password"] == ("nvarchar", "255", False, False)
    assert manifest["setting"]["package_name"] == ("varchar", "25", False, False)


def test_phone_and_setting_uniqueness_gaps_remain_fail_closed():
    assert not rebuild_database.validate_index_definition(None, keys=("phone",), filter_expression="phone IS NOT NULL")
    assert not rebuild_database.validate_index_definition(
        None, keys=("user_id", "package_name", "quiz_id"), filter_expression=""
    )
    assert rebuild_database.validate_index_definition(
        {
            "unique": True,
            "enabled": True,
            "filter": "phoneisnotnull",
            "keys": ((1, "phone"),),
        },
        keys=("phone",),
        filter_expression="phone IS NOT NULL",
    )


def test_legacy_rehearsal_accepts_only_the_exact_reviewed_phone_and_setting_inventory():
    phones = rebuild_database.EXPECTED_INITIAL_PHONE_GROUPS
    setting = {rebuild_database.EXPECTED_SETTING_GROUP}
    assert (
        rebuild_database.validate_legacy_duplicate_inventory(phones, setting, compatibility_enabled=True)
        == "REHEARSAL_WITH_LEGACY_EXCEPTIONS"
    )
    with pytest.raises(RuntimeError, match="explicit review"):
        rebuild_database.validate_legacy_duplicate_inventory(phones, setting, compatibility_enabled=False)
    with pytest.raises(RuntimeError, match="phone duplicate inventory"):
        rebuild_database.validate_legacy_duplicate_inventory(phones | {(900, 901)}, setting, compatibility_enabled=True)
    with pytest.raises(RuntimeError, match="setting duplicate inventory"):
        rebuild_database.validate_legacy_duplicate_inventory(phones, set(), compatibility_enabled=True)
    assert len(phones) == 16 and sum(map(len, phones)) == 34


def test_setting_repair_plan_preserves_reviewed_row_and_fails_closed_on_drift_or_references():
    rows = [
        (1072, 4768, "AG", 3, "same description", "same voice", 18, "created", "edited"),
        (1073, 4768, "AG", 3, "same description", "same voice", 18, "created", "edited"),
    ]
    assert rebuild_database.reviewed_setting_repair_plan(rows) == {
        "keep_id": 1072,
        "delete_id": 1073,
        "key": (4768, "AG", 3),
    }
    with pytest.raises(RuntimeError, match="content differs"):
        rebuild_database.reviewed_setting_repair_plan([rows[0], (*rows[1][:4], "changed", *rows[1][5:])])
    with pytest.raises(RuntimeError, match="dependencies"):
        rebuild_database.reviewed_setting_repair_plan(rows, dependencies=("dbo.some_table.setting_id",))
    with pytest.raises(RuntimeError, match="IDs/key differ"):
        rebuild_database.reviewed_setting_repair_plan([rows[0], (*rows[1][:1], 999, *rows[1][2:])])


def test_duplicate_phone_private_digest_detects_membership_and_account_value_changes():
    rows = [("09120000000", 6162), ("09120000000", 6163), ("09121111111", 9)]
    groups, before = rebuild_database.reviewed_phone_inventory(rows)
    assert groups == {(6162, 6163)}
    changed_groups, changed = rebuild_database.reviewed_phone_inventory(
        [("09120000000", 6162), ("09120000000", 6163), ("09122222222", 9)]
    )
    assert changed_groups == groups and changed != before


def test_setting_repair_sql_has_transactional_marker_and_dependency_guards():
    sql = (ROOT / "helper/db/repair_reviewed_duplicate_settings.sql").read_text(encoding="utf-8-sig")
    assert "BEGIN TRANSACTION;" in sql and "COMMIT TRANSACTION;" in sql and "ROLLBACK TRANSACTION" in sql
    assert "DELETE dbo.setting WHERE setting_id=1073" in sql
    assert "setting_id=1072" in sql and "THROW 51108" in sql and "THROW 51110" in sql
    assert "CREATE UNIQUE INDEX ux_setting_user_package_quiz" in sql
    assert rebuild_database.SETTING_REPAIR in sql
    assert "IF @Apply = 0" in sql and "ROLLBACK TRANSACTION;" in sql
    assert "setting_old" in sql and "@HistoricalRows" in sql and "@HistoricalHash" in sql
    assert "FOR JSON PATH, INCLUDE_NULL_VALUES" in sql
    assert "PK_reviewed_setting_repair_evidence" in sql
    assert "CK_reviewed_setting_repair_evidence_id" in sql
    assert "CK_reviewed_setting_repair_evidence_rows" in sql
    assert "is_hypothetical=0)<>1" in sql
    assert "Historical setting_old row count or content changed during repair." in sql
    assert "DELETE DBO.SETTING_OLD" not in sql.upper()


class SettingOldCatalogCursor:
    def __init__(self, *, references=None, metadata=None, foreign_keys=0, triggers=0):
        self.references = references or [("dbo", "setting_old", "setting_id")]
        self.metadata = metadata or [("int", False, 7, True)]
        self.foreign_keys = foreign_keys
        self.triggers = triggers

    def execute(self, sql, *params):
        normalized = " ".join(sql.casefold().split())
        if "from sys.columns c" in normalized and "order by s.name,t.name,c.name" in normalized:
            self.rows = self.references
        elif "from sys.columns c" in normalized and "case when exists" in normalized:
            self.rows = self.metadata
        elif normalized.startswith("select object_id(n'dbo.setting_old'"):
            self.rows = [(41,)]
        elif "from sys.foreign_keys" in normalized:
            assert params == (41, 41)
            self.rows = [(self.foreign_keys,)]
        elif "from sys.triggers" in normalized:
            assert params == (41,)
            self.rows = [(self.triggers,)]
        else:
            raise AssertionError(f"Unexpected SQL: {sql}")
        return self

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0]


def test_setting_old_historical_identity_exception_is_exact_and_schema_guarded():
    assert rebuild_database.validate_setting_old_identity_exception(SettingOldCatalogCursor()) is True
    with pytest.raises(RuntimeError, match="Unexpected possible setting_id references"):
        rebuild_database.validate_setting_old_identity_exception(
            SettingOldCatalogCursor(references=[("dbo", "setting_old", "setting_id"), ("dbo", "custom", "setting_id")])
        )
    with pytest.raises(RuntimeError, match="identity with a unique key"):
        rebuild_database.validate_setting_old_identity_exception(
            SettingOldCatalogCursor(metadata=[("bigint", False, 7, True)])
        )
    with pytest.raises(RuntimeError, match="foreign-key dependencies"):
        rebuild_database.validate_setting_old_identity_exception(SettingOldCatalogCursor(foreign_keys=1))
    with pytest.raises(RuntimeError, match="triggers"):
        rebuild_database.validate_setting_old_identity_exception(SettingOldCatalogCursor(triggers=1))


def test_final_verifier_rejects_changed_historical_setting_digest(monkeypatch):
    historical_json = '[{"setting_id":1,"value":"' + ("large-historical-value," * 10000) + '"}]'
    expected_hash = hashlib.sha256(historical_json.encode("utf-16le")).hexdigest()

    class EvidenceCursor:
        def __init__(self, current_json):
            self.current_json = current_json

        def execute(self, sql, *_params):
            normalized = " ".join(sql.casefold().split())
            if normalized.startswith("select evidence_id,historical_rows,historical_sha256"):
                self.rows = [(1, 1, expected_hash)]
            elif normalized.startswith("select count_big(*),") and "hashbytes" in normalized:
                # The JSON is deliberately much larger than an ODBC JSON result
                # chunk; production receives only this server-computed scalar.
                self.rows = [(1, hashlib.sha256(self.current_json.encode("utf-16le")).hexdigest())]
            else:
                raise AssertionError(f"Unexpected SQL: {sql}")
            return self

        def fetchall(self):
            return list(self.rows)

        def fetchone(self):
            return self.rows[0]

    class EvidenceConnection:
        def __init__(self, current_hash):
            self.cursor_value = EvidenceCursor(current_hash)

        def cursor(self):
            return self.cursor_value

    # Catalog inspection is tested separately above; this verifies durable
    # row-count/content comparison through the actual final verification helper.
    monkeypatch.setattr(rebuild_database, "exists", lambda *_args: True)
    monkeypatch.setattr(rebuild_database, "validate_setting_old_identity_exception", lambda _cur: True)
    monkeypatch.setattr(rebuild_database, "verify_setting_repair_evidence_schema", lambda _cur: None)
    assert rebuild_database.verify_setting_old_repair_evidence(EvidenceConnection(historical_json).cursor_value) == (
        1,
        expected_hash,
    )
    with pytest.raises(RuntimeError, match="differs from committed repair evidence"):
        rebuild_database.verify_setting_old_repair_evidence(
            EvidenceConnection('[{"setting_id":1,"value":"changed"}]').cursor_value
        )


class SettingEvidenceParityCursor:
    def __init__(self, *, extra_table=False, extra_evidence_column=False):
        self.extra_table = extra_table
        self.extra_evidence_column = extra_evidence_column

    def execute(self, sql, *params):
        normalized = " ".join(sql.casefold().split())
        if normalized.startswith("select name from sys.tables"):
            names = {"users", *rebuild_database.TABLES, *rebuild_database.LEGACY_SCHEMA_EXCEPTIONS}
            if self.extra_table:
                names.add("unexpected_table")
            self.rows = [(name,) for name in sorted(names)]
        elif "from sys.columns c where c.object_id=?" in normalized:
            self.rows = [
                ("evidence_id", "tinyint", 1, False, False, False, 0, 1),
                ("historical_rows", "bigint", 8, False, False, False, 0, 2),
                ("historical_sha256", "char", 64, False, False, False, 0, 3),
            ]
            if self.extra_evidence_column:
                self.rows.append(("unexpected", "int", 4, True, False, False, 0, 4))
        elif normalized.startswith("select c.name, type_name(c.user_type_id), c.max_length"):
            table = params[0].casefold()
            if table == "dbo.users":
                self.rows = [("id", "int", 4, 10, 0, False, False)]
            else:
                raise AssertionError(f"Unexpected schema table query: {params}")
        elif normalized.startswith("select object_id(n'dbo.reviewed_setting_repair_evidence'"):
            self.rows = [(73,)]
        elif "from sys.key_constraints k" in normalized:
            self.rows = [("PK_reviewed_setting_repair_evidence", "evidence_id", 1, True, False)]
        elif normalized.startswith("select count(*) from sys.indexes"):
            self.rows = [(1,)]
        elif "from sys.check_constraints where parent_object_id=?" in normalized:
            self.rows = [
                ("CK_reviewed_setting_repair_evidence_id", "([evidence_id]=(1))", False, False),
                ("CK_reviewed_setting_repair_evidence_rows", "([historical_rows]>=(0))", False, False),
            ]
        elif "from sys.foreign_keys" in normalized or "from sys.triggers" in normalized:
            self.rows = []
        else:
            raise AssertionError(f"Unexpected SQL: {sql}")
        return self

    def fetchall(self):
        return list(self.rows)

    def fetchone(self):
        return self.rows[0]


def test_schema_parity_accepts_exact_setting_evidence_and_rejects_unknown_table_or_shape(monkeypatch):
    monkeypatch.setattr(
        rebuild_database,
        "fresh_schema_column_manifest",
        lambda: {"users": {"id": ("int", None, False, False)}},
    )
    rebuild_database.verify_fresh_schema_parity(SettingEvidenceParityCursor())
    with pytest.raises(RuntimeError, match="Unexpected migrated tables"):
        rebuild_database.verify_fresh_schema_parity(SettingEvidenceParityCursor(extra_table=True))
    with pytest.raises(RuntimeError, match="evidence columns differ"):
        rebuild_database.verify_fresh_schema_parity(SettingEvidenceParityCursor(extra_evidence_column=True))


def test_generated_setting_repair_batch_has_no_empty_else_and_exact_operator_substitutions():
    batch = rebuild_database.reviewed_setting_repair_batch(compatibility_enabled=True)
    assert "DECLARE @Apply bit = 1;" in batch
    assert "DECLARE @AllowReviewedDuplicate bit = 1;" in batch
    assert not re.search(r"ELSE\s+IF\s+@DuplicateGroups\s*=\s*0\s+BEGIN\s*/\*.*?\*/\s*END\s+ELSE", batch, re.S)
    assert "ELSE IF @DuplicateGroups <> 0" in batch


def test_sql_syntax_validation_batches_include_generated_sql_and_unwrapped_triggers():
    from helper.db.migrate_quiz_answers import BATCH_SQL, DATE_CHECK_SQL, VERIFY_BATCH_SQL

    batches = rebuild_database.generated_sql_syntax_batches(compatibility_enabled=True)
    names = [name for name, _sql, _params in batches]
    assert {
        "reviewed_setting_repair",
        "reviewed_capacity_repair",
        "product_schema",
        "purchase_schema",
        "purchase_trigger_1",
        "purchase_trigger_2",
        "purchase_trigger_3",
        "quiz_batch",
        "quiz_verify_batch",
        "quiz_date_check",
        "completion_marker",
    } <= set(names)
    setting = dict((name, sql) for name, sql, _params in batches)["reviewed_setting_repair"]
    assert "ELSE IF @DuplicateGroups <> 0" in setting
    assert "DECLARE @Apply bit = 1;" in setting
    by_name = {name: (sql, params) for name, sql, params in batches}
    for name in ("quiz_batch", "quiz_verify_batch", "quiz_date_check"):
        sql, params = by_name[name]
        assert not params
        assert "CAST(N'[]' AS nvarchar(max))" in sql
    assert "CAST(? AS nvarchar(max))" in BATCH_SQL
    assert "CAST(? AS nvarchar(max))" in VERIFY_BATCH_SQL
    assert "CAST(? AS nvarchar(max))" in DATE_CHECK_SQL


def test_legacy_evidence_schema_is_exact_and_rejects_catalog_drift():
    expected = {
        "evidence_id": ("tinyint", 1, False),
        "compatibility_mode": ("bit", 1, False),
        "phone_group_count": ("bigint", 8, False),
        "phone_account_count": ("bigint", 8, False),
        "phone_rows": ("bigint", 8, False),
        "phone_hash": ("char", 64, False),
        "account_rows": ("bigint", 8, False),
        "account_hash": ("char", 64, False),
        "setting_repair_count": ("bigint", 8, False),
        "setting_survivor_rows": ("bigint", 8, False),
        "setting_survivor_hash": ("char", 64, False),
        "setting_source_rows": ("bigint", 8, False),
        "setting_source_hash": ("char", 64, False),
        "setting_rows": ("bigint", 8, False),
        "setting_hash": ("char", 64, False),
    }
    valid = {
        "check_definition": "([evidence_id]=(1))",
        "primary_key": ("evidence_id",),
        "check_enabled": True,
        "check_trusted": True,
        "pk_enabled": True,
    }
    assert rebuild_database.validate_legacy_evidence_schema(expected, **valid)
    assert not rebuild_database.validate_legacy_evidence_schema({**expected, "leak": ("varchar", 20, True)}, **valid)
    assert not rebuild_database.validate_legacy_evidence_schema(expected, **{**valid, "check_trusted": False})


def test_grant_audit_verifier_requires_exactly_one_increment_per_purchaser_package():
    before = {(7, "PSY_ANX", 1): 2, (7, "PSY_DEP", None): 1}
    after = dict(before)
    for package in rebuild_database.PSY:
        after[7, package, 1] = after.get((7, package, 1), 0) + 1
    rebuild_database.verify_grant_audit_delta(before, after, {7})
    after[7, "PSY_ANX", 1] = 4
    with pytest.raises(RuntimeError, match="audit rows differ"):
        rebuild_database.verify_grant_audit_delta(before, after, {7})


def test_existing_grant_markers_exclude_users_from_regrant_plan():
    roles = [(10, "ins"), (20, "wCon"), (30, "sch")]
    assert rebuild_database.users_requiring_grants(roles, set()) == {10, 20, 30}
    assert rebuild_database.users_requiring_grants(roles, {rebuild_database.GRANTS[0]}) == {30}
    assert rebuild_database.users_requiring_grants(roles, set(rebuild_database.GRANTS)) == set()


def test_legacy_capacity_rows_need_no_audit_but_each_psy_grant_does():
    # Legacy AG/SCL and structural zero rows are not fabricated into audit history.
    # The migration's before/after delta requires one exact change=1 log for
    # every new purchaser PSY package, without assuming any prior AG/SCL logs.
    one_grant_per_psy_package = {(1684, package, 1): 1 for package in rebuild_database.PSY}
    rebuild_database.verify_grant_audit_delta({}, one_grant_per_psy_package, {1684})
    with pytest.raises(RuntimeError, match="exactly one initial grant"):
        rebuild_database.verify_grant_audit_delta({}, {}, {1684})
    with pytest.raises(RuntimeError, match="exactly one initial grant"):
        rebuild_database.verify_grant_audit_delta({}, {**one_grant_per_psy_package, (1684, "PSY_ANX", 1): 2}, {1684})


def test_durable_capacity_evidence_detects_balance_and_audit_changes_without_storing_rows():
    # Hash inputs include zero balances and reviewed preserve_sum values; only digests persist.
    legacy_capacity_rows = [(1116, 1684), (1281, 3896)]
    repaired_packages = [(237, 1116, 1684, "AG", 0, 0, 0), (238, 1116, 1684, "SCL", 2, 0, 2)]
    audit_rows = [(100, 1684, 1116, 500, "PSY_ANX", 1, 0, 1, "created", "edited")]
    ins_ocon_grants = [(1684, "PSY_ANX", 500, 1, 0, 100, 1, 1, 0, "created", "edited")]
    school_grants = [(2000, "PSY_ANX", 700, 1, 0, 200, 1, 1, 0, "created", "edited")]

    def evidence(capacity_rows, packages, audits, ins_grants=ins_ocon_grants, sch_grants=school_grants):
        return {
            "capacity": rebuild_database.digest_records(capacity_rows),
            "packages": rebuild_database.digest_records(packages),
            "audit": rebuild_database.digest_records(audits),
            "ins_ocon_grants": rebuild_database.digest_records(ins_grants),
            "sch_grants": rebuild_database.digest_records(sch_grants),
        }

    saved = evidence(legacy_capacity_rows, repaired_packages, audit_rows)
    assert rebuild_database.capacity_evidence_matches(
        saved, evidence(legacy_capacity_rows, repaired_packages, audit_rows)
    )
    assert not rebuild_database.capacity_evidence_matches(
        saved,
        evidence(legacy_capacity_rows, [repaired_packages[0], (238, 1116, 1684, "SCL", 1, 0, 1)], audit_rows),
    )
    assert not rebuild_database.capacity_evidence_matches(
        saved,
        evidence(
            legacy_capacity_rows,
            repaired_packages,
            [*audit_rows, (101, 1684, 1116, 501, "PSY_DEP", 1, 0, 1, "created", "edited")],
        ),
    )
    assert not rebuild_database.capacity_evidence_matches(
        saved,
        evidence(legacy_capacity_rows, repaired_packages, [(*audit_rows[0][:-1], "edited-later")]),
    )
    assert all(len(value[1]) == 64 for value in saved.values())
    assert not rebuild_database.capacity_evidence_matches(
        saved,
        evidence(
            legacy_capacity_rows,
            repaired_packages,
            audit_rows,
            [(*ins_ocon_grants[0][:5], 101, *ins_ocon_grants[0][6:])],
            school_grants,
        ),
    )


def test_durable_capacity_evidence_schema_is_checked_against_sqlserver_catalog_shape():
    columns = {
        "evidence_id": ("tinyint", 1, False),
        "capacity_rows": ("bigint", 8, False),
        "capacity_hash": ("char", 64, False),
        "package_rows": ("bigint", 8, False),
        "package_hash": ("char", 64, False),
        "audit_rows": ("bigint", 8, False),
        "audit_hash": ("char", 64, False),
        "ins_ocon_grant_rows": ("bigint", 8, False),
        "ins_ocon_grant_hash": ("char", 64, False),
        "sch_grant_rows": ("bigint", 8, False),
        "sch_grant_hash": ("char", 64, False),
    }
    expected = {"check_enabled": True, "check_trusted": True, "pk_enabled": True}
    assert rebuild_database.validate_capacity_evidence_schema(
        columns, "([evidence_id]=(1))", ("evidence_id",), **expected
    )
    assert not rebuild_database.validate_capacity_evidence_schema(
        {**columns, "audit_hash": ("varchar", 64, False)},
        "([evidence_id]=(1))",
        ("evidence_id",),
        **expected,
    )
    assert not rebuild_database.validate_capacity_evidence_schema(
        columns, "([evidence_id]=(2))", ("evidence_id",), **expected
    )
    assert not rebuild_database.validate_capacity_evidence_schema(
        columns, "([evidence_id]=(1))", ("evidence_id",), **{**expected, "check_trusted": False}
    )


def test_pregrant_baseline_schema_requires_exact_catalog_shape():
    columns = {
        "baseline_id": ("tinyint", 1, False),
        "pregrant_capacity_hash": ("char", 64, False),
        "snapshot_sha256": ("char", 64, False),
        "capacity_rows": ("bigint", 8, False),
        "package_rows": ("bigint", 8, False),
        "audit_rows": ("bigint", 8, False),
        "capacity_archive_rows": ("bigint", 8, False),
        "snapshot_json": ("nvarchar", -1, False),
    }
    flags = {"check_enabled": True, "check_trusted": True, "pk_enabled": True}
    assert rebuild_database.validate_capacity_baseline_schema(columns, "([baseline_id]=(1))", ("baseline_id",), **flags)
    assert not rebuild_database.validate_capacity_baseline_schema(
        {**columns, "snapshot_json": ("varchar", -1, False)}, "([baseline_id]=(1))", ("baseline_id",), **flags
    )


def test_pregrant_baseline_continues_from_empty_v3_table_without_reconciliation_rerun():
    old_columns = {
        "baseline_id",
        "pregrant_capacity_hash",
        "capacity_rows",
        "package_rows",
        "audit_rows",
        "capacity_archive_rows",
        "snapshot_json",
    }
    assert rebuild_database.capacity_baseline_upgrade_action(old_columns, 0) == "add_snapshot_digest"
    with pytest.raises(RuntimeError, match="lacks its full-snapshot digest"):
        rebuild_database.capacity_baseline_upgrade_action(old_columns, 1)
    assert rebuild_database.capacity_baseline_upgrade_action(set(), 0) == "create"
    assert rebuild_database.capacity_baseline_upgrade_action(old_columns | {"unexpected"}, 0) == "validate_exact_schema"


def test_pregrant_baseline_uses_reconciliation_projection_and_protects_full_timestamp_snapshot():
    from helper.db.capacity_evidence import (
        CAPACITY_BASELINE_PROJECTIONS,
        CAPACITY_RECONCILIATION_PROJECTIONS,
        canonical_sha256,
        combined_capacity_hash,
        reconciliation_capacity_hash,
    )

    created = datetime(2026, 12, 7, 9, 15, 30, 123000)
    edited = datetime(2026, 12, 7, 9, 16, 45, 456000)
    full_rows = {
        "capacity": [(11, 7, created, edited)],
        "packages": [(21, 11, 7, "PSY_ANX", 2, 1, 3, created, edited)],
        "audit": [(31, 7, 11, 21, "PSY_ANX", 2, 1, 1, created, edited)],
        "archives": [(7, None, "capacity", "2341", "retirement_capacity_parent", '{"id":2341}', "a" * 64)],
    }
    narrow_rows = {
        "capacity": [(11, 7)],
        "packages": [(21, 11, 7, "PSY_ANX", 2, 1, 3)],
        "logs": full_rows["audit"],
        "archives": full_rows["archives"],
    }

    class ProjectionCursor:
        def __init__(self, rows):
            self.rows_by_sql = rows
            self.rows = []

        def execute(self, sql):
            self.rows = list(self.rows_by_sql[sql])
            return self

        def fetchall(self):
            return list(self.rows)

        def fetchmany(self, _size):
            rows, self.rows = self.rows, []
            return rows

    query_rows = {query: full_rows[name] for name, query in CAPACITY_BASELINE_PROJECTIONS.items()}
    query_rows.update({query: narrow_rows[name] for name, query in CAPACITY_RECONCILIATION_PROJECTIONS.items()})
    cursor = ProjectionCursor(query_rows)
    rows, narrow_digests, full_digests = rebuild_database.capacity_baseline_snapshot(cursor)
    stored_narrow_hash = combined_capacity_hash(narrow_digests)
    stored_full_hash = canonical_sha256(full_digests)
    counts = (1, 1, 1, 1)

    assert rows["capacity"] == full_rows["capacity"]
    assert narrow_digests["capacity"] == rebuild_database.digest_cursor(
        cursor, CAPACITY_RECONCILIATION_PROJECTIONS["capacity"]
    )
    assert reconciliation_capacity_hash(cursor) == stored_narrow_hash
    assert rebuild_database.capacity_baseline_matches(
        rows,
        narrow_digests,
        full_digests,
        reconciliation_hash=stored_narrow_hash,
        snapshot_hash=stored_full_hash,
        counts=counts,
    )

    changed_balance = dict(full_rows)
    changed_balance["packages"] = [(21, 11, 7, "PSY_ANX", 3, 1, 4, created, edited)]
    changed_cursor = ProjectionCursor(
        {
            **query_rows,
            CAPACITY_BASELINE_PROJECTIONS["packages"]: changed_balance["packages"],
            CAPACITY_RECONCILIATION_PROJECTIONS["packages"]: [(21, 11, 7, "PSY_ANX", 3, 1, 4)],
        }
    )
    changed_rows, changed_narrow, changed_full = rebuild_database.capacity_baseline_snapshot(changed_cursor)
    assert not rebuild_database.capacity_baseline_matches(
        changed_rows,
        changed_narrow,
        changed_full,
        reconciliation_hash=stored_narrow_hash,
        snapshot_hash=stored_full_hash,
        counts=counts,
    )

    changed_timestamp = dict(full_rows)
    changed_timestamp["packages"] = [(21, 11, 7, "PSY_ANX", 2, 1, 3, created, datetime(2026, 12, 7, 9, 17))]
    timestamp_cursor = ProjectionCursor(
        {
            **query_rows,
            CAPACITY_BASELINE_PROJECTIONS["packages"]: changed_timestamp["packages"],
        }
    )
    timestamp_rows, timestamp_narrow, timestamp_full = rebuild_database.capacity_baseline_snapshot(timestamp_cursor)
    assert combined_capacity_hash(timestamp_narrow) == stored_narrow_hash
    assert not rebuild_database.capacity_baseline_matches(
        timestamp_rows,
        timestamp_narrow,
        timestamp_full,
        reconciliation_hash=stored_narrow_hash,
        snapshot_hash=stored_full_hash,
        counts=counts,
    )


def test_v3_postgrant_recovery_validates_exact_grant_delta_and_preserves_history():
    created = datetime(2026, 12, 6, 8, 0)
    grant_edited = datetime(2026, 12, 7, 9, 0)
    original_baseline = {
        "capacity": [(1, 7, created, created)],
        "packages": [(2, 1, 7, "AG", 2, 3, 5, created, created)],
        "audit": [(10, 7, 1, 2, "AG", 2, 3, 1, created, created)],
        "archives": [(7, None, "capacity", "retired", "retirement_capacity_parent", '{"id":9}', "a" * 64)],
    }
    for index, name in enumerate(rebuild_database.PSY, 1):
        original_baseline["packages"].append((100 + index, 1, 7, name, 0, 0, 0, created, created))

    # The durable JSON baseline deserializes timestamps as strings; current
    # pyodbc rows return datetime objects.
    baseline = json.loads(json.dumps(original_baseline, default=str))
    baseline = {name: [tuple(row) for row in rows] for name, rows in baseline.items()}
    current = {name: list(rows) for name, rows in original_baseline.items()}
    current["capacity"].append((50, 8, created, created))
    current_roles = [(7, "ins"), (8, "ocon")]
    package_ids = {(row[2], row[3]): row[0] for row in current["packages"]}
    for user_id, role in current_roles:
        capacity_id = 1 if user_id == 7 else 50
        for index, name in enumerate(rebuild_database.PSY, 1):
            key = (user_id, name)
            if user_id == 7:
                before = next(row for row in baseline["packages"] if row[2:4] == key)
                current["packages"] = [
                    (row[0], row[1], row[2], row[3], 1, 0, 1, row[7], grant_edited) if row[2:4] == key else row
                    for row in current["packages"]
                ]
                package_id = before[0]
            else:
                package_id = 1000 + index
                current["packages"].append(
                    (package_id, capacity_id, user_id, name, 1, 0, 1, grant_edited, grant_edited)
                )
            package_ids[key] = package_id
            current["audit"].append(
                (
                    2000 + user_id * 20 + index,
                    user_id,
                    capacity_id,
                    package_id,
                    name,
                    1,
                    0,
                    1,
                    grant_edited,
                    grant_edited,
                )
            )

    report = rebuild_database.validate_post_grant_capacity_delta(baseline, current, current_roles)
    assert report == {
        "purchasers": 2,
        "grant_packages": 2 * len(rebuild_database.PSY),
        "new_capacity_parents": 1,
        "new_capacity_packages": len(rebuild_database.PSY),
        "new_grant_audit_rows": 2 * len(rebuild_database.PSY),
    }

    changed_balance = {name: list(rows) for name, rows in current.items()}
    changed_balance["packages"][0] = (
        *changed_balance["packages"][0][:4],
        99,
        3,
        102,
        *changed_balance["packages"][0][7:],
    )
    with pytest.raises(RuntimeError, match="Unrelated capacity package changed"):
        rebuild_database.validate_post_grant_capacity_delta(baseline, changed_balance, current_roles)

    deleted_history = {name: list(rows) for name, rows in current.items()}
    deleted_history["audit"].pop(0)
    with pytest.raises(RuntimeError, match="Historical capacity audit rows"):
        rebuild_database.validate_post_grant_capacity_delta(baseline, deleted_history, current_roles)

    extra_grant = {name: list(rows) for name, rows in current.items()}
    extra_grant["audit"].append(current["audit"][1])
    with pytest.raises(RuntimeError, match="Duplicate post-grant audit log"):
        rebuild_database.validate_post_grant_capacity_delta(baseline, extra_grant, current_roles)

    extra_archive = {name: list(rows) for name, rows in current.items()}
    extra_archive["archives"].append((7, None, "capacity", "surprise", "unexpected", "{}", "b" * 64))
    with pytest.raises(RuntimeError, match="capacity archive records changed"):
        rebuild_database.validate_post_grant_capacity_delta(baseline, extra_archive, current_roles)


def test_v3_diagnosis_uses_actual_verified_baseline_snapshot_and_rejects_balance_drift(monkeypatch, capsys):
    from helper.db.capacity_evidence import (
        CAPACITY_BASELINE_PROJECTIONS,
        CAPACITY_RECONCILIATION_PROJECTIONS,
        canonical_sha256,
        combined_capacity_hash,
        reconciliation_digests_from_baseline,
    )

    created = datetime(2026, 12, 6, 8, 0)
    package_updated = datetime(2026, 12, 7, 9, 0)
    audit_created = datetime(2026, 12, 7, 9, 1)
    baseline = {
        "capacity": [(101, 7, created, created)],
        "packages": [
            (201 + index, 101, 7, name, 0, 0, 0, created, created) for index, name in enumerate(rebuild_database.PSY)
        ],
        "audit": [(1, 7, 101, 900, "AG", 2, 3, 1, created, created)],
        "archives": [(7, None, "capacity", "retired", "retirement_capacity_parent", '{"id":9}', "a" * 64)],
    }
    current = {name: list(rows) for name, rows in baseline.items()}
    current["packages"] = [
        (row[0], row[1], row[2], row[3], 1, 0, 1, row[7], package_updated) for row in baseline["packages"]
    ]
    current["audit"].extend(
        (100 + index, 7, 101, row[0], row[3], 1, 0, 1, audit_created, audit_created)
        for index, row in enumerate(current["packages"])
    )
    baseline_digest = {name: rebuild_database.digest_records(rows) for name, rows in baseline.items()}
    narrow_digest = reconciliation_digests_from_baseline(baseline)
    reconciliation_hash = combined_capacity_hash(narrow_digest)
    full_hash = canonical_sha256(baseline_digest)
    counts = (1, len(rebuild_database.PSY), 1, 1)
    snapshot_json = json.dumps(baseline, separators=(",", ":"), default=str)
    stored_row = (reconciliation_hash, full_hash, *counts, snapshot_json)
    projection_rows = {query: baseline[name] for name, query in CAPACITY_BASELINE_PROJECTIONS.items()}
    projection_rows.update(
        {
            query: [tuple(row[index] for index in indexes) for row in baseline[name]]
            for name, query in CAPACITY_RECONCILIATION_PROJECTIONS.items()
            for indexes in [
                {"capacity": (0, 1), "packages": (0, 1, 2, 3, 4, 5, 6), "logs": None, "archives": None}[name]
            ]
            if indexes is not None
        }
    )
    projection_rows[CAPACITY_RECONCILIATION_PROJECTIONS["logs"]] = baseline["audit"]
    projection_rows[CAPACITY_RECONCILIATION_PROJECTIONS["archives"]] = baseline["archives"]
    current_projection_rows = {query: current[name] for name, query in CAPACITY_BASELINE_PROJECTIONS.items()}
    current_projection_rows.update(
        {
            CAPACITY_RECONCILIATION_PROJECTIONS["capacity"]: [(row[0], row[1]) for row in current["capacity"]],
            CAPACITY_RECONCILIATION_PROJECTIONS["packages"]: [tuple(row[:7]) for row in current["packages"]],
            CAPACITY_RECONCILIATION_PROJECTIONS["logs"]: current["audit"],
            CAPACITY_RECONCILIATION_PROJECTIONS["archives"]: current["archives"],
        }
    )

    class FakeCursor:
        def __init__(self, state):
            self.state = state
            self.rows = []

        def execute(self, sql, *_params):
            normalized = " ".join(sql.casefold().split())
            if "from sys.columns c" in normalized:
                self.rows = [
                    ("baseline_id", "tinyint", 1, False),
                    ("pregrant_capacity_hash", "char", 64, False),
                    ("snapshot_sha256", "char", 64, False),
                    ("capacity_rows", "bigint", 8, False),
                    ("package_rows", "bigint", 8, False),
                    ("audit_rows", "bigint", 8, False),
                    ("capacity_archive_rows", "bigint", 8, False),
                    ("snapshot_json", "nvarchar", -1, False),
                ]
            elif "from sys.check_constraints" in normalized:
                self.rows = [("([baseline_id]=(1))", False, False)]
            elif "from sys.key_constraints" in normalized:
                self.rows = [("baseline_id", False)]
            elif "from dbo.rebuild_capacity_baseline where baseline_id=1" in normalized:
                self.rows = [stored_row]
            elif normalized.startswith("select capacity_after_hash from dbo.account_reconciliation_evidence"):
                self.rows = [(reconciliation_hash,)]
            elif sql in current_projection_rows:
                self.rows = list(current_projection_rows[sql])
            elif sql in projection_rows:
                self.rows = list(projection_rows[sql])
            elif normalized.startswith("select user_id,role from dbo.users"):
                self.rows = [(7, "ins")]
            elif normalized.startswith("select u.user_id,u.role,p.package_name"):
                self.rows = [
                    (7, "ins", row[3], row[0], row[1], 7, row[4], row[5], row[6]) for row in current["packages"]
                ]
            elif normalized.startswith("select l.user_id,l.package_name,l.capacity_id"):
                self.rows = [
                    (row[1], row[4], row[2], row[3], row[5], row[6], row[7])
                    for row in current["audit"]
                    if row[4] in rebuild_database.PSY and row[7] == 1
                ]
            else:
                raise AssertionError(f"Unexpected fake SQL: {sql}")
            return self

        def fetchall(self):
            return list(self.rows)

        def fetchone(self):
            return self.rows[0] if self.rows else None

        def fetchmany(self, _size):
            rows, self.rows = self.rows, []
            return rows

        def close(self):
            pass

    class FakeConnection:
        def __init__(self, state):
            self.state = state

        def cursor(self):
            return FakeCursor(self.state)

    conn = FakeConnection(current)
    monkeypatch.setattr(rebuild_database, "markers", lambda _cursor: rebuild_database.post_grant_checkpoint_markers())
    monkeypatch.setattr(
        rebuild_database,
        "legacy_duplicate_snapshot",
        lambda _cursor: {
            "phone_groups": rebuild_database.EXPECTED_PHONE_GROUPS,
            "setting_groups": {rebuild_database.EXPECTED_SETTING_GROUP},
        },
    )
    monkeypatch.setattr(rebuild_database, "validate_post_account_inventory", lambda *_args, **_kwargs: None)
    monkeypatch.setattr("helper.db.account_reconciliation.verify_sql_reconciliation", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        rebuild_database, "exists", lambda _cursor, table: table == rebuild_database.CAPACITY_EVIDENCE_TABLE
    )
    monkeypatch.setattr(rebuild_database, "scalar", lambda _cursor, _sql, *_args: 0)

    verified = rebuild_database.verify_capacity_baseline(conn, require_live_pregrant=False)
    assert set(verified["snapshot"]) == {"capacity", "packages", "audit", "archives"}
    assert isinstance(verified["snapshot"]["capacity"][0][2], str)
    report = rebuild_database.diagnose_post_grant_checkpoint(conn, compatibility_enabled=True)
    assert report["status"] == "POST_GRANT_RECOVERY_VALIDATED_NO_WRITES"
    assert report["writes_performed"] is False
    output = capsys.readouterr().out
    assert '"snapshot":' not in output
    assert '"capacity":' not in output

    current["packages"][0] = (*current["packages"][0][:4], 2, 0, 2, current["packages"][0][7], package_updated)
    current_projection_rows[CAPACITY_RECONCILIATION_PROJECTIONS["packages"]] = [
        tuple(row[:7]) for row in current["packages"]
    ]
    with pytest.raises(RuntimeError, match="exact migration delta"):
        rebuild_database.diagnose_post_grant_checkpoint(conn, compatibility_enabled=True)


def test_purchase_migration_stops_on_duplicate_entitlements_without_deleting():
    sql = (ROOT / "helper/db/migrations/2026_12_02_purchase_orders.sql").read_text(encoding="utf-8")
    assert "GROUP BY [user_id], [package_name]" in sql
    assert "HAVING COUNT_BIG(*) > 1" in sql
    assert "THROW 51000" in sql
    assert not re.search(r"(?im)^\s*DELETE\s+FROM\s+\[dbo\]\.\[capacity_package\]", sql)


def test_purchase_index_guard_uses_valid_tsql_if_block():
    sql = (ROOT / "helper/db/migrations/2026_12_02_purchase_orders.sql").read_text(encoding="utf-8")
    guard = sql.split("IF @capacity_index_id IS NOT NULL AND (", 1)[1]
    guard = guard.split("IF @capacity_index_id IS NULL", 1)[0]
    assert re.search(r"\)\s*BEGIN\s*;THROW 51004, '[^']+', 1;\s*END;\s*$", guard)


def test_reviewed_capacity_repair_is_targeted_and_rejects_unknown_rows():
    sql = (ROOT / "helper/db/repair_reviewed_capacity_duplicates.sql").read_text(encoding="utf-8")
    assert "DECLARE @ExpectedDatabase sysname = N'AGB2B_REHEARSAL_COPY'" in sql
    assert "DB_NAME()<>@ExpectedDatabase" in sql
    assert "@ExpectedDatabase NOT IN (N'AGB2B_REHEARSAL_COPY',N'AGB2B_COPY')" in sql
    assert "@ExpectedDatabase=N'AGB2B'" in sql
    assert "DECLARE @Apply bit = 0" in sql
    assert "Unexpected duplicate parents elsewhere" in sql
    assert "Unexpected duplicate packages elsewhere" in sql
    assert "Duplicate package rows differ from inspected evidence" in sql
    assert "Historical capacity log found; review before repair" in sql
    assert "preserve_sum" in sql


def test_both_reviewed_repair_batches_bind_only_the_central_authorized_copy_target(monkeypatch):
    monkeypatch.setattr(rebuild_database, "TARGET", "AGB2B_COPY")
    capacity_sql = (ROOT / "helper/db/repair_reviewed_capacity_duplicates.sql").read_text(encoding="utf-8-sig")
    generated_capacity = rebuild_database.bind_repair_sql_target(capacity_sql)
    generated_setting = rebuild_database.reviewed_setting_repair_batch(True)
    generated_batches = dict((name, sql) for name, sql, _params in rebuild_database.generated_sql_syntax_batches(True))
    assert "N'AGB2B_COPY'" in generated_batches["reviewed_capacity_repair"]
    assert "N'AGB2B_COPY'" in generated_batches["reviewed_setting_repair"]
    for sql in (generated_capacity, generated_setting):
        assert "DECLARE @ExpectedDatabase sysname = N'AGB2B_COPY'" in sql
        assert "DB_NAME()<>@ExpectedDatabase" in sql
        assert "@ExpectedDatabase NOT IN (N'AGB2B_REHEARSAL_COPY',N'AGB2B_COPY')" in sql
        assert "@ExpectedDatabase=N'AGB2B'" in sql
        assert "N'AGB2B_REHEARSAL_COPY'; -- central runner binds" not in sql

    monkeypatch.setattr(rebuild_database, "TARGET", "AGB2B")
    with pytest.raises(RuntimeError, match="explicitly authorized"):
        rebuild_database.bind_repair_sql_target(capacity_sql)
    with pytest.raises(RuntimeError, match="explicitly authorized"):
        rebuild_database.reviewed_setting_repair_batch(True)


def test_capacity_repair_executes_bound_preview_and_preserve_sum_batches(monkeypatch):
    monkeypatch.setattr(rebuild_database, "TARGET", "AGB2B_COPY")
    reviewed = (rebuild_database.EXPECTED_PARENT_GROUPS, rebuild_database.EXPECTED_PACKAGE_GROUPS)
    duplicate_snapshots = iter((reviewed, (set(), set())))
    batches = []
    monkeypatch.setattr(rebuild_database, "duplicate_groups", lambda _cur: next(duplicate_snapshots))
    monkeypatch.setattr(rebuild_database, "markers", lambda _cur: set())
    monkeypatch.setattr(rebuild_database, "execute_batch", lambda _conn, sql: batches.append(sql))
    rebuild_database.repair(_FakeRunnerConnection())
    assert len(batches) == 2
    assert all("DECLARE @ExpectedDatabase sysname = N'AGB2B_COPY'" in sql for sql in batches)
    assert "DECLARE @Apply bit = 0;" in batches[0]
    assert "DECLARE @Apply bit = 1;" in batches[1]
    assert "DECLARE @SclPolicy nvarchar(20) = N'preserve_sum';" in batches[1]


def test_fresh_creator_includes_payment_and_purchase_prerequisites():
    assert {"payment", "payment_log", "product", "quiz_labels"} <= set(DEFAULT_TABLES)
    assert {"payment", "payment_log", "product", "quiz_labels"} <= set(TABLE_DEFINITIONS)
    sql = (ROOT / "helper/db/migrations/2026_12_02_purchase_orders.sql").read_text(encoding="utf-8")
    for name in (
        "purchase_order",
        "purchase_order_item",
        "payment_attempt",
        "payment_verification",
        "capacity_allocation",
        "trg_purchase_order_item_immutable",
        "trg_purchase_order_no_delete",
    ):
        assert name in sql


def test_fresh_creator_covers_all_model_tables():
    purchase_tables = {
        "purchase_order",
        "purchase_order_item",
        "payment_attempt",
        "payment_verification",
        "capacity_allocation",
    }
    # NAMA tables are created by their own staged migration (helper/db/nama_migration.py).
    from helper.db.nama_migration import EXTRA_TABLES
    from helper.db.nama_migration import TABLES as NAMA_TABLES

    NAMA_TABLES = {**NAMA_TABLES, **EXTRA_TABLES}
    staged = purchase_tables | set(NAMA_TABLES)
    assert set(Base.metadata.tables) - staged == set(TABLE_DEFINITIONS)
    assert set(Base.metadata.tables) <= set(DEFAULT_TABLES) | staged
    definitions = {**TABLE_DEFINITIONS, **NAMA_TABLES}
    for table_name, table in Base.metadata.tables.items():
        if table_name in purchase_tables:
            continue
        ddl_columns = {
            first or second
            for first, second in re.findall(
                r"^\s*(?:\[([^]]+)\]|([A-Za-z_][A-Za-z0-9_]*))\s+"
                r"(?:BIGINT|INT|INTEGER|VARCHAR|NVARCHAR|BIT|DATETIME|DATETIME2|FLOAT|TEXT|DECIMAL|DATE|VARBINARY)",
                definitions[table_name],
                re.IGNORECASE | re.MULTILINE,
            )
        }
        assert {column.name for column in table.columns} <= ddl_columns, table_name


def test_pinned_sqlserver_payment_bit_predicate_is_equality():
    source = (ROOT / "services/purchase_orders.py").read_text(encoding="utf-8")
    assert "PaymentVerification.verified == true()" in source
    assert "verified_payment_predicate()" in source


def test_rebuild_stages_repair_and_purchase_before_batched_quiz_backfill():
    module = ast.parse((ROOT / "helper/db/rebuild_database.py").read_text(encoding="utf-8"))
    continuation = next(
        node
        for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "continue_after_account_reconciliation"
    )
    calls = sorted(ast.walk(continuation), key=lambda item: getattr(item, "lineno", 0))
    stages = []
    for node in calls:
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id == "run_script" and len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
            stages.append(node.args[1].value)
        elif node.func.id in {"repair_reviewed_setting", "ensure_remaining_application_schema", "run_quiz_backfill"}:
            stages.append(node.func.id)
    positions = [
        stages.index("live_migration.py"),
        stages.index("repair_reviewed_setting"),
        stages.index("ensure_remaining_application_schema"),
        stages.index("run_quiz_backfill"),
    ]
    assert positions == sorted(positions)
    checkpoint = set(
        rebuild_database.LIVE_MARKERS
        + (
            rebuild_database.REPAIR,
            rebuild_database.STARTED,
            rebuild_database.PREPARED,
            rebuild_database.ACCOUNT_RECONCILIATION,
        )
    )
    rebuild_database.validate_pre_grant_checkpoint(checkpoint)
    with pytest.raises(RuntimeError, match="pre-grant checkpoint"):
        rebuild_database.validate_pre_grant_checkpoint(checkpoint | {rebuild_database.GRANTS[0]})


@pytest.mark.parametrize("legacy", [True, False])
def test_reviewed_capacity_preflight_accepts_legacy_and_architecture_schema(legacy):
    package_columns = {
        "capacity_package_id",
        "capacity_id",
        "user_id",
        "package_name",
        "allowed",
        "used",
        "created_time",
        "edited_time",
    }
    if not legacy:
        package_columns.add("total_allowed")
    parent_map = {old: user for user, old, keep in PARENT_REPAIR_MAP}
    parent_map.update({keep: user for user, old, keep in PARENT_REPAIR_MAP})
    parents = [ParentRow(row_id, user_id) for row_id, user_id in parent_map.items()]
    package_map = {}
    for user_id, old, keep, old_parent, keep_parent, package_name in PACKAGE_REPAIR_MAP:
        allowed = int(package_name == "SCL")
        for row_id, parent_id in ((old, old_parent), (keep, keep_parent)):
            package_map[row_id] = PackageRow(
                row_id,
                parent_id,
                user_id,
                package_name,
                allowed,
                0,
                "2024-01-01",
                "2024-01-02",
                allowed if not legacy else None,
            )
    result = validate_reviewed_snapshot(
        columns={
            "capacity": {"capacity_id", "user_id"},
            "capacity_package": package_columns,
            "users": {"user_id", "role"},
            "capacity_logs": {"capacity_id", "capacity_package_id", "user_id", "package_name"},
        },
        parent_rows=parents,
        package_rows=list(package_map.values()),
        roles={1684: "wCon" if legacy else "ocon", 3896: "wCon" if legacy else "ocon"},
        duplicate_groups=expected_duplicate_groups(),
        relevant_logs=[],
    )
    assert result["scl_preserve_sum"] == {1684: 2, 3896: 4}
    assert result["total_allowed_present"] is not legacy


def test_reviewed_capacity_preflight_rejects_unmapped_or_logged_duplicates():
    with pytest.raises(RuntimeError, match="Unreviewed capacity duplicate groups"):
        validate_reviewed_snapshot(
            columns={},
            parent_rows=[],
            package_rows=[],
            roles={},
            duplicate_groups=({(9001, 2)}, set()),
            relevant_logs=[],
        )


# -- one full quiz verification per unchanged run --------------------------------------------


def _reuse_world(monkeypatch, digests):
    """``digests`` maps a table tuple to its current digest; tests mutate it to simulate writes."""
    scripts = []
    monkeypatch.setattr(rebuild_database, "run_script", lambda _server, name, *args: scripts.append((name, args[0])))
    monkeypatch.setattr(rebuild_database, "_fingerprint", lambda _cur, tables: digests[tuple(tables)])
    monkeypatch.setattr(rebuild_database, "_QUIZ_VERIFIED", {})
    monkeypatch.setattr(rebuild_database, "_QUIZ_PLAN_CACHE", {})
    monkeypatch.delenv("AG_QUIZ_BATCH_SIZE", raising=False)
    return scripts


TARGET = rebuild_database.QUIZ_TARGET_TABLES
SOURCE = rebuild_database.QUIZ_SOURCE_TABLES
COUNTS = (66390, 5223792, 1, 30)


def test_full_quiz_verification_runs_once_while_the_quiz_tables_are_unchanged(monkeypatch, capsys):
    scripts = _reuse_world(monkeypatch, {TARGET: "d1"})
    assert rebuild_database.verify_quiz_target("sql", object(), COUNTS) == "verified"
    assert rebuild_database.verify_quiz_target("sql", object(), COUNTS) == "reused"
    assert rebuild_database.verify_quiz_target("sql", object(), COUNTS) == "reused"
    assert scripts == [("migrate_quiz_answers.py", "--verify-only")]
    assert "QUIZ_VERIFY_REUSED" in capsys.readouterr().out


def test_any_quiz_table_change_forces_a_new_full_verification(monkeypatch):
    digests = {TARGET: "d1"}
    scripts = _reuse_world(monkeypatch, digests)
    rebuild_database.verify_quiz_target("sql", object(), COUNTS)
    digests[TARGET] = "d2"  # one answer changed
    assert rebuild_database.verify_quiz_target("sql", object(), COUNTS) == "verified"
    assert rebuild_database.verify_quiz_target("sql", object(), (66390, 5223791, 1, 30)) == "verified"
    assert len(scripts) == 3


def test_an_undigestable_table_is_never_reused(monkeypatch):
    scripts = _reuse_world(monkeypatch, {TARGET: None})
    for _ in range(2):
        assert rebuild_database.verify_quiz_target("sql", object(), COUNTS) == "verified"
    assert len(scripts) == 2


def test_a_table_changing_during_verification_is_never_cached(monkeypatch):
    digests = {TARGET: "d1"}
    _reuse_world(monkeypatch, digests)

    def script(_server, name, *args):
        digests[TARGET] = "changed-meanwhile"

    monkeypatch.setattr(rebuild_database, "run_script", script)
    rebuild_database.verify_quiz_target("sql", object(), COUNTS)
    assert rebuild_database.verify_quiz_target("sql", object(), COUNTS) == "verified"


def test_quiz_plan_source_scan_is_reused_only_for_an_unchanged_legacy_table(monkeypatch, capsys):
    digests = {SOURCE: "s1"}
    _reuse_world(monkeypatch, digests)
    scans = []
    monkeypatch.setattr(rebuild_database, "_quiz_plan_scan", lambda _cur: scans.append(1) or (5, 9, 1, 0))
    assert rebuild_database.quiz_plan(object()) == (5, 9, 1, 0)
    assert rebuild_database.quiz_plan(object()) == (5, 9, 1, 0)
    digests[SOURCE] = "s2"
    rebuild_database.quiz_plan(object())
    digests[SOURCE] = None
    rebuild_database.quiz_plan(object())
    rebuild_database.quiz_plan(object())
    assert len(scans) == 4
    assert "QUIZ_PLAN_REUSED" in capsys.readouterr().out


class _DigestCursor:
    """Returns (chunk, count, sha256) rows and then the table's total row count."""

    def __init__(self, tables):
        self.tables, self.sql, self.pending = tables, [], None

    def execute(self, sql):
        self.sql.append(sql)
        table = next(name for name in self.tables if f"FROM dbo.{name};" in sql)
        self.pending = self.tables[table]
        return self

    def fetchall(self):
        return self.pending["chunks"]

    def nextset(self):
        return True

    def fetchone(self):
        return (self.pending["total"],)


def _digest(chunks, total=None):
    rows = [(index, count, bytes([value]) * 32) for index, (count, value) in enumerate(chunks)]
    total = sum(count for count, _ in chunks) if total is None else total
    tables = {name: {"chunks": rows, "total": total} for name in TARGET}
    return rebuild_database._fingerprint(_DigestCursor(tables), TARGET)


def test_quiz_digest_changes_with_any_range_hash_or_count():
    base = _digest([(5000, 1), (5000, 2)])
    assert base == _digest([(5000, 1), (5000, 2)])
    assert len(base) == 64
    assert base != _digest([(5000, 1), (5000, 3)])  # one row in range 1 changed
    assert base != _digest([(5000, 1), (4999, 2)])
    assert base != _digest([(5000, 2), (5000, 1)])


def test_quiz_digest_refuses_rows_it_cannot_cover():
    assert _digest([(5000, 1)], total=5001) is None  # e.g. NULL or negative keys outside every range
    tables = {name: {"chunks": [(None, 1, b"x" * 32)], "total": 1} for name in TARGET}
    assert rebuild_database._fingerprint(_DigestCursor(tables), TARGET) is None


@pytest.mark.parametrize("table", ["quiz_answer", "quiz_attempt", "quiz_question_answer"])
def test_quiz_digest_sql_hashes_every_column_with_sha256(table):
    sql = rebuild_database.quiz_digest_sql(table)
    assert "CHECKSUM" not in sql.upper()
    assert sql.count("HASHBYTES('SHA2_256'") >= 2
    for column in rebuild_database._QUIZ_DIGEST_TABLES[table][2]:
        assert f"t.{column}" in sql
    assert "ORDER BY 1" in sql and "FOR XML PATH('')" in sql


def test_backfill_has_no_separate_dry_run_and_verifies_once(monkeypatch):
    scripts = _reuse_world(monkeypatch, {TARGET: "d1"})
    monkeypatch.setattr(rebuild_database, "scalar", lambda _cur, _sql: 0)  # empty destination
    assert rebuild_database.run_quiz_backfill("sql", object(), (10, 20, 1, 0)) == "backfilled_or_resumed"
    assert scripts == [("migrate_quiz_answers.py", "--apply"), ("migrate_quiz_answers.py", "--verify-only")]


@pytest.mark.parametrize("value", ["0", "501", "abc"])
def test_quiz_batch_size_is_bounded(monkeypatch, value):
    monkeypatch.setenv("AG_QUIZ_BATCH_SIZE", value)
    with pytest.raises(RuntimeError):
        rebuild_database.batch_options()
