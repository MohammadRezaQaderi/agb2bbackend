"""Read-only preflight for the narrowly reviewed legacy capacity duplicate map."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ParentRow:
    capacity_id: int
    user_id: int


@dataclass(frozen=True)
class PackageRow:
    capacity_package_id: int
    capacity_id: int
    user_id: int
    package_name: str
    allowed: int | None
    used: int | None
    created_time: Any
    edited_time: Any
    total_allowed: int | None = None


PARENT_REPAIR_MAP = (
    (1684, 1117, 1116),
    (3896, 1282, 1281),
    (3896, 1283, 1281),
    (3896, 1284, 1281),
)

PACKAGE_REPAIR_MAP = (
    (1684, 239, 237, 1117, 1116, "AG"),
    (1684, 240, 238, 1117, 1116, "SCL"),
    (3896, 569, 567, 1282, 1281, "AG"),
    (3896, 570, 568, 1282, 1281, "SCL"),
    (3896, 571, 567, 1283, 1281, "AG"),
    (3896, 572, 568, 1283, 1281, "SCL"),
    (3896, 573, 567, 1284, 1281, "AG"),
    (3896, 574, 568, 1284, 1281, "SCL"),
)


class CapacityRepairPreflightError(RuntimeError):
    """The current legacy data differs from the reviewed repair evidence."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise CapacityRepairPreflightError(message)


def expected_duplicate_groups() -> tuple[set[tuple], set[tuple]]:
    parent_counts: dict[int, int] = {}
    for user_id, _, _ in PARENT_REPAIR_MAP:
        parent_counts[user_id] = parent_counts.get(user_id, 0) + 1
    package_counts: dict[tuple[int, str], int] = {}
    for user_id, _, _, _, _, package_name in PACKAGE_REPAIR_MAP:
        key = (user_id, package_name)
        package_counts[key] = package_counts.get(key, 0) + 1
    return (
        {(user_id, old_count + 1) for user_id, old_count in parent_counts.items()},
        {(user_id, package_name, old_count + 1) for (user_id, package_name), old_count in package_counts.items()},
    )


def validate_reviewed_snapshot(
    *,
    columns: dict[str, set[str]],
    parent_rows: list[ParentRow],
    package_rows: list[PackageRow],
    roles: dict[int, str],
    duplicate_groups: tuple[set[tuple], set[tuple]],
    relevant_logs: list[Any],
) -> dict[str, Any]:
    """Validate both pre- and post-Architecture snapshots without writing.

    ``total_allowed`` is optional in the original schema. When absent, the
    expected post-Architecture value is derived from allowed + used, matching
    Architecture Migration's backfill rule. Legacy owner role ``wCon`` is
    accepted here; the strict repair SQL later requires normalized ``ocon``.
    """
    expected_parents, expected_packages = expected_duplicate_groups()
    _require(
        duplicate_groups == (expected_parents, expected_packages),
        "Unreviewed capacity duplicate groups; stop for a new repair plan.",
    )
    required = {
        "capacity": {"capacity_id", "user_id"},
        "capacity_package": {
            "capacity_package_id",
            "capacity_id",
            "user_id",
            "package_name",
            "allowed",
            "used",
            "created_time",
            "edited_time",
        },
        "users": {"user_id", "role"},
        "capacity_logs": {"capacity_id", "capacity_package_id", "user_id", "package_name"},
    }
    for table, wanted in required.items():
        _require(table in columns, f"Required table dbo.{table} is unavailable for duplicate preflight.")
        _require(wanted <= columns[table], f"dbo.{table} lacks columns needed to audit the reviewed mapping.")

    _require(
        not relevant_logs, "Historical capacity log references the reviewed duplicate rows; inspect before repair."
    )

    expected_parent_ids = {row_id for _, old_id, keep_id in PARENT_REPAIR_MAP for row_id in (old_id, keep_id)}
    parent_by_id = {row.capacity_id: row for row in parent_rows}
    _require(len(parent_by_id) == len(parent_rows), "Duplicate capacity identity returned by preflight.")
    _require(set(parent_by_id) == expected_parent_ids, "Capacity parent rows differ from the reviewed identity map.")
    expected_owner = {old_id: user_id for user_id, old_id, _ in PARENT_REPAIR_MAP}
    expected_owner.update({keep_id: user_id for user_id, _, keep_id in PARENT_REPAIR_MAP})
    _require(
        all(parent_by_id[row_id].user_id == user_id for row_id, user_id in expected_owner.items()),
        "Capacity parent ownership differs from the reviewed identity map.",
    )

    expected_roles = {1684, 3896}
    _require(set(roles) == expected_roles, "Reviewed owner accounts are missing or additional role rows were returned.")
    _require(
        all(str(roles[user_id]).casefold() in {"ocon", "wcon"} for user_id in expected_roles),
        "Reviewed owner role is neither legacy wCon nor normalized ocon.",
    )

    expected_package_ids = {
        row_id for _, old_id, keep_id, _, _, _ in PACKAGE_REPAIR_MAP for row_id in (old_id, keep_id)
    }
    package_by_id = {row.capacity_package_id: row for row in package_rows}
    _require(len(package_by_id) == len(package_rows), "Duplicate capacity package identity returned by preflight.")
    _require(set(package_by_id) == expected_package_ids, "Capacity package rows differ from the reviewed identity map.")

    for user_id, old_id, keep_id, old_parent, keep_parent, package_name in PACKAGE_REPAIR_MAP:
        old = package_by_id[old_id]
        keep = package_by_id[keep_id]
        for row, row_id, parent_id in ((old, old_id, old_parent), (keep, keep_id, keep_parent)):
            expected_allowed = 1 if package_name == "SCL" else 0
            _require(
                (row.capacity_package_id, row.capacity_id, row.user_id, row.package_name)
                == (row_id, parent_id, user_id, package_name),
                f"Capacity package {row_id} differs from the reviewed identity map.",
            )
            _require(
                row.allowed == expected_allowed and row.used == 0,
                f"Capacity package {row_id} has an unexpected entitlement balance.",
            )
            if "total_allowed" in columns["capacity_package"]:
                _require(
                    row.total_allowed == row.allowed,
                    f"Capacity package {row_id} total_allowed differs from its reviewed balance.",
                )
            _require(
                row.created_time is not None and row.created_time == keep.created_time,
                f"Capacity package {row_id} creation history differs from its keeper.",
            )
            _require(
                row.edited_time is not None and row.edited_time == keep.edited_time,
                f"Capacity package {row_id} edit history differs from its keeper.",
            )

    preserved_scl = {}
    for user_id in expected_roles:
        scl_ids = {
            row_id
            for package_user, old_id, keep_id, _, _, package_name in PACKAGE_REPAIR_MAP
            if package_user == user_id and package_name == "SCL"
            for row_id in (old_id, keep_id)
        }
        preserved_scl[user_id] = sum(package_by_id[row_id].allowed or 0 for row_id in scl_ids)
    _require(
        preserved_scl == {1684: 2, 3896: 4}, "SCL preserve_sum result differs from the approved duplicate mapping."
    )
    return {
        "roles": dict(roles),
        "scl_preserve_sum": preserved_scl,
        "total_allowed_present": "total_allowed" in columns["capacity_package"],
    }


