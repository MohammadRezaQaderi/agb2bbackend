"""Read-only preflight and approval-contract tooling for a future AGB2B_COPY run.

This module intentionally has no apply, repair, DDL, Redis, or subprocess mode.
The current AGB2B_REHEARSAL_COPY workflow remains independently guarded.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

TARGET_DATABASE = "AGB2B_COPY"
PRODUCTION_DATABASE = "AGB2B"
REHEARSAL_DATABASE = "AGB2B_REHEARSAL_COPY"
PROFILE_TABLES = ("ins", "sch", "ocon", "con", "stu")
PROFILE_ID_COLUMNS = {"ins": "ins_id", "sch": "sch_id", "ocon": "ocon_id", "con": "con_id", "stu": "stu_id"}
PAYMENT_TABLES = (
    "purchase_order",
    "purchase_order_item",
    "payment_attempt",
    "payment_verification",
    "capacity_allocation",
)
SCHEMA_VERSION = 1


class FinalCopyPreflightError(RuntimeError):
    """The read-only preflight could not establish a safe, complete inventory."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise FinalCopyPreflightError(message)


def validate_final_copy_target(target: str, configured_database: str | None) -> None:
    require(target.casefold() != PRODUCTION_DATABASE.casefold(), "Production AGB2B is never a migration target.")
    require(target == TARGET_DATABASE, "The final-copy preflight only accepts the explicit AGB2B_COPY target.")
    require(
        configured_database == TARGET_DATABASE,
        "AG_DB_DATABASE must exactly match AGB2B_COPY for final-copy preflight.",
    )
    require(target != REHEARSAL_DATABASE, "The completed rehearsal database is not a final-copy target.")


def validate_connected_identity(
    actual_server: str | None, actual_database: str | None, expected_server: str, target: str
) -> None:
    require(
        bool(actual_server) and actual_server.casefold() == expected_server.casefold(),
        "Connected SQL Server identity differs from --expected-server.",
    )
    require(
        bool(actual_database) and actual_database.casefold() == target.casefold(),
        "Connected database identity differs from the explicit final-copy target.",
    )
    require(
        str(actual_database).casefold() != PRODUCTION_DATABASE.casefold(),
        "Refusing production AGB2B as a write target.",
    )
    require(
        str(actual_database).casefold() != REHEARSAL_DATABASE.casefold(),
        "Refusing the completed rehearsal database as a final-copy target.",
    )


def quote_identifier(value: str) -> str:
    return "[" + value.replace("]", "]]") + "]"


def _json_value(value: Any) -> Any:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    if isinstance(value, bytearray):
        return bytes(value).hex()
    return value


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=_json_value).encode(
        "utf-8"
    )


def sha256(value: Any) -> str:
    return hashlib.sha256(canonical_bytes(value)).hexdigest()


def private_fingerprint(key: bytes, value: Any) -> str:
    require(len(key) >= 32, "AG_FINAL_COPY_FINGERPRINT_KEY must contain at least 32 bytes.")
    return hmac.new(key, canonical_bytes(value), hashlib.sha256).hexdigest()


def duplicate_phone_groups(user_rows: list[tuple[Any, ...]], key: bytes) -> list[dict[str, Any]]:
    by_phone: dict[str, list[int]] = defaultdict(list)
    for user_id, _role, phone, *_rest in user_rows:
        if phone is not None:
            by_phone[str(phone)].append(int(user_id))
    groups = []
    for phone, user_ids in by_phone.items():
        if len(user_ids) > 1:
            groups.append(
                {
                    "user_ids": sorted(user_ids),
                    "account_count": len(user_ids),
                    "phone_hmac_sha256": private_fingerprint(key, phone),
                }
            )
    return sorted(groups, key=lambda group: group["user_ids"])


def duplicate_phone_groups_from_sql(cur, key: bytes) -> list[dict[str, Any]]:
    """Use SQL Server collation semantics so inventory matches unique-index behavior."""
    groups = cur.execute(
        "SELECT phone,COUNT_BIG(*) FROM dbo.users WHERE phone IS NOT NULL "
        "GROUP BY phone HAVING COUNT_BIG(*)>1 ORDER BY phone"
    ).fetchall()
    result = []
    for phone, count in groups:
        rows = cur.execute("SELECT user_id FROM dbo.users WHERE phone=? ORDER BY user_id", phone).fetchall()
        user_ids = sorted(int(row[0]) for row in rows)
        require(
            len(user_ids) == int(count), "SQL-collated duplicate phone group changed during the snapshot inventory."
        )
        result.append(
            {
                "user_ids": user_ids,
                "account_count": len(user_ids),
                "phone_hmac_sha256": private_fingerprint(key, phone),
            }
        )
    return sorted(result, key=lambda group: group["user_ids"])


def signup_capacity_packages(role: str, all_packages: tuple[str, ...]) -> tuple[str, ...]:
    """The accepted signup rule: purchaser roles start with all 16 packages."""
    if role.casefold() not in {"ins", "sch", "ocon"}:
        return ()
    return tuple(sorted(set(all_packages)))


def existing_account_migration_packages(role: str, psy_packages: tuple[str, ...]) -> tuple[str, ...]:
    """Existing eligible purchaser accounts receive only the 14 new PSY packages."""
    if role.casefold() not in {"ins", "sch", "ocon"}:
        return ()
    return tuple(sorted(set(psy_packages)))


def inventory_digest(inventory: dict[str, Any]) -> str:
    payload = {key: value for key, value in inventory.items() if key != "preview_sha256"}
    return sha256(payload)


def _decision_id(kind: str, payload: Any) -> str:
    return f"{kind}:{sha256(payload)}"


