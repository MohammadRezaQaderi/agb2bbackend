from __future__ import annotations

import copy
import json

import pytest

from helper.db.account_reconciliation import (
    ACCOUNT_MERGES,
    ACCOUNT_RETIREMENTS,
    EXPECTED_LEGACY_PHONE_GROUPS,
    EXPECTED_OWNERSHIP_TRANSFERS,
    EXPECTED_USERS_AFTER,
    PHONE_CORRECTION_IDS,
    REMOVED_ACCOUNT_IDS,
    REVIEWED_RETIREMENT_PSY_PACKAGES,
    UNRESOLVED_GROUPS,
    ReconciliationCommitUncertain,
    ReconciliationError,
    ReconciliationRolledBack,
    _apply_profile_identity_references,
    _invalidate_phone_recovery_state,
    _json_account_ids,
    _reconcile_retirement_capacity,
    _require_reconciliation_transaction,
    _scan_profile_identity_references,
    _start_reconciliation_transaction,
    apply_state_transactionally,
    approval_policy_fingerprints,
    approval_template,
    build_preview,
    build_snapshot_bound_manifest,
    policy_reference_hash,
    sha256,
    validate_account_reconciliation_checkpoint,
    validate_approval_manifest,
    validate_capacity_decision,
    validate_phone_corrections,
    validate_policy_structure,
    validate_reconciliation_target,
)


def make_snapshot():
    groups = sorted(EXPECTED_LEGACY_PHONE_GROUPS)
    phones_by_user = {}
    for number, group in enumerate(groups, start=1):
        phone = f"09{number:09d}"
        phones_by_user.update({user_id: phone for user_id in group})
    users = []
    for user_id in range(1, 18851):
        role = (
            "con"
            if user_id in PHONE_CORRECTION_IDS
            else "sch"
            if user_id == 11589
            else "ocon"
            if user_id in {3896, 3897, 3898, 3899, 1684, 1685}
            else "ins"
        )
        users.append(
            {
                "user_id": user_id,
                "phone": phones_by_user.get(user_id, f"1{user_id:010d}"),
                "role": role,
                "name": f"profile-{user_id}",
            }
        )
    profiles = {table: [] for table in ("ins", "sch", "ocon", "con", "stu")}
    for user_id in sorted(set(ACCOUNT_MERGES) | set(ACCOUNT_MERGES.values())):
        role = next(user["role"] for user in users if user["user_id"] == user_id)
        profiles[role].append({"user_id": user_id, f"{role}_id": user_id + 100000, "name": f"{role}-{user_id}"})
    profiles["sch"].append({"user_id": 11589, "sch_id": 215589, "name": "school-11589"})
    for user_id in PHONE_CORRECTION_IDS:
        profiles["con"].append({"user_id": user_id, "con_id": user_id + 200000, "name": f"con-{user_id}"})
    references = [
        {"source_user_id": loser, "table": f"dbo.{table}", "column": column, "count": amount, "supported": True}
        for (loser, table, column), amount in EXPECTED_OWNERSHIP_TRANSFERS.items()
    ]
    capacity_parents = [{"capacity_id": 2341, "user_id": 11589, "created_time": None, "edited_time": None}]
    capacity_rows = [
        {
            "capacity_package_id": 2687,
            "capacity_id": 2341,
            "user_id": 11589,
            "package_name": "AG",
            "allowed": 1,
            "used": 0,
            "total_allowed": 1,
            "created_time": None,
            "edited_time": None,
        },
        {
            "capacity_package_id": 2688,
            "capacity_id": 2341,
            "user_id": 11589,
            "package_name": "SCL",
            "allowed": 1,
            "used": 0,
            "total_allowed": 1,
            "created_time": None,
            "edited_time": None,
        },
    ]
    for package_id in range(22717, 22731):
        capacity_rows.append(
            {
                "capacity_package_id": package_id,
                "capacity_id": 2341,
                "user_id": 11589,
                "package_name": REVIEWED_RETIREMENT_PSY_PACKAGES[package_id],
                "allowed": 0,
                "used": 0,
                "total_allowed": 0,
                "created_time": None,
                "edited_time": None,
            }
        )
    for user_id in sorted(ACCOUNT_RETIREMENTS):
        references.append(
            {"source_user_id": user_id, "table": "dbo.users", "column": "user_id", "count": 1, "supported": True}
        )
        if user_id == 11589:
            references.append(
                {"source_user_id": user_id, "table": "dbo.capacity", "column": "user_id", "count": 1, "supported": True}
            )
            references.append(
                {
                    "source_user_id": user_id,
                    "table": "dbo.capacity_package",
                    "column": "user_id",
                    "count": 16,
                    "supported": True,
                }
            )
    settings = [
        {
            "setting_id": 11590,
            "user_id": 11589,
            "package_name": "AG",
            "quiz_id": 3,
            "description": "reviewed",
            "voice": "v",
            "editor_id": 11589,
        },
        {
            "setting_id": 1072,
            "user_id": 4768,
            "package_name": "AG",
            "quiz_id": 3,
            "description": "same",
            "voice": "v",
            "editor_id": 7,
        },
        {
            "setting_id": 1073,
            "user_id": 4768,
            "package_name": "AG",
            "quiz_id": 3,
            "description": "same",
            "voice": "v",
            "editor_id": 7,
        },
    ]
    return {
        "users": users,
        "profiles": profiles,
        "references": references,
        "profile_id_references": [],
        "indirect_dependencies": [],
        "student_owner_counts": {9247: 2, 6739: 48},
        "capacity_rows": capacity_rows,
        "capacity_parents": capacity_parents,
        "capacity_audit_rows": [],
        "settings": settings,
        "setting_duplicate_groups": [(4768, "AG", 3, (1072, 1073))],
        "capacity_dependency_blockers": [],
        "setting_dependency_blockers": [],
        "blockers": [],
    }


def make_plan(snapshot=None, replacements=None):
    snapshot = snapshot or make_snapshot()
    replacements = replacements or {11984: "09123456001", 12554: "09123456002"}
    return build_preview(snapshot, replacements)


