from __future__ import annotations

import subprocess
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from helper.db import rebuild_database
from helper.db.rebuild_guards import database_generation, verify_rebuild_connection
from helper.db.refresh_safety import (
    validate_ecosystem_configuration,
    validate_move_plan,
    validate_pm2_process_payload,
    validate_refresh_policy,
)


class GenerationCursor:
    def __init__(self, *, restore_id=1, backup_guid="backup-a", database_guid="db-a", file_path="D:/copy.mdf"):
        self.restore_id = restore_id
        self.backup_guid = backup_guid
        self.database_guid = database_guid
        self.file_path = file_path
        self.row = None

    def execute(self, query):
        if "SERVERPROPERTY" in query:
            self.row = ("SQL-COPY", "AGB2B_COPY", datetime(2026, 12, 9), self.database_guid)
        elif "sys.master_files" in query:
            self.rows = [(1, "ROWS", self.file_path)]
        elif "restorehistory" in query:
            self.row = (self.restore_id, datetime(2026, 12, 9), "D", self.backup_guid, "AGB2B_COPY")
        return self

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class GenerationConnection:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def cursor(self):
        return GenerationCursor(**self.kwargs)


def test_database_generation_changes_when_a_second_restore_replaces_copy():
    first = database_generation(GenerationConnection())
    second = database_generation(GenerationConnection(restore_id=2, backup_guid="backup-b"))
    assert first != second


def test_guard_rejects_generation_drift_after_external_restore(monkeypatch):
    connection = GenerationConnection()
    monkeypatch.setenv("AG_REBUILD_EXPECTED_DATABASE", "AGB2B_COPY")
    monkeypatch.setenv("AG_REBUILD_EXPECTED_SERVER", "sql-copy")
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    monkeypatch.setenv("AG_FINAL_COPY_MODE", "1")
    monkeypatch.setenv("AG_REBUILD_EXPECTED_GENERATION", database_generation(connection))
    verify_rebuild_connection(connection)
    monkeypatch.setenv("AG_REBUILD_EXPECTED_GENERATION", "0" * 64)
    with pytest.raises(RuntimeError, match="generation or restore history changed"):
        verify_rebuild_connection(connection)


def test_verification_retry_is_bounded_and_only_for_transient_sql_states(monkeypatch):
    attempts = []

    class TransientError(Exception):
        pass

    def connect(_server):
        attempts.append(1)
        if len(attempts) < 3:
            raise TransientError("08001", "temporary connection failure")
        return object()

    monkeypatch.setattr(rebuild_database, "connect", connect)
    monkeypatch.setattr("time.sleep", lambda _delay: None)
    assert rebuild_database.connect_for_verification("sql-copy", attempts=3) is not None
    assert len(attempts) == 3

    attempts.clear()

    def permanent(_server):
        attempts.append(1)
        raise RuntimeError("database generation changed")

    monkeypatch.setattr(rebuild_database, "connect", permanent)
    with pytest.raises(RuntimeError, match="generation changed"):
        rebuild_database.connect_for_verification("sql-copy", attempts=3)
    assert len(attempts) == 1


def test_restore_mapping_rejects_source_and_unrelated_paths(tmp_path):
    source = tmp_path / "production.mdf"
    target = tmp_path / "copy.mdf"
    target.touch()
    assert validate_move_plan([source], [target], [None])
    with pytest.raises(ValueError, match="overlap source"):
        validate_move_plan([source], [source], ["AGB2B_COPY"])
    with pytest.raises(ValueError, match="unrelated database"):
        validate_move_plan([source], [target], ["OtherDb"])
    with pytest.raises(ValueError, match="Only AGB2B_COPY"):
        validate_move_plan([source], [target], [None], destination_database="AGB2B")


def test_refresh_policy_fails_closed_for_wrong_database_pair():
    policy = {"source_database": "AGB2B", "destination_database": "AGB2B"}
    with pytest.raises(ValueError, match="only AGB2B as source"):
        validate_refresh_policy(policy, {}, configured_server="sql-copy", mellat_enabled=False)


