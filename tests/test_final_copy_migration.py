from __future__ import annotations

import copy
import json
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from helper.db import final_copy_migration as final_copy

KEY = b"offline-test-only-key-with-32-bytes-minimum"


@pytest.mark.parametrize(
    ("target", "configured"),
    [
        ("AGB2B", "AGB2B"),
        ("AGB2B_REHEARSAL_COPY", "AGB2B_REHEARSAL_COPY"),
        ("OTHER", "OTHER"),
        ("AGB2B_COPY", "AGB2B"),
    ],
)
def test_final_copy_target_guard_rejects_production_rehearsal_and_mismatch(target, configured):
    with pytest.raises(final_copy.FinalCopyPreflightError):
        final_copy.validate_final_copy_target(target, configured)


def test_final_copy_target_guard_requires_exact_copy_database():
    final_copy.validate_final_copy_target("AGB2B_COPY", "AGB2B_COPY")
    with pytest.raises(final_copy.FinalCopyPreflightError):
        final_copy.validate_connected_identity("sql-copy", "AGB2B", "sql-copy", "AGB2B_COPY")
    with pytest.raises(final_copy.FinalCopyPreflightError):
        final_copy.validate_connected_identity("wrong-server", "AGB2B_COPY", "sql-copy", "AGB2B_COPY")


def test_cli_has_no_apply_mode(monkeypatch):
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    with pytest.raises(SystemExit):
        final_copy.parse_args(
            [
                "--apply",
                "--target-database",
                "AGB2B_COPY",
                "--expected-server",
                "copy-server",
                "--output",
                "inventory.json",
            ]
        )


def test_duplicate_phone_inventory_is_private_but_identifies_exact_accounts():
    groups = final_copy.duplicate_phone_groups(
        [(10, "ins", "+1000", "pw-A"), (11, "sch", "+1000", "pw-B"), (12, "ocon", "+2000", "pw-C")],
        KEY,
    )
    assert groups == [
        {
            "user_ids": [10, 11],
            "account_count": 2,
            "phone_hmac_sha256": final_copy.private_fingerprint(KEY, "+1000"),
        }
    ]
    encoded = json.dumps(groups)
    assert "+1000" not in encoded
    assert "pw-A" not in encoded


def test_sql_phone_duplicate_inventory_uses_database_equality_semantics():
    class FakeCursor:
        def __init__(self):
            self.parameters = []

        def execute(self, sql, *params):
            self.parameters.append((sql, params))
            self.rows = [("Phone-A", 2)] if "GROUP BY phone" in sql else [(30,), (31,)]
            return self

        def fetchall(self):
            return self.rows

    cursor = FakeCursor()
    groups = final_copy.duplicate_phone_groups_from_sql(cursor, KEY)
    assert groups == [
        {
            "user_ids": [30, 31],
            "account_count": 2,
            "phone_hmac_sha256": final_copy.private_fingerprint(KEY, "Phone-A"),
        }
    ]
    assert cursor.parameters[1][1] == ("Phone-A",)
    assert "GROUP BY phone" in cursor.parameters[0][0]


def test_json_reference_scanners_distinguish_user_values_from_setting_id_keys():
    payload = {"owner": 18, "settings": [{"setting_id": "1072"}, {"settingId": 1073}]}
    assert final_copy._possible_json_ids(payload, {18, 1072, 1073}) == {18, 1072, 1073}
    assert final_copy._possible_json_setting_ids(payload, {1072, 1073}) == {1072, 1073}
    assert final_copy._possible_json_setting_ids({"setting_id": 9999}, {1072, 1073}) == set()


def test_entitlement_contract_grants_sixteen_on_signup_and_only_fourteen_psy_to_existing():
    packages = ("AG", "SCL", *(f"PSY_{index:02}" for index in range(14)))
    psy = tuple(value for value in packages if value.startswith("PSY_"))
    for role in ("ins", "sch", "ocon"):
        assert final_copy.signup_capacity_packages(role, packages) == tuple(sorted(packages))
        existing = final_copy.existing_account_migration_packages(role, psy)
        assert existing == tuple(sorted(psy))
        assert "AG" not in existing and "SCL" not in existing
    assert final_copy.signup_capacity_packages("stu", packages) == ()
    assert final_copy.existing_account_migration_packages("con", psy) == ()