def required_approval_findings(inventory: dict[str, Any]) -> dict[str, list[str]]:
    """Return deterministic IDs for anomalous groups requiring an explicit choice."""
    capacity = inventory.get("capacity", {})
    settings = inventory.get("settings", {})
    users = inventory.get("users", {})
    return {
        "phone_decisions": sorted(
            _decision_id("phone-group", group["user_ids"]) for group in users.get("phone_duplicate_groups", [])
        ),
        "capacity_decisions": sorted(
            [_decision_id("capacity-parent-duplicate", group) for group in capacity.get("duplicate_parents", [])]
            + [_decision_id("capacity-package-duplicate", group) for group in capacity.get("duplicate_packages", [])]
            + (["capacity-invalid-counters"] if capacity.get("invalid_counters", 0) else [])
        ),
        "setting_decisions": sorted(
            _decision_id("setting-duplicate", group) for group in settings.get("duplicate_groups", [])
        ),
    }


def approval_manifest_template(inventory: dict[str, Any]) -> dict[str, Any]:
    """Create a blank, preview-bound template; no decision is pre-approved."""
    return {
        "format_version": SCHEMA_VERSION,
        "target_database": TARGET_DATABASE,
        "preview_sha256": inventory_digest(inventory),
        "approval_status": "NOT_APPROVED",
        "approved_by": "",
        "approved_at_utc": "",
        "reviewed_findings": {},
        "required_findings": required_approval_findings(inventory),
        "account_decisions": [],
        "phone_decisions": [],
        "profile_ownership_decisions": [],
        "capacity_decisions": [],
        "setting_decisions": [],
        "migration_marker_decisions": [],
        "quiz_inventory_decision": None,
        "product_payment_schema_decision": None,
    }


def validate_approval_manifest(manifest: dict[str, Any], inventory: dict[str, Any]) -> None:
    expected = approval_manifest_template(inventory)
    require(manifest.get("format_version") == SCHEMA_VERSION, "Unsupported final-copy approval format.")
    require(manifest.get("target_database") == TARGET_DATABASE, "Approval manifest target differs from AGB2B_COPY.")
    require(
        manifest.get("preview_sha256") == expected["preview_sha256"],
        "Approval manifest is not bound to this exact inventory.",
    )
    require(
        manifest.get("approval_status") == "APPROVED", "Final-copy approval manifest has not been explicitly approved."
    )
    require(
        isinstance(manifest.get("approved_by"), str)
        and bool(manifest["approved_by"].strip())
        and isinstance(manifest.get("approved_at_utc"), str)
        and manifest["approved_at_utc"].endswith("Z"),
        "Approval requires a named operator and UTC approval timestamp.",
    )
    try:
        approved_at = datetime.fromisoformat(manifest["approved_at_utc"].replace("Z", "+00:00"))
    except ValueError as exc:
        raise FinalCopyPreflightError("Approval timestamp must be ISO-8601 UTC.") from exc
    require(
        approved_at.utcoffset() is not None and approved_at.utcoffset().total_seconds() == 0,
        "Approval timestamp must be UTC.",
    )
    require(set(manifest) == set(expected), "Approval manifest fields differ from the reviewed format.")
    reviewed = manifest["reviewed_findings"]
    require(isinstance(reviewed, dict), "reviewed_findings must map inventory sections to their exact digests.")
    required_sections = {
        key: sha256(value)
        for key, value in inventory.items()
        if key in {"users", "profiles", "references", "capacity", "settings", "migration_markers", "quiz", "schemas"}
    }
    require(
        reviewed == required_sections,
        "Every final-copy inventory section must be reviewed against its exact preview digest.",
    )
    require(
        manifest.get("required_findings") == required_approval_findings(inventory),
        "Approval required-finding inventory differs from the exact preview.",
    )
    for field in (
        "account_decisions",
        "phone_decisions",
        "profile_ownership_decisions",
        "capacity_decisions",
        "setting_decisions",
        "migration_marker_decisions",
    ):
        decisions = manifest[field]
        require(isinstance(decisions, list), f"{field} must be a list of explicit operator decisions.")
        seen = set()
        for decision in decisions:
            require(
                isinstance(decision, dict)
                and set(decision) == {"finding_id", "decision", "operator", "evidence"}
                and all(isinstance(decision[key], str) and decision[key].strip() for key in decision),
                f"{field} contains a missing or malformed explicit decision.",
            )
            require(
                decision["decision"].casefold() not in {"auto", "automatic", "reuse_rehearsal"},
                f"{field} cannot automatically apply a rehearsal decision.",
            )
            require(decision["operator"] == manifest["approved_by"], f"{field} operator differs from approver.")
            require(decision["finding_id"] not in seen, f"{field} contains duplicate finding decisions.")
            seen.add(decision["finding_id"])
        if field in {"phone_decisions", "capacity_decisions", "setting_decisions"}:
            require(
                seen == set(manifest["required_findings"][field]),
                f"{field} must decide every and only anomalous finding in the preview.",
            )
    for field in ("quiz_inventory_decision", "product_payment_schema_decision"):
        decision = manifest[field]
        require(
            isinstance(decision, dict)
            and set(decision) == {"decision", "operator", "evidence"}
            and all(isinstance(value, str) and value.strip() for value in decision.values()),
            f"{field} requires an explicit operator decision and evidence.",
        )
        require(decision["operator"] == manifest["approved_by"], f"{field} operator differs from approver.")


