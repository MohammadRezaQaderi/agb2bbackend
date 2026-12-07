from __future__ import annotations

import pytest

from helper.db import rebuild_database as rebuild


class StrictCursor:
    def __init__(self, connection):
        self.connection = connection
        self.closed = False
        self.rows = []

    def close(self):
        self.closed = True

    def execute(self, *_args, **_kwargs):
        if self.connection.closed:
            raise AssertionError("cursor access after connection close")
        self.rows = []
        return self

    def fetchall(self):
        return list(self.rows)


class StrictConnection:
    def __init__(self):
        self.closed = False
        self.cursors = []

    def cursor(self):
        if self.closed:
            raise AssertionError("cursor access after connection close")
        cursor = StrictCursor(self)
        self.cursors.append(cursor)
        return cursor

    def close(self):
        self.closed = True


class SnapshotCursor:
    def __init__(self, *, columns, settings, duplicate_groups):
        self.columns = columns
        self.settings = settings
        self.duplicate_groups = duplicate_groups
        self.rows = []
        self.last_sql = ""
        self.statements = []

    def execute(self, sql, *params):
        self.last_sql = sql
        self.statements.append(sql)
        normalized = " ".join(sql.casefold().split())
        if normalized.startswith("select phone,user_id from dbo.users"):
            self.rows = []
        elif normalized.startswith("select user_id,phone,password,role from dbo.users"):
            self.rows = []
        elif "from sys.columns where object_id=object_id(n'dbo.setting')" in normalized:
            self.rows = [(column,) for column in self.columns]
        elif normalized.startswith("select setting_id,user_id,") and "from dbo.setting" in normalized:
            self.rows = list(self.settings)
        elif normalized.startswith("select user_id,") and "count_big(*) from dbo.setting" in normalized:
            self.rows = list(self.duplicate_groups)
        elif normalized.startswith("select setting_id from dbo.setting where user_id=?"):
            user_id, package_name, quiz_id = params
            self.rows = [
                (row[0],) for row in self.settings if row[1] == user_id and row[2] == package_name and row[3] == quiz_id
            ]
        else:
            raise AssertionError(f"Unexpected fake SQL: {sql}")
        return self

    def fetchall(self):
        return list(self.rows)

    def fetchmany(self, _size):
        rows, self.rows = self.rows, []
        return rows


def test_legacy_snapshot_projects_ag_when_package_name_is_absent_and_handles_null_keys():
    settings = [
        (1072, 4768, "AG", 3, "same", "voice", 8, None, None),
        (1073, 4768, "AG", 3, "same", "voice", 8, None, None),
        (1074, None, "AG", None, "unrelated", "voice", None, None, None),
    ]
    cursor = SnapshotCursor(
        columns={"setting_id", "user_id", "quiz_id", "description", "voice", "editor_id"},
        settings=settings,
        duplicate_groups=[(4768, "AG", 3, 2)],
    )

    snapshot = rebuild.legacy_duplicate_snapshot(cursor)

    assert snapshot["setting_groups"] == {rebuild.EXPECTED_SETTING_GROUP}
    assert rebuild.validate_setting_repair_snapshot(snapshot)[0] == 1
    assert any("CAST('AG' AS varchar(25)) AS package_name" in sql for sql in cursor.statements)
    assert any("GROUP BY user_id,quiz_id" in sql for sql in cursor.statements)
    assert any(row[1] is None and row[3] is None for row in snapshot["setting_rows"])


def test_legacy_snapshot_reports_duplicate_nullable_keys_without_crashing():
    settings = [
        (1, None, None, None, "a", "v", 1, None, None),
        (2, None, None, None, "b", "v", 1, None, None),
    ]
    cursor = SnapshotCursor(
        columns={"setting_id", "user_id", "package_name", "quiz_id", "description", "voice", "editor_id"},
        settings=settings,
        duplicate_groups=[(None, None, None, 2)],
    )
    snapshot = rebuild.legacy_duplicate_snapshot(cursor)
    assert snapshot["setting_groups"] == {(None, None, None, (1, 2))}
    with pytest.raises(RuntimeError, match="setting duplicate inventory"):
        rebuild.validate_legacy_duplicate_inventory(
            rebuild.EXPECTED_INITIAL_PHONE_GROUPS,
            snapshot["setting_groups"],
            compatibility_enabled=True,
        )