def test_legacy_quiz_projection_supplies_missing_kind_and_owner_columns():
    class FakeCursor:
        def execute(self, sql, *_params):
            self.sql = sql
            return self

        def fetchall(self):
            return [
                ("user_id", "int", 4, 10, 0, False, False),
                ("quiz_id", "int", 4, 10, 0, False, False),
                ("answers", "nvarchar", -1, 0, 0, True, False),
                ("state", "int", 4, 10, 0, False, False),
                ("created_time", "datetime", 8, 23, 3, True, False),
                ("edited_time", "datetime", 8, 23, 3, True, False),
            ]

    sql = final_copy._quiz_source_sql(FakeCursor())
    assert "CAST('AG' AS varchar(25)) AS quiz_kind" in sql
    assert "CAST(NULL AS int) AS ins_id" in sql
    assert "CAST(NULL AS int) AS con_id" in sql
    assert "ORDER BY user_id,UPPER(COALESCE(NULLIF(CAST('AG' AS varchar(25)),''),'AG')),quiz_id" in sql


def test_legacy_setting_inventory_groups_without_package_column_and_preserves_null_keys():
    class Result:
        def __init__(self, rows=()):
            self.rows = list(rows)

        def fetchall(self):
            return self.rows

        def fetchone(self):
            return self.rows[0] if self.rows else None

        def fetchmany(self, _size):
            rows, self.rows = self.rows, []
            return rows

    class FakeCursor:
        def __init__(self):
            self.queries = []

        def execute(self, sql, *_params):
            self.queries.append(sql)
            if "SELECT OBJECT_ID" in sql:
                return Result([("object",)])
            if "SELECT c.name,TYPE_NAME" in sql:
                return Result(
                    [
                        ("setting_id", "int", 4, 10, 0, False, True),
                        ("user_id", "int", 4, 10, 0, True, False),
                        ("quiz_id", "int", 4, 10, 0, True, False),
                        ("description", "nvarchar", -1, 0, 0, True, False),
                        ("voice", "nvarchar", -1, 0, 0, True, False),
                        ("editor_id", "int", 4, 10, 0, True, False),
                    ]
                )
            if "GROUP BY user_id,quiz_id HAVING COUNT_BIG(*)>1" in sql:
                return Result([(None, None, 2, 2)])
            if "SELECT [setting_id],[user_id],[quiz_id],[description],[voice],[editor_id]" in sql:
                return Result([(8, None, 2, "same", "voice", None), (9, None, 2, "same", "voice", None)])
            if "FROM [dbo].[setting] ORDER BY" in sql:
                return Result([(8, None, 2, "same", "voice", None), (9, None, 2, "same", "voice", None)])
            if "FROM sys.tables t JOIN sys.schemas" in sql:
                return Result([])
            if "SELECT setting_id FROM dbo.setting" in sql:
                return Result([(8,), (9,)])
            if "sys.sql_expression_dependencies" in sql:
                return Result([])
            if "FROM sys.triggers tr" in sql:
                return Result([])
            raise AssertionError(f"Unexpected query: {sql}")

    cursor = FakeCursor()
    inventory = final_copy._setting_inventory(cursor, KEY)
    assert "GROUP BY user_id,quiz_id" in cursor.queries[2]
    assert "CAST(NULL AS nvarchar(50))" in cursor.queries[2]
    assert inventory["duplicate_groups"] == [
        {"user_id": None, "package_name": None, "quiz_id": 2, "row_count": 2, "setting_ids": [8, 9]}
    ]
    assert len(inventory["setting_summaries"]) == 2


