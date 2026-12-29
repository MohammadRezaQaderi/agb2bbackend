"""Reviewed, fail-closed account reconciliation for guarded COPY rebuilds.

Preview and approval files contain personal and profile data. Keep them outside
the repository and restrict access to the rehearsal operator.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from quiz_packages.psy.generated_manifest import PACKAGE_NAMES  # noqa: E402

AUTHORIZED_TARGETS = {"AGB2B_REHEARSAL_COPY", "AGB2B_COPY"}
PROTECTED_TARGET = "AGB2B"
TARGET = os.environ.get("AG_DB_DATABASE", "AGB2B_REHEARSAL_COPY")
MARKER = "2026_12_06_reconcile_reviewed_accounts"
ACCOUNT_MERGES = {
    6740: 6739,
    11695: 9247,
    6162: 6163,
    12628: 12626,
    6453: 6456,
    8719: 8720,
    3425: 3393,
    5013: 4840,
    5473: 5472,
}
# These accounts are retired under distinct, reviewed rules. They are never
# represented as cross-role merges or capacity transfers.
ACCOUNT_RETIREMENTS = {
    11589: "archive_school_profile_and_settings",
    3897: "retire_profileless_ocon_after_dependency_and_capacity_checks",
    3898: "retire_profileless_ocon_after_dependency_and_capacity_checks",
    3899: "retire_profileless_ocon_after_dependency_and_capacity_checks",
    1685: "retire_profileless_ocon_after_dependency_and_capacity_checks",
}
REMOVED_ACCOUNT_IDS = set(ACCOUNT_MERGES) | set(ACCOUNT_RETIREMENTS)
# Physical identity map for the accepted rehearsal only. Final COPY approval
# resolves these packages by package_name and binds its current IDs in preview.
REVIEWED_RETIREMENT_PSY_PACKAGES = {
    22717: "PSY_ANX",
    22718: "PSY_COPING_STRATEGIES",
    22719: "PSY_DEP",
    22720: "PSY_EQ_IQ",
    22721: "PSY_GARDNER",
    22722: "PSY_INTERNET",
    22723: "PSY_MBTI",
    22724: "PSY_MOTIVATION",
    22725: "PSY_NEEDS",
    22726: "PSY_NEO",
    22727: "PSY_OCD",
    22728: "PSY_SCL90",
    22729: "PSY_SOCIAL",
    22730: "PSY_STUDY_SKILLS",
}
REVIEWED_RETIREMENT_PSY_PACKAGE_NAMES = frozenset(REVIEWED_RETIREMENT_PSY_PACKAGES.values())
PHONE_CORRECTION_IDS = (11984, 12554)
UNRESOLVED_GROUPS = ((9241, 11468), (5901, 11926))
EXPECTED_LEGACY_PHONE_GROUPS = {
    (6162, 6163),
    (9247, 11695),
    (9241, 11468),
    (12626, 12628),
    (6453, 6456),
    (6739, 6740),
    (8719, 8720),
    (11983, 11984),
    (5472, 5473),
    (12553, 12554),
    (11561, 11589),
    (3896, 3897, 3898, 3899),
    (5901, 11926),
    (3393, 3425),
    (4840, 5013),
    (1684, 1685),
}
EXPECTED_OWNERSHIP_TRANSFERS = {
    (11695, "stu", "owner_user_id"): 3,
    (11695, "con", "owner_user_id"): 1,
    (11695, "student_package_access", "owner_user_id"): 3,
    (6740, "stu", "owner_user_id"): 1,
    (6740, "con", "owner_user_id"): 1,
    (6740, "student_package_access", "owner_user_id"): 1,
}
EXPECTED_FINAL_STUDENTS = {9247: 5, 6739: 49}
EXPECTED_USERS_BEFORE = 18850
EXPECTED_USERS_AFTER = 18836
FINAL_COPY_TARGET = "AGB2B_COPY"
ORGANIZATION_CONTEXT_FIELDS = {
    "org_id",
    "organization_id",
    "tenant_id",
    "company_id",
    "organization_user_id",
    "school_id",
    "school_user_id",
    "owner_user_id",
}
# This legacy snapshot table is retained for audit/history and its sch_id values
# are identities from the old school profile table, not operational foreign keys.
# Keep the exception exact; other *_old references still require review.
REVIEWED_PROFILE_HISTORY_REFERENCES = {("dbo", "sch_old", "sch", "sch_id")}
PROFILE_IDENTITY_COLUMNS = {"ins": "ins_id", "sch": "sch_id", "ocon": "ocon_id", "con": "con_id", "stu": "stu_id"}


class ReconciliationError(RuntimeError):
    """The preview, approval, or current data failed a reviewed invariant."""


class ReconciliationRolledBack(ReconciliationError):
    """Apply failed before commit and the driver confirmed rollback."""


class ReconciliationCommitUncertain(ReconciliationError):
    """The commit call failed or rollback could not establish the durable outcome."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ReconciliationError(message)


def validate_reconciliation_target(target_database: str, configured_database: str | None) -> None:
    require(target_database in AUTHORIZED_TARGETS, "Account reconciliation target is not explicitly authorized.")
    require(target_database != PROTECTED_TARGET, "Production AGB2B is never an account-reconciliation target.")
    require(target_database == TARGET, "Account reconciliation target differs from the process authorization.")
    require(configured_database == target_database, "AG_DB_DATABASE must exactly match the explicit target.")


def validate_account_reconciliation_checkpoint(applied_markers: set[str]) -> None:
    from helper.db.rebuild_database import ACCOUNT_RECONCILIATION, GRANTS, PREPARED

    require(PREPARED in applied_markers, "Account reconciliation requires the prepared pre-grant checkpoint.")
    require(ACCOUNT_RECONCILIATION not in applied_markers, "Account reconciliation marker already exists; verify only.")
    require(not applied_markers.intersection(GRANTS), "Account reconciliation must finish before PSY capacity grants.")


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json(value)).hexdigest()


def _reference_table_name(value: Any) -> str:
    """Normalize SQL Server scanner output (dbo.stu) to inventory keys (stu)."""
    return str(value).replace("[", "").replace("]", "").split(".")[-1].casefold()


def phone_groups(users: list[dict[str, Any]]) -> set[tuple[int, ...]]:
    by_phone: dict[str, list[int]] = defaultdict(list)
    for user in users:
        phone = user.get("phone")
        if phone is not None:
            by_phone[str(phone)].append(int(user["user_id"]))
    return {tuple(sorted(ids)) for ids in by_phone.values() if len(ids) > 1}


def validate_phone_corrections(users: list[dict[str, Any]], replacements: dict[int | str, str]) -> dict[int, str]:
    replacements = {int(user_id): str(phone).strip() for user_id, phone in replacements.items()}
    require(
        set(replacements) == set(PHONE_CORRECTION_IDS),
        "Phone correction manifest must contain exactly 11984 and 12554.",
    )
    for user_id, phone in replacements.items():
        require(re.fullmatch(r"09\d{9}", phone) is not None, f"Replacement phone for user {user_id} is invalid.")
    require(len(set(replacements.values())) == len(replacements), "Replacement phone numbers must be unique.")
    current_by_phone: dict[str, set[int]] = defaultdict(set)
    current_by_id = {int(user["user_id"]): str(user["phone"]) for user in users if user.get("phone") is not None}
    for user in users:
        if user.get("phone") is not None:
            current_by_phone[str(user["phone"])].add(int(user["user_id"]))
    for user_id, phone in replacements.items():
        require(
            phone != current_by_id.get(user_id),
            f"Replacement phone for user {user_id} must change the duplicate value.",
        )
        owners = current_by_phone.get(phone, set()) - {user_id}
        require(not owners, f"Replacement phone for user {user_id} is already assigned.")
    return replacements


def validate_capacity_decision(
    source: dict[str, Any], target: dict[str, Any], decision: dict[str, Any]
) -> dict[str, int]:
    """Sum usage and preserve only explicitly approved remaining source allowance."""
    require(
        decision.get("source_capacity_package_id") == source["capacity_package_id"],
        "Capacity source row differs from preview.",
    )
    require(
        decision.get("target_capacity_package_id") == target["capacity_package_id"],
        "Capacity target row differs from preview.",
    )
    maximum = 2_147_483_647
    counters = {}
    for label, row in (("source", source), ("target", target)):
        values = {key: row.get(key) for key in ("allowed", "used", "total_allowed")}
        require(
            all(type(value) is int and 0 <= value <= maximum for value in values.values()),
            f"Capacity {label} counters must be nonnegative SQL INT values.",
        )
        require(
            values["total_allowed"] == values["allowed"] + values["used"],
            f"Capacity {label} total_allowed must equal remaining allowed plus recorded used.",
        )
        counters[label] = values
    require(
        isinstance(decision.get("preserve_source_entitlement"), bool),
        "Capacity collision must explicitly classify the source allowance.",
    )
    used = counters["source"]["used"] + counters["target"]["used"]
    allowed = counters["target"]["allowed"] + (
        counters["source"]["allowed"] if decision["preserve_source_entitlement"] else 0
    )
    total_allowed = allowed + used
    allowed = decision.get("resulting_allowed")
    require(
        type(allowed) is int
        and allowed
        == counters["target"]["allowed"]
        + (counters["source"]["allowed"] if decision["preserve_source_entitlement"] else 0),
        "Approved resulting allowance must exactly match the reviewed remaining-capacity decision.",
    )
    require(
        used <= maximum and total_allowed <= maximum,
        "Merged capacity counters exceed SQL INT range.",
    )
    return {"allowed": allowed, "used": used, "total_allowed": total_allowed}