def approved_manifest(plan):
    manifest = approval_template(plan)
    manifest["retirement_profile_decisions"] = {key: "archive" for key in plan["retirement_profile_actions_required"]}
    manifest["retirement_capacity_decisions"] = {
        key: "archive_remove" for key in plan["retirement_capacity_decisions_required"]
    }
    manifest["approve_ownership_transfers"] = True
    manifest["approve_capacity_history_preservation"] = True
    manifest["approve_capacity_transfers"] = True
    manifest["reviewed_setting_pair_decision"]["approve_delete_1073_after_dependency_checks"] = True
    manifest["approve_phone_corrections"] = True
    manifest["profile_decisions"] = {
        key: {
            "action": "keep_target_archive_source",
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
    }
    manifest["setting_decisions"] = {key: "archive" for key in manifest["setting_decisions"]}
    return manifest


def add_later_package_rows(snapshot, user_ids=(11589,), **counters):
    """PSY_PARENTS joined after the reviewed 14: live_migration.py gives each account a zero row."""
    for number, user_id in enumerate(user_ids, start=80001):
        parent = next((r["capacity_id"] for r in snapshot["capacity_rows"] if r["user_id"] == user_id), 80000)
        snapshot["capacity_rows"].append(
            {
                "capacity_package_id": number,
                "capacity_id": parent,
                "user_id": user_id,
                "package_name": "PSY_PARENTS",
                "allowed": 0,
                "used": 0,
                "total_allowed": 0,
                "created_time": None,
                "edited_time": None,
                **counters,
            }
        )
        reference = next(
            (
                r
                for r in snapshot["references"]
                if r["source_user_id"] == user_id and r["table"] == "dbo.capacity_package"
            ),
            None,
        )
        if reference:
            reference["count"] += 1
        else:
            snapshot["references"].append(
                {
                    "source_user_id": user_id,
                    "table": "dbo.capacity_package",
                    "column": "user_id",
                    "count": 1,
                    "supported": True,
                }
            )
    return snapshot


def private_policy_for(plan, manifest=None):
    policy = copy.deepcopy(manifest or approved_manifest(plan))
    policy["phone_account_identity_approvals"] = plan["phone_account_identity_approvals"]
    policy["operational_reference_inventory_sha256"] = policy_reference_hash(plan)
    policy["profile_id_reference_inventory_sha256"] = plan["profile_id_reference_inventory_sha256"]
    policy["capacity_audit_inventory_sha256"] = plan["capacity_audit_inventory_sha256"]
    policy["approve_reviewed_setting_pair"] = True
    policy["retirement_capacity_policy"] = "archive_remove_only_when_zero_usage_and_reviewed_inventory_matches"
    policy["approved_inventory_fingerprints"] = approval_policy_fingerprints(plan)
    policy["capacity_collisions"] = {
        item["decision_key"]: {
            "source": {
                key: item["source"][key] for key in ("user_id", "package_name", "allowed", "used", "total_allowed")
            },
            "target": {
                key: item["target"][key] for key in ("user_id", "package_name", "allowed", "used", "total_allowed")
            },
            "preserve_source_entitlement": True,
        }
        for item in plan["capacity_collisions"]
    }
    policy["setting_decisions"] = {
        f"{item['loser']}:{next(row['package_name'] for row in plan['settings'] if row['setting_id'] == item['setting_id'])}:"
        f"{next(row['quiz_id'] for row in plan['settings'] if row['setting_id'] == item['setting_id'])}": "archive"
        for item in plan["setting_decisions_required"]
    }
    validate_policy_structure(policy)
    return policy


def test_prior_approved_preview_and_manifest_convert_to_reusable_policy():
    from helper.db.refresh_safety import derive_private_account_policy

    plan = build_preview(make_snapshot(), {11984: "09123456001", 12554: "09123456002"})
    manifest = approved_manifest(plan)
    policy = derive_private_account_policy(plan, manifest)
    rebound = build_snapshot_bound_manifest(plan, policy)
    assert rebound["preview_sha256"] == plan["preview_sha256"]
    assert policy["approved_inventory_fingerprints"] == approval_policy_fingerprints(plan)


def test_prior_policy_conversion_rejects_manifest_bound_to_another_preview():
    from helper.db.refresh_safety import derive_private_account_policy

    plan = build_preview(make_snapshot(), {11984: "09123456001", 12554: "09123456002"})
    manifest = approved_manifest(plan)
    manifest["preview_sha256"] = "0" * 64
    with pytest.raises(ReconciliationError, match="preview"):
        derive_private_account_policy(plan, manifest)


def test_preview_and_approval_enforce_exact_inventory_and_expected_ownership():
    plan = make_plan()
    manifest = approved_manifest(plan)
    validate_approval_manifest(plan, manifest)
    incorrect_retirement = copy.deepcopy(manifest)
    incorrect_retirement["approved_account_retirements"][0]["action"] = "merge"
    with pytest.raises(ReconciliationError, match="retirement inventory"):
        validate_approval_manifest(plan, incorrect_retirement)
    incorrect_school_archive = copy.deepcopy(manifest)
    incorrect_school_archive["retirement_profile_decisions"]["sch:11589"] = "transfer"
    with pytest.raises(ReconciliationError, match="school profile retirement"):
        validate_approval_manifest(plan, incorrect_school_archive)
    assert plan["expected_user_count_after"] == EXPECTED_USERS_AFTER == 18836
    assert plan["account_merges"] == [
        {"loser_user_id": loser, "keeper_user_id": ACCOUNT_MERGES[loser], "action": "merge_then_remove"}
        for loser in sorted(ACCOUNT_MERGES)
    ]
    assert plan["ownership_transfer_counts"]["11695.stu.owner_user_id"] == 3
    assert plan["account_retirements"] == [
        {"user_id": user_id, "action": action} for user_id, action in sorted(ACCOUNT_RETIREMENTS.items())
    ]
    assert plan["ownership_transfer_counts"]["6740.student_package_access.owner_user_id"] == 1
    assert plan["projected_student_owner_counts"] == {9247: 5, 6739: 49}
    assert plan["unresolved_phone_groups"] == [list(pair) for pair in UNRESOLVED_GROUPS]
    incorrect_setting_approval = copy.deepcopy(manifest)
    incorrect_setting_approval["reviewed_setting_pair_decision"]["approve_delete_1073_after_dependency_checks"] = False
    with pytest.raises(ReconciliationError, match="1072/1073"):
        validate_approval_manifest(plan, incorrect_setting_approval)
    incorrect_capacity_approval = copy.deepcopy(manifest)
    incorrect_capacity_approval["approve_capacity_transfers"] = False
    with pytest.raises(ReconciliationError, match="(?i)capacity balance transfer"):
        validate_approval_manifest(plan, incorrect_capacity_approval)
    unreviewed_profile_difference = copy.deepcopy(manifest)
    unreviewed_profile_difference["profile_decisions"]["ins:5473"]["acknowledged_differing_fields"] = []
    with pytest.raises(ReconciliationError, match="explicit acknowledgement"):
        validate_approval_manifest(plan, unreviewed_profile_difference)


def test_successful_synthetic_merge_preserves_ownership_capacity_history_and_settings_archive():
    snapshot = make_snapshot()
    plan = make_plan(snapshot)
    manifest = approved_manifest(plan)
    state = {
        "users": make_snapshot()["users"],
        "profiles": make_snapshot()["profiles"],
        "ownership": [{"owner_user_id": 11695, "student_id": 10}, {"owner_user_id": 6740, "student_id": 11}],
        "capacity": [],
        "capacity_parents": snapshot["capacity_parents"],
        "capacity_packages": snapshot["capacity_rows"],
        "capacity_history": [{"id": 1, "user_id": 9247, "actor_user_id": 13, "change": 1}],
        "settings": [{"setting_id": 11590, "user_id": 11589, "description": "reviewed"}],
    }
    result = apply_state_transactionally(state, plan, manifest)
    users = {row["user_id"]: row for row in result["users"]}
    assert len(users) == 18836
    assert 6740 not in users and 11695 not in users and 5473 not in users
    assert not (set(REMOVED_ACCOUNT_IDS) & users.keys())
    assert users[11561] == next(user for user in make_snapshot()["users"] if user["user_id"] == 11561)
    assert users[11984]["phone"] == "09123456001"
    assert {row["owner_user_id"] for row in result["ownership"]} == {6739, 9247}
    assert result["capacity"] == []
    assert result["capacity_history"] == state["capacity_history"]
    assert result["capacity_parents"] == [] and result["capacity_packages"] == []
    assert len(result["capacity_archive"]) == len(snapshot["capacity_parents"]) + len(snapshot["capacity_rows"])
    school_packages_archived = [
        row["payload"]
        for row in result["capacity_archive"]
        if row["record_type"] == "retirement_capacity_package" and row["source_user_id"] == 11589
    ]
    assert len(school_packages_archived) == 16
    assert {row["capacity_package_id"] for row in school_packages_archived} == {2687, 2688, *range(22717, 22731)}
    assert {row["package_name"] for row in school_packages_archived} == {
        "AG",
        "SCL",
        *REVIEWED_RETIREMENT_PSY_PACKAGES.values(),
    }
    assert all(
        row["allowed"] == row["used"] == row["total_allowed"] == 0
        for row in school_packages_archived
        if row["capacity_package_id"] in REVIEWED_RETIREMENT_PSY_PACKAGES
    )
    assert all(
        row["allowed"] == row["total_allowed"] == 1 and row["used"] == 0
        for row in school_packages_archived
        if row["package_name"] in {"AG", "SCL"}
    )
    assert result["setting_archive"] == [{"setting_id": 11590, "user_id": 11589, "description": "reviewed"}]
    assert result["profile_archive"] == [{"user_id": 11589, "sch_id": 215589, "name": "school-11589"}]
    assert result["profiles"]["sch"] == []
    assert state["users"][11588]["user_id"] == 11589  # input was not mutated


def test_school_retirement_is_archived_not_cross_role_merged_and_ocon_retirements_need_clean_dependencies():
    snapshot = make_snapshot()
    plan = make_plan(snapshot)
    manifest = approved_manifest(plan)
    validate_approval_manifest(plan, manifest)
    assert 11589 not in ACCOUNT_MERGES
    assert {row["user_id"] for row in plan["profiles"]["sch"]} == {11589}
    assert {user_id for user_id, _ in [(r["user_id"], r["action"]) for r in plan["account_retirements"]]} == set(
        ACCOUNT_RETIREMENTS
    )
    assert plan["setting_decisions_required"] == [
        {"setting_id": 11590, "loser": 11589, "keeper": None, "conflict": False, "decision_key": "11590"}
    ]

    blocked_capacity = make_snapshot()
    next(row for row in blocked_capacity["capacity_rows"] if row["capacity_package_id"] == 2687).update(
        allowed=2, used=1, total_allowed=3
    )
    with pytest.raises(ReconciliationError, match="exact reviewed parent and 16 package inventory"):
        make_plan(blocked_capacity)
    wrong_package_name = make_snapshot()
    next(row for row in wrong_package_name["capacity_rows"] if row["capacity_package_id"] == 22719)["package_name"] = (
        "PSY"
    )
    with pytest.raises(ReconciliationError, match="exact reviewed parent and 16 package inventory"):
        make_plan(wrong_package_name)

    blocked_dependency = make_snapshot()
    blocked_dependency["references"].append(
        {"source_user_id": 3898, "table": "dbo.quiz_attempt", "column": "owner_user_id", "count": 1}
    )
    blocked_plan = make_plan(blocked_dependency)
    with pytest.raises(ReconciliationError, match="unresolved references or schema blockers"):
        validate_approval_manifest(blocked_plan, approved_manifest(blocked_plan))

    extra_capacity_reference = make_snapshot()
    extra_capacity_reference["references"].append(
        {"source_user_id": 3897, "table": "dbo.capacity", "column": "user_id", "count": 1, "supported": True}
    )
    with pytest.raises(ReconciliationError, match="SQL references"):
        make_plan(extra_capacity_reference)

    unexpected_audit = make_snapshot()
    unexpected_audit["capacity_audit_rows"] = [{"id": 88, "user_id": 11589, "actor_user_id": 13}]
    with pytest.raises(ReconciliationError, match="audit inventory"):
        make_plan(unexpected_audit)


def test_preview_approval_and_capacity_apply_archive_physical_shape_retirement_rows():
    snapshot = make_snapshot()
    snapshot["capacity_parents"][0].update(created_time="2026-01-01T10:00:00", edited_time="2026-01-02T10:00:00")
    for package in snapshot["capacity_rows"]:
        package.update(created_time="2026-01-01T10:00:00", edited_time="2026-01-02T10:00:00")
    plan = build_preview(snapshot, {11984: "09123456001", 12554: "09123456002"})
    manifest = approved_manifest(plan)
    validate_approval_manifest(plan, manifest)
    assert plan["capacity_dependency_blockers"] == []
    assert plan["setting_dependency_blockers"] == []
    assert {
        "affected_accounts",
        "capacity_dependency_blockers",
        "final_phone_duplicate_groups_sha256",
        "initial_phone_duplicate_groups_sha256",
        "preview_sha256",
        "profile_collisions",
        "profile_id_references",
        "profiles",
        "references",
        "setting_decisions_required",
        "setting_dependency_blockers",
        "retirement_capacity_inventory",
    } <= plan.keys()
    assert plan["ownership_transfer_counts"]["11695.stu.owner_user_id"] == 3
    assert plan["ownership_transfer_counts"]["6740.student_package_access.owner_user_id"] == 1
    assert any(ref["table"] == "dbo.stu" for ref in plan["references"])
    assert plan["retirement_capacity_actions"]
    assert {item["classification"] for item in plan["retirement_capacity_actions"]} >= {
        "parent",
        "structural_zero",
        "unused_entitlement",
    }
    assert len(plan["retirement_capacity_actions"]) == 17
    assert plan["capacity_audit_rows_preserved"] == []
    assert not any(
        ref.get("source_user_id") in {1685, 3897, 3898, 3899}
        and ref["table"] in {"dbo.capacity", "dbo.capacity_package"}
        for ref in plan["references"]
    )
    assert manifest["retirement_capacity_decisions"] == {
        item["key"]: "archive_remove" for item in plan["retirement_capacity_actions"]
    }
    missing_capacity_approval = copy.deepcopy(manifest)
    missing_capacity_approval["retirement_capacity_decisions"].pop("capacity_package:2687")
    with pytest.raises(ReconciliationError, match="capacity parent/package"):
        validate_approval_manifest(plan, missing_capacity_approval)

    class CapacityCursor:
        def __init__(self):
            self.parents = copy.deepcopy(snapshot["capacity_parents"])
            self.packages = copy.deepcopy(snapshot["capacity_rows"])
            self.archives = []
            self.rowcount = -1
            self.description = []
            self.result = None

        def execute(self, sql, *params):
            normalized = " ".join(sql.casefold().split())
            self.rowcount = -1
            self.result = None
            if normalized.startswith("select * from dbo.capacity_package"):
                package_id, user_id = params
                row = next(
                    (
                        row
                        for row in self.packages
                        if row["capacity_package_id"] == package_id and row["user_id"] == user_id
                    ),
                    None,
                )
                if row:
                    self.description = [(key,) for key in row]
                    self.result = tuple(row.values())
            elif normalized.startswith("select 1 from dbo.capacity_package where capacity_id"):
                self.result = None
            elif normalized.startswith("delete dbo.capacity_package"):
                package_id, user_id = params
                before = len(self.packages)
                self.packages = [
                    row
                    for row in self.packages
                    if not (row["capacity_package_id"] == package_id and row["user_id"] == user_id)
                ]
                self.rowcount = before - len(self.packages)
            elif normalized.startswith("select * from dbo.capacity where capacity_id"):
                capacity_id, user_id = params
                row = next(
                    (row for row in self.parents if row["capacity_id"] == capacity_id and row["user_id"] == user_id),
                    None,
                )
                if row:
                    self.description = [(key,) for key in row]
                    self.result = tuple(row.values())
            elif normalized.startswith("delete dbo.capacity where capacity_id"):
                capacity_id, user_id = params
                before = len(self.parents)
                self.parents = [
                    row for row in self.parents if not (row["capacity_id"] == capacity_id and row["user_id"] == user_id)
                ]
                self.rowcount = before - len(self.parents)
            elif normalized.startswith("insert dbo.account_reconciliation_archive"):
                self.archives.append(params)
            else:
                raise AssertionError(f"Unexpected capacity SQL: {sql}")
            return self

        def fetchone(self):
            return self.result

    cursor = CapacityCursor()
    _reconcile_retirement_capacity(cursor, plan)
    assert cursor.parents == [] and cursor.packages == []
    archived_packages = [record for record in cursor.archives if record[2] == "capacity_package"]
    school_packages = [record for record in archived_packages if record[0] == 11589]
    assert len(school_packages) == 16
    assert {json.loads(record[5])["capacity_package_id"] for record in school_packages} == {
        2687,
        2688,
        *range(22717, 22731),
    }
    assert {json.loads(record[5])["package_name"] for record in school_packages} == {
        "AG",
        "SCL",
        *REVIEWED_RETIREMENT_PSY_PACKAGES.values(),
    }
    assert all(json.loads(record[5])["used"] == 0 for record in school_packages)

    changed_cursor = CapacityCursor()
    changed_cursor.packages[0]["allowed"] = 2
    with pytest.raises(ReconciliationError, match="changed after preview"):
        _reconcile_retirement_capacity(changed_cursor, plan)
    changed_timestamp_cursor = CapacityCursor()
    changed_timestamp_cursor.packages[0]["edited_time"] = "2026-01-03T10:00:00"
    with pytest.raises(ReconciliationError, match="edited_time changed after preview"):
        _reconcile_retirement_capacity(changed_timestamp_cursor, plan)


def test_final_copy_preview_binds_shifted_capacity_identity_values_and_dynamic_user_inventory(monkeypatch):
    import helper.db.account_reconciliation as account_reconciliation

    monkeypatch.setattr(account_reconciliation, "TARGET", "AGB2B_COPY")
    snapshot = add_later_package_rows(make_snapshot())
    snapshot["users"].append({"user_id": 20000, "phone": "19999999999", "role": "admin", "name": "new-admin"})
    snapshot["capacity_parents"][0]["capacity_id"] = 9011
    shifted_package_ids = {}
    for package_id, row in enumerate(snapshot["capacity_rows"], start=51001):
        row["capacity_package_id"] = package_id
        row["capacity_id"] = 9011
        shifted_package_ids[row["package_name"]] = package_id

    plan = build_preview(snapshot, {11984: "09123456001", 12554: "09123456002"})
    manifest = approved_manifest(plan)
    validate_approval_manifest(plan, manifest)
    assert plan["source_user_count"] == 18851
    assert plan["expected_user_count_after"] == 18837
    assert plan["retirement_capacity_inventory"]["parents"][0]["capacity_id"] == 9011
    assert {
        row["package_name"]: row["capacity_package_id"] for row in plan["retirement_capacity_inventory"]["packages"]
    } == shifted_package_ids
    assert plan["retirement_capacity_inventory_sha256"] == sha256(plan["retirement_capacity_inventory"])
    assert plan["preview_sha256"] != make_plan(add_later_package_rows(make_snapshot()))["preview_sha256"]


def test_private_policy_generates_fresh_preview_bound_approval_without_generated_capacity_ids(monkeypatch):
    import helper.db.account_reconciliation as account

    monkeypatch.setattr(account, "TARGET", "AGB2B_COPY")
    snapshot = add_later_package_rows(make_snapshot())
    plan = build_preview(snapshot, {11984: "09123456001", 12554: "09123456002"})
    policy = private_policy_for(plan)
    shifted = copy.deepcopy(snapshot)
    shifted["users"].append({"user_id": 22000, "phone": "19999999999", "role": "admin", "name": "unrelated"})
    shifted["capacity_parents"][0]["capacity_id"] = 9001
    for package_id, row in enumerate(shifted["capacity_rows"], start=61001):
        row["capacity_id"] = 9001
        row["capacity_package_id"] = package_id
    current_plan = build_preview(shifted, policy["phone_corrections"])
    bound = build_snapshot_bound_manifest(current_plan, policy)
    validate_approval_manifest(current_plan, bound)
    assert bound["preview_sha256"] == current_plan["preview_sha256"]
    assert bound["retirement_capacity_inventory_sha256"] == current_plan["retirement_capacity_inventory_sha256"]


def test_private_policy_stops_when_affected_profile_or_capacity_evidence_changes(monkeypatch):
    import helper.db.account_reconciliation as account

    monkeypatch.setattr(account, "TARGET", "AGB2B_COPY")
    snapshot = add_later_package_rows(make_snapshot())
    plan = build_preview(snapshot, {11984: "09123456001", 12554: "09123456002"})
    policy = private_policy_for(plan)
    changed = copy.deepcopy(snapshot)
    next(row for row in changed["profiles"]["ins"] if row["user_id"] == 6740)["name"] = "changed-profile"
    changed_plan = build_preview(changed, policy["phone_corrections"])
    with pytest.raises(ReconciliationError, match="inventory changed"):
        build_snapshot_bound_manifest(changed_plan, policy)


def test_private_policy_preserves_capacity_entitlements_and_stops_on_changed_balances(monkeypatch):
    import helper.db.account_reconciliation as account

    monkeypatch.setattr(account, "TARGET", "AGB2B_COPY")
    snapshot = add_later_package_rows(make_snapshot())
    snapshot["capacity_rows"].extend(
        [
            {
                "capacity_package_id": 70001,
                "capacity_id": 700,
                "user_id": 6740,
                "package_name": "AG",
                "allowed": 1,
                "used": 0,
                "total_allowed": 1,
            },
            {
                "capacity_package_id": 70002,
                "capacity_id": 701,
                "user_id": 6739,
                "package_name": "AG",
                "allowed": 3,
                "used": 2,
                "total_allowed": 5,
            },
        ]
    )
    plan = build_preview(snapshot, {11984: "09123456001", 12554: "09123456002"})
    policy = private_policy_for(plan)
    bound = build_snapshot_bound_manifest(plan, policy)
    decision = bound["capacity_decisions"]["6740->6739:AG"]
    assert decision["preserve_source_entitlement"] is True
    assert decision["resulting_allowed"] == 4
    changed = copy.deepcopy(snapshot)
    source = next(row for row in changed["capacity_rows"] if row["user_id"] == 6740)
    source.update(allowed=2, total_allowed=2)
    changed_plan = build_preview(changed, policy["phone_corrections"])
    with pytest.raises(ReconciliationError, match="inventory changed"):
        build_snapshot_bound_manifest(changed_plan, policy)


@pytest.mark.parametrize(
    ("package_name", "allowed", "used", "total_allowed"),
    [("AG", 2, 0, 2), ("PSY_ANX", 0, 1, 1)],
)
def test_final_copy_shifted_capacity_ids_do_not_approve_changed_retirement_balances(
    monkeypatch, package_name, allowed, used, total_allowed
):
    import helper.db.account_reconciliation as account_reconciliation

    monkeypatch.setattr(account_reconciliation, "TARGET", "AGB2B_COPY")
    snapshot = add_later_package_rows(make_snapshot())
    snapshot["capacity_parents"][0]["capacity_id"] = 9011
    for package_id, row in enumerate(snapshot["capacity_rows"], start=51001):
        row["capacity_package_id"] = package_id
        row["capacity_id"] = 9011
        if row["package_name"] == package_name:
            row["allowed"], row["used"], row["total_allowed"] = allowed, used, total_allowed
    with pytest.raises(ReconciliationError, match="17 package inventory"):
        make_plan(snapshot)


def test_unexpected_phone_group_or_incorrect_identity_inventory_stops_preview():
    snapshot = make_snapshot()
    snapshot["users"][-1]["phone"] = snapshot["users"][0]["phone"]
    with pytest.raises(ReconciliationError, match="duplicate inventory"):
        make_plan(snapshot)
    with pytest.raises(ReconciliationError, match="role"):
        snapshot = make_snapshot()
        next(user for user in snapshot["users"] if user["user_id"] == 6740)["role"] = "sch"
        make_plan(snapshot)


def test_duplicate_or_existing_replacement_phone_is_rejected():
    users = make_snapshot()["users"]
    with pytest.raises(ReconciliationError, match="unique"):
        validate_phone_corrections(users, {11984: "09123456001", 12554: "09123456001"})
    with pytest.raises(ReconciliationError, match="already assigned"):
        validate_phone_corrections(
            users, {11984: next(user["phone"] for user in users if user["user_id"] == 6162), 12554: "09123456002"}
        )


def test_capacity_decision_uses_exact_remaining_allowance_and_summed_usage():
    def decide(source, target, preserve, resulting_allowed):
        return validate_capacity_decision(
            source,
            target,
            {
                "source_capacity_package_id": source["capacity_package_id"],
                "target_capacity_package_id": target["capacity_package_id"],
                "preserve_source_entitlement": preserve,
                "resulting_allowed": resulting_allowed,
            },
        )

    # 6740 -> 6739, SCL: preserve the remaining one allowance, not lifetime total.
    assert decide(
        {"capacity_package_id": 67401, "allowed": 1, "used": 0, "total_allowed": 1},
        {"capacity_package_id": 67391, "allowed": 3, "used": 48, "total_allowed": 51},
        True,
        4,
    ) == {"allowed": 4, "used": 48, "total_allowed": 52}

    # 11695 -> 9247, AG: historical usage is retained even with no remaining allowance.
    assert decide(
        {"capacity_package_id": 116951, "allowed": 0, "used": 3, "total_allowed": 3},
        {"capacity_package_id": 92471, "allowed": 0, "used": 1, "total_allowed": 1},
        False,
        0,
    ) == {"allowed": 0, "used": 4, "total_allowed": 4}

    # 6162 -> 6163, AG: the operator must explicitly decide whether to retain one remaining allowance.
    source = {"capacity_package_id": 61621, "allowed": 1, "used": 0, "total_allowed": 1}
    target = {"capacity_package_id": 61631, "allowed": 0, "used": 1, "total_allowed": 1}
    assert decide(source, target, True, 1) == {"allowed": 1, "used": 1, "total_allowed": 2}
    assert decide(source, target, False, 0) == {"allowed": 0, "used": 1, "total_allowed": 1}

    # A fully structural zero PSY collision remains zero under either approved choice.
    zero_source = {"capacity_package_id": 7, "allowed": 0, "used": 0, "total_allowed": 0}
    zero_target = {"capacity_package_id": 8, "allowed": 0, "used": 0, "total_allowed": 0}
    assert decide(zero_source, zero_target, True, 0) == {"allowed": 0, "used": 0, "total_allowed": 0}
    assert decide(zero_source, zero_target, False, 0) == {"allowed": 0, "used": 0, "total_allowed": 0}


@pytest.mark.parametrize(
    ("source", "target", "decision", "message"),
    [
        (
            {"capacity_package_id": 1, "allowed": -1, "used": 0, "total_allowed": -1},
            {"capacity_package_id": 2, "allowed": 0, "used": 0, "total_allowed": 0},
            {"preserve_source_entitlement": False, "resulting_allowed": 0},
            "nonnegative",
        ),
        (
            {"capacity_package_id": 1, "allowed": 1, "used": 0, "total_allowed": 2},
            {"capacity_package_id": 2, "allowed": 0, "used": 0, "total_allowed": 0},
            {"preserve_source_entitlement": True, "resulting_allowed": 1},
            "total_allowed",
        ),
        (
            {"capacity_package_id": 1, "allowed": 0, "used": 2_147_483_647, "total_allowed": 2_147_483_647},
            {"capacity_package_id": 2, "allowed": 0, "used": 1, "total_allowed": 1},
            {"preserve_source_entitlement": False, "resulting_allowed": 0},
            "SQL INT range",
        ),
        (
            {"capacity_package_id": 1, "allowed": 1, "used": 0, "total_allowed": 1},
            {"capacity_package_id": 2, "allowed": 0, "used": 0, "total_allowed": 0},
            {"preserve_source_entitlement": False, "resulting_allowed": 99},
            "exactly match",
        ),
        (
            {"capacity_package_id": 1, "allowed": 1, "used": 0, "total_allowed": 1},
            {"capacity_package_id": 2, "allowed": 0, "used": 0, "total_allowed": 0},
            {"resulting_allowed": 0},
            "explicitly classify",
        ),
    ],
)
def test_capacity_decision_rejects_invalid_counters_and_unapproved_changes(source, target, decision, message):
    decision.setdefault("source_capacity_package_id", source["capacity_package_id"])
    decision.setdefault("target_capacity_package_id", target["capacity_package_id"])
    with pytest.raises(ReconciliationError, match=message):
        validate_capacity_decision(source, target, decision)


def test_unknown_references_and_setting_dependencies_block_approval():
    snapshot = make_snapshot()
    snapshot["blockers"] = [{"table": "dbo.unclassified", "source_user_id": 5473}]
    plan = make_plan(snapshot)
    manifest = approved_manifest(plan)
    with pytest.raises(ReconciliationError, match="blockers"):
        validate_approval_manifest(plan, manifest)
    snapshot = make_snapshot()
    snapshot["setting_dependency_blockers"] = [{"trigger": "custom_trigger"}]
    assert make_plan(snapshot)["blockers"]


def test_json_reference_scan_matches_exact_account_values_not_substrings():
    assert _json_account_ids({"owner_user_id": "5473", "note": "15473", "ids": [9247, 42]}, {5473, 9247}) == {
        5473,
        9247,
    }


def test_account_reconciliation_target_is_exact_and_guarded():
    validate_reconciliation_target("AGB2B_REHEARSAL_COPY", "AGB2B_REHEARSAL_COPY")
    for protected in ("AGB2B", "AGB2B_COPY", "AGB2B_REHEARSAL_OTHER"):
        with pytest.raises(ReconciliationError):
            validate_reconciliation_target(protected, protected)


def test_account_reconciliation_marker_prevents_a_second_apply_and_grants_are_too_early():
    from helper.db.rebuild_database import ACCOUNT_RECONCILIATION, GRANTS, PREPARED

    validate_account_reconciliation_checkpoint({PREPARED})
    with pytest.raises(ReconciliationError, match="marker already exists"):
        validate_account_reconciliation_checkpoint({PREPARED, ACCOUNT_RECONCILIATION})
    with pytest.raises(ReconciliationError, match="before PSY"):
        validate_account_reconciliation_checkpoint({PREPARED, GRANTS[0]})


def test_otp_invalidation_requires_and_uses_an_isolated_rehearsal_cache(monkeypatch):
    import config

    deleted = []
    database_arguments = []

    class FakeCache:
        def delete(self, key):
            deleted.append(key)

    class FakeDatabase:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            database_arguments.append(kwargs)

        def cache(self, name):
            assert name == "AGB2B_REHEARSAL_OTP"
            return FakeCache()

        def close(self):
            pass

    monkeypatch.setattr("walrus.Database", FakeDatabase)
    monkeypatch.setattr(config, "REDIS_CACHE_OTP", "verify_cache_AG")
    monkeypatch.setenv("AG_REHEARSAL_OTP_CACHE", "AGB2B_REHEARSAL_OTP")
    monkeypatch.setenv("AG_REHEARSAL_REDIS_HOST", "isolated-redis")
    monkeypatch.setenv("AG_REHEARSAL_REDIS_PORT", "6380")
    monkeypatch.setenv("AG_REHEARSAL_REDIS_DB", "7")
    _invalidate_phone_recovery_state({"old-phone", "new-phone"})
    assert deleted == ["new-phone", "old-phone"]
    assert database_arguments == [{"host": "isolated-redis", "port": 6380, "db": 7, "password": None}]

    monkeypatch.setenv("AG_REHEARSAL_OTP_CACHE", "verify_cache_AG")
    with pytest.raises(ReconciliationError, match="dedicated"):
        _invalidate_phone_recovery_state({"phone"})
    monkeypatch.setenv("AG_REHEARSAL_OTP_CACHE", "AGB2B_REHEARSAL_OTP")
    monkeypatch.setenv("AG_REHEARSAL_REDIS_HOST", config.REDIS_HOST)
    monkeypatch.setenv("AG_REHEARSAL_REDIS_PORT", str(config.REDIS_PORT))
    monkeypatch.setenv("AG_REHEARSAL_REDIS_DB", str(config.REDIS_DB))
    with pytest.raises(ReconciliationError, match="must differ"):
        _invalidate_phone_recovery_state({"phone"})


def test_apply_cli_ends_read_snapshot_before_starting_approved_transaction(monkeypatch, tmp_path):
    import json
    import sys

    from helper.db import account_reconciliation as reconciliation
    from helper.db.rebuild_database import PREPARED

    class Cursor:
        closed = False

        def execute(self, *_args, **_kwargs):
            return self

        def fetchall(self):
            return [(PREPARED,)]

        def close(self):
            self.closed = True

    class Connection:
        def __init__(self):
            self.rollbacks = 0
            self.closed = False
            self.current_cursor = Cursor()

        def cursor(self):
            return self.current_cursor

        def rollback(self):
            self.rollbacks += 1

        def close(self):
            self.closed = True

    runtime_manifest = tmp_path / "private-approval.json"
    runtime_manifest.write_text(json.dumps({"phone_corrections": {}}), encoding="utf-8")
    conn = Connection()
    monkeypatch.setenv("AG_DB_DATABASE", "AGB2B_REHEARSAL_COPY")
    monkeypatch.setattr(reconciliation, "connect_expected", lambda _server: conn)
    monkeypatch.setattr(reconciliation, "read_snapshot", lambda _cursor: {"snapshot": "only-for-test"})
    monkeypatch.setattr(reconciliation, "build_preview", lambda *_args: {"preview_sha256": "preview-hash"})
    monkeypatch.setattr(reconciliation, "validate_approval_manifest", lambda *_args: None)

    def apply_after_rollback(server, _plan, _manifest):
        assert server == "offline-fake"
        assert conn.rollbacks == 1
        assert conn.current_cursor.closed and conn.closed

    monkeypatch.setattr(reconciliation, "_apply_and_verify", apply_after_rollback)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "account_reconciliation.py",
            "--apply",
            "--target-database",
            "AGB2B_REHEARSAL_COPY",
            "--expected-server",
            "offline-fake",
            "--runtime-manifest",
            str(runtime_manifest),
            "--confirm-account-reconciliation",
        ],
    )

    reconciliation.cli()

    assert conn.rollbacks == 1
    assert conn.closed


