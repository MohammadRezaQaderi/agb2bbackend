"""Pure preflight validation used by the one-command Windows COPY coordinator."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

SOURCE = "AGB2B"
DESTINATION = "AGB2B_COPY"
PROTECTED = "AGB2B"


def validate_refresh_policy(policy, account_policy, *, configured_server, mellat_enabled):
    if policy.get("source_database") != SOURCE or policy.get("destination_database") != DESTINATION:
        raise ValueError("Refresh policy must name only AGB2B as source and AGB2B_COPY as destination.")
    if not configured_server or policy.get("sql_server", "").casefold() != configured_server.casefold():
        raise ValueError("Refresh policy SQL Server differs from the configured server identity.")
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
    parser.add_argument("--validate-policy", required=True)
    parser.add_argument("--account-policy", required=True)
    args = parser.parse_args()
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
