from __future__ import annotations

import copy

import pytest

from helper.db.account_reconciliation import (
    ACCOUNT_MERGES,
    EXPECTED_LEGACY_PHONE_GROUPS,
    EXPECTED_OWNERSHIP_TRANSFERS,
    EXPECTED_USERS_AFTER,
    PHONE_CORRECTION_IDS,
    UNRESOLVED_GROUPS,
    ReconciliationError,
    approval_template,
    apply_state_transactionally,
    build_preview,
    _json_account_ids,
    validate_approval_manifest,
    validate_capacity_decision,
    validate_account_reconciliation_checkpoint,
    validate_phone_corrections,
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
        role = "con" if user_id in PHONE_CORRECTION_IDS else "ins"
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
        profiles["ins"].append({"user_id": user_id, "ins_id": user_id + 100000, "name": f"ins-{user_id}"})
    for user_id in PHONE_CORRECTION_IDS:
        profiles["con"].append({"user_id": user_id, "con_id": user_id + 200000, "name": f"con-{user_id}"})
    references = [
        {"source_user_id": loser, "table": table, "column": column, "count": amount, "supported": True}
        for (loser, table, column), amount in EXPECTED_OWNERSHIP_TRANSFERS.items()
    ]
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
        "capacity_rows": [],
        "capacity_audit_rows": [{"id": 1, "user_id": 11589, "actor_user_id": 13, "change": 1}],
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


def test_preview_and_approval_enforce_exact_inventory_and_expected_ownership():
    plan = make_plan()
    manifest = approved_manifest(plan)
    validate_approval_manifest(plan, manifest)
    assert plan["expected_user_count_after"] == EXPECTED_USERS_AFTER == 18836
    assert plan["account_merges"] == [
        {"loser_user_id": loser, "keeper_user_id": ACCOUNT_MERGES[loser], "action": "merge_then_remove"}
        for loser in sorted(ACCOUNT_MERGES)
    ]
    assert plan["ownership_transfer_counts"]["11695.stu.owner_user_id"] == 3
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
    plan = make_plan()
    manifest = approved_manifest(plan)
    state = {
        "users": make_snapshot()["users"],
        "ownership": [{"owner_user_id": 11695, "student_id": 10}, {"owner_user_id": 6740, "student_id": 11}],
        "capacity": [{"user_id": 11589, "used": 2, "allowed": 5}],
        "capacity_history": [{"id": 1, "user_id": 11589, "actor_user_id": 13, "change": 1}],
        "settings": [{"setting_id": 11590, "user_id": 11589, "description": "reviewed"}],
    }
    result = apply_state_transactionally(state, plan, manifest)
    users = {row["user_id"]: row for row in result["users"]}
    assert len(users) == 18836
    assert 6740 not in users and 11695 not in users and 5473 not in users
    assert users[11984]["phone"] == "09123456001"
    assert {row["owner_user_id"] for row in result["ownership"]} == {6739, 9247}
    assert result["capacity"] == [{"user_id": 11561, "used": 2, "allowed": 5}]
    assert result["capacity_history"] == state["capacity_history"]
    assert result["setting_archive"] == [{"setting_id": 11590, "user_id": 11589, "description": "reviewed"}]
    assert state["users"][11588]["user_id"] == 11589  # input was not mutated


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


def test_capacity_collision_preserves_usage_and_requires_explicit_entitlement_decision():
    source = {"capacity_package_id": 12, "allowed": 2, "used": 3}
    target = {"capacity_package_id": 10, "allowed": 4, "used": 5}
    decision = {
        "source_capacity_package_id": 12,
        "target_capacity_package_id": 10,
        "preserve_source_entitlement": False,
        "resulting_allowed": 8,
    }
    assert validate_capacity_decision(source, target, decision) == {"allowed": 8, "used": 8, "total_allowed": 16}
    decision["preserve_source_entitlement"] = True
    with pytest.raises(ReconciliationError, match="allowance"):
        validate_capacity_decision(source, target, {**decision, "resulting_allowed": 5})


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


def test_failed_execution_rolls_back_synthetic_state_and_approval_is_preview_bound():
    plan = make_plan()
    manifest = approved_manifest(plan)
    state = {
        "users": make_snapshot()["users"][:-1],
        "ownership": [],
        "capacity": [],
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
