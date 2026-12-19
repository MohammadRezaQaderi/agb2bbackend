"""NAMA-09.0 refresh gates (helper/db/refresh_nama.py) on synthetic data."""

import json
import sqlite3

import pytest

from helper.db import refresh_nama

ROOT = r"D:\WebSites\TestProjects\agb2bbackend"


def _db(*statements):
    conn = sqlite3.connect(":memory:")
    for statement in statements:
        conn.execute(statement)
    cursor = conn.cursor()

    def exists(table):
        return (
            cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None
        )

    return cursor, exists


def test_fresh_copy_without_nama_tables_has_no_production_activity():
    cursor, exists = _db()
    assert refresh_nama.production_activity(cursor, exists) == {
        "nama_requests": 0,
        "admin_sessions": 0,
        "price_publications": 0,
        "nama_orders": 0,
    }
    assert refresh_nama.cutover_lock_reasons(nama_enabled=False, activity={"x": 0}) == []


def test_conversion_writes_alone_never_engage_the_lock():
    cursor, exists = _db(
        "CREATE TABLE nama_request (action TEXT)",
        "INSERT INTO nama_request VALUES ('legacy_conversion'), ('legacy_conversion')",
        "CREATE TABLE admin_session (id INT)",
        "CREATE TABLE nama_price_activation (id INT)",
        "CREATE TABLE purchase_order_item (category TEXT)",
        "INSERT INTO purchase_order_item VALUES ('AG'), ('SCL')",
    )
    activity = refresh_nama.production_activity(cursor, exists)
    assert not any(activity.values())


@pytest.mark.parametrize(
    "statement, key",
    [
        ("INSERT INTO nama_request VALUES ('allocate')", "nama_requests"),
        ("INSERT INTO admin_session VALUES (1)", "admin_sessions"),
        ("INSERT INTO nama_price_activation VALUES (1)", "price_publications"),
        ("INSERT INTO purchase_order_item VALUES ('NAMA')", "nama_orders"),
    ],
)
def test_any_production_write_engages_the_lock(statement, key):
    cursor, exists = _db(
        "CREATE TABLE nama_request (action TEXT)",
        "CREATE TABLE admin_session (id INT)",
        "CREATE TABLE nama_price_activation (id INT)",
        "CREATE TABLE purchase_order_item (category TEXT)",
        statement,
    )
    activity = refresh_nama.production_activity(cursor, exists)
    assert activity[key] == 1
    assert refresh_nama.cutover_lock_reasons(nama_enabled=False, activity=activity) == [f"{key}=1"]


def test_nama_enabled_alone_engages_the_lock():
    reasons = refresh_nama.cutover_lock_reasons(nama_enabled=True, activity={})
    assert reasons and "AG_NAMA_ENABLED" in reasons[0]


def test_completion_gates_require_verified_conversion_and_unconfigured_pricing():
    ok = dict(nama_enabled=False, mellat_enabled=False, conversion_state="verified", active_price_schedule=None)
    assert refresh_nama.completion_problems(**ok) == []
    assert refresh_nama.completion_problems(**{**ok, "conversion_state": "applied"})
    assert refresh_nama.completion_problems(**{**ok, "conversion_state": None})
    assert refresh_nama.completion_problems(**{**ok, "active_price_schedule": 4})
    assert refresh_nama.completion_problems(**{**ok, "nama_enabled": True})
    assert refresh_nama.completion_problems(**{**ok, "mellat_enabled": True})


def _process(name, cwd, database=None, status="online"):
    env = {"pm_cwd": cwd, "status": status, "env": {}}
    if database:
        env["env"]["AG_DB_DATABASE"] = database
    return {"name": name, "pm2_env": env}


def test_affected_processes_cover_copy_workers_but_never_production_or_the_apis():
    payload = [
        _process("ag-test-api-primary-1", ROOT, "AGB2B_COPY"),
        _process("ags-test-student-api-primary-1", ROOT, "AGB2B_COPY"),
        _process("ag-report-scheduler", ROOT, "AGB2B_COPY"),
        _process("copy-worker-elsewhere", r"D:\Other", "AGB2B_COPY", status="stopped"),
        _process("checkout-tool", ROOT.lower() + "\\"),
        _process("production-api", r"D:\WebSites\AGB2B", "AGB2B"),
        _process("production-from-this-checkout", ROOT, "AGB2B"),
        _process("unrelated", r"D:\rond-bot"),
    ]
    assert refresh_nama.affected_pm2_processes(payload, repository_root=ROOT) == {
        "ag-report-scheduler": "online",
        "checkout-tool": "online",
        "copy-worker-elsewhere": "stopped",
    }


def test_affected_processes_reject_bad_inventories():
    with pytest.raises(ValueError):
        refresh_nama.affected_pm2_processes({"not": "a list"}, repository_root=ROOT)
    duplicate = [_process("w", ROOT, "AGB2B_COPY"), _process("w", ROOT, "AGB2B_COPY")]
    with pytest.raises(ValueError):
        refresh_nama.affected_pm2_processes(duplicate, repository_root=ROOT)


def test_cli_lists_affected_processes(tmp_path):
    path = tmp_path / "pm2.json"
    path.write_text(json.dumps([_process("ag-report-scheduler", ROOT, "AGB2B_COPY")]), encoding="utf-8")
    lines = []
    code = refresh_nama.main(["--affected-pm2-json", str(path), "--repository-root", ROOT], printer=lines.append)
    assert code == 0 and json.loads(lines[0]) == {"ag-report-scheduler": "online"}


def test_report_queue_gate(monkeypatch):
    class FakeRedis:
        length = 0

        def __init__(self, **_):
            pass

        def llen(self, name):
            assert name == "userAGB2BCOPYReport"
            return FakeRedis.length

        def close(self):
            pass

    monkeypatch.setattr("redis.Redis", FakeRedis)
    monkeypatch.setattr("config.REDIS_QUEUE_NAME", "userAGB2BCOPYReport")
    lines = []
    assert refresh_nama.main(["--check-report-queue"], printer=lines.append) == 0
    FakeRedis.length = 3
    assert refresh_nama.main(["--check-report-queue"], printer=lines.append) == refresh_nama.EXIT_QUEUE_BUSY
    assert lines == ["REPORT_QUEUE_EMPTY", "REPORT_QUEUE_BUSY pending=3"]