def read_snapshot_only_connection(server: str):
    require(os.environ.get("AG_DB_SERVER") == server, "AG_DB_SERVER must be explicitly set to --expected-server.")
    require(bool(os.environ.get("AG_DB_UID")), "Set AG_DB_UID to the dedicated read-only SQL principal.")
    require(bool(os.environ.get("AG_DB_PWD")), "Set AG_DB_PWD through the protected operator secret store.")
    import pyodbc

    import config

    validate_final_copy_target(TARGET_DATABASE, os.environ.get("AG_DB_DATABASE"))
    require(not config.MELLAT_ENABLED, "Disable Mellat for final-copy preflight.")
    conn = pyodbc.connect(config.DB_CONN_STRING, autocommit=True)
    try:
        cursor = conn.cursor()
        identity = cursor.execute(
            """SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')),DB_NAME(),
                      CONVERT(nvarchar(10),DATABASEPROPERTYEX(DB_NAME(),'IsSnapshotIsolationOn')),
                      ORIGINAL_LOGIN(),SUSER_SNAME(),IS_SRVROLEMEMBER('sysadmin'),
                      IS_SRVROLEMEMBER('securityadmin'),IS_ROLEMEMBER('db_owner'),
                      IS_ROLEMEMBER('db_datawriter'),IS_ROLEMEMBER('db_ddladmin'),
                      IS_ROLEMEMBER('db_securityadmin'),
                      HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','CONTROL'),
                      HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','ALTER'),
                      HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','ALTER ANY SCHEMA'),
                      HAS_PERMS_BY_NAME(DB_NAME(),'DATABASE','CREATE TABLE')"""
        ).fetchone()
        validate_connected_identity(identity[0], identity[1], server, TARGET_DATABASE)
        require(
            str(identity[2]).casefold() == "on",
            "Snapshot isolation must already be enabled for a consistent read-only inventory.",
        )
        require(
            all(identity[index] in (0, None) for index in range(5, 15)),
            "Preflight login has write-capable or elevated database permissions; use a read-only SQL principal.",
        )
        permission_rows = cursor.execute(
            """SELECT s.name,t.name,
                      HAS_PERMS_BY_NAME(QUOTENAME(s.name)+N'.'+QUOTENAME(t.name),'OBJECT','INSERT'),
                      HAS_PERMS_BY_NAME(QUOTENAME(s.name)+N'.'+QUOTENAME(t.name),'OBJECT','UPDATE'),
                      HAS_PERMS_BY_NAME(QUOTENAME(s.name)+N'.'+QUOTENAME(t.name),'OBJECT','DELETE'),
                      HAS_PERMS_BY_NAME(QUOTENAME(s.name)+N'.'+QUOTENAME(t.name),'OBJECT','ALTER'),
                      HAS_PERMS_BY_NAME(QUOTENAME(s.name)+N'.'+QUOTENAME(t.name),'OBJECT','CONTROL')
               FROM sys.objects t JOIN sys.schemas s ON s.schema_id=t.schema_id
               WHERE t.is_ms_shipped=0 AND t.type IN ('U','V') ORDER BY s.name,t.name"""
        ).fetchall()
        require(
            not any(permission in (1, True) for row in permission_rows for permission in row[2:]),
            "Preflight login has object-level write/alter permissions; use a read-only SQL principal.",
        )
        cursor.execute("SET TRANSACTION ISOLATION LEVEL SNAPSHOT")
        # Switch to driver-managed read transactions only after the session is
        # configured, so the first inventory SELECT starts under SNAPSHOT.
        conn.autocommit = False
        return conn
    except BaseException:
        if not conn.autocommit:
            conn.rollback()
        conn.close()
        raise


def _table_columns(cur, table: str) -> list[tuple[str, str, int, int, int, bool, bool]]:
    return [
        (str(row[0]), str(row[1]).casefold(), int(row[2]), int(row[3]), int(row[4]), bool(row[5]), bool(row[6]))
        for row in cur.execute(
            """SELECT c.name,TYPE_NAME(c.user_type_id),c.max_length,c.precision,c.scale,c.is_nullable,c.is_identity
               FROM sys.columns c WHERE c.object_id=OBJECT_ID(?) ORDER BY c.column_id""",
            "dbo." + table,
        ).fetchall()
    ]


def _table_exists(cur, table: str) -> bool:
    return cur.execute("SELECT OBJECT_ID(?,N'U')", "dbo." + table).fetchone()[0] is not None


def _fingerprint_table(cur, table: str, order_by: str | None, key: bytes) -> dict[str, Any]:
    columns = _table_columns(cur, table)
    if not columns:
        return {"exists": False, "row_count": 0, "hmac_sha256": None}
    projection = ",".join(quote_identifier(column[0]) for column in columns)
    if order_by is None or order_by not in {column[0] for column in columns}:
        raise FinalCopyPreflightError(f"dbo.{table} lacks its reviewed stable fingerprint ordering key.")
    order = " ORDER BY " + quote_identifier(order_by)
    cursor = cur.execute(f"SELECT {projection} FROM dbo.{quote_identifier(table)}{order}")
    digest = hmac.new(key, digestmod=hashlib.sha256)
    count = 0
    while rows := cursor.fetchmany(1000):
        for row in rows:
            digest.update(canonical_bytes([_json_value(value) for value in row]))
            digest.update(b"\n")
            count += 1
    return {
        "exists": True,
        "row_count": count,
        "hmac_sha256": digest.hexdigest(),
        "column_names": [column[0] for column in columns],
    }