def test_driver_managed_transaction_is_single_level_and_diagnostics_require_committable_state():
    class DriverManagedCursor:
        def __init__(self):
            self.transaction_count = 0
            self.statements = []
            self.result = None

        def execute(self, sql, *_params):
            self.statements.append(sql)
            normalized = sql.casefold()
            if normalized.startswith("set transaction"):
                # Simulate pyodbc autocommit=False starting its transaction at first SQL.
                self.transaction_count = self.transaction_count or 1
            elif "@@trancount" in normalized:
                self.result = (self.transaction_count, 1 if self.transaction_count else 0)
            return self

        def fetchone(self):
            return self.result

    cursor = DriverManagedCursor()
    _start_reconciliation_transaction(cursor)
    _require_reconciliation_transaction(cursor)
    assert cursor.transaction_count == 1
    assert not any("begin transaction" in sql.casefold() for sql in cursor.statements)

    cursor.transaction_count = 2  # A manual BEGIN would have produced this nested state.
    with pytest.raises(ReconciliationError, match="@@TRANCOUNT=2"):
        _require_reconciliation_transaction(cursor)


def test_nested_sql_server_commit_reproduction_leaves_outer_transaction_open():
    class SqlServerTransactionModel:
        def __init__(self):
            self.trancount = 0

        def driver_execute(self):
            self.trancount = self.trancount or 1

        def manual_begin(self):
            self.trancount += 1

        def commit(self):
            self.trancount -= 1

    nested = SqlServerTransactionModel()
    nested.driver_execute()
    nested.manual_begin()
    nested.commit()
    assert nested.trancount == 1  # SQL Server nested COMMIT only decrements @@TRANCOUNT.

    driver_owned = SqlServerTransactionModel()
    driver_owned.driver_execute()
    driver_owned.commit()
    assert driver_owned.trancount == 0