def build_preview(snapshot: dict[str, Any], phone_replacements: dict[int | str, str]) -> dict[str, Any]:
    users = snapshot["users"]
    ids = {int(user["user_id"]) for user in users}
    require(len(users) == len(ids), "User IDs are not unique in the current inventory.")
    if TARGET != FINAL_COPY_TARGET:
        require(
            len(users) == EXPECTED_USERS_BEFORE,
            "Rehearsal user count differs from its fixed reviewed source evidence.",
        )
    require(
        REMOVED_ACCOUNT_IDS <= ids and set(ACCOUNT_MERGES.values()) <= ids,
        "An approved source or keeper account is missing.",
    )
    corrections = validate_phone_corrections(users, phone_replacements)
    require(
        phone_groups(users) == EXPECTED_LEGACY_PHONE_GROUPS,
        "Pre-reconciliation phone duplicate inventory differs from the reviewed 16 groups.",
    )

    profiles = snapshot.get("profiles", {})
    role_by_id = {int(user["user_id"]): str(user.get("role") or "").casefold() for user in users}
    profile_table_by_role = {table: table for table in ("ins", "sch", "ocon", "con", "stu")}
    for loser, keeper in ACCOUNT_MERGES.items():
        require(
            role_by_id[loser] == role_by_id[keeper], f"Merge {loser}->{keeper} crosses account roles; stop for review."
        )
        profile_table = profile_table_by_role.get(role_by_id[loser])
        require(profile_table is not None, f"Merge {loser}->{keeper} has an unsupported account role.")
        for user_id in (loser, keeper):
            require(
                sum(int(row["user_id"]) == user_id for row in profiles.get(profile_table, [])) == 1,
                f"Account {user_id} has no unique {profile_table} profile for reconciliation.",
            )
    require(
        role_by_id[11589] == "sch" and sum(int(row["user_id"]) == 11589 for row in profiles.get("sch", [])) == 1,
        "Account 11589 must remain the reviewed school account with exactly one school profile.",
    )
    for user_id in (3897, 3898, 3899, 1685):
        require(
            role_by_id[user_id] == "ocon"
            and not any(int(row["user_id"]) == user_id for row in profiles.get("ocon", [])),
            f"Account {user_id} must be the reviewed profile-less ocon account.",
        )
    for user_id in PHONE_CORRECTION_IDS:
        require(role_by_id[user_id] == "con", f"Phone correction account {user_id} is not a consultant.")
        require(
            sum(int(row["user_id"]) == user_id for row in profiles.get("con", [])) == 1,
            f"Phone correction account {user_id} has no unique consultant profile for identity review.",
        )
    require(
        role_by_id[6740] == role_by_id[6739] == role_by_id[11695] == role_by_id[9247] == "ins",
        "Approved institute transfers do not match the reviewed institute roles.",
    )

    refs = snapshot.get("references", [])
    ref_counts = {
        (int(r["source_user_id"]), _reference_table_name(r["table"]), str(r["column"]).casefold()): int(r["count"])
        for r in refs
        if r.get("source_user_id") is not None
    }
    ownership = {
        f"{loser}.{table}.{column}": ref_counts.get((loser, table.casefold(), column.casefold()), 0)
        for loser, table, column in EXPECTED_OWNERSHIP_TRANSFERS
    }
    for (loser, table, column), expected in EXPECTED_OWNERSHIP_TRANSFERS.items():
        require(
            ownership[f"{loser}.{table}.{column}"] == expected,
            f"Reviewed ownership transfer count differs for {loser}.{table}.{column}.",
        )

    import copy

    post_users = copy.deepcopy([user for user in users if int(user["user_id"]) not in REMOVED_ACCOUNT_IDS])
    for user in post_users:
        user_id = int(user["user_id"])
        if user_id in corrections:
            user["phone"] = corrections[user_id]
    post_groups = phone_groups(post_users)
    require(
        post_groups == set(UNRESOLVED_GROUPS), "Post-reconciliation phone groups differ from the two protected groups."
    )

    current_student_counts = snapshot.get("student_owner_counts", {})
    student_keepers = set(ACCOUNT_MERGES.values()) if TARGET == FINAL_COPY_TARGET else set(EXPECTED_FINAL_STUDENTS)
    projected_students = {
        keeper: int(current_student_counts.get(keeper, 0))
        + sum(
            ref_counts.get((loser, "stu", "owner_user_id"), 0)
            for loser, target in ACCOUNT_MERGES.items()
            if target == keeper
        )
        for keeper in student_keepers
    }
    if TARGET != FINAL_COPY_TARGET:
        require(
            projected_students == EXPECTED_FINAL_STUDENTS,
            f"Expected final student ownership counts differ: {projected_students}.",
        )

    operations = []
    for loser, keeper in sorted(ACCOUNT_MERGES.items()):
        operations.append({"loser_user_id": loser, "keeper_user_id": keeper, "action": "merge_then_remove"})
    phone_ops = [{"user_id": user_id, "replacement_phone": phone} for user_id, phone in sorted(corrections.items())]
    phone_identity_approvals = {
        str(user_id): sha256(
            {
                "user": next(user for user in users if int(user["user_id"]) == user_id),
                "profiles": {
                    table: next((row for row in rows if int(row["user_id"]) == user_id), None)
                    for table, rows in profiles.items()
                },
            }
        )
        for user_id in PHONE_CORRECTION_IDS
    }
    profile_collisions = _profile_collisions(profiles)
    cross_organization_differences = [
        {
            "table": item["table"],
            "source_user_id": item["source_user_id"],
            "keeper_user_id": item["keeper_user_id"],
            "fields": sorted(ORGANIZATION_CONTEXT_FIELDS.intersection(item["differing_fields"])),
        }
        for item in profile_collisions
        if ORGANIZATION_CONTEXT_FIELDS.intersection(item["differing_fields"])
    ]
    profile_actions_required = []
    for table, rows in profiles.items():
        for loser in sorted(ACCOUNT_MERGES):
            if any(int(row["user_id"]) == loser for row in rows):
                profile_actions_required.append(f"{table}:{loser}")
    profile_actions_required = sorted(profile_actions_required)
    capacity_collisions = _capacity_collisions(snapshot.get("capacity_rows", []))
    capacity_transfer_inventory = [
        row
        for row in snapshot.get("capacity_rows", [])
        if int(row["user_id"]) in (set(ACCOUNT_MERGES) | set(ACCOUNT_MERGES.values()))
    ]
    settings = snapshot.get("settings", [])
    setting_keys = {
        (int(row.get("user_id") or -1), str(row.get("package_name")), int(row.get("quiz_id") or -1)) for row in settings
    }
    setting_decisions_required = []
    for row in settings:
        setting_id, owner = int(row["setting_id"]), int(row.get("user_id") or -1)
        if owner not in REMOVED_ACCOUNT_IDS:
            continue
        keeper = ACCOUNT_MERGES.get(owner)
        conflict = (
            keeper is not None
            and (
                keeper,
                str(row.get("package_name")),
                int(row.get("quiz_id") or -1),
            )
            in setting_keys
        )
        setting_decisions_required.append(
            {
                "setting_id": setting_id,
                "loser": owner,
                "keeper": keeper,
                "conflict": conflict,
                "decision_key": str(setting_id),
            }
        )
    require(
        any(item["loser"] == 11589 for item in setting_decisions_required),
        "Expected user 11589 setting was not found for explicit preservation.",
    )
    # 1072/1073 are IDs of existing legacy setting rows, not migration-created
    # capacity IDs; their identity and identical content remain review-bound.
    require(
        snapshot.get("setting_duplicate_groups") == [(4768, "AG", 3, (1072, 1073))],
        "Setting duplicate inventory differs from the exact reviewed pair.",
    )
    pair_rows = {int(row["setting_id"]): row for row in settings if int(row["setting_id"]) in {1072, 1073}}
    require(set(pair_rows) == {1072, 1073}, "Reviewed setting pair is incomplete.")
    pair_identity = lambda row: (int(row["user_id"]), str(row["package_name"]), int(row["quiz_id"]))
    require(
        pair_identity(pair_rows[1072]) == pair_identity(pair_rows[1073]) == (4768, "AG", 3),
        "Reviewed setting pair key changed.",
    )
    pair_content = lambda row: (row.get("description"), row.get("voice"), row.get("editor_id"))
    require(
        pair_content(pair_rows[1072]) == pair_content(pair_rows[1073]),
        "Reviewed setting pair content differs; do not delete either row.",
    )
    setting_pair_plan = {
        "user_id": 4768,
        "package_name": "AG",
        "quiz_id": 3,
        "keep_setting_id": 1072,
        "delete_setting_id": 1073,
        "identical_content_sha256": sha256(pair_content(pair_rows[1072])),
    }
    retirement_parents = [
        row for row in snapshot.get("capacity_parents", []) if int(row["user_id"]) in ACCOUNT_RETIREMENTS
    ]
    retirement_packages = [
        row for row in snapshot.get("capacity_rows", []) if int(row["user_id"]) in ACCOUNT_RETIREMENTS
    ]
    parent_by_user = {int(row["user_id"]): row for row in retirement_parents}
    require(
        set(parent_by_user) == {11589} and len(retirement_parents) == 1,
        "Retirement capacity parent inventory differs from the reviewed school-only parent.",
    )
    packages_by_user: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for row in retirement_packages:
        packages_by_user[int(row["user_id"])].append(row)
        parent = parent_by_user.get(int(row["user_id"]))
        require(
            parent is not None and int(row["capacity_id"]) == int(parent["capacity_id"]),
            f"Retirement capacity package {row.get('capacity_package_id')} has no matching parent.",
        )
        allowed, used, total = int(row["allowed"]), int(row["used"]), int(row["total_allowed"])
        require(allowed >= 0 and used >= 0 and total == allowed + used, "Retirement capacity totals are inconsistent.")
    for user_id in (3897, 3898, 3899, 1685):
        require(
            user_id not in parent_by_user and not packages_by_user[user_id],
            f"Profile-less ocon {user_id} must have no capacity parent or package rows.",
        )
    school_packages = packages_by_user[11589]
    school_package_names = [str(row["package_name"]) for row in school_packages]
    # The final COPY holds one structural zero row per registered package, created moments earlier
    # by live_migration.py. The accepted rehearsal keeps its own reviewed physical rows.
    expected_psy_names = (
        frozenset(PACKAGE_NAMES) if TARGET == FINAL_COPY_TARGET else REVIEWED_RETIREMENT_PSY_PACKAGE_NAMES
    )
    expected_school_package_names = {"AG", "SCL", *expected_psy_names}
    expected_package_count = len(expected_school_package_names)
    school_capacity_valid = (
        len(school_packages) == expected_package_count
        and len({int(row["capacity_package_id"]) for row in school_packages}) == expected_package_count
        and set(school_package_names) == expected_school_package_names
        and all(
            int(row["allowed"]) == 1 and int(row["used"]) == 0 and int(row["total_allowed"]) == 1
            for row in school_packages
            if str(row["package_name"]) in {"AG", "SCL"}
        )
        and all(
            int(row["allowed"]) == int(row["used"]) == int(row["total_allowed"]) == 0
            for row in school_packages
            if str(row["package_name"]) in expected_psy_names
        )
    )
    if TARGET == FINAL_COPY_TARGET:
        require(
            school_capacity_valid,
            f"School 11589 capacity differs from the exact reviewed parent and {expected_package_count} package inventory.",
        )
    else:
        require(
            int(parent_by_user[11589]["capacity_id"]) == 2341
            and school_capacity_valid
            and {(int(row["capacity_package_id"]), str(row["package_name"])) for row in school_packages}
            == {
                (2687, "AG"),
                (2688, "SCL"),
                *((package_id, package_name) for package_id, package_name in REVIEWED_RETIREMENT_PSY_PACKAGES.items()),
            },
            f"School 11589 capacity differs from the exact reviewed parent and {expected_package_count} package inventory.",
        )
    require(
        not any(int(row["user_id"]) in ACCOUNT_RETIREMENTS for row in snapshot.get("capacity_audit_rows", [])),
        "Retirement capacity audit inventory differs from the verified empty history.",
    )
    retirement_capacity_actions = []
    for user_id in ACCOUNT_RETIREMENTS:
        require(
            ref_counts.get((user_id, "users", "user_id")) == 1
            and ref_counts.get((user_id, "capacity", "user_id"), 0) == (1 if user_id == 11589 else 0)
            and ref_counts.get((user_id, "capacity_package", "user_id"), 0) == len(packages_by_user[user_id]),
            f"Retirement SQL references for user {user_id}, capacity, and packages differ from the inspected inventory.",
        )
    for user_id, parent in sorted(parent_by_user.items()):
        retirement_capacity_actions.append(
            {"key": f"capacity:{user_id}", "user_id": user_id, "action": "archive_remove", "classification": "parent"}
        )
    for row in sorted(retirement_packages, key=lambda item: int(item["capacity_package_id"])):
        allowed, used = int(row["allowed"]), int(row["used"])
        classification = (
            "structural_zero"
            if allowed == used == 0
            else "unused_entitlement"
            if used == 0 and str(row["package_name"]) in {"AG", "SCL"}
            else "used_balance"
        )
        retirement_capacity_actions.append(
            {
                "key": f"capacity_package:{row['capacity_package_id']}",
                "user_id": int(row["user_id"]),
                "action": "archive_remove",
                "classification": classification,
            }
        )
    retirement_reference_blockers = [
        ref
        for ref in refs
        if ref.get("source_user_id") in ACCOUNT_RETIREMENTS
        and int(ref.get("count", 0)) > 0
        and not ref.get("preserve_historical")
        and _reference_table_name(ref.get("table")) not in {"setting", "sch", "users", "capacity", "capacity_package"}
    ]
    retirement_profile_reference_blockers = [
        ref
        for ref in snapshot.get("profile_id_references", [])
        if not ref.get("preserve_historical")
        if any(
            int(profile.get("user_id", -1)) in ACCOUNT_RETIREMENTS
            and PROFILE_IDENTITY_COLUMNS.get(ref.get("profile_table"))
            and int(profile.get(PROFILE_IDENTITY_COLUMNS[ref["profile_table"]], -2)) == ref.get("source_profile_id")
            for rows in profiles.values()
            for profile in rows
        )
    ]
    plan = {
        "format_version": 1,
        "source_user_count": len(users),
        "affected_accounts": [
            {"user_id": int(user["user_id"]), "phone": user.get("phone"), "role": user.get("role")}
            for user in users
            if int(user["user_id"]) in (REMOVED_ACCOUNT_IDS | set(ACCOUNT_MERGES.values()) | set(PHONE_CORRECTION_IDS))
        ],
        "expected_user_count_after": len(users) - len(REMOVED_ACCOUNT_IDS),
        "account_merges": operations,
        "account_retirements": [
            {"user_id": user_id, "action": action} for user_id, action in sorted(ACCOUNT_RETIREMENTS.items())
        ],
        "phone_corrections": phone_ops,
        "phone_account_identity_approvals": phone_identity_approvals,
        "initial_phone_duplicate_groups": [list(group) for group in sorted(EXPECTED_LEGACY_PHONE_GROUPS)],
        "final_phone_duplicate_groups": [list(group) for group in UNRESOLVED_GROUPS],
        "initial_phone_duplicate_groups_sha256": sha256(
            [list(group) for group in sorted(EXPECTED_LEGACY_PHONE_GROUPS)]
        ),
        "final_phone_duplicate_groups_sha256": sha256([list(group) for group in UNRESOLVED_GROUPS]),
        "unresolved_phone_groups": [list(pair) for pair in UNRESOLVED_GROUPS],
        "ownership_transfer_counts": ownership,
        "projected_student_owner_counts": projected_students,
        "profiles": profiles,
        "profile_collisions": profile_collisions,
        "cross_organization_blockers": cross_organization_differences,
        "profile_actions_required": sorted(profile_actions_required),
        "retirement_profile_actions_required": ["sch:11589"],
        "capacity_rows": snapshot.get("capacity_rows", []),
        "capacity_parents": snapshot.get("capacity_parents", []),
        "capacity_transfer_inventory": capacity_transfer_inventory,
        "capacity_transfer_inventory_sha256": sha256(capacity_transfer_inventory),
        "capacity_collisions": capacity_collisions,
        "retirement_capacity_inventory": {"parents": retirement_parents, "packages": retirement_packages},
        "retirement_capacity_inventory_sha256": sha256(
            {"parents": retirement_parents, "packages": retirement_packages}
        ),
        "retirement_capacity_actions": retirement_capacity_actions,
        "retirement_capacity_decisions_required": [item["key"] for item in retirement_capacity_actions],
        "capacity_audit_rows_preserved": snapshot.get("capacity_audit_rows", []),
        "capacity_audit_inventory_sha256": sha256(snapshot.get("capacity_audit_rows", [])),
        "settings": snapshot.get("settings", []),
        "reviewed_setting_pair": setting_pair_plan,
        "setting_decisions_required": sorted(setting_decisions_required, key=lambda item: item["setting_id"]),
        "archives_required": {
            "setting_owner_11589": "archive",
            "school_profile_11589": "archive",
            "retirement_capacity_rows": "preview_bound_archive_remove_decisions",
        },
        "references": refs,
        "capacity_dependency_blockers": snapshot.get("capacity_dependency_blockers", []),
        "setting_dependency_blockers": snapshot.get("setting_dependency_blockers", []),
        "operational_reference_inventory_sha256": sha256(refs),
        "profile_id_references": snapshot.get("profile_id_references", []),
        "profile_id_reference_inventory_sha256": sha256(snapshot.get("profile_id_references", [])),
        "indirect_dependencies": snapshot.get("indirect_dependencies", []),
        "blockers": snapshot.get("blockers", [])
        + snapshot.get("capacity_dependency_blockers", [])
        + snapshot.get("setting_dependency_blockers", [])
        + snapshot.get("operational_trigger_blockers", [])
        + retirement_reference_blockers
        + retirement_profile_reference_blockers
        + cross_organization_differences
        + [
            ref
            for ref in snapshot.get("profile_id_references", [])
            if not ref.get("supported")
            and any(
                int(profile.get("user_id", -1)) in REMOVED_ACCOUNT_IDS
                and int(profile.get(PROFILE_IDENTITY_COLUMNS.get(ref.get("profile_table"), ""), -2))
                == ref["source_profile_id"]
                for rows in profiles.values()
                for profile in rows
            )
        ],
    }
    plan["preview_sha256"] = sha256(plan)
    return plan