def _reference_inventory(cur, user_ids: set[int], key: bytes, setting_ids: set[int] | None = None) -> dict[str, Any]:
    rows = cur.execute(
        """SELECT DISTINCT s.name,t.name,c.name,TYPE_NAME(c.user_type_id)
           FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id
           JOIN sys.columns c ON c.object_id=t.object_id
           WHERE TYPE_NAME(c.user_type_id) IN (N'int',N'bigint',N'smallint',N'tinyint')
             AND (c.name=N'user_id' OR c.name LIKE N'%[_]user[_]id'
                  OR c.name IN (N'ins_id',N'sch_id',N'ocon_id',N'con_id',N'stu_id',
                                N'student_id',N'school_id',N'institute_id',N'consultant_id',N'account_id')
                  OR c.name LIKE N'%student%id' OR c.name LIKE N'%school%id'
                  OR c.name LIKE N'%institute%id' OR c.name LIKE N'%consultant%id'
                  OR EXISTS (SELECT 1 FROM sys.foreign_key_columns fkc
                             JOIN sys.tables rt ON rt.object_id=fkc.referenced_object_id
                             JOIN sys.schemas rs ON rs.schema_id=rt.schema_id
                             WHERE fkc.parent_object_id=t.object_id AND fkc.parent_column_id=c.column_id
                               AND rs.name=N'dbo' AND rt.name IN (N'users',N'ins',N'sch',N'ocon',N'con',N'stu')))
           ORDER BY s.name,t.name,c.name"""
    ).fetchall()
    references = []
    for schema, table, column, _type_name in rows:
        qualified = f"{quote_identifier(str(schema))}.{quote_identifier(str(table))}"
        field = quote_identifier(str(column))
        values = cur.execute(
            f"SELECT {field},COUNT_BIG(*) FROM {qualified} WHERE {field} IS NOT NULL GROUP BY {field} ORDER BY {field}"
        ).fetchall()
        groups = [(_json_value(value), int(count)) for value, count in values]
        possible_user_matches = [
            {"user_id": int(value), "reference_count": count}
            for value, count in groups
            if isinstance(value, int) and int(value) in user_ids
        ]
        references.append(
            {
                "table": f"{schema}.{table}",
                "column": str(column),
                "non_null_rows": sum(count for _value, count in groups),
                "distinct_values": len(groups),
                "value_groups_hmac_sha256": private_fingerprint(key, groups),
                "possible_user_references": possible_user_matches,
            }
        )

    json_refs = []
    setting_json_refs = []
    setting_ids = setting_ids or set()
    text_columns = cur.execute(
        """SELECT s.name,t.name,c.name FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id
           JOIN sys.columns c ON c.object_id=t.object_id JOIN sys.types ty ON ty.user_type_id=c.user_type_id
           WHERE ty.name IN (N'varchar',N'nvarchar',N'text',N'ntext') ORDER BY s.name,t.name,c.column_id"""
    ).fetchall()
    for schema, table, column in text_columns:
        qualified = f"{quote_identifier(str(schema))}.{quote_identifier(str(table))}"
        field = quote_identifier(str(column))
        cursor = cur.execute(
            f"SELECT TRY_CONVERT(nvarchar(max),{field}) FROM {qualified} "
            f"WHERE ISJSON(TRY_CONVERT(nvarchar(max),{field}))=1"
        )
        found: Counter[int] = Counter()
        found_settings: Counter[int] = Counter()
        documents = 0
        while batch := cursor.fetchmany(500):
            for (raw,) in batch:
                documents += 1
                try:
                    document = json.loads(raw)
                except (TypeError, json.JSONDecodeError):
                    continue
                for user_id in _possible_json_ids(document, user_ids):
                    found[user_id] += 1
                for setting_id in _possible_json_setting_ids(document, setting_ids):
                    found_settings[setting_id] += 1
        if found:
            json_refs.append(
                {
                    "table": f"{schema}.{table}",
                    "column": str(column),
                    "json_document_count": documents,
                    "possible_user_references": [
                        {"user_id": user_id, "document_count": found[user_id]} for user_id in sorted(found)
                    ],
                }
            )
        if found_settings:
            setting_json_refs.append(
                {
                    "table": f"{schema}.{table}",
                    "column": str(column),
                    "json_document_count": documents,
                    "possible_setting_references": [
                        {"setting_id": setting_id, "document_count": found_settings[setting_id]}
                        for setting_id in sorted(found_settings)
                    ],
                }
            )
    return {
        "conventional_and_fk": references,
        "possible_json_user_references": json_refs,
        "possible_json_setting_references": setting_json_refs,
    }


def _possible_json_ids(value: Any, user_ids: set[int]) -> set[int]:
    if isinstance(value, dict):
        children = value.values()
    elif isinstance(value, list):
        children = value
    else:
        if isinstance(value, bool):
            return set()
        if isinstance(value, int) and value in user_ids:
            return {value}
        if isinstance(value, str) and value.isdecimal() and int(value) in user_ids:
            return {int(value)}
        return set()
    result: set[int] = set()
    for child in children:
        result.update(_possible_json_ids(child, user_ids))
    return result


def _possible_json_setting_ids(value: Any, setting_ids: set[int]) -> set[int]:
    if isinstance(value, dict):
        result: set[int] = set()
        for key, child in value.items():
            if str(key).casefold() in {"setting_id", "settingid"}:
                result.update(_possible_json_ids(child, setting_ids))
            else:
                result.update(_possible_json_setting_ids(child, setting_ids))
        return result
    if isinstance(value, list):
        result: set[int] = set()
        for child in value:
            result.update(_possible_json_setting_ids(child, setting_ids))
        return result
    return set()


