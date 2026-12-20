"""Read-only explanation of the blocking issues in a NAMA conversion plan file.

The preflight plan file (written by ``helper.db.nama_conversion --preflight``) lists every
blocking issue with its ids. This tool looks each one up in three places and says which
of these it is:

* the live source ``AGB2B`` (what the conversion compares against);
* the legacy tables kept unchanged inside ``AGB2B_COPY`` (``users``/``stu``/``quiz_answer``
  as they were in the backup the copy was restored from);
* the migrated destination tables in ``AGB2B_COPY``.

A difference between the live source and the copy's own legacy snapshot means production
changed after the backup ("changed_in_source_after_copy"); a difference between the
copy's legacy snapshot and its migrated tables would be a migration defect.

Only SELECT statements run (both connections go through ``ReadOnlySource``). The output
holds codes and counts, never names, phones or ids; ``--details-file`` (outside the
repository) adds the ids for the operator.

    python -m helper.db.nama_conversion_diagnose --plan-file C:\\ProgramData\\AGB2B\\nama-conversion-plan-<id>.json \\
        --source-database AGB2B --target-database AGB2B_COPY --expected-server <server>
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Callable, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from helper.db.nama_conversion import (  # noqa: E402
    ROLES,
    ConversionError,
    ReadOnlySource,
    _has_answers,
    _kind,
    _legacy_role,
)

_CHUNK = 500  # SQL Server allows 2100 parameters per statement


def _chunks(values: Iterable[int]) -> Iterable[list[int]]:
    items = sorted(set(values))
    for start in range(0, len(items), _CHUNK):
        yield items[start : start + _CHUNK]


def _by_ids(db: ReadOnlySource, sql: str, ids: Iterable[int]) -> list[tuple]:
    """Run ``sql`` (with one ``{ids}`` placeholder) for every chunk of ids."""
    rows: list[tuple] = []
    for chunk in _chunks(ids):
        rows.extend(db.rows(sql.format(ids=", ".join("?" * len(chunk))), *chunk))
    return rows


def _quiz(db: ReadOnlySource, table: str, ids: Iterable[int]) -> dict[int, dict[str, dict[int, int]]]:
    """user -> package -> quiz_id -> state, without the answer-less rows the migration skips."""
    result: dict[int, dict[str, dict[int, int]]] = defaultdict(lambda: defaultdict(dict))
    columns = db.columns(table) or set()
    if "answers" in columns:
        length = "LENGTH(answers)" if db.dialect == "sqlite" else "DATALENGTH(answers)"
        limit = 128 if db.dialect == "sqlite" else 256
        short = "answers" if db.dialect == "sqlite" else "CAST(answers AS nvarchar(max))"
        sql = (
            f"SELECT user_id, quiz_kind, quiz_id, state, CASE WHEN {length} <= {limit} THEN {short} END, "
            f"CASE WHEN answers IS NULL THEN 0 WHEN {length} <= {limit} THEN 0 ELSE 1 END "
            f"FROM {table} WHERE user_id IN ({{ids}})"
        )
        for uid, kind, quiz_id, state, short_answers, long in _by_ids(db, sql, ids):
            if quiz_id is not None and _has_answers(short_answers, bool(long)):
                result[int(uid)][_kind(kind)][int(quiz_id)] = int(state or 0)
    else:
        sql = f"SELECT user_id, quiz_kind, quiz_id, state FROM {table} WHERE user_id IN ({{ids}})"
        for uid, kind, quiz_id, state in _by_ids(db, sql, ids):
            if quiz_id is not None:
                result[int(uid)][_kind(kind)][int(quiz_id)] = int(state or 0)
    return result


def _archive(target: ReadOnlySource) -> dict[int, set[str]]:
    if target.columns("account_reconciliation_archive") is None:
        return {}
    records: dict[int, set[str]] = defaultdict(set)
    for user_id, record_type in target.rows("SELECT source_user_id, record_type FROM account_reconciliation_archive"):
        records[int(user_id)].add(str(record_type))
    return records


def explain(issues: list[dict[str, Any]], source: ReadOnlySource, target: ReadOnlySource) -> dict[str, Any]:
    """Classify every blocking issue; returns {code: {classification: count}} and the ids."""
    blocking = [issue for issue in issues if issue.get("blocking")]
    by_code: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for issue in blocking:
        by_code[issue["code"]].append(issue)
    counts: dict[str, Counter] = defaultdict(Counter)
    details: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))

    def note(code: str, label: str, key: Any) -> None:
        counts[code][label] += 1
        details[code][label].append(key)

    max_copy_user = int(target.rows("SELECT MAX(user_id) FROM users")[0][0] or 0)
    archive = _archive(target)

    # Owner/capacity roles: legacy role vs role on the copy.
    role_issues = by_code.get("capacity_on_ineligible_role", [])
    if role_issues:
        ids = [int(issue["user_id"]) for issue in role_issues]
        live = {
            int(uid): str(role or "")
            for uid, role in _by_ids(source, "SELECT user_id, role FROM users WHERE user_id IN ({ids})", ids)
        }
        copy = {
            int(uid): str(role or "")
            for uid, role in _by_ids(target, "SELECT user_id, role FROM users WHERE user_id IN ({ids})", ids)
        }
        for uid in ids:
            raw = live.get(uid, "")
            label = f"{raw.strip().lower() or 'missing'}->{(copy.get(uid) or 'missing').strip().lower()}"
            if _legacy_role(raw) in ROLES and _legacy_role(copy.get(uid)) in ROLES:
                label += " (legacy role name; converted after the wCon fix)"
            note("capacity_on_ineligible_role", label, uid)

    for issue in by_code.get("source_account_missing_in_destination", []):
        uid = int(issue["user_id"])
        if "retirement_capacity_package" in archive.get(uid, set()):
            label = "reviewed_retirement_capacity_archived"
        elif uid > max_copy_user:
            label = "created_in_source_after_copy"
        elif uid in archive:
            label = "reconciled_without_keeper"
        else:
            label = "unexplained"
        note("source_account_missing_in_destination", label, uid)

    student_issues = by_code.get("student_missing_in_destination", [])
    if student_issues:
        ids = [int(issue["stu_id"]) for issue in student_issues]
        copy_users = {int(uid) for (uid,) in _by_ids(target, "SELECT user_id FROM users WHERE user_id IN ({ids})", ids)}
        for uid in ids:
            if uid > max_copy_user:
                label = "created_in_source_after_copy"
            elif uid in archive:
                label = "reconciled_account"
            elif uid in copy_users:
                label = "user_without_student_profile_in_copy"
            else:
                label = "unexplained"
            note("student_missing_in_destination", label, uid)

    quiz_issues = by_code.get("quiz_state_differs", [])
    if quiz_issues:
        ids = [int(issue["stu_id"]) for issue in quiz_issues]
        live = _quiz(source, "quiz_answer" if source.columns("quiz_answer") is not None else "quiz_attempt", ids)
        legacy_in_copy = _quiz(target, "quiz_answer", ids) if target.columns("quiz_answer") is not None else None
        migrated = _quiz(target, "quiz_attempt", ids)
        for issue in quiz_issues:
            uid, package = int(issue["stu_id"]), str(issue["package"])
            now = dict(live.get(uid, {}).get(package, {}))
            done = dict(migrated.get(uid, {}).get(package, {}))
            if legacy_in_copy is None:
                label = "copy_has_no_legacy_quiz_table"
            else:
                snapshot = dict(legacy_in_copy.get(uid, {}).get(package, {}))
                if snapshot == done and now != snapshot:
                    label = "changed_in_source_after_copy"
                elif snapshot != done:
                    label = "copy_migration_mismatch"
                else:
                    label = "unexplained"
            note("quiz_state_differs", label, [uid, package])

    for code, items in by_code.items():
        if code not in counts:
            for issue in items:
                note(code, "not_classified", {k: v for k, v in issue.items() if k not in {"code", "blocking"}})

    return {
        "blocking": {code: dict(sorted(labels.items())) for code, labels in sorted(counts.items())},
        "details": {code: dict(labels) for code, labels in details.items()},
    }


def main(argv: Iterable[str] | None = None, *, printer: Callable[[str], None] = print) -> int:
    from helper.db.nama_conversion import _connect, check_identity

    parser = argparse.ArgumentParser(description="Explain NAMA conversion blockers (read only).")
    parser.add_argument("--plan-file", required=True)
    parser.add_argument("--source-database", default="AGB2B")
    parser.add_argument("--source-backup-set-guid")
    parser.add_argument("--target-database", required=True)
    parser.add_argument("--expected-server", required=True)
    parser.add_argument("--details-file", help="private file for the ids (outside the repository)")
    args = parser.parse_args(list(argv) if argv is not None else None)
    repository = Path(__file__).resolve().parents[2]
    if args.details_file and repository in Path(args.details_file).resolve().parents:
        raise ConversionError("keep the details file outside the repository")
    issues = json.loads(Path(args.plan_file).read_text(encoding="utf-8"))["issues"]
    source_conn = _connect(args.source_database)
    target_conn = _connect(args.target_database)
    try:
        check_identity(
            source_conn,
            target_conn,
            source_database=args.source_database,
            target_database=args.target_database,
            server=args.expected_server,
            source_backup_set_guid=args.source_backup_set_guid,
        )
        result = explain(issues, ReadOnlySource(source_conn), ReadOnlySource(target_conn))
    finally:
        for connection in (source_conn, target_conn):
            connection.rollback()
            connection.close()
    if args.details_file:
        Path(args.details_file).write_text(json.dumps(result["details"], indent=1, default=str), encoding="utf-8")
    printer(json.dumps({"result": "NAMA_CONVERSION_DIAGNOSIS", "blocking": result["blocking"]}, indent=1))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ConversionError as exc:
        print(f"STOPPED: {exc}", file=sys.stderr)
        sys.exit(1)