def validate_approval_manifest(plan: dict[str, Any], manifest: dict[str, Any]) -> None:
    expected_losers = sorted(REMOVED_ACCOUNT_IDS)
    require(manifest.get("format_version") == 1, "Unsupported approval manifest version.")
    require(
        manifest.get("preview_sha256") == plan["preview_sha256"], "Approval does not match the exact current preview."
    )
    require(
        manifest.get("approved_account_removals") == expected_losers,
        "Approval must explicitly list all 14 reviewed account removals.",
    )
    require(
        manifest.get("approved_merge_map") == {str(k): v for k, v in sorted(ACCOUNT_MERGES.items())},
        "Approved merge map differs from the reviewed cleanup proposal.",
    )
    require(
        manifest.get("approved_account_retirements")
        == [{"user_id": user_id, "action": action} for user_id, action in sorted(ACCOUNT_RETIREMENTS.items())],
        "Approved retirement inventory differs from the exact reviewed profile-less and school retirements.",
    )
    require(
        manifest.get("approved_unresolved_phone_groups") == [list(pair) for pair in UNRESOLVED_GROUPS],
        "Both protected duplicate groups must be explicitly preserved.",
    )
    require(
        manifest.get("phone_corrections")
        == {str(row["user_id"]): row["replacement_phone"] for row in plan["phone_corrections"]},
        "Approval phone corrections differ from the private preview.",
    )
    profile_decisions = manifest.get("profile_decisions")
    require(
        isinstance(profile_decisions, dict) and set(profile_decisions) == set(plan["profile_actions_required"]),
        "Every source profile requires an exact transfer/archive decision.",
    )
    for key, decision in profile_decisions.items():
        require(isinstance(decision, dict), f"Profile decision {key} must be an object.")
        matching = next(
            (item for item in plan["profile_collisions"] if key == f"{item['table']}:{item['source_user_id']}"), None
        )
        if matching is None:
            require(
                decision.get("action") == "transfer_to_keeper" and not decision.get("copy_fields"),
                f"Source profile {key} has no target profile; transfer it to the keeper.",
            )
            require(
                decision.get("acknowledged_differing_fields") == [],
                f"Unexpected profile differences were acknowledged for {key}.",
            )
        else:
            require(
                decision.get("action") in {"keep_target_archive_source", "copy_source_fields"},
                f"Unsupported profile decision for {key}.",
            )
            require(
                set(decision.get("copy_fields", [])) <= set(matching["differing_fields"]),
                f"Profile copy fields for {key} differ from preview.",
            )
            require(
                decision.get("acknowledged_differing_fields") == matching["differing_fields"],
                f"Profile differences for {key} require explicit acknowledgement.",
            )
    retirement_profiles = plan.get("retirement_profile_actions_required", [])
    require(
        manifest.get("retirement_profile_decisions") == {key: "archive" for key in retirement_profiles},
        "The school profile retirement must be explicitly approved for archival.",
    )
    require(
        manifest.get("approve_ownership_transfers") is True,
        "Ownership transfer inventory requires explicit operator approval.",
    )
    require(
        manifest.get("operational_reference_inventory_sha256") == plan["operational_reference_inventory_sha256"],
        "Direct, conventional and JSON reference inventory approval differs from preview.",
    )
    require(
        manifest.get("profile_id_reference_inventory_sha256") == plan["profile_id_reference_inventory_sha256"],
        "Quiz/profile identity reference approval differs from preview.",
    )
    require(
        manifest.get("approve_capacity_history_preservation") is True
        and manifest.get("capacity_audit_inventory_sha256") == plan["capacity_audit_inventory_sha256"],
        "Capacity audit actor/history inventory requires exact preservation approval.",
    )
    require(
        manifest.get("approve_capacity_transfers") is True
        and manifest.get("capacity_transfer_inventory_sha256") == plan["capacity_transfer_inventory_sha256"],
        "Capacity balance transfer inventory requires exact approval.",
    )
    expected_retirement_capacity = set(plan["retirement_capacity_decisions_required"])
    require(
        isinstance(manifest.get("retirement_capacity_decisions"), dict)
        and set(manifest["retirement_capacity_decisions"]) == expected_retirement_capacity
        and all(value == "archive_remove" for value in manifest["retirement_capacity_decisions"].values())
        and manifest.get("retirement_capacity_inventory_sha256") == plan["retirement_capacity_inventory_sha256"],
        "Every exact retirement capacity parent/package requires preview-bound archive-and-remove approval.",
    )
    require(
        manifest.get("reviewed_setting_pair_decision")
        == {
            **plan["reviewed_setting_pair"],
            "approve_delete_1073_after_dependency_checks": True,
        },
        "The exact 1072/1073 setting repair requires explicit preview-bound approval.",
    )
    capacity_decisions = manifest.get("capacity_decisions")
    expected_capacity_keys = {item["decision_key"] for item in plan["capacity_collisions"]}
    require(
        isinstance(capacity_decisions, dict) and set(capacity_decisions) == expected_capacity_keys,
        "Capacity decisions must exactly cover every colliding package balance.",
    )
    for item in plan["capacity_collisions"]:
        cap = capacity_decisions[item["decision_key"]]
        validate_capacity_decision(item["source"], item["target"], cap)
    setting_decisions = manifest.get("setting_decisions")
    expected_setting_ids = {item["setting_id"] for item in plan["setting_decisions_required"]}
    require(
        isinstance(setting_decisions, dict) and set(setting_decisions) == {str(key) for key in expected_setting_ids},
        "Setting decisions must exactly cover settings owned by removed accounts.",
    )
    for item in plan["setting_decisions_required"]:
        action = setting_decisions[str(item["setting_id"])]
        require(
            action in ({"archive"} if item["keeper"] is None else {"archive", "transfer"}),
            f"Setting {item['setting_id']} needs an allowed archive/transfer decision.",
        )
        require(
            not item["conflict"] or action == "archive",
            f"Setting {item['setting_id']} conflicts at the keeper; explicitly archive it.",
        )
    for item in plan["setting_decisions_required"]:
        if item["loser"] == 11589:
            require(
                setting_decisions[item["decision_key"]] == "archive",
                "11589's school setting must be archived; cross-role transfer is prohibited.",
            )
    require(manifest.get("approve_phone_corrections") is True, "Verified replacement phones require explicit approval.")
    require(
        manifest.get("phone_account_identity_approvals") == plan["phone_account_identity_approvals"],
        "Phone corrections require exact approval of both account identities and profile data.",
    )
    require(not plan["blockers"], "Preview contains unresolved references or schema blockers.")


def approval_template(plan: dict[str, Any]) -> dict[str, Any]:
    """Return a deliberately incomplete, private checklist bound to this preview."""
    return {
        "format_version": 1,
        "preview_sha256": plan["preview_sha256"],
        "approved_account_removals": sorted(REMOVED_ACCOUNT_IDS),
        "approved_merge_map": {str(key): value for key, value in sorted(ACCOUNT_MERGES.items())},
        "approved_account_retirements": [
            {"user_id": user_id, "action": action} for user_id, action in sorted(ACCOUNT_RETIREMENTS.items())
        ],
        "approved_unresolved_phone_groups": [list(pair) for pair in UNRESOLVED_GROUPS],
        "phone_corrections": {str(item["user_id"]): item["replacement_phone"] for item in plan["phone_corrections"]},
        "phone_account_identity_approvals": plan["phone_account_identity_approvals"],
        "profile_decisions": {
            key: {
                "action": None,
                "copy_fields": [],
                "acknowledged_differing_fields": next(
                    (
                        item["differing_fields"]
                        for item in plan["profile_collisions"]
                        if key == f"{item['table']}:{item['source_user_id']}"
                    ),
                    [],
                ),
            }
            for key in plan["profile_actions_required"]
        },
        "retirement_profile_decisions": {key: None for key in plan.get("retirement_profile_actions_required", [])},
        "approve_ownership_transfers": False,
        "operational_reference_inventory_sha256": plan["operational_reference_inventory_sha256"],
        "profile_id_reference_inventory_sha256": plan["profile_id_reference_inventory_sha256"],
        "approve_capacity_history_preservation": False,
        "capacity_audit_inventory_sha256": plan["capacity_audit_inventory_sha256"],
        "approve_capacity_transfers": False,
        "capacity_transfer_inventory_sha256": plan["capacity_transfer_inventory_sha256"],
        "retirement_capacity_inventory_sha256": plan["retirement_capacity_inventory_sha256"],
        "retirement_capacity_decisions": {key: None for key in plan["retirement_capacity_decisions_required"]},
        "reviewed_setting_pair_decision": {
            **plan["reviewed_setting_pair"],
            "approve_delete_1073_after_dependency_checks": False,
        },
        "capacity_decisions": {
            item["decision_key"]: {
                "source_capacity_package_id": item["source"]["capacity_package_id"],
                "target_capacity_package_id": item["target"]["capacity_package_id"],
                "preserve_source_entitlement": None,
                "resulting_allowed": None,
            }
            for item in plan["capacity_collisions"]
        },
        "setting_decisions": {str(item["setting_id"]): None for item in plan["setting_decisions_required"]},
        "approve_phone_corrections": False,
    }


def validate_policy_structure(policy: dict[str, Any]) -> None:
    """Validate the static, private approval policy before refresh starts."""
    require(isinstance(policy, dict) and policy.get("format_version") == 1, "Unsupported private policy format.")
    require(policy.get("approved_account_removals") == sorted(REMOVED_ACCOUNT_IDS), "Private removal policy differs.")
    require(policy.get("approved_merge_map") == {str(k): v for k, v in sorted(ACCOUNT_MERGES.items())}, "Private merge policy differs.")
    require(
        policy.get("approved_account_retirements")
        == [{"user_id": uid, "action": action} for uid, action in sorted(ACCOUNT_RETIREMENTS.items())],
        "Private retirement policy differs.",
    )
    require(
        policy.get("approved_unresolved_phone_groups") == [list(pair) for pair in UNRESOLVED_GROUPS],
        "Private unresolved-phone policy differs.",
    )
    phones = policy.get("phone_corrections")
    require(
        isinstance(phones, dict) and set(phones) == {str(uid) for uid in PHONE_CORRECTION_IDS}
        and all(isinstance(value, str) and value.strip() for value in phones.values()),
        "Private policy must contain both reviewed replacement phones.",
    )
    for key in (
        "phone_account_identity_approvals",
        "profile_decisions",
        "capacity_collisions",
        "setting_decisions",
    ):
        require(isinstance(policy.get(key), dict), f"Private policy field {key} must be an object.")
    for digest_key in ("operational_reference_inventory_sha256", "profile_id_reference_inventory_sha256", "capacity_audit_inventory_sha256"):
        value = policy.get(digest_key)
        require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None,
                f"Private policy field {digest_key} is invalid.")
    fingerprints = policy.get("approved_inventory_fingerprints")
    require(isinstance(fingerprints, dict), "Private approved inventory fingerprints are missing.")
    for key in ("profiles", "capacity_transfers", "settings"):
        value = fingerprints.get(key)
        require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None,
                f"Private approved {key} fingerprint is invalid.")
    require(policy.get("approve_ownership_transfers") is True, "Ownership transfer approval is missing.")
    require(policy.get("approve_capacity_history_preservation") is True, "Capacity history preservation approval is missing.")
    require(policy.get("approve_capacity_transfers") is True, "Capacity transfer approval is missing.")
    require(policy.get("retirement_capacity_policy") == "archive_remove_only_when_zero_usage_and_reviewed_inventory_matches",
            "Retirement capacity policy is invalid.")
    require(policy.get("approve_reviewed_setting_pair") is True, "Reviewed setting-pair approval is missing.")
    require(policy.get("approve_phone_corrections") is True, "Phone correction approval is missing.")