def _setting_inventory(cur, key: bytes) -> dict[str, Any]:
    if not _table_exists(cur, "setting"):
        return {"exists": False, "columns": [], "duplicate_groups": [], "row_count": 0, "hmac_sha256": None}
    columns = {column[0].casefold() for column in _table_columns(cur, "setting")}
    required = {"user_id", "quiz_id", "setting_id"}
    require(required <= columns, "dbo.setting lacks keys required for deterministic preflight.")
    if "package_name" in columns:
        duplicate_sql = (
            "SELECT user_id,package_name,quiz_id,COUNT_BIG(*) FROM dbo.setting "
            "GROUP BY user_id,package_name,quiz_id HAVING COUNT_BIG(*)>1 ORDER BY user_id,package_name,quiz_id"
        )
    else:
        # A legacy setting table has no package key yet; NULL is an explicit
        # projection for inventory only, while GROUP BY uses physical columns.
        duplicate_sql = (
            "SELECT user_id,CAST(NULL AS nvarchar(50)),quiz_id,COUNT_BIG(*) FROM dbo.setting "
            "GROUP BY user_id,quiz_id HAVING COUNT_BIG(*)>1 ORDER BY user_id,quiz_id"
        )
    duplicate_rows = cur.execute(duplicate_sql).fetchall()
    duplicate_groups = []
    for user_id, package_name, quiz_id, count in duplicate_rows:
        duplicate_groups.append(
            {
                "user_id": _json_value(user_id),
                "package_name": _json_value(package_name),
                "quiz_id": _json_value(quiz_id),
                "row_count": int(count),
            }
        )
    digest = _fingerprint_table(cur, "setting", "setting_id", key)
    detail_columns = [name for name in ("setting_id", "user_id", "package_name", "quiz_id") if name in columns]
    content_columns = [name for name in ("description", "voice", "editor_id") if name in columns]
    selected = detail_columns + content_columns
    setting_rows = cur.execute(
        "SELECT "
        + ",".join(quote_identifier(name) for name in selected)
        + " FROM dbo.setting ORDER BY "
        + quote_identifier("setting_id")
    ).fetchall()
    setting_keys: dict[tuple[Any, ...], list[int]] = defaultdict(list)
    setting_summaries = []
    key_columns = [name for name in ("user_id", "package_name", "quiz_id") if name in columns]
    for row in setting_rows:
        row_values = dict(zip(selected, row, strict=True))
        identity = row_values["setting_id"]
        group_key = tuple(row_values.get(name) for name in key_columns)
        if identity is not None:
            setting_keys[group_key].append(int(identity))
        setting_summaries.append(
            {
                "setting_id": _json_value(identity),
                "user_id": _json_value(row_values.get("user_id")),
                "package_name": _json_value(row_values.get("package_name")),
                "quiz_id": _json_value(row_values.get("quiz_id")),
                "content_hmac_sha256": private_fingerprint(
                    key, {name: _json_value(row_values.get(name)) for name in content_columns}
                ),
            }
        )
    for group in duplicate_groups:
        group_key = tuple(group.get(name) for name in key_columns)
        group["setting_ids"] = sorted(setting_keys.get(group_key, []))
    dependency_columns = cur.execute(
        """SELECT DISTINCT s.name,t.name,c.name,TYPE_NAME(c.user_type_id),c.is_identity,
                  CASE WHEN EXISTS (
                    SELECT 1 FROM sys.indexes i
                    JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id
                    WHERE i.object_id=t.object_id AND i.is_unique=1 AND ic.column_id=c.column_id
                      AND ic.key_ordinal>0 AND (SELECT COUNT(*) FROM sys.index_columns all_ic
                        WHERE all_ic.object_id=i.object_id AND all_ic.index_id=i.index_id
                          AND all_ic.key_ordinal>0)=1) THEN 1 ELSE 0 END,
                  CASE WHEN EXISTS (SELECT 1 FROM sys.foreign_key_columns fkc
                    WHERE fkc.parent_object_id=t.object_id AND fkc.parent_column_id=c.column_id
                      AND fkc.referenced_object_id=OBJECT_ID(N'dbo.setting')) THEN 1 ELSE 0 END
           FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id
           JOIN sys.columns c ON c.object_id=t.object_id
           WHERE c.name=N'setting_id' OR EXISTS (
             SELECT 1 FROM sys.foreign_key_columns fkc
             WHERE fkc.parent_object_id=t.object_id AND fkc.parent_column_id=c.column_id
               AND fkc.referenced_object_id=OBJECT_ID(N'dbo.setting'))
           ORDER BY s.name,t.name,c.name"""
    ).fetchall()
    active_setting_ids = {int(row[0]) for row in cur.execute("SELECT setting_id FROM dbo.setting").fetchall()}
    dependencies = []
    dependency_scan_blockers = []
    for schema, table, column, _type_name, is_identity, is_unique_key, has_foreign_key in dependency_columns:
        qualified = f"{quote_identifier(str(schema))}.{quote_identifier(str(table))}"
        field = quote_identifier(str(column))
        value_scan_supported = str(_type_name).casefold() in {
            "int",
            "bigint",
            "smallint",
            "tinyint",
            "decimal",
            "numeric",
            "varchar",
            "nvarchar",
            "char",
            "nchar",
        }
        if value_scan_supported:
            groups = cur.execute(
                f"SELECT TRY_CONVERT(bigint,{field}),COUNT_BIG(*) FROM {qualified} "
                f"WHERE TRY_CONVERT(bigint,{field}) IS NOT NULL GROUP BY TRY_CONVERT(bigint,{field}) "
                f"ORDER BY TRY_CONVERT(bigint,{field})"
            ).fetchall()
        else:
            groups = []
            dependency_scan_blockers.append(f"{schema}.{table}.{column} has unsupported type {_type_name}.")
        values = [(int(value), int(count)) for value, count in groups]
        dependencies.append(
            {
                "table": f"{schema}.{table}",
                "column": str(column),
                "is_identity": bool(is_identity),
                "is_single_column_unique_key": bool(is_unique_key),
                "has_foreign_key_to_active_setting": bool(has_foreign_key),
                "is_active_setting_table": str(table).casefold() == "setting",
                "value_scan_status": "complete" if value_scan_supported else "unsupported_type",
                "row_count": sum(count for _value, count in values),
                "values_hmac_sha256": private_fingerprint(key, values),
                "value_collisions_with_active_setting_ids": [
                    value for value, _count in values if value in active_setting_ids
                ],
            }
        )
    sql_dependencies = cur.execute(
        """SELECT DISTINCT OBJECT_SCHEMA_NAME(referencing_id),OBJECT_NAME(referencing_id),
                  referenced_schema_name,referenced_entity_name
           FROM sys.sql_expression_dependencies
           WHERE referenced_schema_name=N'dbo' AND referenced_entity_name=N'setting'
           ORDER BY OBJECT_SCHEMA_NAME(referencing_id),OBJECT_NAME(referencing_id)"""
    ).fetchall()
    triggers = cur.execute(
        """SELECT OBJECT_SCHEMA_NAME(tr.object_id),tr.name,tr.is_disabled,
                  OBJECT_DEFINITION(tr.object_id)
           FROM sys.triggers tr WHERE tr.parent_id=OBJECT_ID(N'dbo.setting') ORDER BY tr.name"""
    ).fetchall()
    return {
        "exists": True,
        "columns": sorted(columns),
        "duplicate_groups": duplicate_groups,
        "setting_summaries": setting_summaries,
        "dependencies": dependencies,
        "dependency_scan_blockers": dependency_scan_blockers,
        "sql_expression_dependencies": [tuple(row) for row in sql_dependencies],
        "triggers": [
            {
                "schema": row[0],
                "name": row[1],
                "enabled": not bool(row[2]),
                "definition_hmac_sha256": private_fingerprint(key, row[3]),
            }
            for row in triggers
        ],
        **digest,
    }


