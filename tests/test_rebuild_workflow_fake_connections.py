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

    def fetchone(self):
        return (0,)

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


def test_preparation_resumes_after_all_live_schema_markers_without_rerunning_completed_children(monkeypatch):
    first, second = StrictConnection(), StrictConnection()
    applied = set(rebuild.LIVE_MARKERS + (rebuild.STARTED,))
    batches = []
    monkeypatch.setattr(rebuild, "TARGET", "AGB2B_COPY")
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    monkeypatch.setattr(rebuild, "connect", lambda _server: second)
    monkeypatch.setattr(rebuild, "markers", lambda _cursor: set(applied))

    def execute_batch(_conn, sql):
        batches.append(sql)
        if rebuild.PREPARED in sql:
            applied.add(rebuild.PREPARED)
        if rebuild.STARTED in sql:
            applied.add(rebuild.STARTED)

    monkeypatch.setattr(rebuild, "execute_batch", execute_batch)
    monkeypatch.setattr(rebuild, "repair", lambda _conn: applied.add(rebuild.REPAIR))
    monkeypatch.setattr(
        rebuild,
        "run_script",
        lambda *_args: pytest.fail("architecture and all five Live schema stages are already committed"),
    )

    rebuild.prepare_account_reconciliation(first, "sql-copy")

    assert first.closed and second.closed
    assert rebuild.REPAIR in applied and rebuild.PREPARED in applied
    assert len(batches) == 2  # idempotent evidence/start checkpoint and prepared marker only


def test_apply_command_passes_live_connection_to_continuation(monkeypatch):
    conn = StrictConnection()
    markers = set(
        rebuild.LIVE_MARKERS + (rebuild.REPAIR, rebuild.STARTED, rebuild.PREPARED, rebuild.ACCOUNT_RECONCILIATION)
    )
    monkeypatch.setenv("AG_DB_DATABASE", rebuild.TARGET)
    monkeypatch.setattr(rebuild, "connect", lambda _server: conn)
    monkeypatch.setattr(rebuild, "markers", lambda _cursor: markers)
    monkeypatch.setattr("helper.db.account_reconciliation.verify_sql_reconciliation", lambda _cursor, **_kwargs: None)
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
    initial, baseline_verify, after_grants, *later = [StrictConnection() for _ in range(9)]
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
    monkeypatch.setattr("helper.db.account_reconciliation.verify_sql_reconciliation", lambda _cursor, **_kwargs: None)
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
    # Unchanged quiz tables: the completion check reuses this run's full verification.
    monkeypatch.setattr(rebuild, "_fingerprint", lambda _cursor, _sql: (1,))
    monkeypatch.setattr(rebuild, "_QUIZ_VERIFIED", {})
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
    assert [args[0] for name, args in stages if name == "migrate_quiz_answers.py"] == ["--verify-only"]
    assert durability_events.index("capacity-evidence-commit") < durability_events.index(
        "completion-marker-transaction"
    )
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
    monkeypatch.setattr(
        rebuild,
        "verify_capacity_baseline",
        lambda *_args, **_kwargs: {"snapshot": []},
    )
    monkeypatch.setattr(rebuild, "verify_post_grant_capacity_state", lambda *_args: None)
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


def test_grant_inventory_reports_expected_and_actual_counts_for_each_purchaser_role():
    users = [(7, "ins"), (8, "ins"), (9, "ocon"), (10, "sch"), (11, "sch"), (12, "sch")]
    packages = []
    audits = []
    package_id = 1
    for user_id, role in users:
        for package_name in rebuild.PSY:
            packages.append((user_id, role, package_name, package_id, user_id, user_id, 1, 0, 1))
            audits.append((user_id, package_name, user_id, package_id, 1, 0, 1))
            package_id += 1

    report = rebuild.validate_grant_inventory(users, packages, audits)

    assert report["roles"] == {
        "ins": {
            "users": 2,
            "expected_grants": 2 * len(rebuild.PSY),
            "actual_package_grants": 2 * len(rebuild.PSY),
            "actual_audit_grants": 2 * len(rebuild.PSY),
            "remaining": 2 * len(rebuild.PSY),
            "used": 0,
        },
        "ocon": {
            "users": 1,
            "expected_grants": len(rebuild.PSY),
            "actual_package_grants": len(rebuild.PSY),
            "actual_audit_grants": len(rebuild.PSY),
            "remaining": len(rebuild.PSY),
            "used": 0,
        },
        "sch": {
            "users": 3,
            "expected_grants": 3 * len(rebuild.PSY),
            "actual_package_grants": 3 * len(rebuild.PSY),
            "actual_audit_grants": 3 * len(rebuild.PSY),
            "remaining": 3 * len(rebuild.PSY),
            "used": 0,
        },
    }

    incomplete_school_packages = [row for row in packages if not (row[0] == 10 and row[2] == rebuild.PSY[0])]
    incomplete_school_audits = [row for row in audits if not (row[0] == 10 and row[1] == rebuild.PSY[0])]
    with pytest.raises(RuntimeError, match="coverage is incomplete"):
        rebuild.validate_grant_inventory(users, incomplete_school_packages, incomplete_school_audits)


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
    assert (
        statements.index("SET PARSEONLY ON")
        < statements.index("IF 1=1 BEGIN SELECT 1; END")
        < statements.index("SET PARSEONLY OFF")
    )
    assert not any(
        sql.lstrip().casefold().startswith(("insert", "update", "delete", "create", "alter")) for sql in statements
    )