def build_snapshot_bound_manifest(plan: dict[str, Any], policy: dict[str, Any]) -> dict[str, Any]:
    """Rebind the private reviewed decision policy to one fresh preview.

    The private policy stores decisions by business identity and approved
    before/after counters, never by generated SQL identity. Any changed account
    inventory, reference hash, capacity input, setting key/content, or phone
    identity requires an explicit policy review.
    """
    require(policy.get("format_version") == 1, "Unsupported private account policy format.")
    require(policy.get("approved_account_removals") == sorted(REMOVED_ACCOUNT_IDS), "Private removal policy changed.")
    require(policy.get("approved_merge_map") == {str(k): v for k, v in sorted(ACCOUNT_MERGES.items())}, "Private merge policy changed.")
    require(
        policy.get("approved_account_retirements")
        == [{"user_id": uid, "action": action} for uid, action in sorted(ACCOUNT_RETIREMENTS.items())],
        "Private retirement policy changed.",
    )
    require(
        policy.get("approved_unresolved_phone_groups") == [list(pair) for pair in UNRESOLVED_GROUPS],
        "Private unresolved-phone policy changed.",
    )
    require(not plan["blockers"], "Current account preview contains blockers requiring operator review.")
    require(
        policy.get("phone_corrections")
        == {str(row["user_id"]): row["replacement_phone"] for row in plan["phone_corrections"]},
        "Current verified phone corrections differ from the private policy.",
    )
    require(
        policy.get("phone_account_identity_approvals") == plan["phone_account_identity_approvals"],
        "A corrected account identity changed; require fresh operator review.",
    )
    require(
        policy.get("approved_inventory_fingerprints") == approval_policy_fingerprints(plan),
        "Approved profile, capacity-transfer, or setting inventory changed; require explicit review.",
    )
    require(
        policy.get("operational_reference_inventory_sha256") == policy_reference_hash(plan)
        and policy.get("profile_id_reference_inventory_sha256") == plan["profile_id_reference_inventory_sha256"],
        "Account references changed from the approved private policy.",
    )
    require(
        policy.get("capacity_audit_inventory_sha256") == plan["capacity_audit_inventory_sha256"],
        "Historical capacity audit inventory changed from the approved private policy.",
    )
    template = approval_template(plan)
    policy_profiles = policy.get("profile_decisions")
    require(
        isinstance(policy_profiles, dict) and set(policy_profiles) == set(plan["profile_actions_required"]),
        "Profile decisions changed or contain an unreviewed account.",
    )
    template["profile_decisions"] = policy_profiles
    require(
        policy.get("retirement_profile_decisions") == {key: "archive" for key in plan["retirement_profile_actions_required"]},
        "Retirement profile archival is not approved by private policy.",
    )
    template["retirement_profile_decisions"] = policy["retirement_profile_decisions"]
    template["approve_ownership_transfers"] = policy.get("approve_ownership_transfers") is True
    template["approve_capacity_history_preservation"] = policy.get("approve_capacity_history_preservation") is True
    template["approve_capacity_transfers"] = policy.get("approve_capacity_transfers") is True
    template["operational_reference_inventory_sha256"] = plan["operational_reference_inventory_sha256"]
    template["profile_id_reference_inventory_sha256"] = plan["profile_id_reference_inventory_sha256"]
    template["capacity_audit_inventory_sha256"] = plan["capacity_audit_inventory_sha256"]
    template["capacity_transfer_inventory_sha256"] = plan["capacity_transfer_inventory_sha256"]
    template["retirement_capacity_inventory_sha256"] = plan["retirement_capacity_inventory_sha256"]
    require(
        policy.get("retirement_capacity_policy") == "archive_remove_only_when_zero_usage_and_reviewed_inventory_matches",
        "School retirement capacity policy is missing or changed.",
    )
    template["retirement_capacity_decisions"] = {key: "archive_remove" for key in plan["retirement_capacity_decisions_required"]}
    template["reviewed_setting_pair_decision"] = {
        **plan["reviewed_setting_pair"],
        "approve_delete_1073_after_dependency_checks": policy.get("approve_reviewed_setting_pair") is True,
    }
    approved_collisions = policy.get("capacity_collisions")
    require(isinstance(approved_collisions, dict), "Private capacity collision policy is missing.")
    require(
        set(approved_collisions) == {item["decision_key"] for item in _policy_capacity_collisions(plan)},
        "Capacity collision inventory changed; require explicit review.",
    )
    for item in plan["capacity_collisions"]:
        if item["decision_key"] not in approved_collisions:  # two later-package zero rows
            template["capacity_decisions"][item["decision_key"]] = {
                "source_capacity_package_id": item["source"]["capacity_package_id"],
                "target_capacity_package_id": item["target"]["capacity_package_id"],
                "preserve_source_entitlement": False,
                "resulting_allowed": 0,
            }
            continue
        decision = approved_collisions[item["decision_key"]]
        source = {key: item["source"][key] for key in ("user_id", "package_name", "allowed", "used", "total_allowed")}
        target = {key: item["target"][key] for key in ("user_id", "package_name", "allowed", "used", "total_allowed")}
        require(decision.get("source") == source and decision.get("target") == target,
                f"Capacity inputs changed for {item['decision_key']}; require explicit review.")
        preserve = decision.get("preserve_source_entitlement")
        require(type(preserve) is bool, f"Capacity policy for {item['decision_key']} is not explicit.")
        allowed = int(target["allowed"]) + (int(source["allowed"]) if preserve else 0)
        template["capacity_decisions"][item["decision_key"]] = {
            "source_capacity_package_id": item["source"]["capacity_package_id"],
            "target_capacity_package_id": item["target"]["capacity_package_id"],
            "preserve_source_entitlement": preserve,
            "resulting_allowed": allowed,
        }
    approved_settings = policy.get("setting_decisions")
    current_settings = {
        f"{item['loser']}:{next((row.get('package_name') for row in plan['settings'] if int(row['setting_id']) == item['setting_id']), '')}:{next((row.get('quiz_id') for row in plan['settings'] if int(row['setting_id']) == item['setting_id']), '')}": item
        for item in plan["setting_decisions_required"]
    }
    require(isinstance(approved_settings, dict) and set(approved_settings) == set(current_settings),
            "Setting decision inventory changed; require explicit review.")
    template["setting_decisions"] = {}
    for business_key, item in current_settings.items():
        action = approved_settings[business_key]
        require(action in ({"archive"} if item["keeper"] is None or item["conflict"] else {"archive", "transfer"}),
                f"Unsafe setting decision for {business_key}.")
        template["setting_decisions"][str(item["setting_id"])] = action
    template["approve_phone_corrections"] = policy.get("approve_phone_corrections") is True
    validate_approval_manifest(plan, template)
    return template


def _is_later_package_zero_row(row: dict[str, Any]) -> bool:
    """A structural zero row of a package registered after the private policy was reviewed.

    live_migration.py has just created it: it carries no entitlement and no usage, so it needs no
    owner decision. Any other counter makes it an unreviewed balance, which still stops the run.
    """
    return (
        str(row["package_name"]) in frozenset(PACKAGE_NAMES) - REVIEWED_RETIREMENT_PSY_PACKAGE_NAMES
        and int(row["allowed"]) == int(row["used"]) == int(row["total_allowed"]) == 0
    )


def _policy_capacity_collisions(plan: dict[str, Any]) -> list[dict[str, Any]]:
    """Collisions the owner decides; two later-package zero rows merge to zero either way."""
    return [
        item
        for item in plan["capacity_collisions"]
        if not (_is_later_package_zero_row(item["source"]) and _is_later_package_zero_row(item["target"]))
    ]


def policy_reference_hash(plan: dict[str, Any]) -> str:
    """Reference inventory without later-package zero rows; every other count must match exactly."""
    later_rows: dict[int, int] = defaultdict(int)
    for row in plan["capacity_rows"]:
        if _is_later_package_zero_row(row):
            later_rows[int(row["user_id"])] += 1
    references = []
    for ref in plan["references"]:
        if (
            _reference_table_name(ref.get("table")) == "capacity_package"
            and ref.get("column") == "user_id"
            and later_rows.get(int(ref["source_user_id"]))
        ):
            count = int(ref["count"]) - later_rows[int(ref["source_user_id"])]
            if count == 0:
                continue
            ref = {**ref, "count": count}
        references.append(ref)
    return sha256(references)


def approval_policy_fingerprints(plan: dict[str, Any]) -> dict[str, str]:
    """Stable business-key fingerprints; generated capacity identities are omitted."""
    profile_rows = []
    for table, rows in sorted(plan["profiles"].items()):
        for row in rows:
            if int(row.get("user_id", -1)) in REMOVED_ACCOUNT_IDS | set(ACCOUNT_MERGES.values()) | set(PHONE_CORRECTION_IDS):
                profile_rows.append({"table": table, "row": row})
    transfer_rows = [
        {
            key: row.get(key)
            for key in ("user_id", "package_name", "allowed", "used", "total_allowed")
        }
        for row in plan["capacity_transfer_inventory"]
        if not _is_later_package_zero_row(row)
    ]
    transfer_rows.sort(key=lambda row: (int(row["user_id"]), str(row["package_name"])))
    selected_settings = [
        {key: row.get(key) for key in ("user_id", "package_name", "quiz_id", "description", "voice", "editor_id")}
        for row in plan["settings"]
        if int(row.get("user_id") or -1) in REMOVED_ACCOUNT_IDS or int(row.get("setting_id", -1)) in {1072, 1073}
    ]
    selected_settings.sort(key=lambda row: (int(row.get("user_id") or -1), str(row.get("package_name")), int(row.get("quiz_id") or -1), str(row.get("description"))))
    return {
        "profiles": sha256(profile_rows),
        "capacity_transfers": sha256(transfer_rows),
        "settings": sha256(selected_settings),
    }


def apply_state_transactionally(
    state: dict[str, Any], plan: dict[str, Any], manifest: dict[str, Any]
) -> dict[str, Any]:
    """Synthetic behavioral executor; mutations are committed only after all guards pass."""
    validate_approval_manifest(plan, manifest)
    import copy

    candidate = copy.deepcopy(state)
    users = {int(row["user_id"]): row for row in candidate["users"]}
    require(REMOVED_ACCOUNT_IDS <= users.keys(), "A reviewed removal account disappeared during execution.")
    for loser in REMOVED_ACCOUNT_IDS:
        users.pop(loser)
    replacements = {int(item["user_id"]): item["replacement_phone"] for item in plan["phone_corrections"]}
    for user_id, phone in replacements.items():
        users[user_id]["phone"] = phone
    candidate["users"] = list(users.values())
    for row in candidate.get("ownership", []):
        if int(row["owner_user_id"]) in ACCOUNT_MERGES:
            row["owner_user_id"] = ACCOUNT_MERGES[int(row["owner_user_id"])]
    for row in candidate.get("capacity", []):
        user_id = int(row["user_id"])
        if user_id in ACCOUNT_MERGES:
            row["user_id"] = ACCOUNT_MERGES[user_id]
    for collection, inventory_key, record_type in (
        ("capacity_packages", "packages", "retirement_capacity_package"),
        ("capacity_parents", "parents", "retirement_capacity_parent"),
    ):
        rows = candidate.get(collection, [])
        for expected in plan["retirement_capacity_inventory"][inventory_key]:
            key = "capacity_package_id" if collection == "capacity_packages" else "capacity_id"
            matches = [row for row in rows if int(row[key]) == int(expected[key])]
            require(len(matches) == 1, f"Retirement {collection} inventory changed during synthetic apply.")
            row = matches[0]
            require(
                row == expected,
                f"Retirement {collection} row differs from the preview-bound archival inventory.",
            )
            candidate.setdefault("capacity_archive", []).append(
                {"source_user_id": int(row["user_id"]), "record_type": record_type, "payload": copy.deepcopy(row)}
            )
            rows.remove(row)
    for row in candidate.get("settings", []):
        user_id = int(row["user_id"])
        if user_id in ACCOUNT_MERGES:
            decision = manifest["setting_decisions"].get(str(row["setting_id"]))
            if decision == "transfer":
                row["user_id"] = ACCOUNT_MERGES[user_id]
            elif decision == "archive":
                candidate.setdefault("setting_archive", []).append(copy.deepcopy(row))
                row["archived"] = True
        elif user_id in ACCOUNT_RETIREMENTS:
            candidate.setdefault("setting_archive", []).append(copy.deepcopy(row))
            row["archived"] = True
    school_profiles = candidate.get("profiles", {}).get("sch", [])
    for row in list(school_profiles):
        if int(row["user_id"]) == 11589:
            candidate.setdefault("profile_archive", []).append(copy.deepcopy(row))
            school_profiles.remove(row)
    for row in candidate.get("capacity_history", []):
        # Audit actor identities and original capacity history are immutable.
        require(row in state.get("capacity_history", []), "Historical capacity audit row changed.")
    require(
        len(candidate["users"]) == plan["expected_user_count_after"],
        "Final user count differs from the preview-bound current inventory.",
    )
    return candidate


def _quote(name: str) -> str:
    return "[" + name.replace("]", "]]") + "]"


def _jsonable_row(cursor, table: str, where_sql: str, *params: Any) -> dict[str, Any] | None:
    row = cursor.execute(f"SELECT * FROM {table} WHERE {where_sql}", *params).fetchone()
    return dict(zip([col[0] for col in cursor.description], row)) if row else None


def _archive(
    cursor,
    *,
    loser: int,
    keeper: int,
    table: str,
    key: str,
    record_type: str,
    payload: dict[str, Any],
    preview_hash: str,
) -> None:
    cursor.execute(
        """INSERT dbo.account_reconciliation_archive
           (source_user_id,keeper_user_id,source_table,source_key,record_type,payload_json,preview_sha256)
           VALUES (?,?,?,?,?,?,?)""",
        loser,
        keeper,
        table,
        key,
        record_type,
        canonical_json(payload).decode("utf-8"),
        preview_hash,
    )


def _create_reconciliation_tables(cursor) -> None:
    cursor.execute(
        """IF OBJECT_ID(N'dbo.account_reconciliation_archive',N'U') IS NULL
           CREATE TABLE dbo.account_reconciliation_archive (
             archive_id BIGINT IDENTITY(1,1) NOT NULL PRIMARY KEY,
             source_user_id INT NOT NULL, keeper_user_id INT NULL,
             source_table SYSNAME NOT NULL, source_key NVARCHAR(200) NOT NULL,
             record_type VARCHAR(40) NOT NULL, payload_json NVARCHAR(MAX) NOT NULL,
             preview_sha256 CHAR(64) NOT NULL,
             archived_at DATETIME2(7) NOT NULL CONSTRAINT df_account_reconciliation_archive_time DEFAULT SYSUTCDATETIME()
           );
           IF OBJECT_ID(N'dbo.account_reconciliation_evidence',N'U') IS NULL
           CREATE TABLE dbo.account_reconciliation_evidence (
             evidence_id TINYINT NOT NULL PRIMARY KEY CHECK (evidence_id=1),
             preview_sha256 CHAR(64) NOT NULL,
             users_before BIGINT NOT NULL, users_after BIGINT NOT NULL,
             removals BIGINT NOT NULL, phone_corrections BIGINT NOT NULL,
             users_after_hash CHAR(64) NOT NULL,
             capacity_after_hash CHAR(64) NOT NULL,
             settings_after_hash CHAR(64) NOT NULL,
             initial_phone_groups_hash CHAR(64) NOT NULL,
             final_phone_groups_hash CHAR(64) NOT NULL
           );"""
    )