def test_prepare_command_passes_live_connection_through_to_preparation(monkeypatch):
    first, second = StrictConnection(), StrictConnection()
    applied = set()
    connections = iter((first, second))
    monkeypatch.setenv("AG_DB_DATABASE", rebuild.TARGET)
    monkeypatch.setattr(rebuild, "connect", lambda _server: next(connections))
    monkeypatch.setattr(rebuild, "markers", lambda _cursor: set(applied))
    monkeypatch.setattr(rebuild, "exists", lambda _cursor, table: table == "wCon")
    monkeypatch.setattr(rebuild, "duplicate_groups", lambda _cursor: (set(), set()))
    monkeypatch.setattr(rebuild, "approved_duplicates", lambda *_args: "clean")
    monkeypatch.setattr(
        rebuild, "legacy_duplicate_snapshot", lambda _cursor: {"phone_groups": set(), "setting_groups": set()}
    )
    monkeypatch.setattr(rebuild, "validate_legacy_duplicate_inventory", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(rebuild, "validate_setting_repair_snapshot", lambda _snapshot: None)
    monkeypatch.setattr(rebuild, "repair", lambda _conn: applied.add(rebuild.REPAIR))

    def apply_batch(_conn, sql):
        if rebuild.STARTED in sql:
            applied.add(rebuild.STARTED)
        if rebuild.PREPARED in sql:
            applied.add(rebuild.PREPARED)

    def run_script(_server, name, *args):
        if name == "live_migration.py" and "--stop-before-grants" in args:
            applied.update(rebuild.LIVE_MARKERS)

    monkeypatch.setattr(rebuild, "execute_batch", apply_batch)
    monkeypatch.setattr(rebuild, "run_script", run_script)
    monkeypatch.setattr(
        "sys.argv",
        [
            "rebuild_database.py",
            "--prepare-account-reconciliation",
            "--legacy-rehearsal-compatibility",
            "--target-database",
            rebuild.TARGET,
            "--expected-server",
            "offline-fake",
            "--confirm-offline-and-verified-backup",
        ],
    )

    rebuild.main()

    assert first.closed and second.closed
    assert rebuild.PREPARED in applied


def test_apply_command_passes_live_connection_to_continuation(monkeypatch):
    conn = StrictConnection()
    markers = set(
        rebuild.LIVE_MARKERS + (rebuild.REPAIR, rebuild.STARTED, rebuild.PREPARED, rebuild.ACCOUNT_RECONCILIATION)
    )
    monkeypatch.setenv("AG_DB_DATABASE", rebuild.TARGET)
    monkeypatch.setattr(rebuild, "connect", lambda _server: conn)
    monkeypatch.setattr(rebuild, "markers", lambda _cursor: markers)
    monkeypatch.setattr(
        "helper.db.account_reconciliation.verify_sql_reconciliation", lambda _cursor, **_kwargs: None
    )
    continuation_called = []

    def continue_run(_args, connection):
        connection.cursor()
        continuation_called.append(True)

    monkeypatch.setattr(rebuild, "continue_after_account_reconciliation", continue_run)
    monkeypatch.setattr(
        "sys.argv",
        [
            "rebuild_database.py",
            "--apply",
            "--target-database",
            rebuild.TARGET,
            "--expected-server",
            "offline-fake",
            "--confirm-offline-and-verified-backup",
        ],
    )

    rebuild.main()

    assert continuation_called == [True]
    assert conn.closed


def test_apply_command_runs_post_account_pipeline_with_live_strict_connections(monkeypatch):
    initial, baseline_verify, after_grants, *later = [StrictConnection() for _ in range(7)]
    connections = iter((initial, baseline_verify, after_grants, *later))
    pregrant = set(
        rebuild.LIVE_MARKERS + (rebuild.REPAIR, rebuild.STARTED, rebuild.PREPARED, rebuild.ACCOUNT_RECONCILIATION)
    )
    grants_done = False
    stages = []
    durability_events = []
    snapshot = {
        "phone_groups": rebuild.EXPECTED_PHONE_GROUPS,
        "setting_groups": {rebuild.EXPECTED_SETTING_GROUP},
        "setting_rows": [],
    }
    monkeypatch.setenv("AG_DB_DATABASE", rebuild.TARGET)
    monkeypatch.setattr(rebuild, "connect", lambda _server: next(connections))
    monkeypatch.setattr(rebuild, "markers", lambda _cursor: pregrant | set(rebuild.GRANTS) if grants_done else pregrant)
    monkeypatch.setattr(rebuild, "legacy_duplicate_snapshot", lambda _cursor: snapshot)
    monkeypatch.setattr(rebuild, "validate_setting_repair_snapshot", lambda _snapshot: (1, "setting-hash"))
    monkeypatch.setattr(
        "helper.db.account_reconciliation.verify_sql_reconciliation", lambda _cursor, **_kwargs: None
    )
    monkeypatch.setattr(rebuild, "balance_snapshot", lambda _cursor: {})
    monkeypatch.setattr(rebuild, "grant_audit_snapshot", lambda _cursor: [])
    monkeypatch.setattr(rebuild, "users_requiring_grants", lambda _rows, _markers: [])
    monkeypatch.setattr(
        rebuild,
        "save_capacity_baseline",
        lambda _conn: durability_events.append("capacity-baseline-commit"),
    )
    monkeypatch.setattr(
        rebuild,
        "verify_capacity_baseline",
        lambda _conn: durability_events.append("capacity-baseline-independent-verify") or {"counts": (0, 0, 0, 0)},
    )
    monkeypatch.setattr(rebuild, "verify_grant_audit_delta", lambda *_args: None)
    monkeypatch.setattr(rebuild, "repair_reviewed_setting", lambda *_args: snapshot)
    monkeypatch.setattr(rebuild, "expected_balances", lambda *_args: {})
    monkeypatch.setattr(rebuild, "ensure_product_schema", lambda _conn: None)
    monkeypatch.setattr(rebuild, "purchase_schema", lambda _conn: None)
    monkeypatch.setattr(rebuild, "verify_fresh_schema_parity", lambda _cursor: None)
    monkeypatch.setattr(rebuild, "quiz_plan", lambda _cursor: (0, 0, 0, 0))
    monkeypatch.setattr(rebuild, "verify", lambda *_args, **_kwargs: durability_events.append("verify"))
    monkeypatch.setattr(
        rebuild, "save_capacity_evidence", lambda _conn: durability_events.append("capacity-evidence-commit")
    )
    monkeypatch.setattr(
        rebuild, "save_legacy_evidence", lambda *_args: durability_events.append("legacy-evidence-commit")
    )
    monkeypatch.setattr(
        rebuild, "execute_batch", lambda *_args: durability_events.append("completion-marker-transaction")
    )

    def run_script(_server, name, *args):
        nonlocal grants_done
        stages.append((name, args))
        if name == "live_migration.py":
            grants_done = True
            durability_events.append("grants-start")
        if name == "migrate_quiz_answers.py" and args and args[0] == "--verify-only":
            durability_events.append("independent-quiz-verification")

    monkeypatch.setattr(rebuild, "run_script", run_script)
    monkeypatch.setattr(
        "sys.argv",
        [
            "rebuild_database.py",
            "--apply",
            "--legacy-rehearsal-compatibility",
            "--target-database",
            rebuild.TARGET,
            "--expected-server",
            "offline-fake",
            "--confirm-offline-and-verified-backup",
            "--expected-attempts",
            "0",
            "--expected-answers",
            "0",
            "--expected-skipped",
            "0",
            "--expected-duplicates",
            "0",
        ],
    )

    rebuild.main()

    assert all(connection.closed for connection in (initial, baseline_verify, after_grants, *later))
    migration_stages = [stage[0] for stage in stages]
    assert migration_stages.index("live_migration.py") < migration_stages.index("migrate_quiz_answers.py")
    assert [args[0] for name, args in stages if name == "migrate_quiz_answers.py"] == [
        "--dry-run",
        "--apply",
        "--verify-only",
        "--verify-only",
    ]
    assert durability_events.index("capacity-evidence-commit") < durability_events.index("completion-marker-transaction")
    assert durability_events.index("capacity-baseline-commit") < durability_events.index(
        "capacity-baseline-independent-verify"
    )
    assert durability_events.index("capacity-baseline-independent-verify") < durability_events.index("grants-start")
    assert durability_events.index("legacy-evidence-commit") < durability_events.index("completion-marker-transaction")
    assert durability_events.index("independent-quiz-verification") < durability_events.index(
        "completion-marker-transaction"
    )
    assert durability_events.index("completion-marker-transaction") < max(
        index for index, event in enumerate(durability_events) if event == "verify"
    )


def test_post_grant_apply_routes_to_read_only_recovery_and_never_reruns_grants(monkeypatch):
    conn = StrictConnection()
    checkpoint = rebuild.post_grant_checkpoint_markers()
    calls = []
    monkeypatch.setenv("AG_DB_DATABASE", rebuild.TARGET)
    monkeypatch.setattr(rebuild, "connect", lambda _server: conn)
    monkeypatch.setattr(rebuild, "markers", lambda _cursor: checkpoint)
    monkeypatch.setattr(rebuild, "run_script", lambda *_args: pytest.fail("must not run a migration"))

    def diagnose(_conn, *, compatibility_enabled):
        calls.append(compatibility_enabled)
        raise RuntimeError("recovery stopped read-only")

    monkeypatch.setattr(rebuild, "diagnose_post_grant_checkpoint", diagnose)
    monkeypatch.setattr(
        "sys.argv",
        [
            "rebuild_database.py",
            "--apply",
            "--legacy-rehearsal-compatibility",
            "--target-database",
            rebuild.TARGET,
            "--expected-server",
            "offline-fake",
            "--confirm-offline-and-verified-backup",
        ],
    )

    with pytest.raises(RuntimeError, match="recovery stopped read-only"):
        rebuild.main()

    assert calls == [True]
    assert conn.closed


def test_post_grant_apply_continues_after_validated_recovery_without_grant_subprocess(monkeypatch):
    conn = StrictConnection()
    continued = []
    monkeypatch.setenv("AG_DB_DATABASE", rebuild.TARGET)
    monkeypatch.setattr(rebuild, "connect", lambda _server: conn)
    monkeypatch.setattr(rebuild, "markers", lambda _cursor: rebuild.post_grant_checkpoint_markers())
    monkeypatch.setattr(rebuild, "run_script", lambda *_args: pytest.fail("must not rerun grants"))
    monkeypatch.setattr(
        rebuild,
        "continue_after_account_reconciliation",
        lambda _args, _conn, *, grants_already_applied=False: continued.append(grants_already_applied),
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "rebuild_database.py",
            "--apply",
            "--legacy-rehearsal-compatibility",
            "--target-database",
            rebuild.TARGET,
            "--expected-server",
            "offline-fake",
            "--confirm-offline-and-verified-backup",
        ],
    )

    rebuild.main()

    assert continued == [True]
    assert conn.closed