def test_post_backfill_finalization_resumes_exact_checkpoint_without_replaying_stages(monkeypatch, capsys):
    state = set(rebuild.expected_migration_markers(require_complete=False))
    events = []

    class Connection:
        def cursor(self):
            return object()

        def close(self):
            events.append("connection-close")

    monkeypatch.setenv("AG_DB_DATABASE", rebuild.TARGET)
    monkeypatch.setattr(
        "sys.argv",
        [
            "rebuild_database.py",
            "--finalize-post-backfill",
            "--target-database",
            rebuild.TARGET,
            "--expected-server",
            "offline-fake",
            "--confirm-offline-and-verified-backup",
            "--legacy-rehearsal-compatibility",
            "--expected-attempts",
            "64881",
            "--expected-answers",
            "5084474",
            "--expected-skipped",
            "1",
            "--expected-duplicates",
            "30",
        ],
    )
    monkeypatch.setattr(rebuild, "connect", lambda _server: Connection())
    monkeypatch.setattr(rebuild, "markers", lambda _cursor: set(state))
    monkeypatch.setattr(
        rebuild,
        "validate_post_backfill_state",
        lambda _args, _conn: events.append("preflight-verified")
        or {
            "counts": (64881, 5084474, 1, 30),
            "legacy_snapshot": {"phone_groups": rebuild.EXPECTED_PHONE_GROUPS},
        },
    )
    monkeypatch.setattr(
        rebuild,
        "run_script",
        lambda _server, name, *args: events.append(("subprocess", name, tuple(args))),
    )
    monkeypatch.setattr(rebuild, "save_capacity_evidence", lambda _conn: events.append("save-capacity-evidence"))
    monkeypatch.setattr(
        rebuild,
        "save_legacy_evidence",
        lambda _conn, _snapshot, _compat: events.append("save-legacy-evidence"),
    )

    def fake_verify(_conn, counts, *, require_complete=True, **_kwargs):
        events.append(("independent-verify", require_complete, tuple(state)))
        assert counts == (64881, 5084474, 1, 30)

    monkeypatch.setattr(rebuild, "verify", fake_verify)

    def fake_execute_batch(_conn, sql):
        assert f"VALUES (N'{rebuild.COMPLETE}')" in sql
        events.append("completion-marker-commit")
        state.add(rebuild.COMPLETE)

    monkeypatch.setattr(rebuild, "execute_batch", fake_execute_batch)

    rebuild.main()

    subprocess_stages = [event for event in events if isinstance(event, tuple) and event[0] == "subprocess"]
    assert len(subprocess_stages) == 1
    assert subprocess_stages[0][1:] == (
        "migrate_quiz_answers.py",
        (
            "--verify-only",
            "--expected-attempts",
            "64881",
            "--expected-answers",
            "5084474",
            "--expected-skipped",
            "1",
            "--expected-duplicates",
            "30",
        ),
    )
    assert events.index("preflight-verified") < events.index("save-capacity-evidence")
    assert events.index("save-capacity-evidence") < events.index("save-legacy-evidence")
    assert events.index("save-legacy-evidence") < events.index("completion-marker-commit")
    assert state == rebuild.expected_migration_markers()
    assert "POST_BACKFILL_FINALIZATION_PASS; no prior migrations or quiz backfill were run." in capsys.readouterr().out


def test_post_backfill_diagnostic_is_read_only(monkeypatch, capsys):
    from types import SimpleNamespace

    stages = []
    monkeypatch.setattr(
        rebuild,
        "validate_post_backfill_state",
        lambda _args, _conn: {
            "counts": (64881, 5084474, 1, 30),
            "legacy_snapshot": {},
            "baseline": {"snapshot_sha256": "a" * 64},
            "grant_inventory": {"purchasers": 1982, "package_rows": 27748},
            "capacity_delta": {"new_grant_audit_rows": 27748},
        },
    )
    monkeypatch.setattr(
        rebuild,
        "run_script",
        lambda _server, name, *args: stages.append((name, args)),
    )
    report = rebuild.diagnose_post_backfill(
        SimpleNamespace(expected_server="offline-fake"),
        object(),
    )
    assert report["status"] == "POST_BACKFILL_FINALIZATION_VALIDATED_NO_WRITES"
    assert report["writes_performed"] is False
    assert stages == [
        (
            "migrate_quiz_answers.py",
            (
                "--verify-only",
                "--expected-attempts",
                "64881",
                "--expected-answers",
                "5084474",
                "--expected-skipped",
                "1",
                "--expected-duplicates",
                "30",
            ),
        )
    ]
    assert "POST_BACKFILL_FINALIZATION_VALIDATED_NO_WRITES" in capsys.readouterr().out