def _toggle_user_foreign_keys(cursor, enable: bool) -> None:
    if not enable:
        rows = cursor.execute(
            """SELECT fk.name,OBJECT_SCHEMA_NAME(fk.parent_object_id),OBJECT_NAME(fk.parent_object_id),
                      fk.is_disabled,fk.is_not_trusted
               FROM sys.foreign_keys fk
               WHERE fk.referenced_object_id IN (OBJECT_ID(N'dbo.users'),OBJECT_ID(N'dbo.ins'),
                 OBJECT_ID(N'dbo.sch'),OBJECT_ID(N'dbo.ocon'),OBJECT_ID(N'dbo.con'),OBJECT_ID(N'dbo.stu'))
               ORDER BY 2,3,1"""
        ).fetchall()
        for name, schema, table, disabled, trusted in rows:
            require(
                not bool(disabled) and not bool(trusted),
                f"Foreign key {schema}.{table}.{name} has unexpected disabled/untrusted state.",
            )
            cursor.execute(
                f"ALTER TABLE {_quote(str(schema))}.{_quote(str(table))} NOCHECK CONSTRAINT {_quote(str(name))}"
            )
    else:
        rows = cursor.execute(
            """SELECT fk.name,OBJECT_SCHEMA_NAME(fk.parent_object_id),OBJECT_NAME(fk.parent_object_id)
               FROM sys.foreign_keys fk
               WHERE fk.referenced_object_id IN (OBJECT_ID(N'dbo.users'),OBJECT_ID(N'dbo.ins'),
                 OBJECT_ID(N'dbo.sch'),OBJECT_ID(N'dbo.ocon'),OBJECT_ID(N'dbo.con'),OBJECT_ID(N'dbo.stu'))
                 AND fk.is_disabled=1 ORDER BY 2,3,1"""
        ).fetchall()
        for name, schema, table in rows:
            cursor.execute(
                f"ALTER TABLE {_quote(str(schema))}.{_quote(str(table))} WITH CHECK CHECK CONSTRAINT {_quote(str(name))}"
            )


def _capacity_parent(cursor, user_id: int):
    rows = cursor.execute(
        "SELECT capacity_id,user_id,created_time,edited_time FROM dbo.capacity WHERE user_id=? ORDER BY capacity_id",
        user_id,
    ).fetchall()
    require(len(rows) <= 1, f"User {user_id} has unreviewed duplicate capacity parents.")
    return rows[0] if rows else None


def _reconcile_capacity(cursor, plan: dict[str, Any], manifest: dict[str, Any]) -> None:
    decisions = manifest["capacity_decisions"]
    for loser, keeper in sorted(ACCOUNT_MERGES.items()):
        source_parent = _capacity_parent(cursor, loser)
        target_parent = _capacity_parent(cursor, keeper)
        if source_parent is None:
            require(
                not cursor.execute("SELECT 1 FROM dbo.capacity_package WHERE user_id=?", loser).fetchone(),
                f"User {loser} has packages without a capacity parent.",
            )
            continue
        source_capacity_id = int(source_parent[0])
        if target_parent is None:
            cursor.execute(
                "UPDATE dbo.capacity SET user_id=? WHERE capacity_id=? AND user_id=?", keeper, source_capacity_id, loser
            )
            require(cursor.rowcount == 1, f"Could not transfer capacity parent for {loser}->{keeper}.")
            cursor.execute(
                "UPDATE dbo.capacity_package SET user_id=? WHERE capacity_id=? AND user_id=?",
                keeper,
                source_capacity_id,
                loser,
            )
            continue
        target_capacity_id = int(target_parent[0])
        source_rows = cursor.execute(
            "SELECT capacity_package_id,capacity_id,user_id,package_name,allowed,used,total_allowed,created_time,edited_time "
            "FROM dbo.capacity_package WHERE user_id=? ORDER BY package_name,capacity_package_id",
            loser,
        ).fetchall()
        target_rows = cursor.execute(
            "SELECT capacity_package_id,capacity_id,user_id,package_name,allowed,used,total_allowed,created_time,edited_time "
            "FROM dbo.capacity_package WHERE user_id=? ORDER BY package_name,capacity_package_id",
            keeper,
        ).fetchall()
        columns = [
            "capacity_package_id",
            "capacity_id",
            "user_id",
            "package_name",
            "allowed",
            "used",
            "total_allowed",
            "created_time",
            "edited_time",
        ]
        require(
            len({str(row[3]) for row in source_rows}) == len(source_rows)
            and len({str(row[3]) for row in target_rows}) == len(target_rows),
            f"Duplicate package balances remain for merge {loser}->{keeper}.",
        )
        for raw in source_rows:
            source = dict(zip(columns, raw))
            target_row = cursor.execute(
                "SELECT capacity_package_id,capacity_id,user_id,package_name,allowed,used,total_allowed,created_time,edited_time "
                "FROM dbo.capacity_package WHERE user_id=? AND package_name=?",
                keeper,
                source["package_name"],
            ).fetchone()
            if target_row:
                target = dict(zip(columns, target_row))
                decision_key = f"{loser}->{keeper}:{source['package_name']}"
                result = validate_capacity_decision(source, target, decisions[decision_key])
                target_before = dict(target)
                _archive(
                    cursor,
                    loser=loser,
                    keeper=keeper,
                    table="capacity_package",
                    key=str(target["capacity_package_id"]),
                    record_type="capacity_package_keeper_before",
                    payload=target_before,
                    preview_hash=plan["preview_sha256"],
                )
                _archive(
                    cursor,
                    loser=loser,
                    keeper=keeper,
                    table="capacity_package",
                    key=str(source["capacity_package_id"]),
                    record_type="capacity_package_collision",
                    payload=source,
                    preview_hash=plan["preview_sha256"],
                )
                cursor.execute(
                    "UPDATE dbo.capacity_package SET allowed=?,used=?,total_allowed=?,edited_time=? WHERE capacity_package_id=?",
                    result["allowed"],
                    result["used"],
                    result["total_allowed"],
                    target["edited_time"],
                    target["capacity_package_id"],
                )
                cursor.execute("DELETE dbo.capacity_package WHERE capacity_package_id=?", source["capacity_package_id"])
                require(cursor.rowcount == 1, "Capacity package collision source row changed during reconciliation.")
            else:
                cursor.execute(
                    "UPDATE dbo.capacity_package SET user_id=?,capacity_id=? WHERE capacity_package_id=? AND user_id=?",
                    keeper,
                    target_capacity_id,
                    source["capacity_package_id"],
                    loser,
                )
                require(cursor.rowcount == 1, "Capacity package transfer did not update exactly one row.")
        _archive(
            cursor,
            loser=loser,
            keeper=keeper,
            table="capacity",
            key=str(source_capacity_id),
            record_type="capacity_parent_merged",
            payload=dict(zip(("capacity_id", "user_id", "created_time", "edited_time"), source_parent)),
            preview_hash=plan["preview_sha256"],
        )
        cursor.execute("DELETE dbo.capacity WHERE capacity_id=? AND user_id=?", source_capacity_id, loser)
        require(cursor.rowcount == 1, "Capacity source parent did not delete exactly once after package transfer.")


def _reconcile_retirement_capacity(cursor, plan: dict[str, Any]) -> None:
    """Archive reviewed retirement balances, then remove only their operational rows."""
    inventory = plan["retirement_capacity_inventory"]
    for package in sorted(inventory["packages"], key=lambda row: int(row["capacity_package_id"])):
        package_id = int(package["capacity_package_id"])
        user_id = int(package["user_id"])
        current = _jsonable_row(
            cursor, "dbo.capacity_package", "capacity_package_id=? AND user_id=?", package_id, user_id
        )
        require(current is not None, f"Retirement capacity package {package_id} disappeared after preview.")
        for field in (
            "capacity_id",
            "package_name",
            "allowed",
            "used",
            "total_allowed",
            "created_time",
            "edited_time",
        ):
            require(
                current.get(field) == package.get(field),
                f"Retirement capacity package {package_id}.{field} changed after preview.",
            )
        _archive(
            cursor,
            loser=user_id,
            keeper=None,
            table="capacity_package",
            key=str(package_id),
            record_type="retirement_capacity_package",
            payload=current,
            preview_hash=plan["preview_sha256"],
        )
        cursor.execute("DELETE dbo.capacity_package WHERE capacity_package_id=? AND user_id=?", package_id, user_id)
        require(cursor.rowcount == 1, f"Retirement capacity package {package_id} was not removed exactly once.")
    for parent in sorted(inventory["parents"], key=lambda row: int(row["capacity_id"])):
        capacity_id, user_id = int(parent["capacity_id"]), int(parent["user_id"])
        current = _jsonable_row(cursor, "dbo.capacity", "capacity_id=? AND user_id=?", capacity_id, user_id)
        require(current is not None, f"Retirement capacity parent {capacity_id} disappeared after preview.")
        require(
            all(
                current.get(field) == parent.get(field)
                for field in ("capacity_id", "user_id", "created_time", "edited_time")
            ),
            f"Retirement capacity parent {capacity_id} changed after preview.",
        )
        require(
            not cursor.execute("SELECT 1 FROM dbo.capacity_package WHERE capacity_id=?", capacity_id).fetchone(),
            f"Retirement capacity parent {capacity_id} still has package rows after archival.",
        )
        _archive(
            cursor,
            loser=user_id,
            keeper=None,
            table="capacity",
            key=str(capacity_id),
            record_type="retirement_capacity_parent",
            payload=current,
            preview_hash=plan["preview_sha256"],
        )
        cursor.execute("DELETE dbo.capacity WHERE capacity_id=? AND user_id=?", capacity_id, user_id)
        require(cursor.rowcount == 1, f"Retirement capacity parent {capacity_id} was not removed exactly once.")


def _evidence_hashes(cursor):
    from helper.db.rebuild_database import digest_cursor
    from helper.db.capacity_evidence import CAPACITY_RECONCILIATION_PROJECTIONS, projection_digests

    capacity_evidence = projection_digests(cursor, CAPACITY_RECONCILIATION_PROJECTIONS)

    return {
        "users": digest_cursor(cursor, "SELECT user_id,phone,password,role FROM dbo.users ORDER BY user_id"),
        "capacity": capacity_evidence["capacity"],
        "packages": capacity_evidence["packages"],
        "logs": capacity_evidence["logs"],
        "capacity_archives": capacity_evidence["archives"],
        "settings": digest_cursor(
            cursor,
            "SELECT setting_id,user_id,package_name,quiz_id,description,voice,editor_id,created_time,edited_time FROM dbo.setting ORDER BY setting_id",
        ),
    }


def _invalidate_phone_recovery_state(old_and_new_phones: set[str]) -> None:
    """Clear only an explicitly isolated rehearsal Redis endpoint/database/cache."""
    from config import REDIS_CACHE_OTP, REDIS_DB, REDIS_HOST, REDIS_PORT
    from walrus import Database

    cache_name = os.environ.get("AG_REHEARSAL_OTP_CACHE", "").strip()
    redis_host = os.environ.get("AG_REHEARSAL_REDIS_HOST", "").strip()
    redis_port = os.environ.get("AG_REHEARSAL_REDIS_PORT", "").strip()
    redis_db_index = os.environ.get("AG_REHEARSAL_REDIS_DB", "").strip()
    require(
        cache_name.startswith("AGB2B_REHEARSAL_") and cache_name != REDIS_CACHE_OTP,
        "Set AG_REHEARSAL_OTP_CACHE to a dedicated AGB2B_REHEARSAL_* namespace distinct from the application OTP cache.",
    )
    require(
        redis_host and redis_port.isdecimal() and redis_db_index.isdecimal(),
        "Set explicit AG_REHEARSAL_REDIS_HOST, PORT and DB for the isolated rehearsal cache.",
    )
    isolated_endpoint = (redis_host.casefold(), int(redis_port), int(redis_db_index))
    application_endpoint = (str(REDIS_HOST).casefold(), int(REDIS_PORT), int(REDIS_DB))
    require(
        isolated_endpoint != application_endpoint,
        "The rehearsal Redis endpoint/database must differ from the application Redis endpoint/database.",
    )
    cache_db = Database(
        host=redis_host,
        port=int(redis_port),
        db=int(redis_db_index),
        password=os.environ.get("AG_REHEARSAL_REDIS_PASSWORD") or None,
    )
    try:
        cache = cache_db.cache(cache_name)
        for phone in sorted(old_and_new_phones):
            cache.delete(phone)
    finally:
        cache_db.close()