def test_legacy_quiz_inventory_plans_dynamic_counts_duplicates_and_skips_without_writes():
    class Result:
        def __init__(self, rows=()):
            self.rows = list(rows)

        def fetchone(self):
            return self.rows[0] if self.rows else None

        def fetchall(self):
            return self.rows

    class IterableQuizRow(SimpleNamespace):
        def __iter__(self):
            return iter(
                (
                    self.user_id,
                    self.quiz_id,
                    self.quiz_kind,
                    self.answers,
                    self.state,
                    self.ins_id,
                    self.con_id,
                    self.created_time,
                    self.edited_time,
                )
            )

    source_rows = [
        IterableQuizRow(
            user_id=41,
            quiz_id=7,
            quiz_kind="AG",
            answers='{"1":"yes","2":2}',
            state=1,
            ins_id=None,
            con_id=None,
            created_time=datetime(2026, 1, 1),
            edited_time=datetime(2026, 1, 2),
        ),
        IterableQuizRow(
            user_id=41,
            quiz_id=7,
            quiz_kind="AG",
            answers='{"1":"yes","2":2}',
            state=1,
            ins_id=None,
            con_id=None,
            created_time=datetime(2026, 1, 1),
            edited_time=datetime(2026, 1, 2),
        ),
        IterableQuizRow(
            user_id=42,
            quiz_id=8,
            quiz_kind="AG",
            answers="{}",
            state=1,
            ins_id=None,
            con_id=None,
            created_time=None,
            edited_time=None,
        ),
    ]

    class FakeCursor:
        def __init__(self):
            self.executed = []

        def execute(self, sql, *params):
            self.executed.append(sql)
            if "SELECT OBJECT_ID" in sql:
                table = params[0].split(".")[-1]
                return Result([(1 if table == "quiz_answer" else None,)])
            if "FROM sys.columns" in sql:
                return Result(
                    [
                        (name, "nvarchar", -1, 0, 0, True, False)
                        for name in ("user_id", "quiz_id", "answers", "state", "created_time", "edited_time")
                    ]
                )
            if "FROM dbo.quiz_answer" in sql:
                assert "CAST('AG' AS varchar(25)) AS quiz_kind" in sql
                return Result(source_rows)
            if "FROM OPENJSON" in sql:
                payload = json.loads(params[0])
                return Result([(len(payload), 0)])
            raise AssertionError(f"Unexpected query: {sql}")

    cursor = FakeCursor()
    inventory = final_copy._quiz_inventory(cursor, KEY)
    assert inventory["source_rows"] == 3
    assert inventory["attempts"] == 1
    assert inventory["answers"] == 2
    assert inventory["skipped"] == 1
    assert inventory["duplicate_excess"] == 1
    assert inventory["duplicate_groups"] == [{"key": [41, "AG", 7], "source_rows": 2}]
    assert inventory["skipped_groups"] == [{"key": [42, "AG", 8], "source_rows": 1}]
    assert inventory["target_integrity"] == "target_tables_missing"
    assert not any(
        sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "ALTER", "CREATE")) for sql in cursor.executed
    )


