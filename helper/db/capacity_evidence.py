"""Canonical projections for reconciliation and pre-grant capacity evidence."""

from __future__ import annotations

import hashlib
import json

CAPACITY_RECONCILIATION_PROJECTIONS = {
    "capacity": "SELECT capacity_id,user_id FROM dbo.capacity ORDER BY capacity_id",
    "packages": (
        "SELECT capacity_package_id,capacity_id,user_id,package_name,allowed,used,total_allowed "
        "FROM dbo.capacity_package ORDER BY capacity_package_id"
    ),
    "logs": (
        "SELECT id,user_id,capacity_id,capacity_package_id,package_name,allowed,used,[change],created_time,edited_time "
        "FROM dbo.capacity_logs ORDER BY id"
    ),
    "archives": (
        "SELECT source_user_id,keeper_user_id,source_table,source_key,record_type,payload_json,preview_sha256 "
        "FROM dbo.account_reconciliation_archive "
        "WHERE source_table IN (N'capacity',N'capacity_package') ORDER BY archive_id"
    ),
}

CAPACITY_BASELINE_PROJECTIONS = {
    "capacity": "SELECT capacity_id,user_id,created_time,edited_time FROM dbo.capacity ORDER BY capacity_id",
    "packages": (
        "SELECT capacity_package_id,capacity_id,user_id,package_name,allowed,used,total_allowed,created_time,edited_time "
        "FROM dbo.capacity_package ORDER BY capacity_package_id"
    ),
    "audit": CAPACITY_RECONCILIATION_PROJECTIONS["logs"],
    "archives": CAPACITY_RECONCILIATION_PROJECTIONS["archives"],
}


def digest_records(rows):
    digest = hashlib.sha256()
    count = 0
    for row in rows:
        digest.update(json.dumps(tuple(row), ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))
        digest.update(b"\n")
        count += 1
    return count, digest.hexdigest()


def digest_query(cursor, sql):
    cursor.execute(sql)
    digest = hashlib.sha256()
    count = 0
    while rows := cursor.fetchmany(10000):
        for row in rows:
            digest.update(
                json.dumps(tuple(row), ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
            )
            digest.update(b"\n")
            count += 1
    return count, digest.hexdigest()


def projection_digests(cursor, projections):
    return {name: digest_query(cursor, query) for name, query in projections.items()}


def canonical_sha256(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def combined_capacity_hash(digests):
    return canonical_sha256(
        {
            "capacity": digests["capacity"],
            "packages": digests["packages"],
            "logs": digests["logs"],
            "archives": digests.get("archives", digests.get("capacity_archives")),
        }
    )


def reconciliation_capacity_hash(cursor):
    digests = projection_digests(cursor, CAPACITY_RECONCILIATION_PROJECTIONS)
    return combined_capacity_hash(digests)