def apply_sql_reconciliation(conn, plan: dict[str, Any], manifest: dict[str, Any]) -> None:
    validate_approval_manifest(plan, manifest)
    cursor = conn.cursor()
    commit_attempted = False
    cursor_closed = False
    try:
        # With pyodbc autocommit=False, the driver owns the transaction. An
        # explicit BEGIN here nests a second SQL Server transaction; one COMMIT
        # then only decrements @@TRANCOUNT and leaves durability to later rollback.
        _start_reconciliation_transaction(cursor)
        cursor.execute("SELECT user_id FROM dbo.users WITH (TABLOCKX,HOLDLOCK) ORDER BY user_id").fetchall()
        _require_reconciliation_transaction(cursor)
        current = build_preview(read_snapshot(cursor), manifest["phone_corrections"])
        require(
            current["preview_sha256"] == plan["preview_sha256"],
            "Source changed between preview and reconciliation; transaction rolled back.",
        )
        require(
            not cursor.execute("SELECT 1 FROM dbo.schema_migrations WHERE name=?", MARKER).fetchone(),
            "Account reconciliation marker already exists; use verification mode.",
        )
        require(
            not plan["capacity_dependency_blockers"], "Unexpected capacity parent references block account removal."
        )
        require(not plan["setting_dependency_blockers"], "Setting dependencies or triggers require review.")
        _create_reconciliation_tables(cursor)

        affected_accounts = {int(row["user_id"]): row for row in plan["affected_accounts"]}
        replacement_map = {int(k): str(v) for k, v in manifest["phone_corrections"].items()}
        phone_keys = {str(affected_accounts[user_id]["phone"]) for user_id in PHONE_CORRECTION_IDS}
        phone_keys.update(replacement_map.values())
        _invalidate_phone_recovery_state(phone_keys)

        # FK constraints are transactionally disabled only while identity columns are remapped.
        _toggle_user_foreign_keys(cursor, enable=False)

        for item in plan["profile_collisions"]:
            key = f"{item['table']}:{item['source_user_id']}"
            decision = manifest["profile_decisions"][key]
            table, loser, keeper = item["table"], item["source_user_id"], item["keeper_user_id"]
            source = _jsonable_row(cursor, f"dbo.{_quote(table)}", "user_id=?", loser)
            target = _jsonable_row(cursor, f"dbo.{_quote(table)}", "user_id=?", keeper)
            require(source is not None and target is not None, f"Profile collision {key} changed after preview.")
            _archive(
                cursor,
                loser=loser,
                keeper=keeper,
                table=table,
                key=str(source.get("user_id")),
                record_type="profile_collision",
                payload=source,
                preview_hash=plan["preview_sha256"],
            )
            fields = decision.get("copy_fields", [])
            for field in fields:
                require(
                    field in item["differing_fields"] and field not in {"user_id"},
                    f"Unreviewed source profile field selected for copy: {table}.{field}.",
                )
                cursor.execute(
                    f"UPDATE dbo.{_quote(table)} SET {_quote(field)}=? WHERE user_id=?",
                    source[field],
                    keeper,
                )
            cursor.execute(f"DELETE dbo.{_quote(table)} WHERE user_id=?", loser)
            require(cursor.rowcount == 1, f"Profile collision {key} did not remove exactly one source profile.")

        school_profile = _jsonable_row(cursor, "dbo.sch", "user_id=?", 11589)
        require(school_profile is not None, "Reviewed school profile for 11589 disappeared after preview.")
        _archive(
            cursor,
            loser=11589,
            keeper=None,
            table="sch",
            key=str(school_profile.get("user_id")),
            record_type="school_profile_retirement",
            payload=school_profile,
            preview_hash=plan["preview_sha256"],
        )
        cursor.execute("DELETE dbo.sch WHERE user_id=?", 11589)
        require(cursor.rowcount == 1, "School profile 11589 was not archived and removed exactly once.")

        # Archive or transfer each setting according to the signed manifest.
        for item in plan["setting_decisions_required"]:
            setting_id = item["setting_id"]
            action = manifest["setting_decisions"][str(setting_id)]
            row = _jsonable_row(cursor, "dbo.setting", "setting_id=?", setting_id)
            require(
                row is not None and int(row["user_id"]) == item["loser"], f"Setting {setting_id} changed since preview."
            )
            if action == "archive":
                _archive(
                    cursor,
                    loser=item["loser"],
                    keeper=item["keeper"],
                    table="setting",
                    key=str(setting_id),
                    record_type="setting_archive",
                    payload=row,
                    preview_hash=plan["preview_sha256"],
                )
                cursor.execute("DELETE dbo.setting WHERE setting_id=?", setting_id)
                require(cursor.rowcount == 1, f"Setting {setting_id} did not archive/delete exactly once.")
            else:
                cursor.execute(
                    "UPDATE dbo.setting SET user_id=? WHERE setting_id=? AND user_id=?",
                    item["keeper"],
                    setting_id,
                    item["loser"],
                )
                require(cursor.rowcount == 1, f"Setting {setting_id} did not transfer exactly once.")

        _reconcile_capacity(cursor, plan, manifest)
        _reconcile_retirement_capacity(cursor, plan)

        # Invalidate bearer tokens for removed and phone-corrected identities.
        affected_auth_ids = sorted(REMOVED_ACCOUNT_IDS | set(PHONE_CORRECTION_IDS))
        for user_id in affected_auth_ids:
            cursor.execute("DELETE dbo.tokens WHERE user_id=?", user_id)

        # Repoint all reviewed conventional operational references. Audit tables and *_old
        # remain untouched; an FK on one of those references was already rejected.
        for ref in plan["references"]:
            if ref.get("preserve_historical"):
                continue
            table = ref["table"].split(".", 1)[1]
            column = ref["column"]
            if table in {"users", "capacity", "capacity_package", "capacity_logs", "tokens", "setting"}:
                continue
            loser = ref.get("source_user_id")
            if loser not in ACCOUNT_MERGES:
                continue
            cursor.execute(
                f"UPDATE {_quote(ref['table'].split('.')[0])}.{_quote(table)} SET {_quote(column)}=? WHERE {_quote(column)}=?",
                ACCOUNT_MERGES[loser],
                loser,
            )

        # If both identities have a role profile, preserve the keeper profile ID and
        # remap only the reviewed references to that profile ID.
        profile_by_user = {
            table: {int(row["user_id"]): row for row in rows} for table, rows in plan["profiles"].items()
        }
        profile_identity = {"ins": "ins_id", "sch": "sch_id", "ocon": "ocon_id", "con": "con_id", "stu": "stu_id"}
        for item in plan["profile_collisions"]:
            table, loser, keeper = item["table"], item["source_user_id"], item["keeper_user_id"]
            source_id = profile_by_user[table][loser][profile_identity[table]]
            keeper_id = profile_by_user[table][keeper][profile_identity[table]]
            _apply_profile_identity_references(cursor, plan["profile_id_references"], table, source_id, keeper_id)

        # Transfer profiles which had no keeper collision. Source rows that were
        # archived above no longer exist and are skipped by the predicate.
        for loser, keeper in ACCOUNT_MERGES.items():
            for table in profile_by_user:
                if loser in profile_by_user[table] and keeper not in profile_by_user[table]:
                    cursor.execute(f"UPDATE dbo.{_quote(table)} SET user_id=? WHERE user_id=?", keeper, loser)

        # Reconcile the two replacement numbers only after proving current identity and uniqueness.
        for user_id, new_phone in replacement_map.items():
            cursor.execute(
                "SELECT user_id FROM dbo.users WITH (UPDLOCK,HOLDLOCK) WHERE phone=? AND user_id<>?", new_phone, user_id
            )
            require(cursor.fetchone() is None, f"Replacement phone for {user_id} became occupied.")
            current_phone = affected_accounts[user_id]["phone"]
            cursor.execute(
                "UPDATE dbo.users SET phone=? WHERE user_id=? AND phone=?", new_phone, user_id, current_phone
            )
            require(cursor.rowcount == 1, f"Phone correction for {user_id} did not update exactly one account.")

        for loser in sorted(REMOVED_ACCOUNT_IDS):
            cursor.execute("DELETE dbo.users WHERE user_id=?", loser)
            require(cursor.rowcount == 1, f"Account {loser} was not removed exactly once.")

        _toggle_user_foreign_keys(cursor, enable=True)
        final_count = int(cursor.execute("SELECT COUNT_BIG(*) FROM dbo.users").fetchone()[0])
        require(
            final_count == plan["expected_user_count_after"],
            f"Final users count {final_count} differs from the preview-bound inventory.",
        )
        final_phone_users = [
            dict(user_id=int(uid), phone=phone, role=role)
            for uid, phone, role in cursor.execute(
                "SELECT user_id,phone,role FROM dbo.users ORDER BY user_id"
            ).fetchall()
        ]
        require(
            phone_groups(final_phone_users) == set(UNRESOLVED_GROUPS),
            "Final duplicate phone inventory differs from the two explicitly protected groups.",
        )
        duplicate_setting_groups = []
        for owner, package, quiz, _ in cursor.execute(
            "SELECT user_id,package_name,quiz_id,COUNT_BIG(*) FROM dbo.setting "
            "GROUP BY user_id,package_name,quiz_id HAVING COUNT_BIG(*)>1"
        ).fetchall():
            row_ids = tuple(
                int(row[0])
                for row in cursor.execute(
                    "SELECT setting_id FROM dbo.setting WHERE user_id=? AND package_name=? AND quiz_id=? ORDER BY setting_id",
                    owner,
                    package,
                    quiz,
                ).fetchall()
            )
            duplicate_setting_groups.append((int(owner), str(package), int(quiz), row_ids))
        require(
            duplicate_setting_groups == [(4768, "AG", 3, (1072, 1073))],
            "Account reconciliation changed the reviewed 1072/1073 pair or created another duplicate setting.",
        )
        evidence = _evidence_hashes(cursor)
        from helper.db.capacity_evidence import combined_capacity_hash

        cursor.execute(
            """INSERT dbo.account_reconciliation_evidence
               (evidence_id,preview_sha256,users_before,users_after,removals,phone_corrections,
                users_after_hash,capacity_after_hash,settings_after_hash,initial_phone_groups_hash,final_phone_groups_hash)
               VALUES (1,?,?,?,?,?,?,?,?,?,?)""",
            plan["preview_sha256"],
            plan["source_user_count"],
            final_count,
            len(REMOVED_ACCOUNT_IDS),
            len(PHONE_CORRECTION_IDS),
            evidence["users"][1],
            combined_capacity_hash(evidence),
            evidence["settings"][1],
            plan["initial_phone_duplicate_groups_sha256"],
            plan["final_phone_duplicate_groups_sha256"],
        )
        cursor.execute("INSERT dbo.schema_migrations(name) VALUES (?)", MARKER)
        _require_reconciliation_transaction(cursor)
        cursor.close()
        cursor_closed = True
        commit_attempted = True
        conn.commit()
    except BaseException as exc:
        if not commit_attempted:
            try:
                conn.rollback()
            except BaseException as rollback_error:
                raise ReconciliationCommitUncertain(
                    "Apply failed and the driver could not confirm rollback; inspect durable state independently."
                ) from rollback_error
            raise ReconciliationRolledBack(
                "Apply failed before commit; driver rollback completed and the SQL transaction was discarded."
            ) from exc
        raise ReconciliationCommitUncertain(
            "The commit call failed; durable outcome requires independent verification."
        ) from exc
    finally:
        if not cursor_closed:
            try:
                cursor.close()
            except Exception:
                pass


def _start_reconciliation_transaction(cursor) -> None:
    """Set isolation inside the single implicit transaction owned by pyodbc."""
    cursor.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")


def _require_reconciliation_transaction(cursor) -> None:
    transaction_count, transaction_state = cursor.execute("SELECT @@TRANCOUNT,XACT_STATE()").fetchone()
    require(
        int(transaction_count) == 1 and int(transaction_state) == 1,
        f"Expected one committable driver-owned transaction, got @@TRANCOUNT={transaction_count}, XACT_STATE()={transaction_state}.",
    )


def _verify_on_fresh_connection(server: str) -> None:
    conn = connect_expected(server)
    cursor = None
    try:
        cursor = conn.cursor()
        current_markers = {row[0] for row in cursor.execute("SELECT name FROM dbo.schema_migrations").fetchall()}
        from helper.db.rebuild_database import GRANTS, SETTING_REPAIR

        verify_sql_reconciliation(
            cursor,
            verify_capacity=not bool(current_markers.intersection(GRANTS)),
            verify_settings=SETTING_REPAIR not in current_markers,
        )
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        try:
            conn.rollback()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def _inspect_durable_outcome(server: str, plan: dict[str, Any], manifest: dict[str, Any]) -> str:
    """Classify an uncertain commit from a new guarded SQL Server session."""
    try:
        conn = connect_expected(server)
    except Exception:
        return "uncertain"
    cursor = None
    try:
        cursor = conn.cursor()
        marker_present = cursor.execute("SELECT 1 FROM dbo.schema_migrations WHERE name=?", MARKER).fetchone()
        if marker_present:
            from helper.db.rebuild_database import GRANTS, SETTING_REPAIR

            current_markers = {row[0] for row in cursor.execute("SELECT name FROM dbo.schema_migrations").fetchall()}
            verify_sql_reconciliation(
                cursor,
                verify_capacity=not bool(current_markers.intersection(GRANTS)),
                verify_settings=SETTING_REPAIR not in current_markers,
            )
            return "committed"

        evidence_exists = cursor.execute(
            "SELECT CASE WHEN OBJECT_ID(N'dbo.account_reconciliation_evidence',N'U') IS NULL THEN 0 "
            "WHEN EXISTS(SELECT 1 FROM dbo.account_reconciliation_evidence) THEN 1 ELSE 0 END"
        ).fetchone()[0]
        archive_exists = cursor.execute(
            "SELECT CASE WHEN OBJECT_ID(N'dbo.account_reconciliation_archive',N'U') IS NULL THEN 0 "
            "WHEN EXISTS(SELECT 1 FROM dbo.account_reconciliation_archive) THEN 1 ELSE 0 END"
        ).fetchone()[0]
        users_count = int(cursor.execute("SELECT COUNT_BIG(*) FROM dbo.users").fetchone()[0])
        present_removals = int(
            cursor.execute(
                f"SELECT COUNT_BIG(*) FROM dbo.users WHERE user_id IN ({','.join('?' for _ in REMOVED_ACCOUNT_IDS)})",
                *sorted(REMOVED_ACCOUNT_IDS),
            ).fetchone()[0]
        )
        current_preview = build_preview(read_snapshot(cursor), manifest["phone_corrections"])
        if (
            not evidence_exists
            and not archive_exists
            and users_count == plan["source_user_count"]
            and present_removals == len(REMOVED_ACCOUNT_IDS)
            and current_preview["preview_sha256"] == plan["preview_sha256"]
        ):
            return "rolled_back"
        return "uncertain"
    except Exception:
        return "uncertain"
    finally:
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        try:
            conn.rollback()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass


def _apply_and_verify(server: str, plan: dict[str, Any], manifest: dict[str, Any]) -> None:
    """Apply on one connection, then confirm durable state on a new connection."""
    apply_conn = connect_expected(server)
    try:
        apply_sql_reconciliation(apply_conn, plan, manifest)
    except ReconciliationRolledBack:
        print("ACCOUNT_RECONCILIATION_ROLLBACK_CONFIRMED", flush=True)
        raise
    except ReconciliationCommitUncertain as exc:
        try:
            apply_conn.close()
        except Exception:
            pass
        apply_conn = None
        outcome = _inspect_durable_outcome(server, plan, manifest)
        if outcome == "committed":
            _verify_on_fresh_connection(server)
            print("ACCOUNT_RECONCILIATION_COMMIT_CONFIRMED", flush=True)
            print("ACCOUNT_RECONCILIATION_APPLY_PASS", flush=True)
            return
        if outcome == "rolled_back":
            print("ACCOUNT_RECONCILIATION_ROLLBACK_CONFIRMED", flush=True)
            raise ReconciliationRolledBack(
                "Commit response was uncertain, but independent verification confirmed the original state."
            ) from exc
        print("ACCOUNT_RECONCILIATION_OUTCOME_UNCERTAIN", flush=True)
        raise
    finally:
        if apply_conn is not None:
            try:
                apply_conn.close()
            except Exception:
                pass

    # conn.commit() returned, but success is reported only if an independent,
    # target-guarded connection verifies the committed marker and evidence.
    try:
        _verify_on_fresh_connection(server)
    except Exception:
        print("ACCOUNT_RECONCILIATION_COMMIT_CONFIRMED_VERIFY_FAILED", flush=True)
        raise
    print("ACCOUNT_RECONCILIATION_COMMIT_CONFIRMED", flush=True)
    print("ACCOUNT_RECONCILIATION_APPLY_PASS", flush=True)