def test_apply_and_verify_reports_pass_only_after_fresh_independent_verification(monkeypatch, capsys):
    from helper.db import account_reconciliation as reconciliation

    class FakeConnection:
        def __init__(self, identity):
            self.identity = identity
            self.closed = False
            self.commits = 0
            self.rollbacks = 0
            self.fake_cursor = FakeCursor()

        def cursor(self):
            return self.fake_cursor

        def close(self):
            self.closed = True

        def rollback(self):
            self.rollbacks += 1

        def commit(self):
            self.commits += 1

    class FakeCursor:
        def execute(self, *_args):
            return self

        def fetchall(self):
            from helper.db.account_reconciliation import MARKER

            return [(MARKER,)]

        def close(self):
            pass

    apply_conn = FakeConnection("apply")
    verify_conn = FakeConnection("independent-verify")
    supplied = iter((apply_conn, verify_conn))
    monkeypatch.setattr(reconciliation, "connect_expected", lambda _server: next(supplied))

    def apply(connection, plan, _manifest):
        assert plan["preview_sha256"] == "a6a762aa73fc00b3b4b26514ba0077a7b8bc09e8510a7441ea41d61475273d14"
        connection.commit()

    monkeypatch.setattr(reconciliation, "apply_sql_reconciliation", apply)

    def verify_sql(cursor, **kwargs):
        assert cursor is verify_conn.fake_cursor
        assert kwargs == {"verify_capacity": True, "verify_settings": True}

    monkeypatch.setattr(reconciliation, "verify_sql_reconciliation", verify_sql)
    reconciliation._apply_and_verify(
        "physical-server",
        {"preview_sha256": "a6a762aa73fc00b3b4b26514ba0077a7b8bc09e8510a7441ea41d61475273d14"},
        {},
    )
    assert apply_conn.closed and apply_conn.commits == 1
    assert verify_conn.closed and verify_conn.rollbacks == 1
    assert "ACCOUNT_RECONCILIATION_APPLY_PASS" in capsys.readouterr().out