def _capacity_inventory(cur, key: bytes) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for table, order in (
        ("capacity", "capacity_id"),
        ("capacity_package", "capacity_package_id"),
        ("capacity_logs", "id"),
    ):
        result[table] = _fingerprint_table(cur, table, order, key)
    result["duplicate_parents"] = []
    result["duplicate_packages"] = []
    if result["capacity"]["exists"]:
        result["parents"] = [
            {"capacity_id": _json_value(capacity_id), "user_id": _json_value(user_id)}
            for capacity_id, user_id in cur.execute(
                "SELECT capacity_id,user_id FROM dbo.capacity ORDER BY user_id,capacity_id"
            ).fetchall()
        ]
        result["duplicate_parents"] = [
            {"user_id": _json_value(user_id), "row_count": int(count)}
            for user_id, count in cur.execute(
                "SELECT user_id,COUNT_BIG(*) FROM dbo.capacity GROUP BY user_id HAVING COUNT_BIG(*)>1 ORDER BY user_id"
            ).fetchall()
        ]
    if result["capacity_package"]["exists"]:
        package_columns = {column[0].casefold() for column in _table_columns(cur, "capacity_package")}
        package_required = {
            "capacity_package_id",
            "capacity_id",
            "user_id",
            "package_name",
            "allowed",
            "used",
            "total_allowed",
        }
        require(
            package_required <= package_columns,
            f"dbo.capacity_package lacks inventory columns: {sorted(package_required - package_columns)}",
        )
        result["balances"] = [
            {
                "capacity_package_id": int(package_id),
                "capacity_id": _json_value(capacity_id),
                "user_id": _json_value(user_id),
                "package_name": _json_value(package_name),
                "allowed": _json_value(allowed),
                "used": _json_value(used),
                "total_allowed": _json_value(total_allowed),
            }
            for package_id, capacity_id, user_id, package_name, allowed, used, total_allowed in cur.execute(
                "SELECT capacity_package_id,capacity_id,user_id,package_name,allowed,used,total_allowed "
                "FROM dbo.capacity_package ORDER BY user_id,package_name,capacity_package_id"
            ).fetchall()
        ]
        result["duplicate_packages"] = [
            {"user_id": _json_value(user_id), "package_name": _json_value(package_name), "row_count": int(count)}
            for user_id, package_name, count in cur.execute(
                "SELECT user_id,package_name,COUNT_BIG(*) FROM dbo.capacity_package "
                "GROUP BY user_id,package_name HAVING COUNT_BIG(*)>1 ORDER BY user_id,package_name"
            ).fetchall()
        ]
        result["invalid_counters"] = int(
            cur.execute(
                """SELECT COUNT_BIG(*) FROM dbo.capacity_package WHERE allowed IS NULL OR used IS NULL
                   OR total_allowed IS NULL OR allowed<0 OR used<0
                   OR CAST(total_allowed AS bigint)<>CAST(allowed AS bigint)+CAST(used AS bigint)"""
            ).fetchone()[0]
        )
    if result["capacity_logs"]["exists"]:
        log_columns = {column[0].casefold() for column in _table_columns(cur, "capacity_logs")}
        log_required = {"user_id", "package_name", "change", "created_time"}
        require(
            log_required <= log_columns,
            f"dbo.capacity_logs lacks inventory columns: {sorted(log_required - log_columns)}",
        )
        result["audit_by_user_package"] = [
            {
                "user_id": _json_value(user_id),
                "package_name": _json_value(package_name),
                "row_count": int(count),
                "net_change": int(net_change or 0),
                "first_created_time": _json_value(first_created),
                "last_created_time": _json_value(last_created),
            }
            for user_id, package_name, count, net_change, first_created, last_created in cur.execute(
                "SELECT user_id,package_name,COUNT_BIG(*),SUM(CONVERT(bigint,[change])),MIN(created_time),MAX(created_time) "
                "FROM dbo.capacity_logs GROUP BY user_id,package_name ORDER BY user_id,package_name"
            ).fetchall()
        ]
    return result


def _quiz_source_sql(cur) -> str:
    columns = {row[0].casefold() for row in _table_columns(cur, "quiz_answer")}
    required = {"user_id", "quiz_id", "answers", "state", "created_time", "edited_time"}
    require(required <= columns, f"dbo.quiz_answer lacks required legacy quiz columns: {sorted(required - columns)}")
    kind_expression = "quiz_kind" if "quiz_kind" in columns else "CAST('AG' AS varchar(25))"
    kind = f"{kind_expression} AS quiz_kind"
    ins = "ins_id" if "ins_id" in columns else "CAST(NULL AS int) AS ins_id"
    con = "con_id" if "con_id" in columns else "CAST(NULL AS int) AS con_id"
    return f"""SELECT user_id,quiz_id,{kind},answers,state,{ins},{con},created_time,edited_time
               FROM dbo.quiz_answer
               ORDER BY user_id,UPPER(COALESCE(NULLIF({kind_expression},''),'AG')),quiz_id"""