def test_refresh_safety_cli_accepts_move_plan_mode_and_rejects_conflicting_modes(tmp_path):
    plan = tmp_path / "moves.json"
    plan.write_text(
        '{"source_paths":["D:/source.mdf"],"move_paths":["D:/copy.mdf"],"owners":[null],'
        '"destination_database":"AGB2B_COPY"}',
        encoding="utf-8",
    )
    accepted = subprocess.run(
        [sys.executable, "-m", "helper.db.refresh_safety", "--validate-move-plan", str(plan)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert accepted.returncode == 0
    assert accepted.stdout.strip() == "RESTORE_MOVE_PLAN_VALID"
    rejected = subprocess.run(
        [
            sys.executable,
            "-m",
            "helper.db.refresh_safety",
            "--validate-move-plan",
            str(plan),
            "--validate-policy",
            str(plan),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert rejected.returncode != 0


def test_pm2_payload_requires_exact_copy_directory_database_and_both_apps():
    names = ("ag-test-api-primary-1", "ags-test-student-api-primary-1")
    payload = [
        {
            "name": name,
            "pm2_env": {
                "pm_cwd": r"D:\WebSites\TestProjects\agb2bbackend",
                "pm_exec_path": r"D:\WebSites\TestProjects\agb2bbackend\venv\Scripts\python.exe",
                "status": "online",
                "env": {"AG_DB_DATABASE": "AGB2B_COPY", "USERNAME": "x", "username": "y"},
            },
        }
        for name in names
    ]
    states = validate_pm2_process_payload(
        payload,
        repository_root=r"D:\WebSites\TestProjects\agb2bbackend",
        expected_python_path=r"D:\WebSites\TestProjects\agb2bbackend\venv\Scripts\python.exe",
    )
    assert set(states) == set(names)
    bad = [dict(payload[0]), dict(payload[1])]
    bad[1] = {**bad[1], "pm2_env": {**bad[1]["pm2_env"], "env": {}}}
    with pytest.raises(ValueError, match="not positively verified"):
        validate_pm2_process_payload(
            bad,
            repository_root=r"D:\WebSites\TestProjects\agb2bbackend",
            expected_python_path=r"D:\WebSites\TestProjects\agb2bbackend\venv\Scripts\python.exe",
        )
    bad_python = [dict(payload[0]), dict(payload[1])]
    bad_python[0] = {
        **bad_python[0],
        "pm2_env": {**bad_python[0]["pm2_env"], "pm_exec_path": r"C:\Python\python.exe"},
    }
    with pytest.raises(ValueError, match="repository virtual-environment Python"):
        validate_pm2_process_payload(
            bad_python,
            repository_root=r"D:\WebSites\TestProjects\agb2bbackend",
            expected_python_path=r"D:\WebSites\TestProjects\agb2bbackend\venv\Scripts\python.exe",
        )
    assert validate_pm2_process_payload(
        [payload[0]],
        repository_root=r"D:\WebSites\TestProjects\agb2bbackend",
        expected_python_path=r"D:\WebSites\TestProjects\agb2bbackend\venv\Scripts\python.exe",
        allow_missing=True,
    ) == {names[0]: {"status": "online", "cwd": r"D:\WebSites\TestProjects\agb2bbackend", "database": "AGB2B_COPY"}}
    with pytest.raises(ValueError, match="exactly"):
        validate_pm2_process_payload(
            [payload[0]],
            repository_root=r"D:\WebSites\TestProjects\agb2bbackend",
            expected_python_path=r"D:\WebSites\TestProjects\agb2bbackend\venv\Scripts\python.exe",
        )
    wrong_identity = {**payload[0], "pm2_env": {**payload[0]["pm2_env"], "env": {"AG_DB_DATABASE": "AGB2B"}}}
    with pytest.raises(ValueError, match="not positively verified"):
        validate_pm2_process_payload(
            [wrong_identity],
            repository_root=r"D:\WebSites\TestProjects\agb2bbackend",
            expected_python_path=r"D:\WebSites\TestProjects\agb2bbackend\venv\Scripts\python.exe",
            allow_missing=True,
        )


def test_approved_ecosystem_config_names_only_the_two_copy_apis_and_fresh_metrics(tmp_path):
    import json

    root = tmp_path
    deployment = root / "deployment"
    deployment.mkdir()
    actual_deployment = Path(__file__).parents[1] / "deployment"
    (deployment / "ecosystem.config.js").write_text(
        (actual_deployment / "ecosystem.config.js").read_text(encoding="utf-8"), encoding="utf-8"
    )
    config = json.loads((actual_deployment / "instances.json").read_text(encoding="utf-8"))
    (deployment / "instances.json").write_text(json.dumps(config), encoding="utf-8")
    assert validate_ecosystem_configuration(root)
    config["services"]["ag_api"]["instances"][0]["name"] = "unrelated-api"
    (deployment / "instances.json").write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(ValueError, match="unexpected COPY API"):
        validate_ecosystem_configuration(root)


def test_committed_purchase_schema_is_verified_without_reexecuting_ddl(monkeypatch):
    connection = SimpleNamespace(cursor=lambda: object())
    calls = []
    monkeypatch.setattr(
        rebuild_database, "markers", lambda _cursor: {rebuild_database.PRODUCT, rebuild_database.PAYMENT}
    )
    monkeypatch.setattr(rebuild_database, "verify_product_schema", lambda _cursor: calls.append("product-verify"))
    monkeypatch.setattr(rebuild_database, "purchase_schema_diagnostics", lambda *_args: [])
    monkeypatch.setattr(rebuild_database, "scalar", lambda *_args: 0)
    monkeypatch.setattr(rebuild_database, "purchase_schema", lambda _conn: calls.append("purchase-ddl"))
    monkeypatch.setattr(rebuild_database, "ensure_product_schema", lambda _conn: calls.append("product-ddl"))
    rebuild_database.ensure_remaining_application_schema(connection)
    assert calls == ["product-verify"]


def test_committed_purchase_marker_with_drift_stops_without_ddl(monkeypatch):
    connection = SimpleNamespace(cursor=lambda: object())
    calls = []
    monkeypatch.setattr(
        rebuild_database, "markers", lambda _cursor: {rebuild_database.PRODUCT, rebuild_database.PAYMENT}
    )
    monkeypatch.setattr(rebuild_database, "verify_product_schema", lambda _cursor: None)
    monkeypatch.setattr(rebuild_database, "purchase_schema_diagnostics", lambda *_args: ["one catalog mismatch"])
    monkeypatch.setattr(rebuild_database, "scalar", lambda *_args: 0)
    monkeypatch.setattr(rebuild_database, "purchase_schema", lambda _conn: calls.append("ddl"))
    with pytest.raises(RuntimeError, match="schema drift"):
        rebuild_database.ensure_remaining_application_schema(connection)
    assert calls == []


def test_only_one_committed_grant_checkpoint_resumes_through_missing_stage(monkeypatch, tmp_path):
    monkeypatch.setattr(rebuild_database, "TARGET", "AGB2B_COPY")
    monkeypatch.setenv("AG_REBUILD_EXPECTED_GENERATION", "a" * 64)
    args = SimpleNamespace(
        runtime_manifest=str(tmp_path / "runtime.json"),
        preview_file=str(tmp_path / "preview.json"),
        approval_template=str(tmp_path / "approval.json"),
        approval_policy=str(tmp_path / "policy.json"),
        expected_server="sql-copy",
        legacy_rehearsal_compatibility=True,
        confirm_offline_and_verified_backup=True,
    )
    for path in (args.runtime_manifest, args.approval_policy):
        Path(path).write_text("{}", encoding="utf-8")
    state = rebuild_database.pre_grant_checkpoint_markers() | {rebuild_database.GRANTS[0]}
    conn = SimpleNamespace(cursor=lambda: object(), close=lambda: None)
    calls = []
    monkeypatch.setattr(rebuild_database, "markers", lambda _cursor: set(state))
    monkeypatch.setattr(rebuild_database, "connect", lambda _server: conn)
    monkeypatch.setattr(
        rebuild_database, "_account_approval_ready", lambda *_args: pytest.fail("must not reconcile again")
    )
    monkeypatch.setattr(
        rebuild_database, "diagnose_partial_grant_checkpoint", lambda _conn: calls.append("validate-committed-grant")
    )
    monkeypatch.setattr(rebuild_database, "quiz_plan", lambda _cur: (calls.append("quiz-plan") or (3, 5, 0, 0)))
    monkeypatch.setattr(rebuild_database, "verify", lambda *_args, **_kwargs: calls.append("final-verify"))

    def resume(
        _args, _conn, *, grants_already_applied=False, partial_grant_resume=False, partial_grant_validated=False
    ):
        assert partial_grant_validated is partial_grant_resume
        calls.append(("resume", grants_already_applied, partial_grant_resume))
        state.update(rebuild_database.expected_migration_markers())

    monkeypatch.setattr(rebuild_database, "continue_after_account_reconciliation", resume)
    scripts = []
    monkeypatch.setattr(rebuild_database, "run_script", lambda _server, name, *args: scripts.append(name))
    monkeypatch.setattr(rebuild_database, "_fingerprint", lambda _cur, _sql: (1,))
    monkeypatch.setattr(rebuild_database, "_QUIZ_VERIFIED", {})
    rebuild_database.run_final_copy(args, conn)
    assert calls == ["validate-committed-grant", "quiz-plan", ("resume", False, True), "quiz-plan", "final-verify"]
    assert scripts.count("migrate_quiz_answers.py") == 1
    assert "live_migration.py" not in scripts


def _partial_grant_capacity_snapshots():
    created = datetime(2026, 12, 1)
    edited = datetime(2026, 12, 2)
    roles = [(101, "ins"), (202, "sch")]
    parents = [(11, 101, created, created), (22, 202, created, created)]
    packages = []
    current_packages = []
    audit = []
    for user_id, capacity_id in ((101, 11), (202, 22)):
        for offset, package in enumerate(rebuild_database.PSY):
            package_id = user_id * 100 + offset
            before = (package_id, capacity_id, user_id, package, 0, 0, 0, created, created)
            packages.append(before)
            if user_id == 101:
                current_packages.append((package_id, capacity_id, user_id, package, 1, 0, 1, created, edited))
                audit.append((package_id + 100000, user_id, capacity_id, package_id, package, 1, 0, 1, edited, edited))
            else:
                current_packages.append(before)
    return (
        {"capacity": parents, "packages": packages, "audit": [], "archives": []},
        {"capacity": parents, "packages": current_packages, "audit": audit, "archives": []},
        roles,
    )


def test_partial_grant_delta_accepts_only_committed_ins_ocon_family():
    baseline, current, roles = _partial_grant_capacity_snapshots()
    result = rebuild_database.validate_post_grant_capacity_delta(baseline, current, roles, granted_user_ids={101})
    assert result["grant_packages"] == len(rebuild_database.PSY)
    assert result["new_grant_audit_rows"] == len(rebuild_database.PSY)


def test_partial_grant_delta_rejects_ungranted_role_balance_drift():
    baseline, current, roles = _partial_grant_capacity_snapshots()
    row = list(current["packages"][len(rebuild_database.PSY)])
    row[4] = 1
    row[6] = 1
    current["packages"][len(rebuild_database.PSY)] = tuple(row)
    with pytest.raises(
        RuntimeError, match="Unexpected package insertion or deletion|Unrelated capacity package changed"
    ):
        rebuild_database.validate_post_grant_capacity_delta(baseline, current, roles, granted_user_ids={101})


_DEPLOYMENT = Path(__file__).resolve().parents[1] / "deployment"


def test_coordinator_parameter_defaults_never_use_script_root():
    """powershell.exe -File leaves $PSScriptRoot empty while defaults are evaluated."""
    script = (_DEPLOYMENT / "refresh-and-migrate.ps1").read_text(encoding="utf-8")
    param_block = script[script.index("param(") : script.index("\n)\n")]
    assert "PSScriptRoot" not in param_block
    assert "MyInvocation" not in param_block
    after = script[script.index("\n)\n") :]
    assert "Resolve-ScriptDirectory $PSScriptRoot $MyInvocation.MyCommand.Path" in after


def test_cmd_wrapper_forwards_to_the_coordinator_with_crlf():
    raw = (_DEPLOYMENT / "refresh-and-migrate.cmd").read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n")
    text = raw.decode("ascii")
    assert '-File "%~dp0refresh-and-migrate.ps1" %*' in text
    assert "exit /b %ERRORLEVEL%" in text


def test_backup_header_checks_keep_every_identity_and_integrity_field():
    script = (_DEPLOYMENT / "refresh-and-migrate.ps1").read_text(encoding="utf-8")
    body = script[script.index("function Get-BackupHeaderChecks") : script.index("function Assert-BackupHeader")]
    for check in (
        "single_backup_set",
        "database_name",
        "backup_type_full_database",
        "server_name",
        "backup_set_guid",
        "is_copy_only",
        "has_backup_checksums",
        "binding_id_is_database_guid",
        "database_creation_date_to_second",
    ):
        assert f"'{check}" in body
    assert "RESTORE VERIFYONLY" in script[script.index("function Invoke-RefreshRestore") :]