def test_approval_is_bound_to_all_fresh_inventory_sections_and_required_findings():
    inventory = {
        "target_database": "AGB2B_COPY",
        "users": {"phone_duplicate_groups": [{"user_ids": [20, 21]}]},
        "profiles": {"ins": {"row_count": 1}},
        "references": {"conventional_and_fk": [], "possible_json": []},
        "capacity": {"duplicate_parents": [], "duplicate_packages": [], "invalid_counters": 0},
        "settings": {"duplicate_groups": [{"user_id": 21, "quiz_id": 4}]},
        "migration_markers": ["legacy_marker"],
        "quiz": {"attempts": 2, "answers": 3, "target_integrity": "empty_destination"},
        "schemas": {"product": "table_missing", "purchase": {"status": "tables_missing"}},
        "write_execution_enabled": False,
    }
    inventory["preview_sha256"] = final_copy.inventory_digest(inventory)
    manifest = final_copy.approval_manifest_template(inventory)
    assert manifest["approval_status"] == "NOT_APPROVED"
    assert set(manifest["required_findings"]["phone_decisions"]) == {final_copy._decision_id("phone-group", [20, 21])}
    manifest.update(approval_status="APPROVED", approved_by="database-owner", approved_at_utc="2026-12-08T10:00:00Z")
    manifest["reviewed_findings"] = {
        key: final_copy.sha256(value)
        for key, value in inventory.items()
        if key in {"users", "profiles", "references", "capacity", "settings", "migration_markers", "quiz", "schemas"}
    }
    for category, finding_ids in manifest["required_findings"].items():
        manifest[category] = [
            {
                "finding_id": finding_id,
                "decision": "preserve_for_manual_resolution",
                "operator": "database-owner",
                "evidence": "Reviewed individually; no automatic change approved.",
            }
            for finding_id in finding_ids
        ]
    manifest["quiz_inventory_decision"] = {
        "decision": "reviewed_no_backfill_approval",
        "operator": "database-owner",
        "evidence": "Fresh source and target inventory reviewed.",
    }
    manifest["product_payment_schema_decision"] = {
        "decision": "schema_gap_reviewed",
        "operator": "database-owner",
        "evidence": "Fresh catalog compared with canonical DDL.",
    }
    final_copy.validate_approval_manifest(manifest, inventory)

    changed = copy.deepcopy(manifest)
    changed["preview_sha256"] = "0" * 64
    with pytest.raises(final_copy.FinalCopyPreflightError, match="bound to this exact inventory"):
        final_copy.validate_approval_manifest(changed, inventory)

    missing_phone_decision = copy.deepcopy(manifest)
    missing_phone_decision["phone_decisions"] = []
    with pytest.raises(final_copy.FinalCopyPreflightError, match="every and only anomalous"):
        final_copy.validate_approval_manifest(missing_phone_decision, inventory)

    auto_reused = copy.deepcopy(manifest)
    auto_reused["phone_decisions"][0]["decision"] = "reuse_rehearsal"
    with pytest.raises(final_copy.FinalCopyPreflightError, match="automatically apply"):
        final_copy.validate_approval_manifest(auto_reused, inventory)


def test_snapshot_connection_checks_identity_and_uses_read_only_snapshot_session(monkeypatch):
    calls = []

    class FakeCursor:
        def execute(self, sql):
            calls.append(sql)
            return self

        def fetchone(self):
            return ("copy-server", "AGB2B_COPY", "ON", "readonly", "readonly", *([0] * 10))

        def fetchall(self):
            return []

    class FakeConnection:
        closed = False
        rolled_back = False
        autocommit = True

        def cursor(self):
            return FakeCursor()

        def rollback(self):
            self.rolled_back = True

        def close(self):
            self.closed = True

    connection = FakeConnection()
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    monkeypatch.setenv("AG_DB_SERVER", "copy-server")
    monkeypatch.setenv("AG_DB_UID", "readonly-user")
    monkeypatch.setenv("AG_DB_PWD", "test-secret")
    monkeypatch.setitem(sys.modules, "config", SimpleNamespace(MELLAT_ENABLED=False, DB_CONN_STRING="fake-read-only"))
    monkeypatch.setitem(sys.modules, "pyodbc", SimpleNamespace(connect=lambda *_args, **_kwargs: connection))

    returned = final_copy.read_snapshot_only_connection("copy-server")
    assert returned is connection
    assert "SERVERPROPERTY('ServerName')" in calls[0]
    assert "HAS_PERMS_BY_NAME" in calls[1]
    assert calls[2] == "SET TRANSACTION ISOLATION LEVEL SNAPSHOT"
    assert not connection.closed and not connection.rolled_back and not connection.autocommit
    connection.rollback()
    connection.close()
    assert connection.closed and connection.rolled_back