def _quiz_inventory(cur, key: bytes) -> dict[str, Any]:
    from helper.db.migrate_quiz_answers import scan, validate_dates

    if not _table_exists(cur, "quiz_answer"):
        return {
            "source_available": False,
            "source_counts": None,
            "target_counts": None,
            "duplicates": None,
            "skipped": None,
        }
    source_rows = cur.execute(_quiz_source_sql(cur)).fetchall()
    attempts = answers = skipped = duplicates = 0
    duplicate_groups = []
    skipped_groups = []
    for quiz_key, _row, answer_map, duplicate_count in scan(source_rows):
        duplicates += duplicate_count - 1
        if duplicate_count > 1:
            duplicate_groups.append({"key": list(quiz_key), "source_rows": duplicate_count})
        if not answer_map:
            skipped += duplicate_count
            skipped_groups.append({"key": list(quiz_key), "source_rows": duplicate_count})
        else:
            attempts += 1
            answers += len(answer_map)
    validate_dates(cur, source_rows)
    target_exists = _table_exists(cur, "quiz_attempt") and _table_exists(cur, "quiz_question_answer")
    target_counts = None
    integrity = "target_tables_missing"
    if target_exists:
        target_counts = tuple(
            int(value)
            for value in cur.execute(
                "SELECT (SELECT COUNT_BIG(*) FROM dbo.quiz_attempt),(SELECT COUNT_BIG(*) FROM dbo.quiz_question_answer)"
            ).fetchone()
        )
        if target_counts == (0, 0):
            integrity = "empty_destination"
        elif target_counts == (attempts, answers):
            from helper.db.migrate_quiz_answers import verify_existing

            try:
                verify_existing(cur, source_rows, 1000)
                integrity = "source_target_rows_match"
            except Exception as exc:
                integrity = f"mismatch:{type(exc).__name__}:{str(exc)[:240]}"
        else:
            integrity = "partial_or_different_destination"
    return {
        "source_available": True,
        "source_rows": len(source_rows),
        "attempts": attempts,
        "answers": answers,
        "skipped": skipped,
        "duplicate_excess": duplicates,
        "duplicate_groups": duplicate_groups,
        "skipped_groups": skipped_groups,
        "target_counts": target_counts,
        "target_integrity": integrity,
        "source_hmac_sha256": private_fingerprint(
            key, [tuple(_json_value(value) for value in row) for row in source_rows]
        ),
    }


def _schema_inventory(cur, table_names: list[str], key: bytes) -> dict[str, Any]:
    product = None
    purchase = None
    if "product" in table_names:
        from helper.db.rebuild_database import verify_product_schema

        try:
            verify_product_schema(cur)
            product = "canonical_schema_pass"
        except Exception as exc:
            product = f"schema_mismatch:{type(exc).__name__}:{str(exc)[:240]}"
    present_payment = [table for table in PAYMENT_TABLES if table in table_names]
    if present_payment:
        if len(present_payment) != len(PAYMENT_TABLES):
            purchase = {"status": "partial_purchase_schema", "present_tables": present_payment}
        else:
            from helper.db.rebuild_database import verify_purchase_columns, verify_purchase_constraints

            ddl = (ROOT / "helper/db/migrations/2026_12_02_purchase_orders.sql").read_text(encoding="utf-8-sig")
            checks = []
            for label, func in (
                ("columns", verify_purchase_columns),
                ("constraints_defaults_indexes", verify_purchase_constraints),
            ):
                try:
                    func(cur, ddl)
                    checks.append({"check": label, "status": "pass"})
                except Exception as exc:
                    checks.append(
                        {"check": label, "status": "mismatch", "detail": f"{type(exc).__name__}:{str(exc)[:240]}"}
                    )
            try:
                from helper.db.rebuild_database import verify_purchase_triggers

                verify_purchase_triggers(cur)
                checks.append({"check": "triggers", "status": "pass"})
            except Exception as exc:
                checks.append(
                    {"check": "triggers", "status": "mismatch", "detail": f"{type(exc).__name__}:{str(exc)[:240]}"}
                )
            purchase = {"status": "complete", "checks": checks}
    schema_rows = cur.execute(
        """SELECT s.name,t.name,c.column_id,c.name,TYPE_NAME(c.user_type_id),c.max_length,c.precision,
                  c.scale,c.is_nullable,c.is_identity
           FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id
           JOIN sys.columns c ON c.object_id=t.object_id WHERE t.is_ms_shipped=0
           ORDER BY s.name,t.name,c.column_id"""
    ).fetchall()
    table_counts = {
        table: int(cur.execute(f"SELECT COUNT_BIG(*) FROM dbo.{quote_identifier(table)}").fetchone()[0])
        for table in sorted(set(table_names) & (set(PAYMENT_TABLES) | {"product"}))
    }
    return {
        "product": product or "table_missing",
        "purchase": purchase or {"status": "tables_missing", "present_tables": []},
        "product_payment_row_counts": table_counts,
        "column_catalog_hmac_sha256": private_fingerprint(key, [tuple(row) for row in schema_rows]),
        "user_tables": sorted(table_names),
    }