def test_quiz_verify_only_reports_progress_each_thousand_attempts(monkeypatch, capsys):
    from types import SimpleNamespace

    from helper.db import migrate_quiz_answers

    groups = [
        (
            (index, "AG", index),
            SimpleNamespace(
                user_id=index,
                quiz_id=index,
                state="{}",
                ins_id=None,
                con_id=None,
                created_time=None,
                edited_time=None,
            ),
            {1: "answer"},
            1,
        )
        for index in range(2100)
    ]
    monkeypatch.setattr(migrate_quiz_answers, "scan", lambda _rows: iter(groups))

    class Cursor:
        def execute(self, *_args):
            return self

        def nextset(self):
            return False

    verified = migrate_quiz_answers.verify_existing(Cursor(), object(), batch_size=100)
    assert verified == (2100, 2100)
    progress = [line for line in capsys.readouterr().out.splitlines() if line.startswith("VERIFY_PROGRESS")]
    assert progress == ["VERIFY_PROGRESS attempts=1000 answers=1000", "VERIFY_PROGRESS attempts=2000 answers=2000"]


def test_fast_purchase_schema_diagnostic_collects_all_sections_without_quiz_scan(monkeypatch, capsys):
    errors = {
        "columns": "missing paid_at",
        "constraints/defaults/indexes": "invalid category check",
        "triggers": "disabled immutable trigger",
    }
    monkeypatch.setattr(
        rebuild,
        "verify_purchase_columns",
        lambda *_args: (_ for _ in ()).throw(RuntimeError(errors["columns"])),
    )
    monkeypatch.setattr(
        rebuild,
        "verify_purchase_constraints",
        lambda *_args: (_ for _ in ()).throw(RuntimeError(errors["constraints/defaults/indexes"])),
    )
    monkeypatch.setattr(
        rebuild,
        "verify_purchase_triggers",
        lambda *_args: (_ for _ in ()).throw(RuntimeError(errors["triggers"])),
    )
    report = rebuild.purchase_schema_diagnostics(object(), "canonical purchase DDL")
    assert len(report) == 3
    assert all(any(label in item and message in item for item in report) for label, message in errors.items())


def test_purchase_schema_cli_mode_does_not_run_quiz_or_mutation_stages(monkeypatch):
    calls = []

    class Connection:
        def cursor(self):
            return object()

        def close(self):
            calls.append("close")

    monkeypatch.setenv("AG_DB_DATABASE", rebuild.TARGET)
    monkeypatch.setattr(
        "sys.argv",
        [
            "rebuild_database.py",
            "--diagnose-purchase-schema",
            "--target-database",
            rebuild.TARGET,
            "--expected-server",
            "offline-fake",
        ],
    )
    monkeypatch.setattr(rebuild, "connect", lambda _server: Connection())
    monkeypatch.setattr(rebuild, "markers", lambda _cur: set())
    monkeypatch.setattr(rebuild, "diagnose_purchase_schema", lambda _conn: calls.append("purchase-diagnostic"))
    monkeypatch.setattr(rebuild, "quiz_plan", lambda *_args: pytest.fail("quiz inventory must not be scanned"))
    monkeypatch.setattr(rebuild, "run_script", lambda *_args: pytest.fail("no subprocess is allowed"))

    rebuild.main()
    assert calls == ["purchase-diagnostic", "close"]


def test_apply_on_completed_rebuild_is_verification_only_and_idempotent(monkeypatch):
    events = []
    counts = (64881, 5084474, 1, 30)

    class Connection:
        def cursor(self):
            return object()

        def close(self):
            events.append("connection-close")

    monkeypatch.setenv("AG_DB_DATABASE", rebuild.TARGET)
    monkeypatch.setattr(
        "sys.argv",
        [
            "rebuild_database.py",
            "--apply",
            "--target-database",
            rebuild.TARGET,
            "--expected-server",
            "offline-fake",
            "--legacy-rehearsal-compatibility",
        ],
    )
    monkeypatch.setattr(rebuild, "connect", lambda _server: Connection())
    monkeypatch.setattr(
        rebuild,
        "markers",
        lambda _cur: rebuild.expected_migration_markers(),
    )
    monkeypatch.setattr(rebuild, "quiz_plan", lambda _cur: counts)
    monkeypatch.setattr(rebuild, "verify", lambda _conn, current: events.append(("verify", current)))
    monkeypatch.setattr(
        rebuild,
        "run_script",
        lambda _server, name, *args: events.append(("subprocess", name, tuple(args))),
    )
    monkeypatch.setattr(
        rebuild,
        "continue_after_account_reconciliation",
        lambda *_args, **_kwargs: pytest.fail("completed apply must not replay migrations"),
    )
    monkeypatch.setattr(
        rebuild,
        "purchase_schema",
        lambda *_args: pytest.fail("completed apply must not rerun purchase DDL"),
    )

    rebuild.main()

    assert events == [
        ("verify", counts),
        (
            "subprocess",
            "migrate_quiz_answers.py",
            (
                "--verify-only",
                "--expected-attempts",
                "64881",
                "--expected-answers",
                "5084474",
                "--expected-skipped",
                "1",
                "--expected-duplicates",
                "30",
            ),
        ),
        "connection-close",
    ]