def test_uncertain_commit_is_confirmed_only_by_durable_fresh_verification(monkeypatch, capsys):
    from helper.db import account_reconciliation as reconciliation

    class FakeConnection:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    apply_conn = FakeConnection()
    monkeypatch.setattr(reconciliation, "connect_expected", lambda _server: apply_conn)
    monkeypatch.setattr(
        reconciliation,
        "apply_sql_reconciliation",
        lambda *_args: (_ for _ in ()).throw(ReconciliationCommitUncertain("commit response lost")),
    )
    monkeypatch.setattr(reconciliation, "_inspect_durable_outcome", lambda *_args: "committed")
    monkeypatch.setattr(reconciliation, "_verify_on_fresh_connection", lambda _server: None)
    reconciliation._apply_and_verify("physical-server", {}, {})
    assert apply_conn.closed
    assert "ACCOUNT_RECONCILIATION_APPLY_PASS" in capsys.readouterr().out


def test_uncertain_commit_can_be_classified_as_rollback_only_after_full_preview_matches(monkeypatch, capsys):
    from helper.db import account_reconciliation as reconciliation

    class FakeConnection:
        def close(self):
            pass

    monkeypatch.setattr(reconciliation, "connect_expected", lambda _server: FakeConnection())
    monkeypatch.setattr(
        reconciliation,
        "apply_sql_reconciliation",
        lambda *_args: (_ for _ in ()).throw(ReconciliationCommitUncertain("commit response lost")),
    )
    monkeypatch.setattr(reconciliation, "_inspect_durable_outcome", lambda *_args: "rolled_back")
    with pytest.raises(ReconciliationRolledBack, match="original state"):
        reconciliation._apply_and_verify("physical-server", {}, {})
    output = capsys.readouterr().out
    assert "ACCOUNT_RECONCILIATION_ROLLBACK_CONFIRMED" in output
    assert "ACCOUNT_RECONCILIATION_APPLY_PASS" not in output


