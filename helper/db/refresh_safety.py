"""Pure preflight validation used by the one-command Windows COPY coordinator."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from pathlib import PureWindowsPath

SOURCE = "AGB2B"
DESTINATION = "AGB2B_COPY"
PROTECTED = "AGB2B"


def validate_refresh_policy(policy, account_policy, *, configured_server, mellat_enabled):
    if policy.get("source_database") != SOURCE or policy.get("destination_database") != DESTINATION:
        raise ValueError("Refresh policy must name only AGB2B as source and AGB2B_COPY as destination.")
    if not configured_server or policy.get("sql_connection_address", "").casefold() != configured_server.casefold():
        raise ValueError("Refresh policy SQL connection address differs from the configured address.")
    if not policy.get("expected_server_name"):
        raise ValueError("Refresh policy must name the expected SERVERPROPERTY ServerName separately.")
    if policy.get("destination_database") == PROTECTED:
        raise ValueError("Production AGB2B is never a refresh destination.")
    if mellat_enabled:
        raise ValueError("Mellat must remain disabled during refresh/migration.")
    for key in ("backup_directory", "data_directory", "log_directory"):
        value = policy.get(key)
        if not isinstance(value, str) or not Path(value).is_absolute() or not Path(value).is_dir():
            raise ValueError(f"Private refresh policy {key} must name an existing absolute directory.")
    redis = policy.get("migration_redis")
    if not isinstance(redis, dict) or not redis.get("host") or not str(redis.get("port", "")).isdecimal():
        raise ValueError("A dedicated migration Redis endpoint is required.")
    if not str(redis.get("database", "")).isdecimal():
        raise ValueError("Migration Redis database index must be numeric.")
    if not str(redis.get("otp_namespace", "")).startswith("AGB2B_REHEARSAL_"):
        raise ValueError("Migration OTP namespace is not isolated.")
    if (
        str(redis["host"]).casefold() == str(os.environ.get("AG_REDIS_HOST", "")).casefold()
        and int(redis["port"]) == int(os.environ.get("AG_REDIS_PORT", 6379))
        and int(redis["database"]) == int(os.environ.get("AG_REDIS_DB", 1))
    ):
        raise ValueError("Migration Redis endpoint/database overlaps application Redis.")
    from helper.db.account_reconciliation import validate_policy_structure

    validate_policy_structure(account_policy)
    return True


def validate_pm2_process_payload(
    payload,
    *,
    repository_root,
    expected_python_path=None,
    required_database=DESTINATION,
    allow_missing=False,
):
    """Return sanitized target process states after strict PM2 JSON validation."""
    if not isinstance(payload, list):
        raise ValueError("PM2 process inventory must be a JSON array.")
    expected_root = PureWindowsPath(str(repository_root)).as_posix().rstrip("/").casefold()
    result = {}
    wanted = {"ag-test-api-primary-1", "ags-test-student-api-primary-1"}
    for process in payload:
        if not isinstance(process, dict) or process.get("name") not in wanted:
            continue
        name = process["name"]
        if name in result:
            raise ValueError("PM2 returned duplicate approved API process entries.")
        env = process.get("pm2_env")
        if not isinstance(env, dict):
            raise ValueError("Approved PM2 API is missing its process identity.")
        cwd = env.get("pm_cwd")
        actual_root = PureWindowsPath(str(cwd or "")).as_posix().rstrip("/").casefold()
        if actual_root != expected_root:
            raise ValueError("Approved PM2 API is not running from the exact COPY application directory.")
        if expected_python_path:
            expected_python = PureWindowsPath(str(expected_python_path)).as_posix().casefold()
            actual_python = PureWindowsPath(str(env.get("pm_exec_path", ""))).as_posix().casefold()
            if actual_python != expected_python:
                raise ValueError("Approved PM2 API is not using the repository virtual-environment Python.")
        process_environment = env.get("env")
        if not isinstance(process_environment, dict):
            raise ValueError("Approved PM2 API is missing its environment identity.")
        database_values = [
            value for key, value in process_environment.items() if str(key).casefold() == "ag_db_database"
        ]
        if len(database_values) != 1 or str(database_values[0]) != required_database:
            raise ValueError("Approved PM2 API is not positively verified for AGB2B_COPY.")
        status = str(env.get("status", "")).casefold()
        if status not in {"online", "stopped", "launching", "errored"}:
            raise ValueError("Approved PM2 API has an unknown process status.")
        result[name] = {"status": status, "cwd": str(cwd), "database": str(database_values[0])}
    if (not allow_missing and set(result) != wanted) or not set(result).issubset(wanted):
        raise ValueError("PM2 inventory does not contain both approved COPY APIs exactly once.")
    return result


def validate_ecosystem_configuration(repository_root):
    """Validate the exact two API entries and the metrics-safe ecosystem launcher."""
    root = Path(repository_root).resolve()
    config_path = root / "deployment" / "instances.json"
    ecosystem_path = root / "deployment" / "ecosystem.config.js"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    services = config.get("services")
    expected = {
        "ag_api": ("ag-test-api-primary-1", 5559),
        "ags_api": ("ags-test-student-api-primary-1", 5560),
    }
    if not isinstance(services, dict) or set(services) != set(expected):
        raise ValueError("Ecosystem configuration must contain only the two approved COPY API services.")
    for service, (name, port) in expected.items():
        instances = services[service].get("instances") if isinstance(services[service], dict) else None
        if (
            not isinstance(instances, list)
            or len(instances) != 1
            or instances[0].get("name") != name
            or int(instances[0].get("port", -1)) != port
        ):
            raise ValueError("Ecosystem configuration contains an unexpected COPY API name or port.")
    scheduler = config.get("scheduler")
    if scheduler and scheduler.get("enabled", True) is not False:
        raise ValueError("The report scheduler must remain disabled in the approved API configuration.")
    source = ecosystem_path.read_text(encoding="utf-8")
    required_fragments = (
        "path.resolve(deploymentDir, '..')",
        "path.join(deploymentDir, 'instances.json')",
        "path.join(projectRoot, 'venv', 'Scripts', 'python.exe')",
        "function prepareMetricsDir(instanceName)",
        "PROMETHEUS_MULTIPROC_DIR: metricsDir",
        "script: pythonPath",
        "cwd: projectRoot",
    )
    if any(fragment not in source for fragment in required_fragments):
        raise ValueError("Ecosystem launcher no longer satisfies the approved venv and fresh metrics configuration.")
    return True


def derive_private_account_policy(preview, manifest):
    """Convert one exact, previously approved preview into reusable private decisions."""
    from helper.db.account_reconciliation import (
        _policy_capacity_collisions,
        approval_policy_fingerprints,
        policy_reference_hash,
        validate_approval_manifest,
        validate_policy_structure,
    )

    if not isinstance(preview, dict) or not isinstance(manifest, dict):
        raise ValueError("Prior preview and approval must both be JSON objects.")
    validate_approval_manifest(preview, manifest)
    policy = {
        "format_version": 1,
        "approved_account_removals": manifest["approved_account_removals"],
        "approved_merge_map": manifest["approved_merge_map"],
        "approved_account_retirements": manifest["approved_account_retirements"],
        "approved_unresolved_phone_groups": manifest["approved_unresolved_phone_groups"],
        "phone_corrections": manifest["phone_corrections"],
        "phone_account_identity_approvals": manifest["phone_account_identity_approvals"],
        "profile_decisions": manifest["profile_decisions"],
        "retirement_profile_decisions": manifest["retirement_profile_decisions"],
        "operational_reference_inventory_sha256": policy_reference_hash(preview),
        "profile_id_reference_inventory_sha256": manifest["profile_id_reference_inventory_sha256"],
        "approve_ownership_transfers": manifest["approve_ownership_transfers"],
        "approve_capacity_history_preservation": manifest["approve_capacity_history_preservation"],
        "capacity_audit_inventory_sha256": manifest["capacity_audit_inventory_sha256"],
        "approve_capacity_transfers": manifest["approve_capacity_transfers"],
        "retirement_capacity_policy": "archive_remove_only_when_zero_usage_and_reviewed_inventory_matches",
        "approve_reviewed_setting_pair": manifest["reviewed_setting_pair_decision"][
            "approve_delete_1073_after_dependency_checks"
        ],
        "approve_phone_corrections": manifest["approve_phone_corrections"],
        "approved_inventory_fingerprints": approval_policy_fingerprints(preview),
        "capacity_collisions": {},
        "setting_decisions": {},
    }
    capacity_decisions = manifest["capacity_decisions"]
    for collision in _policy_capacity_collisions(preview):
        decision = capacity_decisions[collision["decision_key"]]
        policy["capacity_collisions"][collision["decision_key"]] = {
            "source": {
                key: collision["source"][key] for key in ("user_id", "package_name", "allowed", "used", "total_allowed")
            },
            "target": {
                key: collision["target"][key] for key in ("user_id", "package_name", "allowed", "used", "total_allowed")
            },
            "preserve_source_entitlement": decision["preserve_source_entitlement"],
        }
    settings_by_id = {str(row["setting_id"]): row for row in preview["settings"]}
    for item in preview["setting_decisions_required"]:
        setting = settings_by_id[str(item["setting_id"])]
        key = f"{item['loser']}:{setting['package_name']}:{setting['quiz_id']}"
        policy["setting_decisions"][key] = manifest["setting_decisions"][str(item["setting_id"])]
    validate_policy_structure(policy)
    return policy


def validate_move_plan(source_paths, move_paths, owners, *, destination_database=DESTINATION):
    """Reject source overwrite, duplicate MOVE paths, and unrelated database files."""
    if destination_database != DESTINATION or destination_database == PROTECTED:
        raise ValueError("Only AGB2B_COPY may receive a restore.")
    normalize = lambda value: str(Path(value).resolve()).casefold()
    source = {normalize(path) for path in source_paths}
    target = [normalize(path) for path in move_paths]
    if not target or len(target) != len(set(target)) or source.intersection(target):
        raise ValueError("Restore MOVE paths are empty, duplicated, or overlap source physical files.")
    if len(owners) != len(target) or any(owner not in (None, DESTINATION) for owner in owners):
        raise ValueError("Restore MOVE path belongs to an unrelated database.")
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--validate-policy")
    modes.add_argument("--validate-move-plan")
    modes.add_argument("--validate-pm2-json")
    modes.add_argument("--validate-ecosystem", action="store_true")
    modes.add_argument("--initialize-account-policy", action="store_true")
    parser.add_argument("--account-policy")
    parser.add_argument("--repository-root")
    parser.add_argument("--prior-preview")
    parser.add_argument("--prior-manifest")
    parser.add_argument("--output-policy")
    parser.add_argument("--allow-missing-targets", action="store_true")
    args = parser.parse_args()
    if args.allow_missing_targets and not args.validate_pm2_json:
        parser.error("--allow-missing-targets requires --validate-pm2-json")
    if args.validate_move_plan:
        plan = json.loads(Path(args.validate_move_plan).read_text(encoding="utf-8"))
        validate_move_plan(
            plan["source_paths"],
            plan["move_paths"],
            plan["owners"],
            destination_database=plan.get("destination_database", DESTINATION),
        )
        print("RESTORE_MOVE_PLAN_VALID", flush=True)
        return
    if args.validate_pm2_json:
        if not args.repository_root:
            parser.error("--repository-root is required with --validate-pm2-json")
        payload = json.loads(Path(args.validate_pm2_json).read_text(encoding="utf-8"))
        states = validate_pm2_process_payload(
            payload,
            repository_root=args.repository_root,
            expected_python_path=str(PureWindowsPath(args.repository_root) / "venv" / "Scripts" / "python.exe"),
            allow_missing=args.allow_missing_targets,
        )
        print(json.dumps({name: row["status"] for name, row in sorted(states.items())}, sort_keys=True), flush=True)
        return
    if args.validate_ecosystem:
        if not args.repository_root:
            parser.error("--repository-root is required with --validate-ecosystem")
        validate_ecosystem_configuration(args.repository_root)
        print("APPROVED_COPY_ECOSYSTEM_VALID", flush=True)
        return
    if args.initialize_account_policy:
        if not (args.prior_preview and args.prior_manifest and args.output_policy):
            parser.error(
                "--prior-preview, --prior-manifest, and --output-policy are required with --initialize-account-policy"
            )
        policy = derive_private_account_policy(
            json.loads(Path(args.prior_preview).read_text(encoding="utf-8")),
            json.loads(Path(args.prior_manifest).read_text(encoding="utf-8")),
        )
        output = Path(args.output_policy)
        output.parent.mkdir(parents=True, exist_ok=True)
        content = json.dumps(policy, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
        if output.exists():
            if output.read_text(encoding="utf-8") != content:
                raise ValueError("Existing private account policy differs; refusing to overwrite it.")
        else:
            temporary = output.with_name(output.name + ".tmp")
            temporary.write_text(content, encoding="utf-8")
            temporary.replace(output)
        if os.name != "nt":
            output.chmod(0o600)
        print("PRIVATE_ACCOUNT_POLICY_INITIALIZED; prior preview and approval matched exactly.", flush=True)
        return
    if not args.account_policy:
        parser.error("--account-policy is required with --validate-policy")
    policy = json.loads(Path(args.validate_policy).read_text(encoding="utf-8"))
    account_policy = json.loads(Path(args.account_policy).read_text(encoding="utf-8"))
    validate_refresh_policy(
        policy,
        account_policy,
        configured_server=os.environ.get("AG_DB_SERVER", ""),
        mellat_enabled=os.environ.get("AG_MELLAT_ENABLED", "false").casefold() in {"true", "yes", "1", "on"},
    )
    print("REFRESH_POLICY_PREFLIGHT_PASS", flush=True)


if __name__ == "__main__":
    main()