def verify_sql_reconciliation(cursor, *, verify_capacity: bool = True, verify_settings: bool = True) -> None:
    marker = cursor.execute("SELECT 1 FROM dbo.schema_migrations WHERE name=?", MARKER).fetchone()
    require(marker is not None, "Account reconciliation marker is missing.")
    evidence = cursor.execute(
        "SELECT preview_sha256,users_before,users_after,removals,phone_corrections,users_after_hash,capacity_after_hash,settings_after_hash,initial_phone_groups_hash,final_phone_groups_hash "
        "FROM dbo.account_reconciliation_evidence WHERE evidence_id=1"
    ).fetchone()
    require(evidence is not None, "Account reconciliation evidence row is missing.")
    require(
        int(evidence[1]) - int(evidence[2]) == len(REMOVED_ACCOUNT_IDS)
        and int(evidence[3]) == len(REMOVED_ACCOUNT_IDS)
        and int(evidence[4]) == len(PHONE_CORRECTION_IDS),
        "Stored account reconciliation inventory differs from the approved outcome.",
    )
    require(
        str(evidence[8]).strip().casefold() == sha256([list(group) for group in sorted(EXPECTED_LEGACY_PHONE_GROUPS)])
        and str(evidence[9]).strip().casefold() == sha256([list(group) for group in UNRESOLVED_GROUPS]),
        "Stored before/after duplicate phone inventory evidence differs from the reviewed mapping.",
    )
    actual = _evidence_hashes(cursor)
    require(
        actual["users"] == (int(evidence[2]), str(evidence[5]).strip().casefold()),
        "User roles, phones, credentials or remaining identities changed after reconciliation.",
    )
    if verify_capacity:
        from helper.db.capacity_evidence import combined_capacity_hash

        require(
            combined_capacity_hash(actual) == str(evidence[6]).strip().casefold(),
            "Capacity balances or historical audit rows changed after reconciliation.",
        )
    if verify_settings:
        require(
            actual["settings"] == (actual["settings"][0], str(evidence[7]).strip().casefold()),
            "Settings changed after account reconciliation.",
        )
    users = [
        dict(user_id=int(uid), phone=phone, role=role)
        for uid, phone, role in cursor.execute("SELECT user_id,phone,role FROM dbo.users ORDER BY user_id").fetchall()
    ]
    require(
        len(users) == int(evidence[2]) and phone_groups(users) == set(UNRESOLVED_GROUPS),
        "Completed account inventory differs from the approved exact remaining groups.",
    )


def read_snapshot(cursor) -> dict[str, Any]:
    """Collect a deterministic schema-aware preview snapshot; this function is read-only."""
    users = [
        dict(user_id=int(uid), phone=phone, role=role)
        for uid, phone, role in cursor.execute("SELECT user_id,phone,role FROM dbo.users ORDER BY user_id").fetchall()
    ]
    affected = sorted(REMOVED_ACCOUNT_IDS | set(ACCOUNT_MERGES.values()) | set(PHONE_CORRECTION_IDS))
    profiles: dict[str, list[dict[str, Any]]] = {}
    for table in ("ins", "sch", "ocon", "con", "stu"):
        if cursor.execute("SELECT OBJECT_ID(?, 'U')", f"dbo.{table}").fetchone()[0] is None:
            profiles[table] = []
            continue
        cols = [
            str(row[0])
            for row in cursor.execute(
                "SELECT name FROM sys.columns WHERE object_id=OBJECT_ID(?) ORDER BY column_id", f"dbo.{table}"
            ).fetchall()
        ]
        if "user_id" not in cols:
            raise ReconciliationError(f"dbo.{table} profile table has no user_id column.")
        sql = f"SELECT * FROM dbo.[{table}] WHERE user_id IN ({','.join('?' for _ in affected)}) ORDER BY user_id"
        cur = cursor.execute(sql, *affected)
        names = [col[0] for col in cur.description]
        profiles[table] = [dict(zip(names, row)) for row in cur.fetchall()]

    refs = _scan_conventional_references(cursor, affected)
    refs.extend(_scan_json_references(cursor, affected))
    profile_id_references = _scan_profile_identity_references(cursor, profiles)
    indirect_dependencies = cursor.execute(
        """SELECT DISTINCT OBJECT_SCHEMA_NAME(d.referencing_id),OBJECT_NAME(d.referencing_id)
           FROM sys.sql_expression_dependencies d
           WHERE d.referenced_id=OBJECT_ID(N'dbo.users') ORDER BY 1,2"""
    ).fetchall()
    student_owner_counts = {}
    if "stu" in profiles:
        student_owner_counts = {
            int(uid): int(n)
            for uid, n in cursor.execute(
                "SELECT owner_user_id,COUNT_BIG(*) FROM dbo.stu WHERE owner_user_id IN (9247,6739) GROUP BY owner_user_id"
            ).fetchall()
        }
    capacity_rows = []
    capacity_parents = []
    if cursor.execute("SELECT OBJECT_ID(N'dbo.capacity','U')").fetchone()[0]:
        cur = cursor.execute(
            f"SELECT capacity_id,user_id,created_time,edited_time FROM dbo.capacity "
            f"WHERE user_id IN ({','.join('?' for _ in affected)}) ORDER BY user_id,capacity_id",
            *affected,
        )
        capacity_parents = [dict(zip([c[0] for c in cur.description], row)) for row in cur.fetchall()]
    if cursor.execute("SELECT OBJECT_ID(N'dbo.capacity_package','U')").fetchone()[0]:
        cur = cursor.execute(
            f"SELECT capacity_package_id,capacity_id,user_id,package_name,allowed,used,total_allowed,created_time,edited_time "
            f"FROM dbo.capacity_package WHERE user_id IN ({','.join('?' for _ in affected)}) ORDER BY user_id,package_name,capacity_package_id",
            *affected,
        )
        capacity_rows = [dict(zip([c[0] for c in cur.description], row)) for row in cur.fetchall()]
    logs = []
    if cursor.execute("SELECT OBJECT_ID(N'dbo.capacity_logs','U')").fetchone()[0]:
        log_columns = [
            str(row[0])
            for row in cursor.execute(
                "SELECT name FROM sys.columns WHERE object_id=OBJECT_ID(N'dbo.capacity_logs') ORDER BY column_id"
            ).fetchall()
        ]
        cur = cursor.execute(
            f"SELECT * FROM dbo.capacity_logs WHERE user_id IN ({','.join('?' for _ in affected)}) ORDER BY id",
            *affected,
        )
        logs = [dict(zip(log_columns, row)) for row in cur.fetchall()]
    settings = []
    if cursor.execute("SELECT OBJECT_ID(N'dbo.setting','U')").fetchone()[0]:
        cur = cursor.execute(
            f"SELECT setting_id,user_id,package_name,quiz_id,description,voice,editor_id,created_time,edited_time "
            f"FROM dbo.setting WHERE user_id IN ({','.join('?' for _ in affected)}) OR setting_id IN (1072,1073) ORDER BY setting_id",
            *affected,
        )
        settings = [dict(zip([c[0] for c in cur.description], row)) for row in cur.fetchall()]
    duplicate_groups = []
    if cursor.execute("SELECT OBJECT_ID(N'dbo.setting','U')").fetchone()[0]:
        for uid, package, quiz, _ in cursor.execute(
            "SELECT user_id,package_name,quiz_id,COUNT_BIG(*) FROM dbo.setting "
            "GROUP BY user_id,package_name,quiz_id HAVING COUNT_BIG(*)>1"
        ).fetchall():
            ids = cursor.execute(
                "SELECT setting_id FROM dbo.setting WHERE user_id=? AND package_name=? AND quiz_id=? ORDER BY setting_id",
                uid,
                package,
                quiz,
            ).fetchall()
            duplicate_groups.append((int(uid), str(package), int(quiz), tuple(int(row[0]) for row in ids)))
    blockers = [
        ref
        for ref in refs
        if not ref["supported"]
        and int(ref["count"]) > 0
        and (
            ref.get("source_user_id") in REMOVED_ACCOUNT_IDS
            or any(match.get("possible_user_id") in REMOVED_ACCOUNT_IDS for match in ref.get("matches", []))
        )
    ]
    operational_triggers = _scan_operational_triggers(cursor)
    return {
        "users": users,
        "profiles": profiles,
        "references": refs,
        "profile_id_references": profile_id_references,
        "indirect_dependencies": [tuple(row) for row in indirect_dependencies],
        "student_owner_counts": student_owner_counts,
        "capacity_rows": capacity_rows,
        "capacity_parents": capacity_parents,
        "capacity_audit_rows": logs,
        "settings": settings,
        "setting_duplicate_groups": duplicate_groups,
        "capacity_dependency_blockers": _scan_capacity_dependencies(cursor),
        "setting_dependency_blockers": _scan_setting_dependencies(cursor),
        "trigger_dependencies": operational_triggers,
        "operational_trigger_blockers": operational_triggers,
        "blockers": blockers,
    }


def _scan_conventional_references(cursor, affected: list[int]) -> list[dict[str, Any]]:
    rows = cursor.execute(
        """SELECT s.name,t.name,c.name,ty.name,fk.name
           FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id
           JOIN sys.columns c ON c.object_id=t.object_id
           JOIN sys.types ty ON ty.user_type_id=c.user_type_id
           LEFT JOIN sys.foreign_key_columns fkc ON fkc.parent_object_id=t.object_id AND fkc.parent_column_id=c.column_id
           LEFT JOIN sys.foreign_keys fk ON fk.object_id=fkc.constraint_object_id
           WHERE (c.name=N'user_id' OR c.name LIKE N'%[_]user[_]id')
           ORDER BY s.name,t.name,c.column_id"""
    ).fetchall()
    refs = []
    for schema, table, column, type_name, fk_name in rows:
        if str(type_name).casefold() not in {"int", "bigint", "smallint", "tinyint", "numeric", "decimal"}:
            continue
        qualified = f"[{schema}].[{table}]"
        # Only known ownership and user identity fields can be rewritten automatically.
        historical = (
            table.endswith(("_logs", "_audit", "_history"))
            or table.endswith("_old")
            or table in {"capacity_logs", "api_logs", "payment_log", "redis_logs", "otp_logs"}
        )
        supported = (
            column in {"user_id", "owner_user_id", "consultant_user_id", "stu_user_id"}
            and table not in {"rebuild_capacity_evidence", "rebuild_legacy_evidence"}
        ) or historical
        if historical and fk_name:
            supported = False
        for source_user_id, count in cursor.execute(
            f"SELECT [{column}],COUNT_BIG(*) FROM {qualified} WHERE [{column}] IN ({','.join('?' for _ in affected)}) "
            f"GROUP BY [{column}] ORDER BY [{column}]",
            *affected,
        ).fetchall():
            refs.append(
                {
                    "table": f"{schema}.{table}",
                    "column": str(column),
                    "count": int(count),
                    "foreign_key": str(fk_name) if fk_name else None,
                    "supported": supported,
                    "preserve_historical": historical and not fk_name,
                    "source_user_id": int(source_user_id),
                }
            )
    known = {(item["table"], item["column"], item["source_user_id"]) for item in refs}
    for schema, table, column, fk_name in cursor.execute(
        """SELECT ps.name,pt.name,pc.name,fk.name
           FROM sys.foreign_key_columns fkc JOIN sys.foreign_keys fk ON fk.object_id=fkc.constraint_object_id
           JOIN sys.tables pt ON pt.object_id=fkc.parent_object_id JOIN sys.schemas ps ON ps.schema_id=pt.schema_id
           JOIN sys.columns pc ON pc.object_id=fkc.parent_object_id AND pc.column_id=fkc.parent_column_id
           WHERE fkc.referenced_object_id=OBJECT_ID(N'dbo.users') ORDER BY ps.name,pt.name,pc.name"""
    ).fetchall():
        qualified = f"[{schema}].[{table}]"
        for source_user_id, count in cursor.execute(
            f"SELECT [{column}],COUNT_BIG(*) FROM {qualified} WHERE [{column}] IN ({','.join('?' for _ in affected)}) "
            f"GROUP BY [{column}] ORDER BY [{column}]",
            *affected,
        ).fetchall():
            key = (f"{schema}.{table}", str(column), int(source_user_id))
            if key not in known:
                refs.append(
                    {
                        "table": key[0],
                        "column": key[1],
                        "count": int(count),
                        "foreign_key": str(fk_name),
                        "supported": False,
                        "source_user_id": int(source_user_id),
                        "preserve_historical": False,
                    }
                )
    return refs


