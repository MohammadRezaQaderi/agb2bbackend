"""Service-free checks of the legacy payment cleanup; SQL Server behaviour is in tests/sqlserver."""

import json
import re
from pathlib import Path

import pytest

from helper.db import legacy_payment_cleanup as cleanup
from helper.db import refresh_nama

SCRIPT = (Path(__file__).resolve().parents[1] / "deployment" / "refresh-and-migrate.ps1").read_text(encoding="utf-8")
RUN = "a" * 32
GENERATION = "d" * 64


def _plan(**changes):
    table = {"rows": 1, "min_id": 3, "max_id": 3, "sha256": "0" * 64}
    content = {
        "version": 1,
        "workflow_id": RUN,
        "generation": GENERATION,
        "tables": {"payment": table, "payment_log": table},
    }
    content.update(changes)
    return {**content, "plan_sha256": cleanup._digest(content)}


def _never_connect():
    raise AssertionError("must stop before connecting")


def test_a_plan_is_bound_to_its_run_and_restore():
    plan = _plan()
    assert cleanup.check_plan(plan, workflow_id=RUN, generation=GENERATION) is plan
    for bad in ({**plan, "generation": "e" * 64}, {**plan, "version": 2}, [], _plan(tables={"payment": {}})):
        with pytest.raises(cleanup.LegacyPaymentError):
            cleanup.check_plan(bad, workflow_id=RUN, generation=GENERATION)
    for run, generation in (("b" * 32, GENERATION), (RUN, "e" * 64)):
        with pytest.raises(cleanup.LegacyPaymentError, match="another run or restore"):
            cleanup.check_plan(plan, workflow_id=run, generation=generation)
    assert len(cleanup.marker_name(plan)) <= 255


@pytest.mark.parametrize(
    "missing",
    ["AG_DB_DATABASE", "AG_REBUILD_EXPECTED_DATABASE", "AG_REBUILD_EXPECTED_SERVER", "AG_REBUILD_EXPECTED_GENERATION"],
)
def test_a_step_not_bound_by_the_workflow_never_queries(monkeypatch, missing):
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_COPY")
    monkeypatch.setenv("AG_REBUILD_EXPECTED_DATABASE", "AGB2B_COPY")
    monkeypatch.setenv("AG_REBUILD_EXPECTED_SERVER", "server")
    monkeypatch.setenv("AG_REBUILD_EXPECTED_GENERATION", GENERATION)
    monkeypatch.setenv(missing, "AGB2B" if "DATABASE" in missing else "")
    with pytest.raises(cleanup.LegacyPaymentError, match="did not bind"):
        cleanup.check_target(object())


def test_every_new_flow_and_nama_table_is_protected():
    names = cleanup.protected_names(
        ["payment", "payment_log", "payment_attempt", "capacity_logs", "nama_future", "stu", "users", "api_logs"]
    )
    assert names == ["capacity_logs", "nama_future", "payment_attempt", "stu", "users"]


def test_unsafe_command_lines_stop_before_connecting(tmp_path):
    plan = tmp_path / "plan.json"
    repository = Path(cleanup.__file__).resolve().parents[2]
    apply = ["--apply", "--workflow-id", RUN]
    for argv, reason in (
        ([*apply, "--plan-file", str(plan)], "confirm-verified-backup"),
        ([*apply, "--confirm-verified-backup"], "--plan-file"),
        ([*apply, "--confirm-verified-backup", "--plan-file", str(plan)], "missing or unreadable"),
        (["--plan", "--workflow-id", RUN, "--plan-file", str(repository / "x.json")], "outside the repository"),
    ):
        with pytest.raises(cleanup.LegacyPaymentError, match=reason):
            cleanup.main(argv, connect=_never_connect)


def test_the_coordinator_uses_arguments_this_command_accepts():
    calls = re.findall(r"'helper\.db\.legacy_payment_cleanup' (.+?) -StreamOutput", SCRIPT)
    assert len(calls) == 3
    flags = set(
        re.findall(r"'(--[a-z-]+)'", " ".join(calls) + SCRIPT.split("function Get-LegacyPaymentArguments")[1][:200])
    )
    known = {option for action in cleanup._parser()._actions for option in action.option_strings}
    assert (
        flags == {"--plan", "--apply", "--verify", "--confirm-verified-backup", "--workflow-id", "--plan-file"} <= known
    )


def test_the_completion_gate_fails_while_legacy_rows_remain():
    ok = dict(nama_enabled=False, mellat_enabled=False, conversion_state="verified", active_price_schedule=None)
    assert refresh_nama.completion_problems(**ok, legacy_payment_rows=0) == []
    assert "2 legacy payment rows" in json.dumps(refresh_nama.completion_problems(**ok, legacy_payment_rows=2))