def test_apply_and_verify_does_not_report_pass_when_independent_verification_fails(monkeypatch, capsys):
    from helper.db import account_reconciliation as reconciliation

    class FakeConnection:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    apply_conn = FakeConnection()
    verify_conn = FakeConnection()
    supplied = iter((apply_conn, verify_conn))
    monkeypatch.setattr(reconciliation, "connect_expected", lambda _server: next(supplied))
    monkeypatch.setattr(reconciliation, "apply_sql_reconciliation", lambda *_args: None)

    def failed_verify(_server):
        raise ReconciliationError("marker absent on fresh connection")

    monkeypatch.setattr(reconciliation, "_verify_on_fresh_connection", failed_verify)
    with pytest.raises(ReconciliationError, match="marker absent"):
        reconciliation._apply_and_verify("physical-server", {}, {})
    output = capsys.readouterr().out
    assert "ACCOUNT_RECONCILIATION_COMMIT_CONFIRMED_VERIFY_FAILED" in output
    assert "ACCOUNT_RECONCILIATION_APPLY_PASS" not in output
    assert apply_conn.closed


def test_apply_and_verify_distinguishes_confirmed_rollback_and_uncertain_commit(monkeypatch, capsys):
    from helper.db import account_reconciliation as reconciliation

    class FakeConnection:
        def close(self):
            pass

    monkeypatch.setattr(reconciliation, "connect_expected", lambda _server: FakeConnection())
    monkeypatch.setattr(
        reconciliation,
        "apply_sql_reconciliation",
        lambda *_args: (_ for _ in ()).throw(ReconciliationRolledBack("rollback confirmed")),
    )
    with pytest.raises(ReconciliationRolledBack):
        reconciliation._apply_and_verify("server", {}, {})
    assert "ACCOUNT_RECONCILIATION_ROLLBACK_CONFIRMED" in capsys.readouterr().out

    monkeypatch.setattr(
        reconciliation,
        "apply_sql_reconciliation",
        lambda *_args: (_ for _ in ()).throw(ReconciliationCommitUncertain("commit response lost")),
    )
    monkeypatch.setattr(reconciliation, "_inspect_durable_outcome", lambda *_args: "uncertain")
    with pytest.raises(ReconciliationCommitUncertain):
        reconciliation._apply_and_verify("server", {}, {})
    output = capsys.readouterr().out
    assert "ACCOUNT_RECONCILIATION_OUTCOME_UNCERTAIN" in output
    assert "ACCOUNT_RECONCILIATION_APPLY_PASS" not in output