def build_final_copy_inventory(cur, *, target: str, server: str, fingerprint_key: bytes) -> dict[str, Any]:
    require(target == TARGET_DATABASE, "Final-copy inventory target must be AGB2B_COPY.")
    require(len(fingerprint_key) >= 32, "Fingerprint key must contain at least 32 bytes.")
    table_names = [
        str(row[0])
        for row in cur.execute(
            "SELECT t.name FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id "
            "WHERE s.name=N'dbo' AND t.is_ms_shipped=0 ORDER BY t.name"
        ).fetchall()
    ]
    require("users" in table_names, "dbo.users is missing; preflight cannot establish the purchaser inventory.")
    user_rows = cur.execute("SELECT user_id,role,phone,password FROM dbo.users ORDER BY user_id").fetchall()
    roles = Counter(str(role or "").casefold() for _user_id, role, _phone, _password in user_rows)
    user_ids = {int(row[0]) for row in user_rows}
    phone_groups = duplicate_phone_groups_from_sql(cur, fingerprint_key)
    users = {
        "count": len(user_rows),
        "role_counts": dict(sorted(roles.items())),
        "null_phone_count": sum(phone is None for _user_id, _role, phone, _password in user_rows),
        "empty_phone_count": sum(
            phone is not None and not str(phone).strip() for _user_id, _role, phone, _password in user_rows
        ),
        "null_password_count": sum(password is None for _user_id, _role, _phone, password in user_rows),
        "phone_duplicate_groups": phone_groups,
        "accounts_hmac_sha256": private_fingerprint(fingerprint_key, [tuple(row) for row in user_rows]),
    }
    profiles = {}
    for table in PROFILE_TABLES:
        if table not in table_names:
            profiles[table] = {"exists": False, "row_count": 0, "hmac_sha256": None}
            continue
        columns = {column[0] for column in _table_columns(cur, table)}
        projection = [
            name
            for name in ("user_id", PROFILE_ID_COLUMNS[table], "org_id", "organization_id", "tenant_id", "school_id")
            if name in columns
        ]
        if "user_id" not in projection:
            profiles[table] = {"exists": True, "status": "missing_user_id_column", "columns": sorted(columns)}
            continue
        order = ",".join(quote_identifier(name) for name in projection)
        rows = cur.execute(f"SELECT {order} FROM dbo.{quote_identifier(table)} ORDER BY {order}").fetchall()
        profiles[table] = {
            "exists": True,
            "row_count": len(rows),
            "identity_column_present": PROFILE_ID_COLUMNS[table] in columns,
            "ownership_rows": [tuple(row) for row in rows],
            "ownership_hmac_sha256": private_fingerprint(fingerprint_key, [tuple(row) for row in rows]),
        }

    marker_rows = []
    marker_table_exists = "schema_migrations" in table_names
    if marker_table_exists:
        marker_rows = [
            str(row[0]) for row in cur.execute("SELECT name FROM dbo.schema_migrations ORDER BY name").fetchall()
        ]
    capacity = _capacity_inventory(cur, fingerprint_key)
    settings = _setting_inventory(cur, fingerprint_key)
    active_setting_ids = (
        {int(row[0]) for row in cur.execute("SELECT setting_id FROM dbo.setting").fetchall()}
        if settings.get("exists")
        else set()
    )
    references = _reference_inventory(cur, user_ids, fingerprint_key, active_setting_ids)
    quiz = _quiz_inventory(cur, fingerprint_key)
    schema = _schema_inventory(cur, table_names, fingerprint_key)
    inventory = {
        "format_version": SCHEMA_VERSION,
        "target_database": target,
        "expected_server": server,
        "users": users,
        "profiles": profiles,
        "references": references,
        "capacity": capacity,
        "settings": settings,
        "migration_marker_table_exists": marker_table_exists,
        "migration_markers": marker_rows,
        "quiz": quiz,
        "schemas": schema,
        "write_execution_enabled": False,
        "production_ready": False,
        "production_readiness_blockers": [
            "final-copy apply and independent completion verification are not implemented",
            *(["duplicate phone groups require reviewed identity resolution"] if phone_groups else []),
            *(
                ["null or empty phone values block strict phone uniqueness"]
                if users["null_phone_count"] or users["empty_phone_count"]
                else []
            ),
        ],
    }
    inventory["preview_sha256"] = inventory_digest(inventory)
    return inventory


def write_new_private_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = canonical_bytes(payload) + b"\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    descriptor = os.open(path, flags, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def run_preflight(args: argparse.Namespace) -> dict[str, Any]:
    validate_final_copy_target(args.target_database, os.environ.get("AG_DB_DATABASE"))
    key_text = os.environ.get("AG_FINAL_COPY_FINGERPRINT_KEY", "")
    require(len(key_text.encode("utf-8")) >= 32, "Set a private AG_FINAL_COPY_FINGERPRINT_KEY of at least 32 bytes.")
    conn = read_snapshot_only_connection(args.expected_server)
    try:
        inventory = build_final_copy_inventory(
            conn.cursor(),
            target=args.target_database,
            server=args.expected_server,
            fingerprint_key=key_text.encode("utf-8"),
        )
    finally:
        conn.rollback()
        conn.close()
    write_new_private_json(args.output, inventory)
    if args.approval_template_output:
        write_new_private_json(args.approval_template_output, approval_manifest_template(inventory))
    print(
        json.dumps(
            {
                "status": "FINAL_COPY_READ_ONLY_PREFLIGHT_PASS",
                "preview_sha256": inventory["preview_sha256"],
                "inventory_path": str(args.output),
                "approval_template_path": str(args.approval_template_output) if args.approval_template_output else None,
                "duplicate_phone_groups": len(inventory["users"]["phone_duplicate_groups"]),
                "quiz_attempts": inventory["quiz"].get("attempts"),
                "quiz_answers": inventory["quiz"].get("answers"),
                "database_writes": False,
                "redis_access": False,
                "final_copy_apply_available": False,
            },
            sort_keys=True,
        ),
        flush=True,
    )
    return inventory


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--preflight", action="store_true", required=True)
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--expected-server", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--approval-template-output", type=Path)
    args = parser.parse_args(argv)
    validate_final_copy_target(args.target_database, os.environ.get("AG_DB_DATABASE"))
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    run_preflight(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