def _scan_json_references(cursor, affected: list[int]) -> list[dict[str, Any]]:
    text_columns = cursor.execute(
        """SELECT s.name,t.name,c.name FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id
           JOIN sys.columns c ON c.object_id=t.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id
           WHERE ty.name IN (N'varchar',N'nvarchar',N'text',N'ntext') ORDER BY s.name,t.name,c.column_id"""
    ).fetchall()
    refs = []
    ids = sorted(set(affected))
    patterns = [f"%{user_id}%" for user_id in ids]
    for schema, table, column in text_columns:
        qualified = f"[{schema}].[{table}]"
        like_clauses = " OR ".join(f"TRY_CONVERT(nvarchar(max),[{column}]) LIKE ?" for _ in ids)
        json_cursor = cursor.execute(
            f"SELECT TRY_CONVERT(nvarchar(max),[{column}]) FROM {qualified} "
            f"WHERE ISJSON(TRY_CONVERT(nvarchar(max),[{column}]))=1 AND ({like_clauses})",
            *patterns,
        )
        match_counts: dict[int, int] = defaultdict(int)
        while rows := json_cursor.fetchmany(500):
            for (raw_json,) in rows:
                try:
                    document = json.loads(raw_json)
                except (TypeError, json.JSONDecodeError):
                    continue
                found = _json_account_ids(document, set(ids))
                for user_id in found:
                    match_counts[user_id] += 1
        matches = [{"possible_user_id": user_id, "count": count} for user_id, count in sorted(match_counts.items())]
        if matches:
            preserve_historical = str(table).endswith("_old")
            refs.append(
                {
                    "table": f"{schema}.{table}",
                    "column": str(column),
                    "count": sum(i["count"] for i in matches),
                    "kind": "json_possible_reference",
                    "matches": matches,
                    "supported": preserve_historical,
                    "preserve_historical": preserve_historical,
                    "source_user_id": None,
                }
            )
    return refs


def _json_account_ids(value: Any, affected_ids: set[int]) -> set[int]:
    found: set[int] = set()
    if isinstance(value, dict):
        children = value.values()
    elif isinstance(value, list):
        children = value
    else:
        if isinstance(value, (int, float)) and int(value) == value and int(value) in affected_ids:
            found.add(int(value))
        elif isinstance(value, str) and value.isdecimal() and int(value) in affected_ids:
            found.add(int(value))
        return found
    for child in children:
        found.update(_json_account_ids(child, affected_ids))
    return found


def _scan_profile_identity_references(cursor, profiles: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    refs = []
    for table, profile_rows in profiles.items():
        identity = PROFILE_IDENTITY_COLUMNS[table]
        if profile_rows and identity not in profile_rows[0]:
            raise ReconciliationError(f"dbo.{table}.{identity} is required to preserve profile references.")
        source_ids = [
            int(row[identity])
            for row in profile_rows
            if row.get(identity) is not None and int(row["user_id"]) in REMOVED_ACCOUNT_IDS
        ]
        if not source_ids:
            continue
        children = cursor.execute(
            """SELECT s.name,t.name,c.name,
                      CASE WHEN EXISTS (
                          SELECT 1 FROM sys.foreign_key_columns fkc
                          WHERE fkc.parent_object_id=t.object_id AND fkc.parent_column_id=c.column_id
                      ) THEN 1 ELSE 0 END AS has_foreign_key
               FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id
               JOIN sys.columns c ON c.object_id=t.object_id
               WHERE c.name=? AND t.name<>?
               ORDER BY t.name""",
            identity,
            table,
        ).fetchall()
        for schema, child_table, column, has_foreign_key in children:
            qualified = f"[{schema}].[{child_table}]"
            for profile_id, count in cursor.execute(
                f"SELECT [{column}],COUNT_BIG(*) FROM {qualified} WHERE [{column}] IN ({','.join('?' for _ in source_ids)}) "
                f"GROUP BY [{column}] ORDER BY [{column}]",
                *source_ids,
            ).fetchall():
                historical = (
                    str(schema),
                    str(child_table),
                    table,
                    str(column),
                ) in REVIEWED_PROFILE_HISTORY_REFERENCES and not bool(has_foreign_key)
                refs.append(
                    {
                        "profile_table": table,
                        "source_profile_id": int(profile_id),
                        "identity_id": int(profile_id),
                        "table": f"{schema}.{child_table}",
                        "column": str(column),
                        "count": int(count),
                        "supported": historical
                        or (child_table in {"quiz_answer", "quiz_attempt"} and not has_foreign_key),
                        "preserve_historical": historical,
                    }
                )
    return refs


def _apply_profile_identity_references(cursor, references, profile_table, source_id, keeper_id) -> None:
    for ref in references:
        if ref["profile_table"] != profile_table or ref["source_profile_id"] != int(source_id):
            continue
        if ref.get("preserve_historical"):
            continue
        if not ref["supported"]:
            raise ReconciliationError(f"Unsupported profile reference {ref['table']}.{ref['column']}.")
        schema, table = ref["table"].split(".", 1)
        cursor.execute(
            f"UPDATE {_quote(schema)}.{_quote(table)} SET {_quote(ref['column'])}=? WHERE {_quote(ref['column'])}=?",
            keeper_id,
            source_id,
        )


def _scan_capacity_dependencies(cursor) -> list[dict[str, Any]]:
    if not cursor.execute("SELECT OBJECT_ID(N'dbo.capacity','U')").fetchone()[0]:
        return [{"reason": "dbo.capacity is missing"}]
    rows = cursor.execute(
        """SELECT fk.name,OBJECT_SCHEMA_NAME(fkc.parent_object_id),OBJECT_NAME(fkc.parent_object_id),pc.name
           FROM sys.foreign_key_columns fkc JOIN sys.foreign_keys fk ON fk.object_id=fkc.constraint_object_id
           JOIN sys.columns pc ON pc.object_id=fkc.parent_object_id AND pc.column_id=fkc.parent_column_id
           WHERE fkc.referenced_object_id=OBJECT_ID(N'dbo.capacity')
             AND fkc.parent_object_id<>OBJECT_ID(N'dbo.capacity_package')"""
    ).fetchall()
    package_rows = cursor.execute(
        """SELECT fk.name,OBJECT_SCHEMA_NAME(fkc.parent_object_id),OBJECT_NAME(fkc.parent_object_id),pc.name
           FROM sys.foreign_key_columns fkc JOIN sys.foreign_keys fk ON fk.object_id=fkc.constraint_object_id
           JOIN sys.columns pc ON pc.object_id=fkc.parent_object_id AND pc.column_id=fkc.parent_column_id
           WHERE fkc.referenced_object_id=OBJECT_ID(N'dbo.capacity_package')"""
    ).fetchall()
    return [
        {"foreign_key": str(fk), "table": f"{schema}.{table}", "column": str(column)}
        for fk, schema, table, column in [*rows, *package_rows]
    ]


def _scan_setting_dependencies(cursor) -> list[dict[str, Any]]:
    dependencies = cursor.execute(
        """SELECT fk.name,OBJECT_SCHEMA_NAME(fkc.parent_object_id),OBJECT_NAME(fkc.parent_object_id)
           FROM sys.foreign_key_columns fkc JOIN sys.foreign_keys fk ON fk.object_id=fkc.constraint_object_id
           WHERE fkc.referenced_object_id=OBJECT_ID(N'dbo.setting')"""
    ).fetchall()
    triggers = cursor.execute(
        "SELECT name,is_disabled FROM sys.triggers WHERE parent_id=OBJECT_ID(N'dbo.setting')"
    ).fetchall()
    modules = cursor.execute(
        """SELECT DISTINCT OBJECT_SCHEMA_NAME(referencing_id),OBJECT_NAME(referencing_id)
           FROM sys.sql_expression_dependencies WHERE referenced_id=OBJECT_ID(N'dbo.setting')
             AND referencing_id<>OBJECT_ID(N'dbo.setting')"""
    ).fetchall()
    return (
        [{"foreign_key": str(row[0]), "table": f"{row[1]}.{row[2]}"} for row in dependencies]
        + [{"trigger": str(row[0]), "disabled": bool(row[1])} for row in triggers]
        + [{"module": f"{row[0]}.{row[1]}"} for row in modules]
    )


def _scan_operational_triggers(cursor) -> list[dict[str, Any]]:
    rows = cursor.execute(
        """SELECT OBJECT_SCHEMA_NAME(t.parent_id),OBJECT_NAME(t.parent_id),t.name,t.is_disabled
           FROM sys.triggers t
           WHERE t.parent_id IN (OBJECT_ID(N'dbo.users'),OBJECT_ID(N'dbo.ins'),OBJECT_ID(N'dbo.sch'),
             OBJECT_ID(N'dbo.ocon'),OBJECT_ID(N'dbo.con'),OBJECT_ID(N'dbo.stu'),
             OBJECT_ID(N'dbo.capacity'),OBJECT_ID(N'dbo.capacity_package'),OBJECT_ID(N'dbo.setting'),
             OBJECT_ID(N'dbo.tokens'))
           ORDER BY 1,2,3"""
    ).fetchall()
    return [
        {"schema": str(schema), "table": str(table), "trigger": str(name), "disabled": bool(disabled)}
        for schema, table, name, disabled in rows
    ]


def _profile_collisions(profiles: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    result = []
    for table, rows in profiles.items():
        by_user = {int(row["user_id"]): row for row in rows}
        for loser, keeper in sorted(ACCOUNT_MERGES.items()):
            if loser not in by_user or keeper not in by_user:
                continue
            source, target = by_user[loser], by_user[keeper]
            fields = sorted(key for key in source if key in target and key != "user_id" and source[key] != target[key])
            result.append(
                {
                    "decision_key": f"{table}:{loser}->{keeper}",
                    "table": table,
                    "source_user_id": loser,
                    "keeper_user_id": keeper,
                    "source_profile": source,
                    "keeper_profile": target,
                    "differing_fields": fields,
                }
            )
    return result


def _capacity_collisions(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_user_package = {(int(row["user_id"]), str(row["package_name"])): row for row in rows}
    collisions = []
    for loser, keeper in sorted(ACCOUNT_MERGES.items()):
        for (user_id, package_name), source in list(by_user_package.items()):
            if user_id != loser:
                continue
            target = by_user_package.get((keeper, package_name))
            if target:
                collisions.append(
                    {
                        "decision_key": f"{loser}->{keeper}:{package_name}",
                        "source": source,
                        "target": target,
                    }
                )
    return collisions


def connect_expected(server: str):
    import pyodbc
    import config

    from helper.db.rebuild_guards import verify_rebuild_connection

    validate_reconciliation_target(TARGET, os.environ.get("AG_DB_DATABASE"))
    conn = pyodbc.connect(config.DB_CONN_STRING, autocommit=False)
    try:
        actual = (
            conn.cursor().execute("SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')),DB_NAME()").fetchone()
        )
        require(
            actual[1] == TARGET and actual[0].casefold() == server.casefold(),
            "Connected server/database differs from the guarded rehearsal target.",
        )
        os.environ["AG_REBUILD_EXPECTED_DATABASE"] = TARGET
        os.environ["AG_REBUILD_EXPECTED_SERVER"] = server
        verify_rebuild_connection(conn)
        require(not config.MELLAT_ENABLED, "Disable Mellat before account reconciliation.")
        return conn
    except BaseException:
        conn.close()
        raise


def cli() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--preview", action="store_true")
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--verify", action="store_true")
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--expected-server", required=True)
    parser.add_argument("--runtime-manifest", required=True, help="Private JSON file; never commit this file.")
    parser.add_argument("--preview-file", help="Absolute private preview output path; required with --preview.")
    parser.add_argument("--approval-template", help="Optional private approval checklist path with --preview.")
    parser.add_argument("--confirm-account-reconciliation", action="store_true")
    args = parser.parse_args()
    validate_reconciliation_target(args.target_database, os.environ.get("AG_DB_DATABASE"))
    manifest_path = Path(args.runtime_manifest)
    require(
        manifest_path.is_absolute() and ROOT not in manifest_path.resolve().parents,
        "Runtime manifest must be an absolute private file outside the repository.",
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    phone_replacements = manifest.get("phone_corrections", {})
    conn = connect_expected(args.expected_server)
    try:
        cursor = conn.cursor()
        current_markers = {row[0] for row in cursor.execute("SELECT name FROM dbo.schema_migrations").fetchall()}
        if args.verify:
            from helper.db.rebuild_database import GRANTS, SETTING_REPAIR

            verify_sql_reconciliation(
                cursor,
                verify_capacity=not bool(current_markers.intersection(GRANTS)),
                verify_settings=SETTING_REPAIR not in current_markers,
            )
            print("ACCOUNT_RECONCILIATION_VERIFY_PASS", flush=True)
            return
        validate_account_reconciliation_checkpoint(current_markers)
        snapshot = read_snapshot(cursor)
        plan = build_preview(snapshot, phone_replacements)
        if args.preview:
            require(args.preview_file is not None, "--preview-file is required for a private preview output.")
            output_path = Path(args.preview_file)
            require(
                output_path.is_absolute()
                and ROOT not in output_path.resolve().parents
                and ROOT != output_path.resolve(),
                "Preview output must be an absolute private path outside the repository.",
            )
            require(
                output_path.resolve() != manifest_path.resolve(),
                "Preview output must not overwrite the runtime phone manifest.",
            )
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(canonical_json(plan) + b"\n")
            if os.name != "nt":
                output_path.chmod(0o600)
            if args.approval_template:
                approval_path = Path(args.approval_template)
                require(
                    approval_path.is_absolute() and ROOT not in approval_path.resolve().parents,
                    "Approval checklist must be an absolute private path outside the repository.",
                )
                require(
                    approval_path.resolve() not in {output_path.resolve(), manifest_path.resolve()},
                    "Approval checklist, preview and runtime manifest must be separate files.",
                )
                approval_path.parent.mkdir(parents=True, exist_ok=True)
                approval_path.write_bytes(canonical_json(approval_template(plan)) + b"\n")
                if os.name != "nt":
                    approval_path.chmod(0o600)
            print(
                json.dumps(
                    {
                        "preview_sha256": plan["preview_sha256"],
                        "account_removals": len(REMOVED_ACCOUNT_IDS),
                        "phone_corrections": 2,
                        "unresolved_groups": 2,
                        "blockers": len(plan["blockers"]),
                        "preview_file": str(output_path),
                    },
                    sort_keys=True,
                ),
                flush=True,
            )
            conn.rollback()
            return
        require(args.confirm_account_reconciliation, "Explicit account reconciliation confirmation is required.")
        validate_approval_manifest(plan, manifest)
        cursor.close()
        conn.rollback()
        conn.close()
        conn = None
        _apply_and_verify(args.expected_server, plan, manifest)
    finally:
        if conn is not None:
            conn.rollback()
            conn.close()


if __name__ == "__main__":
    cli()