def test_cross_organization_profile_context_blocks_ownership_changes():
    snapshot = make_snapshot()
    source = next(row for row in snapshot["profiles"]["ins"] if row["user_id"] == 5473)
    target = next(row for row in snapshot["profiles"]["ins"] if row["user_id"] == 5472)
    source["organization_id"] = 200
    target["organization_id"] = 100
    plan = make_plan(snapshot)
    assert plan["cross_organization_blockers"]
    with pytest.raises(ReconciliationError, match="blockers"):
        validate_approval_manifest(plan, approved_manifest(plan))


def test_reviewed_sch_old_identity_is_previewed_and_preserved_while_unknown_operational_ref_blocks():
    class ScannerCursor:
        def __init__(self, historical_has_foreign_key=False):
            self.result = []
            self.historical_has_foreign_key = historical_has_foreign_key

        def execute(self, sql, *params):
            normalized = " ".join(sql.casefold().split())
            if "from sys.tables t join sys.schemas" in normalized:
                self.result = [
                    ("dbo", "sch_old", "sch_id", int(self.historical_has_foreign_key)),
                    ("dbo", "sch_archive", "sch_id", 0),
                ]
            elif normalized.startswith("select [sch_id],count_big(*)"):
                table = "sch_old" if "[sch_old]" in normalized else "sch_archive"
                self.result = [(params[0], 2 if table == "sch_old" else 1)]
            else:
                raise AssertionError(f"Unexpected scanner SQL: {sql}")
            return self

        def fetchall(self):
            return self.result

    profiles = {"sch": [{"user_id": 11589, "sch_id": 215589}]}
    references = _scan_profile_identity_references(ScannerCursor(), profiles)
    historical = next(ref for ref in references if ref["table"] == "dbo.sch_old")
    unknown = next(ref for ref in references if ref["table"] == "dbo.sch_archive")
    assert historical["supported"] is True
    assert historical["preserve_historical"] is True
    assert historical["count"] == 2
    assert unknown["supported"] is False
    assert unknown["preserve_historical"] is False
    fk_reference = _scan_profile_identity_references(ScannerCursor(historical_has_foreign_key=True), profiles)[0]
    assert fk_reference["supported"] is False
    assert fk_reference["preserve_historical"] is False

    snapshot = make_snapshot()
    snapshot["profile_id_references"] = [historical]
    preview = make_plan(snapshot)
    assert not preview["blockers"]

    class ApplyCursor:
        def execute(self, sql, *params):
            raise AssertionError(f"Historical identity must never be updated: {sql} {params}")

    _apply_profile_identity_references(ApplyCursor(), [historical], "sch", 215589, 999999)

    snapshot["profile_id_references"] = [unknown]
    blocked_preview = make_plan(snapshot)
    assert blocked_preview["blockers"]
    with pytest.raises(ReconciliationError, match="Unsupported profile reference"):
        _apply_profile_identity_references(ApplyCursor(), [unknown], "sch", 215589, 999999)