def _row_dicts(cursor: Any) -> list[dict[str, Any]]:
    names = [column[0].casefold() for column in cursor.description]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def _columns(cursor: Any, table_name: str) -> set[str]:
    cursor.execute(
        "SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_SCHEMA='dbo' AND TABLE_NAME=?",
        table_name,
    )
    return {str(row[0]).casefold() for row in cursor.fetchall()}


def inspect_legacy_capacity_preflight(cursor: Any, duplicate_groups: tuple[set[tuple], set[tuple]]) -> dict[str, Any]:
    """Read legacy/converted schema and rows using only metadata and SELECTs."""
    tables = ("capacity", "capacity_package", "users", "capacity_logs")
    columns = {table: _columns(cursor, table) for table in tables}
    required_package = {
        "capacity_package_id",
        "capacity_id",
        "user_id",
        "package_name",
        "allowed",
        "used",
        "created_time",
        "edited_time",
    }
    for table, required in (
        ("capacity", {"capacity_id", "user_id"}),
        ("capacity_package", required_package),
        ("users", {"user_id", "role"}),
        ("capacity_logs", {"capacity_id", "capacity_package_id", "user_id", "package_name"}),
    ):
        _require(
            bool(columns[table]) and required <= columns[table],
            f"dbo.{table} lacks columns needed to audit the reviewed mapping.",
        )

    user_ids = (1684, 3896)
    parent_ids = tuple(sorted({value for _, old, keep in PARENT_REPAIR_MAP for value in (old, keep)}))
    duplicate_parent_ids = tuple(sorted({old for _, old, _ in PARENT_REPAIR_MAP}))
    package_ids = tuple(sorted({value for _, old, keep, _, _, _ in PACKAGE_REPAIR_MAP for value in (old, keep)}))
    placeholders = ",".join("?" for _ in parent_ids)
    cursor.execute(
        f"SELECT [capacity_id], [user_id] FROM [dbo].[capacity] WHERE [capacity_id] IN ({placeholders})", *parent_ids
    )
    parents = [ParentRow(int(row[0]), int(row[1])) for row in cursor.fetchall()]

    selected_package_columns = [
        "capacity_package_id",
        "capacity_id",
        "user_id",
        "package_name",
        "allowed",
        "used",
        "created_time",
        "edited_time",
    ]
    if "total_allowed" in columns["capacity_package"]:
        selected_package_columns.append("total_allowed")
    select_columns = ", ".join(f"[{name}]" for name in selected_package_columns)
    parent_placeholders = ",".join("?" for _ in duplicate_parent_ids)
    package_placeholders = ",".join("?" for _ in package_ids)
    cursor.execute(
        f"SELECT {select_columns} FROM [dbo].[capacity_package] "
        f"WHERE [capacity_id] IN ({parent_placeholders}) OR [capacity_package_id] IN ({package_placeholders})",
        *duplicate_parent_ids,
        *package_ids,
    )
    package_dicts = _row_dicts(cursor)
    packages = [PackageRow(**{key: row.get(key) for key in PackageRow.__dataclass_fields__}) for row in package_dicts]

    user_placeholders = ",".join("?" for _ in user_ids)
    cursor.execute(f"SELECT [user_id], [role] FROM [dbo].[users] WHERE [user_id] IN ({user_placeholders})", *user_ids)
    roles = {int(row[0]): str(row[1]) for row in cursor.fetchall()}

    log_parent_placeholders = ",".join("?" for _ in parent_ids)
    log_package_placeholders = ",".join("?" for _ in package_ids)
    cursor.execute(
        "SELECT [capacity_id], [capacity_package_id], [user_id], [package_name] "
        f"FROM [dbo].[capacity_logs] WHERE [capacity_id] IN ({log_parent_placeholders}) "
        f"OR [capacity_package_id] IN ({log_package_placeholders}) "
        "OR ([user_id] IN (?,?) AND [package_name] IN ('AG','SCL'))",
        *parent_ids,
        *package_ids,
        *user_ids,
    )
    relevant_logs = cursor.fetchall()
    return validate_reviewed_snapshot(
        columns=columns,
        parent_rows=parents,
        package_rows=packages,
        roles=roles,
        duplicate_groups=duplicate_groups,
        relevant_logs=list(relevant_logs),
    )