def test_post_grant_continuation_validates_inventory_then_skips_grant_stage(monkeypatch):
    conn = StrictConnection()
    events = []
    snapshot = {"phone_groups": rebuild.EXPECTED_PHONE_GROUPS, "setting_groups": {rebuild.EXPECTED_SETTING_GROUP}}
    monkeypatch.setattr(rebuild, "markers", lambda _cursor: rebuild.post_grant_checkpoint_markers())
    monkeypatch.setattr(
        rebuild,
        "diagnose_post_grant_checkpoint",
        lambda _conn, *, compatibility_enabled: events.append(("diagnose", compatibility_enabled)),
    )
    monkeypatch.setattr("helper.db.account_reconciliation.verify_sql_reconciliation", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(rebuild, "legacy_duplicate_snapshot", lambda _cursor: snapshot)
    monkeypatch.setattr(rebuild, "validate_post_account_inventory", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(rebuild, "validate_setting_repair_snapshot", lambda _snapshot: None)
    monkeypatch.setattr(rebuild, "run_script", lambda *_args: pytest.fail("recovery reran a grant migration"))

    def stop_after_setting(*_args):
        events.append("setting-stage")
        raise RuntimeError("test stopped after setting stage")

    monkeypatch.setattr(rebuild, "repair_reviewed_setting", stop_after_setting)
    args = type(
        "Args",
        (),
        {
            "legacy_rehearsal_compatibility": True,
            "expected_server": "offline-fake",
        },
    )()

    with pytest.raises(RuntimeError, match="test stopped after setting stage"):
        rebuild.continue_after_account_reconciliation(args, conn, grants_already_applied=True)

    assert events == [("diagnose", True), "setting-stage"]


def test_checkpoint_classification_is_exact_and_partial_grants_are_not_restartable():
    pregrant = rebuild.pre_grant_checkpoint_markers()
    assert rebuild.classify_rebuild_checkpoint(pregrant) == "pre_grant"
    assert rebuild.classify_rebuild_checkpoint(pregrant | {rebuild.GRANTS[0]}) == "partial_grant_recovery_required"
    assert rebuild.classify_rebuild_checkpoint(rebuild.post_grant_checkpoint_markers()) == "post_grant_pre_setting"
    assert rebuild.classify_rebuild_checkpoint(pregrant | {"unexpected_marker"}) == "unknown_checkpoint"


def test_grant_inventory_requires_exact_package_and_audit_coverage():
    users = [(7, "ins")]
    packages = [(7, "ins", name, index + 1, 1, 7, 1, 0, 1) for index, name in enumerate(rebuild.PSY)]
    audits = [(7, name, 1, index + 1, 1, 0, 1) for index, name in enumerate(rebuild.PSY)]
    report = rebuild.validate_grant_inventory(users, packages, audits)
    assert report["purchasers"] == 1
    assert report["package_rows"] == report["grant_logs"] == len(rebuild.PSY)
    with pytest.raises(RuntimeError, match="coverage is incomplete"):
        rebuild.validate_grant_inventory(users, packages[:-1], audits)
    with pytest.raises(RuntimeError, match="Multiple initial grant"):
        rebuild.validate_grant_inventory(users, packages, audits + [audits[0]])


def test_read_only_diagnosis_mode_returns_without_migration_writes(monkeypatch):
    conn = StrictConnection()
    calls = []
    monkeypatch.setenv("AG_DB_DATABASE", rebuild.TARGET)
    monkeypatch.setattr(rebuild, "connect", lambda _server: conn)
    monkeypatch.setattr(rebuild, "markers", lambda _cursor: rebuild.post_grant_checkpoint_markers())
    monkeypatch.setattr(rebuild, "run_script", lambda *_args: pytest.fail("read-only diagnosis ran a subprocess"))
    monkeypatch.setattr(
        rebuild,
        "diagnose_post_grant_checkpoint",
        lambda _conn, *, compatibility_enabled: calls.append(compatibility_enabled) or {"writes_performed": False},
    )
    monkeypatch.setattr(
        "sys.argv",
        [
            "rebuild_database.py",
            "--diagnose-post-grant",
            "--legacy-rehearsal-compatibility",
            "--target-database",
            rebuild.TARGET,
            "--expected-server",
            "offline-fake",
        ],
    )

    rebuild.main()

    assert calls == [True]
    assert conn.closed


def test_parseonly_validator_uses_separate_read_only_batch_and_checks_state(monkeypatch):
    class ParseCursor:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, *params):
            if self.connection.closed:
                raise AssertionError("SQL parser used a closed connection")
            self.connection.statements.append((sql, params))
            return self

        def close(self):
            pass

    class ParseConnection:
        def __init__(self):
            self.closed = False
            self.statements = []

        def cursor(self):
            if self.closed:
                raise AssertionError("cursor access after connection close")
            return ParseCursor(self)

        def close(self):
            self.closed = True

    conn = ParseConnection()
    monkeypatch.setattr(rebuild, "markers", lambda _cursor: {"marker"})
    monkeypatch.setattr(rebuild, "scalar", lambda _cursor, _sql, *_args: 0)
    monkeypatch.setattr(
        rebuild,
        "generated_sql_syntax_batches",
        lambda _compat: [("generated-setting-batch", "IF 1=1 BEGIN SELECT 1; END", ())],
    )

    checked = rebuild.validate_sql_syntax(conn, compatibility_enabled=True)

    statements = [sql for sql, _params in conn.statements]
    assert checked == ["generated-setting-batch"]
    assert statements.count("SET PARSEONLY ON") == 1
    assert statements.count("SET PARSEONLY OFF") == 1
    assert statements.index("SET PARSEONLY ON") < statements.index("IF 1=1 BEGIN SELECT 1; END") < statements.index(
        "SET PARSEONLY OFF"
    )
    assert not any(sql.lstrip().casefold().startswith(("insert", "update", "delete", "create", "alter")) for sql in statements)