def test_snapshot_connection_closes_if_database_is_production(monkeypatch):
    class FakeCursor:
        def execute(self, _sql):
            return self

        def fetchone(self):
            return ("copy-server", "AGB2B", "ON", "login", "login", *([0] * 10))

    class FakeConnection:
        closed = False
        rolled_back = False
        autocommit = True

        def cursor(self):
            return FakeCursor()

        def rollback(self):
            self.rolled_back = True

        def close(self):
            self.closed = True

    connection = FakeConnection()
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    monkeypatch.setenv("AG_DB_SERVER", "copy-server")
    monkeypatch.setenv("AG_DB_UID", "readonly-user")
    monkeypatch.setenv("AG_DB_PWD", "test-secret")
    monkeypatch.setitem(sys.modules, "config", SimpleNamespace(MELLAT_ENABLED=False, DB_CONN_STRING="fake"))
    monkeypatch.setitem(sys.modules, "pyodbc", SimpleNamespace(connect=lambda *_args, **_kwargs: connection))
    with pytest.raises(final_copy.FinalCopyPreflightError, match="explicit final-copy target"):
        final_copy.read_snapshot_only_connection("copy-server")
    assert connection.closed and not connection.rolled_back


def test_snapshot_connection_rejects_write_capable_login(monkeypatch):
    class FakeCursor:
        def execute(self, sql):
            self.sql = sql
            return self

        def fetchone(self):
            return ("copy-server", "AGB2B_COPY", "ON", "writer", "writer", 0, 0, 0, 1, *([0] * 6))

    class FakeConnection:
        closed = False
        autocommit = True

        def cursor(self):
            return FakeCursor()

        def rollback(self):
            pass

        def close(self):
            self.closed = True

    connection = FakeConnection()
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    monkeypatch.setenv("AG_DB_SERVER", "copy-server")
    monkeypatch.setenv("AG_DB_UID", "readonly-user")
    monkeypatch.setenv("AG_DB_PWD", "test-secret")
    monkeypatch.setitem(sys.modules, "config", SimpleNamespace(MELLAT_ENABLED=False, DB_CONN_STRING="fake"))
    monkeypatch.setitem(sys.modules, "pyodbc", SimpleNamespace(connect=lambda *_args, **_kwargs: connection))
    with pytest.raises(final_copy.FinalCopyPreflightError, match="read-only SQL principal"):
        final_copy.read_snapshot_only_connection("copy-server")
    assert connection.closed and connection.autocommit


def test_snapshot_connection_rejects_object_level_write_grants(monkeypatch):
    class FakeCursor:
        def execute(self, sql):
            self.sql = sql
            return self

        def fetchone(self):
            return ("copy-server", "AGB2B_COPY", "ON", "login", "login", *([0] * 10))

        def fetchall(self):
            return [("dbo", "users", 1, 0, 0, 0, 0)]

    class FakeConnection:
        autocommit = True
        closed = False

        def cursor(self):
            return FakeCursor()

        def rollback(self):
            pytest.fail("No transaction should have started before this permission rejection.")

        def close(self):
            self.closed = True

    connection = FakeConnection()
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    monkeypatch.setenv("AG_DB_SERVER", "copy-server")
    monkeypatch.setenv("AG_DB_UID", "readonly-user")
    monkeypatch.setenv("AG_DB_PWD", "test-secret")
    monkeypatch.setitem(sys.modules, "config", SimpleNamespace(MELLAT_ENABLED=False, DB_CONN_STRING="fake"))
    monkeypatch.setitem(sys.modules, "pyodbc", SimpleNamespace(connect=lambda *_args, **_kwargs: connection))
    with pytest.raises(final_copy.FinalCopyPreflightError, match="object-level write/alter permissions"):
        final_copy.read_snapshot_only_connection("copy-server")
    assert connection.closed and connection.autocommit


def test_private_inventory_file_is_created_exclusively_with_restricted_mode(tmp_path: Path):
    target = tmp_path / "private" / "inventory.json"
    final_copy.write_new_private_json(target, {"preview_sha256": "abc"})
    assert json.loads(target.read_text()) == {"preview_sha256": "abc"}
    assert target.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        final_copy.write_new_private_json(target, {"preview_sha256": "changed"})
    assert json.loads(target.read_text()) == {"preview_sha256": "abc"}