def test_failed_execution_rolls_back_synthetic_state_and_approval_is_preview_bound():
    plan = make_plan()
    manifest = approved_manifest(plan)
    state = {
        "users": make_snapshot()["users"][:-1],
        "ownership": [],
        "capacity": [],
        "capacity_parents": make_snapshot()["capacity_parents"],
        "capacity_packages": make_snapshot()["capacity_rows"],
        "capacity_history": [],
        "settings": [],
    }
    before = copy.deepcopy(state)
    with pytest.raises(ReconciliationError, match="Final user count"):
        apply_state_transactionally(state, plan, manifest)
    assert state == before
    manifest["preview_sha256"] = "0" * 64
    with pytest.raises(ReconciliationError, match="exact current preview"):
        apply_state_transactionally({"users": make_snapshot()["users"]}, plan, manifest)


def test_private_policy_reviewed_with_fourteen_packages_accepts_a_later_zero_package(monkeypatch):
    """The owner's policy file predates PSY_PARENTS; its zero rows must not force a new review."""
    import helper.db.account_reconciliation as account

    reviewed = build_preview(make_snapshot(), {11984: "09123456001", 12554: "09123456002"})
    policy = private_policy_for(reviewed)
    monkeypatch.setattr(account, "TARGET", "AGB2B_COPY")

    def bind(snapshot):
        plan = build_preview(snapshot, policy["phone_corrections"])
        return plan, build_snapshot_bound_manifest(plan, policy)

    accounts = (11589, 6740, 6739)
    plan, bound = bind(add_later_package_rows(make_snapshot(), accounts))
    validate_approval_manifest(plan, bound)
    assert bound["capacity_decisions"]["6740->6739:PSY_PARENTS"]["resulting_allowed"] == 0
    assert "capacity_package:80001" in bound["retirement_capacity_decisions"]

    for user_id in (6740, 6739):
        changed = add_later_package_rows(make_snapshot(), accounts)
        next(
            row
            for row in changed["capacity_rows"]
            if row["user_id"] == user_id and row["package_name"] == "PSY_PARENTS"
        ).update(allowed=1, total_allowed=1)
        with pytest.raises(ReconciliationError, match="inventory changed"):
            bind(changed)

    extra_reference = add_later_package_rows(make_snapshot(), accounts)
    next(
        r for r in extra_reference["references"] if r["table"] == "dbo.capacity_package" and r["source_user_id"] == 6740
    )["count"] += 1
    with pytest.raises(ReconciliationError, match="references changed"):
        bind(extra_reference)


def test_final_copy_school_needs_a_zero_row_for_every_registered_package(monkeypatch):
    import helper.db.account_reconciliation as account

    monkeypatch.setattr(account, "TARGET", "AGB2B_COPY")
    with pytest.raises(ReconciliationError, match="17 package inventory"):
        make_plan(make_snapshot())
    with pytest.raises(ReconciliationError, match="17 package inventory"):
        make_plan(add_later_package_rows(make_snapshot(), allowed=1, total_allowed=1))
    assert len(make_plan(add_later_package_rows(make_snapshot()))["retirement_capacity_inventory"]["packages"]) == 17
