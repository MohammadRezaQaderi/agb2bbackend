"""Guarded migration runner for rehearsal and final AGB2B_COPY targets.
Production AGB2B is never a migration write target. No gateway access.
Final-copy reruns resume only from validated committed checkpoints.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import time
import sys
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
DB_DIR = Path(__file__).resolve().parent
AUTHORIZED_TARGETS = {"AGB2B_REHEARSAL_COPY", "AGB2B_COPY"}
PROTECTED_TARGET = "AGB2B"
TARGET = os.environ.get("AG_DB_DATABASE", "AGB2B_REHEARSAL_COPY")
ROLES = ("ins", "ocon", "sch")
PSY = (
    "PSY_ANX",
    "PSY_COPING_STRATEGIES",
    "PSY_DEP",
    "PSY_EQ_IQ",
    "PSY_GARDNER",
    "PSY_INTERNET",
    "PSY_MBTI",
    "PSY_MOTIVATION",
    "PSY_NEEDS",
    "PSY_NEO",
    "PSY_OCD",
    "PSY_SCL90",
    "PSY_SOCIAL",
    "PSY_STUDY_SKILLS",
)
TABLES = ("purchase_order", "purchase_order_item", "payment_attempt", "payment_verification", "capacity_allocation")
LIVE_MARKERS = (
    "2026_08_10_add_ocon_logo",
    "2026_11_03_add_student_education",
    "2026_11_06_add_psy_capacity_packages",
    "2026_11_16_add_student_archiving",
    "2026_11_17_add_quiz_labels",
)
GRANTS = ("2026_12_04_grant_psy_capacity_to_ins_ocon", "2026_12_05_grant_psy_capacity_to_sch")
REPAIR = "2026_12_05_repair_reviewed_capacity_duplicates"
PAYMENT = "2026_12_05_create_purchase_order_schema"
PRODUCT = "2026_12_06_create_legacy_product_table"
SETTING_REPAIR = "2026_12_06_repair_reviewed_duplicate_setting"
COMPLETE = "2026_12_05_rehearsal_rebuild_complete"
STARTED = "2026_12_06_rehearsal_rebuild_started"
PREPARED = "2026_12_06_account_reconciliation_prepared"
ACCOUNT_RECONCILIATION = "2026_12_06_reconcile_reviewed_accounts"
CAPACITY_EVIDENCE_TABLE = "rebuild_capacity_evidence"
CAPACITY_BASELINE_TABLE = "rebuild_capacity_baseline"
LEGACY_EVIDENCE_TABLE = "rebuild_legacy_evidence"
SETTING_REPAIR_EVIDENCE_TABLE = "reviewed_setting_repair_evidence"
EXPECTED_PARENT_GROUPS = {(1684, 2), (3896, 4)}
EXPECTED_PACKAGE_GROUPS = {(1684, "AG", 2), (1684, "SCL", 2), (3896, "AG", 4), (3896, "SCL", 4)}
EXPECTED_INITIAL_PHONE_GROUPS = {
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
EXPECTED_PHONE_GROUPS = {(9241, 11468), (5901, 11926)}
EXPECTED_SETTING_GROUP = (4768, "AG", 3, (1072, 1073))
REPAIR_TARGET_DECLARATION = "DECLARE @ExpectedDatabase sysname = N'AGB2B_REHEARSAL_COPY';"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def validate_target(target, configured):
    require(target in AUTHORIZED_TARGETS, "Only AGB2B_REHEARSAL_COPY or explicitly authorized AGB2B_COPY is allowed.")
    require(target != PROTECTED_TARGET, "Production AGB2B is never a migration write target.")
    require(configured == target, "AG_DB_DATABASE must exactly match the explicit target.")
    return target


def bind_repair_sql_target(sql):
    """Bind reviewed SQL templates to the already validated central-runner target."""
    validate_target(TARGET, TARGET)
    require(sql.count(REPAIR_TARGET_DECLARATION) == 1, "Reviewed SQL target guard declaration changed unexpectedly.")
    return sql.replace(REPAIR_TARGET_DECLARATION, f"DECLARE @ExpectedDatabase sysname = N'{TARGET}';")


def connect(server):
    import pyodbc

    import config

    validate_target(TARGET, os.environ.get("AG_DB_DATABASE"))
    require(not config.MELLAT_ENABLED, "Disable Mellat before migration.")
    conn = pyodbc.connect(config.DB_CONN_STRING, autocommit=True)
    try:
        actual, database, snapshot_state = conn.cursor().execute(
            """SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')),DB_NAME(),
                      snapshot_isolation_state FROM sys.databases WHERE database_id=DB_ID()"""
        ).fetchone()
        require(
            database == TARGET and actual.casefold() == server.casefold(),
            "Actual server/database does not match the explicitly authorized COPY target.",
        )
        require(database != PROTECTED_TARGET, "Production AGB2B is never a migration write target.")
        os.environ["AG_REBUILD_EXPECTED_DATABASE"] = TARGET
        os.environ["AG_REBUILD_EXPECTED_SERVER"] = server
        from helper.db.rebuild_guards import verify_rebuild_connection

        verify_rebuild_connection(conn)
        if TARGET == "AGB2B_COPY" and os.environ.get("AG_FINAL_COPY_MODE") == "1":
            require(snapshot_state == 1, "SNAPSHOT isolation is not fully enabled for AGB2B_COPY.")
        return conn
    except BaseException:
        conn.close()
        raise


def connect_for_verification(server, *, attempts=3):
    """Retry only transient transport failures; each successful retry checks generation."""
    import time

    for attempt in range(attempts):
        try:
            return connect(server)
        except Exception as exc:
            states = " ".join(str(value) for value in getattr(exc, "args", ()))
            transient = re.search(r"\b(?:08[0-9A-Z]{3}|HYT00|HYT01)\b", states, re.I) is not None
            if not transient or attempt + 1 == attempts:
                raise
            time.sleep(2**attempt)
    raise RuntimeError("Verification connection retry loop ended unexpectedly.")


def scalar(cur, sql, *args):
    return cur.execute(sql, *args).fetchone()[0]


def exists(cur, table):
    return scalar(cur, "SELECT OBJECT_ID(?, 'U')", "dbo." + table) is not None


def markers(cur):
    if not exists(cur, "schema_migrations"):
        return set()
    return {r[0] for r in cur.execute("SELECT name FROM dbo.schema_migrations").fetchall()}


def duplicate_groups(cur):
    parents = {
        tuple(r)
        for r in cur.execute(
            "SELECT user_id,COUNT_BIG(*) FROM dbo.capacity GROUP BY user_id HAVING COUNT_BIG(*)>1"
        ).fetchall()
    }
    packages = {
        tuple(r)
        for r in cur.execute(
            "SELECT user_id,package_name,COUNT_BIG(*) FROM dbo.capacity_package GROUP BY user_id,package_name HAVING COUNT_BIG(*)>1"
        ).fetchall()
    }
    return parents, packages


def approved_duplicates(parents, packages):
    if not parents and not packages:
        return "clean"
    require(
        parents == EXPECTED_PARENT_GROUPS and packages == EXPECTED_PACKAGE_GROUPS,
        "Unreviewed duplicate groups: stop for a new repair plan.",
    )
    return "reviewed"


# Collision-resistant digests of the quiz tables. A full answer-level verification is reused
# only inside the same process and only while the SHA-256 digest of every row of the tables it
# verified is unchanged, so any change to a quiz row (or an added or removed row) forces a
# new full verification. A new process always starts with nothing to reuse.
#
# Each row is encoded unambiguously ('|'-separated: integers as digits, datetimes as ISO 8601,
# every other value as the SHA-256 of its text, NULL as 'N') and hashed with SHA-256. Rows are
# grouped into key ranges; SQL Server returns the SHA-256 of each range's sorted row hashes,
# and Python hashes the range hashes together. Only ~1,000 short rows cross the network.
_QUIZ_DIGEST_TABLES = {
    "quiz_answer": (
        "user_id",
        1000,
        {
            "user_id": "int",
            "quiz_id": "int",
            "quiz_kind": "text",
            "answers": "text",
            "state": "text",
            "ins_id": "text",
            "con_id": "text",
            "created_time": "text",
            "edited_time": "text",
        },
    ),
    "quiz_attempt": (
        "id",
        5000,
        {
            "id": "int",
            "user_id": "int",
            "quiz_kind": "text",
            "quiz_id": "int",
            "definition_version": "text",
            "scoring_version": "text",
            "state": "int",
            "remain_time": "int",
            "owner_user_id": "int",
            "consultant_user_id": "int",
            "created_time": "datetime",
            "edited_time": "datetime",
        },
    ),
    "quiz_question_answer": (
        "id",
        5000,
        {
            "id": "int",
            "attempt_id": "int",
            "user_id": "int",
            "quiz_kind": "text",
            "quiz_id": "int",
            "question_id": "int",
            "answer_value": "text",
            "created_time": "datetime",
            "edited_time": "datetime",
        },
    ),
}
QUIZ_SOURCE_TABLES = ("quiz_answer",)
QUIZ_TARGET_TABLES = ("quiz_attempt", "quiz_question_answer")
_QUIZ_PLAN_CACHE: dict = {}
_QUIZ_VERIFIED: dict = {}


def _digest_token(column, kind):
    if kind == "int":
        value = f"CONVERT(varchar(20), t.{column})"
    elif kind == "datetime":
        value = f"CONVERT(varchar(30), t.{column}, 126)"
    else:
        # Style 126 keeps full datetime precision; it is ignored for text and integers.
        value = f"CONVERT(varchar(64), HASHBYTES('SHA2_256', CONVERT(nvarchar(max), t.{column}, 126)), 2)"
    return f"ISNULL({value}, 'N')"


def quiz_digest_sql(table):
    key, width, columns = _QUIZ_DIGEST_TABLES[table]
    row = ", '|', ".join(_digest_token(column, kind) for column, kind in columns.items())
    row_hash = f"CONVERT(varchar(64), HASHBYTES('SHA2_256', CONCAT({row})), 2)"
    return f"""
SELECT r.chunk,
       (SELECT COUNT_BIG(*) FROM dbo.{table} t WHERE t.{key} >= r.chunk * {width} AND t.{key} < (r.chunk + 1) * {width}),
       HASHBYTES('SHA2_256', (
           SELECT {row_hash} AS [text()]
           FROM dbo.{table} t
           WHERE t.{key} >= r.chunk * {width} AND t.{key} < (r.chunk + 1) * {width}
           ORDER BY 1
           FOR XML PATH(''), TYPE).value('.', 'varchar(max)'))
FROM (SELECT DISTINCT {key} / {width} AS chunk FROM dbo.{table}) r
ORDER BY r.chunk;
SELECT COUNT_BIG(*) FROM dbo.{table};
"""


def _fingerprint(cur, tables):
    """SHA-256 over every row of ``tables``; None when it cannot cover every row (never reused)."""
    digest = hashlib.sha256()
    for table in tables:
        cur.execute(quiz_digest_sql(table))
        chunks = cur.fetchall()
        cur.nextset()
        total = int(cur.fetchone()[0])
        if (
            any(chunk is None for chunk, _count, _hash in chunks)
            or sum(int(count) for _c, count, _h in chunks) != total
        ):
            return None  # e.g. a NULL key: those rows would not be covered
        digest.update(f"{table}:{total}\n".encode())
        for chunk, count, value in chunks:
            if value is None:
                return None
            digest.update(f"{int(chunk)}:{int(count)}:{bytes(value).hex()}\n".encode())
    return digest.hexdigest()


@contextmanager
def stage_timer(label, **counts):
    """Print elapsed seconds (and rows/s for counted stages) after a stage finishes."""
    started = time.monotonic()
    yield
    elapsed = time.monotonic() - started
    rates = " ".join(f"{name}={value} {name}_per_s={value / elapsed:.0f}" for name, value in counts.items() if elapsed > 0)
    print(f"STAGE_TIME {label} seconds={elapsed:.1f}" + (f" {rates}" if rates else ""), flush=True)


def quiz_plan(cur):
    """Source quiz inventory; reused within this process while dbo.quiz_answer is unchanged."""
    fingerprint = _fingerprint(cur, QUIZ_SOURCE_TABLES)
    cached = _QUIZ_PLAN_CACHE.get(fingerprint) if fingerprint is not None else None
    if cached is not None:
        attempts, answers, skipped, duplicates = cached
        print(
            f"QUIZ_PLAN_REUSED attempts={attempts} answers={answers} skipped={skipped} duplicates={duplicates}; "
            "legacy quiz_answer unchanged in this run",
            flush=True,
        )
        return cached
    with stage_timer("quiz_plan_full_source_scan"):
        counts = _quiz_plan_scan(cur)
    if fingerprint is not None and _fingerprint(cur, QUIZ_SOURCE_TABLES) == fingerprint:
        _QUIZ_PLAN_CACHE[fingerprint] = counts
    return counts


def verify_quiz_target(server, cur, counts):
    """Answer-level verification, run once per process while the migrated quiz tables are unchanged."""
    key = tuple(counts)
    before = _fingerprint(cur, QUIZ_TARGET_TABLES)
    if before is not None and _QUIZ_VERIFIED.get(key) == before:
        print(
            f"QUIZ_VERIFY_REUSED attempts={counts[0]} answers={counts[1]}; SHA-256 of every quiz row unchanged "
            "since this run's full answer-level verification",
            flush=True,
        )
        return "reused"
    with stage_timer("quiz_full_verification", attempts=counts[0], answers=counts[1]):
        run_script(server, "migrate_quiz_answers.py", "--verify-only", *options(counts), *batch_options())
    # The child read the tables between the two digests; equal digests bind its pass to them.
    if before is not None and _fingerprint(cur, QUIZ_TARGET_TABLES) == before:
        _QUIZ_VERIFIED[key] = before
    return "verified"


def batch_options():
    """Quiz backfill/verification batch size (attempts per statement), default 500."""
    raw = os.environ.get("AG_QUIZ_BATCH_SIZE", "500")
    require(raw.isdigit() and 1 <= int(raw) <= 500, "AG_QUIZ_BATCH_SIZE must be 1..500.")
    return ["--batch-size", raw]


def _quiz_plan_scan(cur):
    from helper.db.migrate_quiz_answers import SOURCE_SQL, scan, validate_dates

    require(
        scalar(cur, "SELECT compatibility_level FROM sys.databases WHERE database_id=DB_ID()") >= 130,
        "OPENJSON requires compatibility >= 130.",
    )
    require(
        not scalar(
            cur,
            "SELECT COUNT_BIG(*) FROM dbo.quiz_answer q LEFT JOIN dbo.users u ON u.user_id=q.user_id WHERE u.user_id IS NULL",
        ),
        "Missing quiz user.",
    )
    rows = cur.execute(SOURCE_SQL).fetchall()
    attempts = answers = skipped = duplicates = 0
    for _, _, values, n in scan(rows):
        duplicates += n - 1
        if not values:
            skipped += n
            continue
        attempts += 1
        answers += len(values)
    validate_dates(cur, rows)
    counts = (attempts, answers, skipped, duplicates)
    print(f"QUIZ_PLAN attempts={attempts} answers={answers} skipped={skipped} duplicates={duplicates}", flush=True)
    return counts


def options(counts):
    flags = ("--expected-attempts", "--expected-answers", "--expected-skipped", "--expected-duplicates")
    return [str(v) for name, count in zip(flags, counts) for v in (name, count)]


def run_quiz_backfill(server, cur, counts):
    """Resume the batched migration only when target counts show incomplete work."""
    target_counts = (
        int(scalar(cur, "SELECT COUNT_BIG(*) FROM dbo.quiz_attempt")),
        int(scalar(cur, "SELECT COUNT_BIG(*) FROM dbo.quiz_question_answer")),
    )
    expected_counts = counts[:2]
    require(
        all(actual <= expected for actual, expected in zip(target_counts, expected_counts)),
        f"Quiz destination contains rows beyond the freshly derived source inventory: {target_counts} > {expected_counts}.",
    )
    quiz_options = options(counts)
    if target_counts == expected_counts:
        print("QUIZ_BACKFILL_ALREADY_COMPLETE; running read-only integrity verification.", flush=True)
        verify_quiz_target(server, cur, counts)
        return "already_complete"
    # --apply repeats every --dry-run check (counts, skipped/duplicates, target bounds, date
    # conversion) before its first write, so a separate dry-run pass only re-read the source.
    print(
        f"QUIZ_BACKFILL_RESUME target_attempts={target_counts[0]} target_answers={target_counts[1]} "
        f"source_attempts={expected_counts[0]} source_answers={expected_counts[1]}",
        flush=True,
    )
    with stage_timer("quiz_backfill", attempts=expected_counts[0] - target_counts[0], answers=expected_counts[1] - target_counts[1]):
        run_script(server, "migrate_quiz_answers.py", "--apply", *quiz_options, *batch_options())
    verify_quiz_target(server, cur, counts)
    return "backfilled_or_resumed"


def run_script(server, name, *args):
    with_connection = connect_for_verification(server)
    with_connection.close()
    child_env = os.environ.copy()
    child_env.update(
        {
            "AG_DB_DATABASE": TARGET,
            "AG_REBUILD_EXPECTED_DATABASE": TARGET,
            "AG_REBUILD_EXPECTED_SERVER": server,
            "AG_MELLAT_ENABLED": "false",
            "AG_FINAL_COPY_MODE": "1" if TARGET == "AGB2B_COPY" else "0",
        }
    )
    print(f"STAGE_START child={name} args={' '.join(args)}", flush=True)
    started = time.monotonic()
    if name == "sqlserver_purchase_smoke.py":
        command = [sys.executable, "-u", "-m", "helper.db.sqlserver_purchase_smoke", *args]
    else:
        command = [sys.executable, "-u", str(DB_DIR / name), *args]
    subprocess.run(command, cwd=ROOT, env=child_env, check=True)
    # A privileged external restore can bypass application locks. Recheck the
    # recorded generation immediately after each isolated stage.
    verified = connect_for_verification(server)
    verified.close()
    print(f"STAGE_PASS child={name} seconds={time.monotonic() - started:.1f}", flush=True)


def _validate_final_copy_artifact_paths(args):
    from pathlib import Path

    require(args.runtime_manifest is not None, "Final-copy workflow requires the private runtime manifest path.")
    require(args.preview_file is not None, "Final-copy workflow requires a private preview output path.")
    require(args.approval_template is not None, "Final-copy workflow requires a private approval-template path.")
    require(args.approval_policy is not None, "Final-copy workflow requires a private approved decision policy.")
    paths = [Path(value).resolve() for value in (args.runtime_manifest, args.preview_file, args.approval_template, args.approval_policy)]
    require(all(path.is_absolute() for path in paths), "All final-copy manifest and preview paths must be absolute.")
    require(all(ROOT not in path.parents for path in paths), "Private final-copy artifacts must be outside the repository.")
    require(len(set(paths)) == len(paths), "Private policy, runtime manifest, preview, and approval must be separate files.")
    require(paths[3].is_file(), "The private approved migration policy file is missing.")
    return paths


def _set_quiz_count_arguments(args, counts):
    args.expected_attempts, args.expected_answers, args.expected_skipped, args.expected_duplicates = counts


def _account_approval_ready(args, conn):
    """Bind the private reviewed decision policy to the current source preview."""
    from helper.db import account_reconciliation as account

    runtime_path, preview_path, manifest_path, policy_path = _validate_final_copy_artifact_paths(args)
    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    account.validate_policy_structure(policy)
    runtime_path.parent.mkdir(parents=True, exist_ok=True)
    runtime_path.write_bytes(account.canonical_json({"phone_corrections": policy["phone_corrections"]}) + b"\n")
    if os.name != "nt":
        runtime_path.chmod(0o600)
    run_script(
        args.expected_server,
        "account_reconciliation.py",
        "--preview",
        "--target-database",
        TARGET,
        "--expected-server",
        args.expected_server,
        "--runtime-manifest",
        str(runtime_path),
        "--preview-file",
        str(preview_path),
        "--approval-template",
        str(manifest_path),
    )
    plan = account.build_preview(account.read_snapshot(conn.cursor()), policy.get("phone_corrections", {}))
    require(not plan["blockers"], f"Current account preview has non-approvable blockers: {plan['blockers']}")
    try:
        runtime_manifest = account.build_snapshot_bound_manifest(plan, policy)
        runtime_path.write_bytes(account.canonical_json(runtime_manifest) + b"\n")
        manifest_path.write_bytes(account.canonical_json(runtime_manifest) + b"\n")
        if os.name != "nt":
            runtime_path.chmod(0o600)
            manifest_path.chmod(0o600)
    except account.ReconciliationError as exc:
        print(
            json.dumps(
                {
                    "status": "FINAL_COPY_STOPPED_FOR_PRIVATE_POLICY_REVIEW",
                    "preview_sha256": plan["preview_sha256"],
                    "blockers": len(plan["blockers"]),
                    "preview_file": str(preview_path),
                    "approval_template": str(manifest_path),
                    "action": "Current data is outside the approved private policy. Obtain explicit owner review before rerunning.",
                    "reason": str(exc),
                    "writes_after_preparation": False,
                },
                sort_keys=True,
            ),
            flush=True,
        )
        raise
    print("STAGE_START account_reconciliation_apply", flush=True)
    run_script(
        args.expected_server,
        "account_reconciliation.py",
        "--apply",
        "--confirm-account-reconciliation",
        "--target-database",
        TARGET,
        "--expected-server",
        args.expected_server,
        "--runtime-manifest",
        str(runtime_path),
    )
    run_script(
        args.expected_server,
        "account_reconciliation.py",
        "--verify",
        "--target-database",
        TARGET,
        "--expected-server",
        args.expected_server,
        "--runtime-manifest",
        str(runtime_path),
    )
    print("STAGE_PASS account_reconciliation_apply_and_independent_verify", flush=True)
    return True


def _preflight_and_prepare_final_copy(args, conn, current):
    cur = conn.cursor()
    if not current:
        print("STAGE_START final_copy_read_only_preflight", flush=True)
        require(not exists(cur, "ocon") and exists(cur, "wCon"), "Fresh AGB2B_COPY is not in the expected legacy schema.")
        parents, packages = duplicate_groups(cur)
        print("PREFLIGHT_CAPACITY_DUPLICATES", sorted(parents), sorted(packages), flush=True)
        approved_duplicates(parents, packages)
        legacy = legacy_duplicate_snapshot(cur)
        validate_legacy_duplicate_inventory(
            legacy["phone_groups"], legacy["setting_groups"], compatibility_enabled=True
        )
        validate_setting_repair_snapshot(legacy)
        require(not any(exists(cur, table) for table in TABLES), "Purchase tables already exist before final COPY migration.")
        require(not exists(cur, CAPACITY_EVIDENCE_TABLE), "Rebuild capacity evidence exists on the restored copy.")
        require(not exists(cur, LEGACY_EVIDENCE_TABLE), "Legacy evidence exists on the restored copy.")
        repair_preview(conn)
        run_script(args.expected_server, "architecture_migration.py", "--dry-run")
        counts = quiz_plan(cur)
        roles = cur.execute("SELECT role,COUNT_BIG(*) FROM dbo.users GROUP BY role ORDER BY role").fetchall()
        print(
            json.dumps(
                {
                    "status": "FINAL_COPY_PREFLIGHT_PASS",
                    "target": TARGET,
                    "users_by_role": [tuple(row) for row in roles],
                    "initial_phone_groups": [list(group) for group in sorted(legacy["phone_groups"])],
                    "setting_groups": sorted(legacy["setting_groups"]),
                    "quiz_attempts": counts[0],
                    "quiz_answers": counts[1],
                    "quiz_skipped": counts[2],
                    "quiz_duplicate_excess": counts[3],
                    "strict_phone_uniqueness": "UNRESOLVED_REVIEWED_EXCEPTIONS",
                    "writes_performed": False,
                },
                sort_keys=True,
                default=str,
            ),
            flush=True,
        )
        print("STAGE_PASS final_copy_read_only_preflight", flush=True)
    else:
        allowed = set(LIVE_MARKERS + (REPAIR, STARTED, PREPARED))
        require(current <= allowed, "Current marker inventory is beyond preparation; use central checkpoint continuation.")
        print("FINAL_COPY_PREPARATION_RESUME markers=" + json.dumps(sorted(current)), flush=True)
    if PREPARED not in current:
        require(args.confirm_offline_and_verified_backup, "Confirm the fresh COPY_ONLY backup before schema preparation.")
        print("STAGE_START architecture_live_schema_and_reviewed_capacity_repair", flush=True)
        prepare_account_reconciliation(conn, args.expected_server)
        print("STAGE_PASS architecture_live_schema_and_reviewed_capacity_repair", flush=True)
        return connect(args.expected_server)
    return conn


def run_final_copy(args, conn):
    require(TARGET == "AGB2B_COPY", "--final-copy is exclusively authorized for AGB2B_COPY.")
    require(args.legacy_rehearsal_compatibility, "Current reviewed duplicate-phone exceptions require explicit compatibility acknowledgement.")
    require(args.confirm_offline_and_verified_backup, "Confirm the latest production COPY_ONLY backup and isolated COPY target.")
    require(
        bool(os.environ.get("AG_REBUILD_EXPECTED_GENERATION")),
        "The refresh coordinator must bind this run to the restored database generation.",
    )
    _validate_final_copy_artifact_paths(args)
    current = markers(conn.cursor())
    validate_final_copy_marker_order(current)
    if COMPLETE in current:
        require(current == expected_migration_markers(), "Completed COPY has unexpected or missing migration markers.")
        counts = quiz_plan(conn.cursor())
        verify(conn, counts)
        run_script(args.expected_server, "migrate_quiz_answers.py", "--verify-only", *options(counts))
        print("STAGE_START rollback_only_purchase_smoke", flush=True)
        run_script(args.expected_server, "sqlserver_purchase_smoke.py", "--expected-server", args.expected_server)
        print("FINAL_COPY_MIGRATION_COMPLETE; strict phone uniqueness remains unresolved for the two reviewed groups.", flush=True)
        return

    if PREPARED not in current:
        conn = _preflight_and_prepare_final_copy(args, conn, current)
    else:
        allowed_resume_markers = expected_migration_markers(require_complete=False)
        require(current <= allowed_resume_markers, "COPY has unknown markers; stop for read-only recovery review.")
        print("FINAL_COPY_RESUME committed_markers=" + json.dumps(sorted(current)), flush=True)
    current = markers(conn.cursor())
    require(PREPARED in current, "Preparation checkpoint did not commit its marker.")

    if ACCOUNT_RECONCILIATION not in current:
        if not _account_approval_ready(args, conn):
            return
        conn = connect(args.expected_server)
        current = markers(conn.cursor())
    else:
        paths = _validate_final_copy_artifact_paths(args)
        run_script(
            args.expected_server,
            "account_reconciliation.py",
            "--verify",
            "--target-database",
            TARGET,
            "--expected-server",
            args.expected_server,
            "--runtime-manifest",
            str(paths[0]),
        )

    require(ACCOUNT_RECONCILIATION in current, "Account reconciliation must commit before capacity grants.")
    checkpoint = classify_rebuild_checkpoint(current)
    partial_grant_resume = checkpoint == "partial_grant_recovery_required"
    grants_already_applied = set(GRANTS) <= current
    partial_grant_validated = False
    if partial_grant_resume:
        # Validate the committed family and full row-level delta before quiz
        # planning performs its comparatively expensive source scan.
        diagnose_partial_grant_checkpoint(conn)
        partial_grant_validated = True
    counts = quiz_plan(conn.cursor())
    _set_quiz_count_arguments(args, counts)
    if grants_already_applied:
        print("CHECKPOINT_RESUME grants=already_committed; no grant migration will be rerun.", flush=True)
    else:
        print("STAGE_START dynamic_capacity_baseline_and_psy_grants", flush=True)
    continue_after_account_reconciliation(
        args,
        conn,
        grants_already_applied=grants_already_applied,
        partial_grant_resume=partial_grant_resume,
        partial_grant_validated=partial_grant_validated,
    )
    conn = connect_for_verification(args.expected_server)
    try:
        final_markers = markers(conn.cursor())
        require(final_markers == expected_migration_markers(), "Final COPY marker inventory is not exact.")
        final_counts = quiz_plan(conn.cursor())
        with stage_timer("final_copy_verification"):
            verify(conn, final_counts)
        verify_quiz_target(args.expected_server, conn.cursor(), final_counts)
    finally:
        conn.close()
    print("STAGE_START rollback_only_purchase_smoke", flush=True)
    run_script(args.expected_server, "sqlserver_purchase_smoke.py", "--expected-server", args.expected_server)
    print("FINAL_COPY_MIGRATION_COMPLETE; strict phone uniqueness remains unresolved for the two reviewed groups.", flush=True)


def execute_batch(conn, sql):
    cur = conn.cursor()
    try:
        cur.execute(sql)
        while True:
            if cur.description:
                for row in cur.fetchall():
                    print(tuple(row), flush=True)
            if not cur.nextset():
                break
    except BaseException:
        # SQL batches manage explicit transactions under autocommit=True.
        try:
            conn.cursor().execute("IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;")
        finally:
            raise
    finally:
        cur.close()


def add_marker_before_commit(sql, marker):
    require(re.fullmatch(r"[a-z0-9_]+", marker), "Invalid marker.")
    require(sql.count("COMMIT TRANSACTION;") == 1, "Unexpected SQL transaction structure.")
    require(not re.search(r"^\s*GO\s*$", sql, re.M | re.I), "Unexpected GO batch separator.")
    return sql.replace(
        "COMMIT TRANSACTION;", f"INSERT INTO dbo.schema_migrations(name) VALUES (N'{marker}');\nCOMMIT TRANSACTION;"
    )


def repair(conn):
    cur = conn.cursor()
    status = approved_duplicates(*duplicate_groups(cur))
    if REPAIR in markers(cur):
        require(status == "clean", "Capacity repair marker exists but duplicate parents or packages remain.")
        require(
            scalar(
                cur,
                "SELECT COUNT(*) FROM sys.indexes WHERE object_id=OBJECT_ID('dbo.capacity') AND name='ux_capacity_user_id' AND is_unique=1 AND is_disabled=0",
            )
            == 1,
            "Committed capacity repair marker exists without the required parent index.",
        )
        return
    if status == "clean":
        # Architecture creates the parent index if the data was already clean.
        require(
            scalar(
                cur,
                "SELECT COUNT(*) FROM sys.indexes WHERE object_id=OBJECT_ID('dbo.capacity') AND name='ux_capacity_user_id' AND is_unique=1 AND is_disabled=0",
            )
            == 1,
            "Clean parent index missing.",
        )
        execute_batch(
            conn,
            f"BEGIN TRANSACTION; INSERT INTO dbo.schema_migrations(name) VALUES (N'{REPAIR}'); COMMIT TRANSACTION;",
        )
        return
    sql = bind_repair_sql_target(
        (DB_DIR / "repair_reviewed_capacity_duplicates.sql").read_text(encoding="utf-8-sig")
    )
    execute_batch(conn, sql)
    require(
        sql.count("DECLARE @Apply bit = 0;") == 1 and sql.count("DECLARE @SclPolicy nvarchar(20) = NULL;") == 1,
        "Unexpected repair script.",
    )
    sql = sql.replace("DECLARE @Apply bit = 0;", "DECLARE @Apply bit = 1;").replace(
        "DECLARE @SclPolicy nvarchar(20) = NULL;", "DECLARE @SclPolicy nvarchar(20) = N'preserve_sum';"
    )
    execute_batch(conn, add_marker_before_commit(sql, REPAIR))
    require(duplicate_groups(cur) == (set(), set()), "Duplicates remain.")


def repair_reviewed_setting(conn, compatibility_enabled):
    cur = conn.cursor()
    snapshot = legacy_duplicate_snapshot(cur)
    if SETTING_REPAIR in markers(cur):
        verify_setting_old_repair_evidence(cur)
        require(not snapshot["setting_groups"], "Setting repair marker exists but duplicate setting keys remain.")
        expected = index_definition(cur, "setting", "ux_setting_user_package_quiz")
        require(
            validate_index_definition(
                expected, keys=("user_id", "package_name", "quiz_id"), filter_expression=""
            ),
            "Setting repair marker exists without the exact enabled unique index.",
        )
        archived = reviewed_setting_archive_rows(cur)
        snapshot["setting_rows"] = sorted(snapshot["setting_rows"] + [archived[1]], key=lambda row: int(row[0]))
        snapshot["setting_groups"] = {EXPECTED_SETTING_GROUP}
        snapshot["setting_inventory"] = digest_records(snapshot["setting_rows"])
        validate_setting_repair_snapshot(snapshot)
        return snapshot
    validate_setting_old_identity_exception(cur)
    if compatibility_enabled:
        validate_setting_repair_snapshot(snapshot)
    else:
        validate_legacy_duplicate_inventory(
            snapshot["phone_groups"], snapshot["setting_groups"], compatibility_enabled=False
        )
    sql = reviewed_setting_repair_batch(compatibility_enabled)
    execute_batch(conn, sql)
    require(
        not cur.execute(
            "SELECT 1 FROM dbo.setting GROUP BY user_id,package_name,quiz_id HAVING COUNT_BIG(*)>1"
        ).fetchall(),
        "Duplicate settings remain after reviewed repair.",
    )
    return snapshot


def validate_setting_old_identity_exception(cur):
    """Permit only the reviewed historical identity column as a name-only hit."""
    references = cur.execute(
        """SELECT s.name,t.name,c.name FROM sys.columns c
           JOIN sys.tables t ON t.object_id=c.object_id
           JOIN sys.schemas s ON s.schema_id=t.schema_id
           WHERE t.object_id<>OBJECT_ID(N'dbo.setting')
             AND c.name IN (N'setting_id',N'settingId') ORDER BY s.name,t.name,c.name"""
    ).fetchall()
    normalized = {(str(schema).casefold(), str(table).casefold(), str(column).casefold())
                  for schema, table, column in references}
    historical = ("dbo", "setting_old", "setting_id")
    require(
        normalized - {historical} == set(),
        "Unexpected possible setting_id references require manual dependency review.",
    )
    require(historical in normalized, "Reviewed dbo.setting_old.setting_id identity is missing.")
    metadata = cur.execute(
        """SELECT TYPE_NAME(c.user_type_id),c.is_nullable,ic.column_id,
                  CASE WHEN EXISTS (
                    SELECT 1 FROM sys.indexes i
                    JOIN sys.index_columns ic2 ON ic2.object_id=i.object_id AND ic2.index_id=i.index_id
                    JOIN sys.columns c2 ON c2.object_id=ic2.object_id AND c2.column_id=ic2.column_id
                    WHERE i.object_id=c.object_id AND i.is_unique=1 AND i.is_disabled=0
                      AND i.has_filter=0 AND ic2.key_ordinal=1 AND c2.name=N'setting_id'
                      AND (SELECT COUNT(*) FROM sys.index_columns all_ic
                           WHERE all_ic.object_id=i.object_id AND all_ic.index_id=i.index_id
                             AND all_ic.key_ordinal>0)=1
                  ) THEN 1 ELSE 0 END
           FROM sys.columns c JOIN sys.tables t ON t.object_id=c.object_id
           JOIN sys.schemas s ON s.schema_id=t.schema_id
           LEFT JOIN sys.identity_columns ic ON ic.object_id=c.object_id AND ic.column_id=c.column_id
           WHERE s.name=N'dbo' AND t.name=N'setting_old' AND c.name=N'setting_id'"""
    ).fetchall()
    require(
        len(metadata) == 1
        and str(metadata[0][0]).casefold() == "int"
        and not bool(metadata[0][1])
        and metadata[0][2] is not None
        and bool(metadata[0][3]),
        "dbo.setting_old.setting_id is not the reviewed NOT NULL int identity with a unique key.",
    )
    old_object = cur.execute("SELECT OBJECT_ID(N'dbo.setting_old',N'U')").fetchone()[0]
    foreign_keys = cur.execute(
        """SELECT COUNT_BIG(*) FROM sys.foreign_keys
           WHERE parent_object_id=? OR referenced_object_id=?""",
        old_object,
        old_object,
    ).fetchone()[0]
    require(not int(foreign_keys), "dbo.setting_old has unexpected foreign-key dependencies.")
    triggers = cur.execute(
        "SELECT COUNT_BIG(*) FROM sys.triggers WHERE parent_id=?", old_object
    ).fetchone()[0]
    require(not int(triggers), "dbo.setting_old has unexpected triggers.")
    return True


def reviewed_setting_repair_batch(compatibility_enabled):
    sql = bind_repair_sql_target(
        (DB_DIR / "repair_reviewed_duplicate_settings.sql").read_text(encoding="utf-8-sig")
    )
    require(
        sql.count("DECLARE @Apply bit = 0;") == 1
        and sql.count("DECLARE @AllowReviewedDuplicate bit = 0;") == 1,
        "Unexpected reviewed setting repair script.",
    )
    return sql.replace("DECLARE @Apply bit = 0;", "DECLARE @Apply bit = 1;").replace(
        "DECLARE @AllowReviewedDuplicate bit = 0;",
        f"DECLARE @AllowReviewedDuplicate bit = {int(compatibility_enabled)};",
    )


def reviewed_setting_archive_rows(cur):
    rows = cur.execute(
        """SELECT payload_json FROM dbo.account_reconciliation_archive
           WHERE source_table=N'setting' AND source_key=N'1073'
             AND record_type=N'reviewed_setting_duplicate' ORDER BY archive_id"""
    ).fetchall()
    require(len(rows) == 1, "Exactly one archived source record for setting_id 1073 is required.")
    payload = json.loads(rows[0][0])
    expected_keys = {
        "setting_id",
        "user_id",
        "package_name",
        "quiz_id",
        "description",
        "voice",
        "editor_id",
        "created_time",
        "edited_time",
    }
    require(set(payload) == expected_keys, "Archived setting 1073 payload has an unexpected shape.")
    archived = (
        int(payload["setting_id"]),
        int(payload["user_id"]),
        str(payload["package_name"]),
        int(payload["quiz_id"]),
        payload["description"],
        payload["voice"],
        None if payload["editor_id"] is None else int(payload["editor_id"]),
        _archive_datetime(payload["created_time"]),
        _archive_datetime(payload["edited_time"]),
    )
    survivor = cur.execute(
        "SELECT setting_id,user_id,package_name,quiz_id,description,voice,editor_id,created_time,edited_time "
        "FROM dbo.setting WHERE setting_id=1072"
    ).fetchone()
    require(survivor is not None, "Reviewed setting survivor 1072 is missing.")
    survivor = tuple(survivor)
    require(
        (archived[0], archived[1], archived[2], archived[3]) == (1073, 4768, "AG", 3)
        and (survivor[0], survivor[1], survivor[2], survivor[3]) == (1072, 4768, "AG", 3),
        "Archived and surviving setting identities differ from the approved pair.",
    )
    reviewed_setting_repair_plan([survivor, archived])
    return survivor, archived


def _archive_datetime(value):
    from datetime import datetime

    return datetime.fromisoformat(value) if isinstance(value, str) else value


def repair_preview(conn):
    from helper.db.capacity_repair import inspect_legacy_capacity_preflight

    cur = conn.cursor()
    status = approved_duplicates(*duplicate_groups(cur))
    if status == "clean":
        print("CAPACITY_REPAIR_PREVIEW clean; no rows will be changed.", flush=True)
        return
    result = inspect_legacy_capacity_preflight(cur, (EXPECTED_PARENT_GROUPS, EXPECTED_PACKAGE_GROUPS))
    print(
        f"CAPACITY_REPAIR_PREVIEW reviewed; roles={result['roles']} preserve_sum={result['scl_preserve_sum']}; read-only.",
        flush=True,
    )


def purchase_schema(conn):
    cur = conn.cursor()
    require(not any(exists(cur, t) for t in TABLES), "Existing purchase tables: do not infer migration completion.")
    sql = (DB_DIR / "migrations" / "2026_12_02_purchase_orders.sql").read_text(encoding="utf-8-sig")
    require(sql.count("BEGIN TRANSACTION;") == 1, "Unexpected purchase transaction structure.")
    execute_batch(conn, add_marker_before_commit(sql, PAYMENT))


def product_table_ddl():
    from helper.db.db_creator import TABLE_DEFINITIONS

    ddl = TABLE_DEFINITIONS["product"].strip()
    require(
        re.match(r"CREATE\s+TABLE\s+product\s*\(", ddl, re.I) is not None,
        "Canonical product table DDL has an unexpected form.",
    )
    return re.sub(r"CREATE\s+TABLE\s+product\b", "CREATE TABLE [dbo].[product]", ddl, count=1, flags=re.I)


def verify_product_schema(cur):
    require(exists(cur, "product"), "Canonical dbo.product table is missing.")
    expected = fresh_schema_column_manifest()["product"]
    rows = cur.execute(
        """SELECT c.name,TYPE_NAME(c.user_type_id),c.max_length,c.precision,c.scale,c.is_nullable,c.is_identity
           FROM sys.columns c WHERE c.object_id=OBJECT_ID(N'dbo.product')"""
    ).fetchall()
    actual = {
        str(name).casefold(): physical_creator_column_signature(
            type_name, max_length, precision, scale, nullable, identity
        )
        for name, type_name, max_length, precision, scale, nullable, identity in rows
    }
    require(actual == expected, f"dbo.product differs from canonical db_creator schema: {actual}")
    primary_key = cur.execute(
        """SELECT c.name,i.is_disabled FROM sys.key_constraints k
           JOIN sys.index_columns ic ON ic.object_id=k.parent_object_id AND ic.index_id=k.unique_index_id
           JOIN sys.indexes i ON i.object_id=k.parent_object_id AND i.index_id=k.unique_index_id
           JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id
           WHERE k.parent_object_id=OBJECT_ID(N'dbo.product') AND k.type='PK' AND ic.key_ordinal>0
           ORDER BY ic.key_ordinal"""
    ).fetchall()
    require(
        tuple(str(row[0]).casefold() for row in primary_key) == ("product_id",)
        and not any(bool(row[1]) for row in primary_key),
        "dbo.product primary key differs from the canonical db_creator schema.",
    )


def ensure_product_schema(conn):
    cur = conn.cursor()
    applied = PRODUCT in markers(cur)
    product_exists = exists(cur, "product")
    if applied:
        require(product_exists, "Product migration marker exists but dbo.product is missing.")
        verify_product_schema(cur)
        return
    if product_exists:
        # Preserve populated historical product data; only accept canonical structure.
        verify_product_schema(cur)
        execute_batch(
            conn,
            f"BEGIN TRANSACTION; INSERT INTO dbo.schema_migrations(name) VALUES (N'{PRODUCT}'); COMMIT TRANSACTION;",
        )
        return
    ddl = product_table_ddl()
    execute_batch(
        conn,
        f"BEGIN TRANSACTION; {ddl}; INSERT INTO dbo.schema_migrations(name) VALUES (N'{PRODUCT}'); COMMIT TRANSACTION;",
    )


def ensure_remaining_application_schema(conn):
    """Resume product/payment installation from durable migration markers."""
    cur = conn.cursor()
    current = markers(cur)
    if PRODUCT in current:
        verify_product_schema(cur)
    else:
        ensure_product_schema(conn)
    current = markers(conn.cursor())
    purchase_sql = (DB_DIR / "migrations" / "2026_12_02_purchase_orders.sql").read_text(encoding="utf-8-sig")
    if PAYMENT in current:
        mismatches = purchase_schema_diagnostics(conn.cursor(), purchase_sql)
        require(not mismatches, "Committed purchase schema marker has schema drift: " + "; ".join(mismatches))
        require(
            all(scalar(conn.cursor(), f"SELECT COUNT_BIG(*) FROM dbo.[{table}]") == 0 for table in TABLES),
            "New migration payment tables contain unexpected rows; stop before quiz backfill.",
        )
    else:
        purchase_schema(conn)


def balance_snapshot(cur):
    # Preserve aggregate allowed/used for all existing packages, including
    # duplicates. Do not assume their previous total_allowed was correct.
    return {
        (int(uid), name): (int(allowed), int(used))
        for uid, name, allowed, used in cur.execute("""
        SELECT user_id,package_name,SUM(CAST(allowed AS bigint)),SUM(CAST(used AS bigint))
        FROM dbo.capacity_package GROUP BY user_id,package_name
    """).fetchall()
    }


def expected_balances(before, purchasers):
    result = dict(before)
    for uid in purchasers:
        for package in PSY:
            allowed, used = result.get((uid, package), (0, 0))
            result[uid, package] = (allowed + 1, used)
    return result


def users_requiring_grants(role_rows, applied_markers):
    grant_users = set()
    for user_id, raw_role in role_rows:
        role = str(raw_role).casefold()
        if role == "wcon":
            role = "ocon"
        if role in {"ins", "ocon"} and GRANTS[0] not in applied_markers:
            grant_users.add(int(user_id))
        if role == "sch" and GRANTS[1] not in applied_markers:
            grant_users.add(int(user_id))
    return grant_users


def grant_audit_snapshot(cur):
    snapshot = {}
    for user_id, package_name, change, count in cur.execute(
        """SELECT user_id, package_name, [change], COUNT_BIG(*)
           FROM dbo.capacity_logs GROUP BY user_id, package_name, [change]"""
    ).fetchall():
        snapshot[(int(user_id), str(package_name), None if change is None else int(change))] = int(count)
    return snapshot


def verify_grant_audit_delta(before, after, purchasers):
    expected = dict(before)
    for user_id in purchasers:
        for package_name in PSY:
            key = (int(user_id), package_name, 1)
            expected[key] = expected.get(key, 0) + 1
    require(after == expected, "Capacity grant audit rows differ from exactly one initial grant per purchaser/package.")


def index_definition(cur, table, name):
    rows = cur.execute(
        """SELECT i.is_unique, i.is_disabled, i.filter_definition, c.name, ic.key_ordinal
           FROM sys.indexes i
           LEFT JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id AND ic.key_ordinal>0
           LEFT JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id
           WHERE i.object_id=OBJECT_ID(?) AND i.name=? ORDER BY ic.key_ordinal""",
        "dbo." + table,
        name,
    ).fetchall()
    if not rows:
        return None
    normalize = lambda value: re.sub(r"[\[\]()]|\s+", "", (value or "")).casefold()
    return {
        "unique": bool(rows[0][0]),
        "enabled": not bool(rows[0][1]),
        "filter": normalize(rows[0][2]),
        "keys": tuple((int(row[4]), str(row[3]).casefold()) for row in rows if row[3] is not None),
    }


def validate_index_definition(actual, *, keys, filter_expression):
    normalize = lambda value: re.sub(r"[\[\]()]|\s+", "", value).casefold()
    return actual == {
        "unique": True,
        "enabled": True,
        "filter": normalize(filter_expression),
        "keys": tuple((ordinal, name.casefold()) for ordinal, name in enumerate(keys, 1)),
    }


def purchase_column_manifest(sql):
    manifest = {}
    for table, body in re.findall(
        r"CREATE\s+TABLE\s+\[dbo\]\.\[([^]]+)\]\s*\((.*?)\n\);",
        sql,
        re.I | re.S,
    ):
        columns = {}
        for line in body.splitlines():
            match = re.match(
                r"\s*\[([^]]+)\]\s+([A-Z][A-Z0-9_]*)\b(?:\((MAX|\d+(?:,\s*\d+)?)\))?.*?\b(NOT NULL|NULL)\b",
                line.strip(),
                re.I,
            )
            if match:
                col, type_name, size, nullability = match.groups()
                if type_name.casefold() == "datetime2" and size is None:
                    size = "7"
                columns[col.casefold()] = (
                    type_name.casefold(),
                    normalize_declared_size(size),
                    nullability.casefold() == "null",
                )
        manifest[table.casefold()] = columns
    return manifest


def verify_purchase_columns(cur, sql):
    manifest, actual_inventory = purchase_table_column_inventory(cur, sql)
    require(set(manifest) == set(TABLES), "Purchase migration column manifest is incomplete.")
    mismatches = []
    for table, expected in manifest.items():
        actual = actual_inventory.get(table, {})
        missing = sorted(set(expected) - set(actual))
        extra = sorted(set(actual) - set(expected))
        incompatible = {
            name: {"expected": expected[name], "actual": actual[name]}
            for name in sorted(set(expected) & set(actual))
            if expected[name] != actual[name]
        }
        if missing or extra or incompatible:
            mismatches.append(
                f"dbo.{table}: missing={missing}, extra={extra}, incompatible={incompatible}"
            )
    require(not mismatches, "Purchase column drift: " + "; ".join(mismatches))


def purchase_table_column_inventory(cur, sql):
    manifest = purchase_column_manifest(sql)
    actual_inventory = {}
    for table in sorted(manifest):
        rows = cur.execute(
            "SELECT c.name,TYPE_NAME(c.user_type_id),c.max_length,c.precision,c.scale,c.is_nullable "
            "FROM sys.columns c WHERE c.object_id=OBJECT_ID(?)",
            "dbo." + table,
        ).fetchall()
        actual_inventory[table] = {
            str(name).casefold(): physical_column_signature(type_name, max_length, precision, scale, nullable)
            for name, type_name, max_length, precision, scale, nullable in rows
        }
    return manifest, actual_inventory


def purchase_constraint_manifest(sql):
    result = {}
    for table, body in re.findall(r"CREATE\s+TABLE\s+\[dbo\]\.\[([^]]+)\]\s*\((.*?)\n\);", sql, re.I | re.S):
        for name, child, parent, referenced in re.findall(
            r"CONSTRAINT\s+\[([^]]+)\]\s+FOREIGN KEY\s*\(([^)]*)\)\s*REFERENCES\s+\[dbo\]\.\[([^]]+)\]\s*\(([^)]*)\)",
            body,
            re.I | re.S,
        ):
            result[name] = (
                "FOREIGN_KEY_CONSTRAINT",
                table.casefold(),
                tuple(value.casefold() for value in re.findall(r"\[([^]]+)\]", child)),
                parent.casefold(),
                tuple(value.casefold() for value in re.findall(r"\[([^]]+)\]", referenced)),
            )
        for name, columns in re.findall(
            r"CONSTRAINT\s+\[([^]]+)\]\s+UNIQUE\s*\(([^)]*)\)", body, re.I | re.S
        ):
            result[name] = (
                "UNIQUE_CONSTRAINT",
                table.casefold(),
                tuple(value.casefold() for value in re.findall(r"\[([^]]+)\]", columns)),
            )
        for match in re.finditer(r"CONSTRAINT\s+\[([^]]+)\]\s+CHECK\s*\(", body, re.I):
            depth = 1
            end = match.end()
            while end < len(body) and depth:
                if body[end] == "(":
                    depth += 1
                elif body[end] == ")":
                    depth -= 1
                end += 1
            result[match.group(1)] = (
                "CHECK_CONSTRAINT",
                table.casefold(),
                normalize_purchase_expression(body[match.end() : end - 1]),
            )
        for column_line in body.splitlines():
            default_match = re.match(
                r"\s*\[([^]]+)\].*?CONSTRAINT\s+\[([^]]+)\]\s+DEFAULT\s+(.+?),\s*$",
                column_line,
                re.I,
            )
            if not default_match:
                continue
            column, name, expression = default_match.groups()
            result[name] = (
                "DEFAULT_CONSTRAINT",
                table.casefold(),
                column.casefold(),
                normalize_purchase_expression(expression),
            )
    return result


def normalize_purchase_expression(value):
    """Normalize supported purchase catalog expressions without changing meaning.

    Only equality disjunctions over one identifier are canonicalized as IN.
    Unsupported SQL syntax fails closed instead of being string-normalized.
    """
    token_re = re.compile(
        r"\s*(?:(\[((?:[^\]]|\]\])+)\])|('(?:''|[^'])*')|"
        r"(>=|<=|<>|!=|=|>|<|[+*/-])|([(),])|([A-Za-z_][A-Za-z0-9_#$@]*)|"
        r"(\d+(?:\.\d+)?))"
    )
    tokens = []
    position = 0
    source = str(value).strip()
    if not source:
        raise ValueError("An empty SQL expression has no canonical representation.")
    while position < len(source):
        match = token_re.match(source, position)
        if match is None:
            raise ValueError(f"Unsupported purchase CHECK expression near {source[position:position + 24]!r}.")
        bracketed, identifier, string, operator, punctuation, bare, number = match.groups()
        if bracketed is not None:
            tokens.append(("identifier", identifier.replace("]]", "]")))
        elif string is not None:
            tokens.append(("literal", string))
        elif operator is not None:
            tokens.append(("operator", operator))
        elif punctuation is not None:
            tokens.append((punctuation, punctuation))
        elif bare is not None:
            keyword = bare.casefold()
            tokens.append(
                (keyword.upper(), keyword)
                if keyword in {"and", "or", "in", "is", "not", "null"}
                else ("identifier", bare)
            )
        else:
            tokens.append(("literal", number))
        position = match.end()

    class Parser:
        def __init__(self, values):
            self.values = values
            self.index = 0

        def peek(self, kind=None):
            if self.index >= len(self.values):
                return False if kind else None
            return self.values[self.index][0] == kind if kind else self.values[self.index]

        def take(self, kind):
            if not self.peek(kind):
                raise ValueError(f"Unsupported purchase CHECK expression: expected {kind}.")
            token = self.values[self.index]
            self.index += 1
            return token[1]

        def expression(self):
            return self.disjunction()

        def disjunction(self):
            nodes = [self.conjunction()]
            while self.peek("OR"):
                self.take("OR")
                nodes.append(self.conjunction())
            if len(nodes) == 1:
                return nodes[0]
            flattened = []
            for node in nodes:
                if node[0] == "or":
                    flattened.extend(node[1])
                elif node[0] == "in":
                    flattened.extend(("compare", "=", node[1], literal) for literal in node[2])
                else:
                    flattened.append(node)
            nodes = flattened
            equalities = [node for node in nodes if node[0] == "compare" and node[1] == "="]
            if len(equalities) == len(nodes):
                identifiers = {node[2] for node in equalities}
                literals = [node[3] for node in equalities]
                if len(identifiers) == 1 and all(literal[0] == "literal" for literal in literals):
                    return ("in", equalities[0][2], tuple(sorted(literals)))
            return ("or", tuple(nodes))

        def conjunction(self):
            nodes = [self.predicate()]
            while self.peek("AND"):
                self.take("AND")
                nodes.append(self.predicate())
            return nodes[0] if len(nodes) == 1 else ("and", tuple(nodes))

        def predicate(self):
            left = self.arithmetic()
            if self.peek("IS"):
                self.take("IS")
                negated = bool(self.peek("NOT"))
                if negated:
                    self.take("NOT")
                self.take("NULL")
                return ("is-null", left, negated)
            if self.peek("IN"):
                self.take("IN")
                self.take("(")
                values = [self.primary()]
                while self.peek(","):
                    self.take(",")
                    values.append(self.primary())
                self.take(")")
                if left[0] != "identifier" or not all(item[0] == "literal" for item in values):
                    raise ValueError("Unsupported purchase CHECK IN expression.")
                return ("in", left, tuple(sorted(values)))
            if self.peek("operator"):
                operator = self.values[self.index][1]
                if operator in {"=", "!=", "<>", ">", "<", ">=", "<="}:
                    self.take("operator")
                    return ("compare", operator, left, self.arithmetic())
            return left

        def arithmetic(self):
            node = self.term()
            while self.peek("operator") and self.values[self.index][1] in {"+", "-"}:
                node = ("arithmetic", self.take("operator"), node, self.term())
            return node

        def term(self):
            node = self.primary()
            while self.peek("operator") and self.values[self.index][1] in {"*", "/"}:
                node = ("arithmetic", self.take("operator"), node, self.primary())
            return node

        def primary(self):
            if self.peek("("):
                self.take("(")
                node = self.expression()
                self.take(")")
                return node
            if self.peek("identifier"):
                identifier = self.take("identifier")
                if self.peek("("):
                    self.take("(")
                    self.take(")")
                    if identifier.casefold() != "sysutcdatetime":
                        raise ValueError(f"Unsupported purchase CHECK function {identifier!r}.")
                    return ("call", identifier.casefold())
                return ("identifier", identifier)
            if self.peek("literal"):
                return ("literal", self.take("literal"))
            raise ValueError("Unsupported purchase CHECK expression operand.")

    parser = Parser(tokens)
    tree = parser.expression()
    if parser.index != len(tokens):
        raise ValueError("Unsupported trailing tokens in purchase CHECK expression.")
    return repr(tree)


def purchase_index_manifest(sql):
    result = {}
    for unique, name, table, columns, filter_expression in re.findall(
        r"CREATE\s+(UNIQUE\s+)?INDEX\s+\[([^]]+)\]\s+ON\s+\[dbo\]\.\[([^]]+)\]\s*\(([^)]*)\)(?:\s+WHERE\s+([^;]+))?;",
        sql,
        re.I | re.S,
    ):
        if table.casefold() not in TABLES:
            continue
        keys = tuple(
            (column.casefold(), (direction or "ASC").casefold() == "desc")
            for column, direction in re.findall(r"\[([^]]+)\](?:\s+(ASC|DESC))?", columns, re.I)
        )
        filter_present = bool(filter_expression and filter_expression.strip())
        result[name] = (
            table.casefold(),
            bool(unique),
            keys,
            filter_present,
            normalize_purchase_expression(filter_expression) if filter_present else None,
        )
    return result


def purchase_foreign_key_catalog_rows(cur, name, table):
    return cur.execute(
        """SELECT ps.name,pt.name,pc.name,rs.name,rt.name,rc.name,fkc.constraint_column_id,
                  fk.is_disabled,fk.is_not_trusted,fk.delete_referential_action,
                  fk.update_referential_action,fk.is_not_for_replication
           FROM sys.foreign_keys fk
           JOIN sys.foreign_key_columns fkc ON fkc.constraint_object_id=fk.object_id
           JOIN sys.tables pt ON pt.object_id=fkc.parent_object_id
           JOIN sys.schemas ps ON ps.schema_id=pt.schema_id
           JOIN sys.tables rt ON rt.object_id=fkc.referenced_object_id
           JOIN sys.schemas rs ON rs.schema_id=rt.schema_id
           JOIN sys.columns pc ON pc.object_id=fkc.parent_object_id AND pc.column_id=fkc.parent_column_id
           JOIN sys.columns rc ON rc.object_id=fkc.referenced_object_id AND rc.column_id=fkc.referenced_column_id
           WHERE fk.name=? AND fk.parent_object_id=OBJECT_ID(?) ORDER BY fkc.constraint_column_id""",
        name,
        "dbo." + table,
    ).fetchall()


def valid_purchase_foreign_key_rows(rows, expected, table):
    return (
        tuple((str(row[2]).casefold(), str(row[5]).casefold()) for row in rows)
        == tuple(zip(expected[2], expected[4]))
        and all(str(row[0]).casefold() == "dbo" and str(row[1]).casefold() == table for row in rows)
        and all(str(row[3]).casefold() == "dbo" and str(row[4]).casefold() == expected[3] for row in rows)
        and all(int(row[6]) == index for index, row in enumerate(rows, 1))
        and all(not bool(row[7]) and not bool(row[8]) for row in rows)
        and all(int(row[9]) == 0 and int(row[10]) == 0 and not bool(row[11]) for row in rows)
    )


def valid_purchase_default(actual, table, column, expression):
    return (
        actual is not None
        and str(actual[0]).casefold() == table
        and str(actual[1]).casefold() == column
        and normalize_purchase_expression(actual[2]) == expression
    )


def purchase_index_mismatches(name, expected, rows):
    table, unique, expected_keys, filter_present, expected_filter = expected
    actual_keys = tuple(
        (str(row[4]).casefold(), bool(row[7]))
        for row in sorted(rows, key=lambda row: int(row[5] or 0))
        if int(row[5] or 0) > 0
    )
    actual_included = any(bool(row[6]) for row in rows)
    try:
        actual_filter = normalize_purchase_expression(rows[0][3]) if rows and rows[0][3] is not None else None
    except ValueError:
        actual_filter = f"unsupported:{rows[0][3]}" if rows else None
    actual = {
        "unique": bool(rows[0][0]) if rows else None,
        "enabled": not bool(rows[0][1]) if rows else None,
        "filter_present": bool(rows[0][2]) if rows else None,
        "filter": actual_filter,
        "keys": actual_keys,
        "included_columns": actual_included if rows else None,
    }
    wanted = {
        "unique": unique,
        "enabled": True,
        "filter_present": filter_present,
        "filter": expected_filter,
        "keys": expected_keys,
        "included_columns": False,
    }
    return {
        attribute: {"expected": wanted[attribute], "actual": actual[attribute]}
        for attribute in wanted
        if wanted[attribute] != actual[attribute]
    }


def verify_purchase_constraints(cur, sql):
    manifest = purchase_constraint_manifest(sql)
    mismatches = []
    expected_named = {
        (expected[1], name.casefold(), expected[0]) for name, expected in manifest.items()
    }
    parent_ids = ",".join("OBJECT_ID(?)" for _ in TABLES)
    actual_named = {
        (str(table).casefold(), str(name).casefold(), str(type_desc))
        for table, name, type_desc in cur.execute(
            f"""SELECT OBJECT_NAME(parent_object_id),name,type_desc FROM sys.objects
                WHERE parent_object_id IN ({parent_ids}) AND type IN ('F','UQ','C','D')""",
            *["dbo." + table for table in TABLES],
        ).fetchall()
    }
    if actual_named != expected_named:
        mismatches.append(
            f"constraint inventory missing={sorted(expected_named - actual_named)}, "
            f"extra={sorted(actual_named - expected_named)}"
        )
    for name, expected in manifest.items():
        table = expected[1]
        if expected[0] == "FOREIGN_KEY_CONSTRAINT":
            rows = purchase_foreign_key_catalog_rows(cur, name, table)
            if not valid_purchase_foreign_key_rows(rows, expected, table):
                mismatches.append(
                    f"foreign key dbo.{table}.{name} ownership, columns, target, order, trust or actions differ"
                )
        elif expected[0] == "UNIQUE_CONSTRAINT":
            rows = cur.execute(
                """SELECT OBJECT_NAME(k.parent_object_id),c.name,ic.key_ordinal,i.is_unique,i.is_disabled,i.has_filter
                   FROM sys.key_constraints k
                   JOIN sys.indexes i ON i.object_id=k.parent_object_id AND i.index_id=k.unique_index_id
                   JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id
                   JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id
                   WHERE k.name=? AND k.parent_object_id=OBJECT_ID(?) AND ic.key_ordinal>0 ORDER BY ic.key_ordinal""",
                name,
                "dbo." + table,
            ).fetchall()
            valid = (
                tuple((str(row[1]).casefold(), int(row[2])) for row in rows)
                == tuple((column, ordinal) for ordinal, column in enumerate(expected[2], 1))
                and all(str(row[0]).casefold() == table and bool(row[3]) and not bool(row[4]) and not bool(row[5]) for row in rows)
            )
            if not valid:
                mismatches.append(f"unique constraint dbo.{table}.{name} ownership, keys, order or status differ")
        elif expected[0] == "CHECK_CONSTRAINT":
            actual_definition = cur.execute(
                "SELECT OBJECT_NAME(parent_object_id),definition,is_disabled,is_not_trusted "
                "FROM sys.check_constraints WHERE name=? AND parent_object_id=OBJECT_ID(?)",
                name,
                "dbo." + table,
            ).fetchone()
            try:
                valid = (
                    actual_definition is not None
                    and str(actual_definition[0]).casefold() == table
                    and normalize_purchase_expression(actual_definition[1]) == expected[2]
                    and not bool(actual_definition[2])
                    and not bool(actual_definition[3])
                )
            except ValueError:
                valid = False
            if not valid:
                mismatches.append(
                    f"check constraint dbo.{table}.{name} definition, ownership, enabled or trusted status differs"
                )
        elif expected[0] == "DEFAULT_CONSTRAINT":
            actual_default = cur.execute(
                """SELECT OBJECT_NAME(d.parent_object_id),c.name,d.definition
                   FROM sys.default_constraints d JOIN sys.columns c
                     ON c.object_id=d.parent_object_id AND c.column_id=d.parent_column_id
                   WHERE d.name=? AND d.parent_object_id=OBJECT_ID(?)""",
                name,
                "dbo." + table,
            ).fetchone()
            try:
                valid = valid_purchase_default(actual_default, table, expected[2], expected[3])
            except ValueError:
                valid = False
            if not valid:
                mismatches.append(f"default dbo.{table}.{name} column, expression or ownership differs")

    primary = cur.execute(
        f"""SELECT OBJECT_NAME(k.parent_object_id),c.name,ic.key_ordinal,i.is_unique,i.is_disabled
            FROM sys.key_constraints k JOIN sys.indexes i
              ON i.object_id=k.parent_object_id AND i.index_id=k.unique_index_id
            JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id
            JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id
            WHERE k.type='PK' AND k.parent_object_id IN ({parent_ids}) AND ic.key_ordinal>0
            ORDER BY OBJECT_NAME(k.parent_object_id),ic.key_ordinal""",
        *["dbo." + table for table in TABLES],
    ).fetchall()
    primary_by_table = {}
    for table, column, ordinal, unique, disabled in primary:
        primary_by_table.setdefault(str(table).casefold(), []).append(
            (str(column).casefold(), int(ordinal), bool(unique), bool(disabled))
        )
    if primary_by_table != {table: [("id", 1, True, False)] for table in TABLES}:
        mismatches.append(f"primary key inventory differs: {primary_by_table}")

    index_manifest = purchase_index_manifest(sql)
    actual_indexes = {
        (str(table).casefold(), str(name).casefold())
        for table, name in cur.execute(
            f"""SELECT OBJECT_NAME(i.object_id),i.name FROM sys.indexes i
                WHERE i.object_id IN ({parent_ids}) AND i.index_id>0
                  AND NOT EXISTS (SELECT 1 FROM sys.key_constraints k
                                  WHERE k.parent_object_id=i.object_id AND k.unique_index_id=i.index_id)""",
            *["dbo." + table for table in TABLES],
        ).fetchall()
    }
    expected_indexes = {(value[0], name.casefold()) for name, value in index_manifest.items()}
    if actual_indexes != expected_indexes:
        mismatches.append(
            f"index inventory missing={sorted(expected_indexes - actual_indexes)}, "
            f"extra={sorted(actual_indexes - expected_indexes)}"
        )
    for name, expected in index_manifest.items():
        table = expected[0]
        rows = cur.execute(
            """SELECT i.is_unique,i.is_disabled,i.has_filter,i.filter_definition,c.name,ic.key_ordinal,
                      ic.is_included_column,ic.is_descending_key
               FROM sys.indexes i LEFT JOIN sys.index_columns ic
                 ON ic.object_id=i.object_id AND ic.index_id=i.index_id
               LEFT JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id
               WHERE i.object_id=OBJECT_ID(?) AND i.name=? ORDER BY ic.index_column_id""",
            "dbo." + table,
            name,
        ).fetchall()
        differences = purchase_index_mismatches(name, expected, rows)
        if differences:
            mismatches.append(f"index dbo.{table}.{name} attributes={differences}")

    require(not mismatches, "Purchase constraint/index drift: " + "; ".join(mismatches))


def verify_purchase_triggers(cur):
    expected = {
        ("dbo", "purchase_order_item", "trg_purchase_order_item_immutable"),
        ("dbo", "purchase_order", "trg_purchase_order_snapshot_immutable"),
        ("dbo", "purchase_order", "trg_purchase_order_no_delete"),
    }
    rows = cur.execute(
        f"""SELECT s.name,t.name,tr.name,tr.is_disabled,OBJECT_SCHEMA_NAME(tr.object_id),
                   OBJECT_DEFINITION(tr.object_id)
            FROM sys.triggers tr JOIN sys.tables t ON t.object_id=tr.parent_id
            JOIN sys.schemas s ON s.schema_id=t.schema_id
            WHERE tr.parent_id IN ({','.join('OBJECT_ID(?)' for _ in TABLES)})""",
        *["dbo." + table for table in TABLES],
    ).fetchall()
    actual = {
        (str(schema).casefold(), str(table).casefold(), str(name).casefold())
        for schema, table, name, _disabled, _trigger_schema, _definition in rows
    }
    mismatches = []
    if actual != expected:
        mismatches.append(
            f"trigger inventory missing={sorted(expected - actual)}, extra={sorted(actual - expected)}"
        )
    for schema, table, name, disabled, trigger_schema, definition in rows:
        key = (str(schema).casefold(), str(table).casefold(), str(name).casefold())
        if key in expected and (
            bool(disabled) or str(trigger_schema).casefold() != "dbo" or definition is None
        ):
            mismatches.append(f"trigger dbo.{table}.{name} is disabled or has invalid ownership/definition")
    require(not mismatches, "Purchase trigger drift: " + "; ".join(mismatches))


def purchase_schema_diagnostics(cur, sql):
    mismatches = []
    for label, check in (
        ("columns", lambda: verify_purchase_columns(cur, sql)),
        ("constraints/defaults/indexes", lambda: verify_purchase_constraints(cur, sql)),
        ("triggers", lambda: verify_purchase_triggers(cur)),
    ):
        try:
            check()
        except RuntimeError as exc:
            mismatches.append(f"{label}: {exc}")
    return mismatches


def diagnose_purchase_schema(conn):
    sql = (DB_DIR / "migrations" / "2026_12_02_purchase_orders.sql").read_text(encoding="utf-8-sig")
    mismatches = purchase_schema_diagnostics(conn.cursor(), sql)
    report = {
        "status": "PURCHASE_SCHEMA_DIAGNOSTIC_FAIL" if mismatches else "PURCHASE_SCHEMA_DIAGNOSTIC_PASS",
        "mismatches": mismatches,
        "writes_performed": False,
        "quiz_scan_performed": False,
    }
    print(json.dumps(report, sort_keys=True), flush=True)
    require(not mismatches, "Purchase schema diagnostic found mismatches; no database changes were made.")
    return report


LEGACY_SCHEMA_EXCEPTIONS = {
    "quiz_answer",
    "capacity_old",
    "schema_migrations",
    CAPACITY_EVIDENCE_TABLE,
    CAPACITY_BASELINE_TABLE,
    LEGACY_EVIDENCE_TABLE,
    SETTING_REPAIR_EVIDENCE_TABLE,
    "account_reconciliation_archive",
    "account_reconciliation_evidence",
}


def fresh_schema_column_manifest():
    from helper.db.db_creator import DEFAULT_TABLES, TABLE_DEFINITIONS

    manifest = {}
    column_pattern = re.compile(
        r"^\s*(?:\[([^]]+)\]|([A-Za-z_][A-Za-z0-9_]*))\s+"
        r"(INT|INTEGER|VARCHAR|NVARCHAR|BIT|DATETIME|DATETIME2|FLOAT|TEXT|DECIMAL|DATE|VARBINARY|CHAR|NCHAR|BIGINT)"
        r"\b(?:\((MAX|\d+(?:,\s*\d+)?)\))?.*$",
        re.I,
    )
    for table in DEFAULT_TABLES:
        ddl = TABLE_DEFINITIONS[table]
        match = re.search(r"CREATE\s+TABLE\s+\[?([A-Za-z_][A-Za-z0-9_]*)\]?\s*\((.*)\n\s*\)", ddl, re.I | re.S)
        require(
            match is not None and match.group(1).casefold() == table.casefold(),
            f"Fresh schema DDL for {table} is unparseable.",
        )
        columns = {}
        for line in match.group(2).splitlines():
            parsed = column_pattern.match(line)
            if not parsed:
                continue
            name, bare_name, type_name, size = parsed.groups()
            column_name = name or bare_name
            is_identity = bool(re.search(r"\bIDENTITY\s*\(", line, re.I))
            nullable = not bool(re.search(r"\bNOT\s+NULL\b|\bPRIMARY\s+KEY\b", line, re.I) or is_identity)
            if type_name.casefold() == "datetime2" and size is None:
                size = "7"
            columns[column_name.casefold()] = (
                type_name.casefold(),
                normalize_declared_size(size),
                nullable,
                is_identity,
            )
        require(columns, f"Fresh schema DDL for {table} has no parsed columns.")
        manifest[table.casefold()] = columns
    return manifest


def normalize_declared_size(size):
    return re.sub(r"\s+", "", size).casefold() if size is not None else None


def physical_column_signature(type_name, max_length, precision, scale, nullable):
    type_name = str(type_name).casefold()
    if type_name in {"nvarchar", "nchar"}:
        size = "max" if max_length == -1 else str(max_length // 2)
    elif type_name in {"varchar", "char", "varbinary", "binary"}:
        size = "max" if max_length == -1 else str(max_length)
    elif type_name in {"decimal", "numeric"}:
        size = f"{precision},{scale}"
    elif type_name in {"datetime2", "time", "datetimeoffset"}:
        size = str(scale)
    else:
        size = None
    return type_name, size, bool(nullable)


def physical_creator_column_signature(type_name, max_length, precision, scale, nullable, is_identity):
    return (*physical_column_signature(type_name, max_length, precision, scale, nullable), bool(is_identity))


def verify_fresh_schema_parity(cur):
    manifest = fresh_schema_column_manifest()
    actual_tables = {
        str(row[0]).casefold()
        for row in cur.execute("SELECT name FROM sys.tables WHERE schema_id=SCHEMA_ID('dbo')").fetchall()
    }
    from games.install import expected_tables as game_tables

    # The student games are installed separately (docs/GAMES.md), before or after a refresh.
    expected_tables = set(manifest) | set(TABLES) | LEGACY_SCHEMA_EXCEPTIONS | set(game_tables())
    missing = set(manifest) - actual_tables
    extras = {
        table
        for table in actual_tables - expected_tables
        if table not in LEGACY_SCHEMA_EXCEPTIONS and not table.endswith("_old")
    }
    require(not missing, f"Migrated schema is missing fresh-creator tables: {sorted(missing)}")
    require(not extras, f"Unexpected migrated tables outside documented legacy exceptions: {sorted(extras)}")
    verify_setting_repair_evidence_schema(cur)
    for table, expected_columns in manifest.items():
        rows = cur.execute(
            """SELECT c.name, TYPE_NAME(c.user_type_id), c.max_length, c.precision, c.scale, c.is_nullable,
                      c.is_identity
               FROM sys.columns c WHERE c.object_id=OBJECT_ID(?)""",
            "dbo." + table,
        ).fetchall()
        actual_columns = {
            str(name).casefold(): physical_creator_column_signature(
                type_name, max_length, precision, scale, nullable, identity
            )
            for name, type_name, max_length, precision, scale, nullable, identity in rows
        }
        unexpected_columns = set(actual_columns) - set(expected_columns)
        if table not in LEGACY_SCHEMA_EXCEPTIONS:
            require(
                not unexpected_columns,
                f"Migrated dbo.{table} has undocumented extra columns: {sorted(unexpected_columns)}",
            )
        mismatches = {
            name: (signature, actual_columns.get(name))
            for name, signature in expected_columns.items()
            if actual_columns.get(name) != signature
        }
        require(not mismatches, f"Migrated dbo.{table} differs from fresh db_creator schema: {mismatches}")


def verify_setting_repair_evidence_schema(cur):
    table = SETTING_REPAIR_EVIDENCE_TABLE
    table_id = cur.execute("SELECT OBJECT_ID(N'dbo.reviewed_setting_repair_evidence',N'U')").fetchone()[0]
    require(table_id is not None, "Migration-internal setting preservation evidence table is missing.")
    columns = cur.execute(
        """SELECT c.name,TYPE_NAME(c.user_type_id),c.max_length,c.is_nullable,c.is_identity,
                  c.is_computed,c.default_object_id,c.column_id
           FROM sys.columns c WHERE c.object_id=? ORDER BY c.column_id""",
        table_id,
    ).fetchall()
    expected_columns = (
        ("evidence_id", "tinyint", 1, False, False, False, 0, 1),
        ("historical_rows", "bigint", 8, False, False, False, 0, 2),
        ("historical_sha256", "char", 64, False, False, False, 0, 3),
    )
    normalized_columns = tuple(
        (
            str(name).casefold(),
            str(type_name).casefold(),
            int(max_length),
            bool(nullable),
            bool(identity),
            bool(computed),
            int(default_id),
            int(ordinal),
        )
        for name, type_name, max_length, nullable, identity, computed, default_id, ordinal in columns
    )
    require(
        normalized_columns == expected_columns,
        "Migration-internal setting evidence columns differ from the required catalog shape.",
    )
    primary = cur.execute(
        """SELECT k.name,c.name,ic.key_ordinal,i.is_unique,i.is_disabled
           FROM sys.key_constraints k
           JOIN sys.indexes i ON i.object_id=k.parent_object_id AND i.index_id=k.unique_index_id
           JOIN sys.index_columns ic ON ic.object_id=i.object_id AND ic.index_id=i.index_id
           JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id
           WHERE k.parent_object_id=? AND k.type=N'PK' AND ic.key_ordinal>0
           ORDER BY ic.key_ordinal""",
        table_id,
    ).fetchall()
    require(
        len(primary) == 1
        and tuple(str(item).casefold() for item in primary[0][:2])
        == ("pk_reviewed_setting_repair_evidence", "evidence_id")
        and int(primary[0][2]) == 1
        and bool(primary[0][3])
        and not bool(primary[0][4]),
        "Migration-internal setting evidence primary key differs from the required catalog shape.",
    )
    indexes = cur.execute(
        "SELECT COUNT(*) FROM sys.indexes WHERE object_id=? AND index_id>0 AND is_hypothetical=0", table_id
    ).fetchone()[0]
    require(int(indexes) == 1, "Migration-internal setting evidence has unexpected indexes.")
    constraints = cur.execute(
        """SELECT name,definition,is_disabled,is_not_trusted
           FROM sys.check_constraints WHERE parent_object_id=? ORDER BY name""",
        table_id,
    ).fetchall()
    normalize = lambda value: re.sub(r"[\[\]()]|\s+", "", str(value)).casefold()
    actual_constraints = {
        str(name).casefold(): (normalize(definition), bool(disabled), bool(untrusted))
        for name, definition, disabled, untrusted in constraints
    }
    require(
        actual_constraints
        == {
            "ck_reviewed_setting_repair_evidence_id": ("evidence_id=1", False, False),
            "ck_reviewed_setting_repair_evidence_rows": ("historical_rows>=0", False, False),
        },
        "Migration-internal setting evidence check constraints differ from the required catalog shape.",
    )
    require(
        not cur.execute(
            "SELECT 1 FROM sys.foreign_keys WHERE parent_object_id=? OR referenced_object_id=?", table_id, table_id
        ).fetchall()
        and not cur.execute("SELECT 1 FROM sys.triggers WHERE parent_id=?", table_id).fetchall(),
        "Migration-internal setting evidence has unexpected foreign keys or triggers.",
    )
    return table


def digest_records(rows):
    digest = hashlib.sha256()
    count = 0
    for row in rows:
        digest.update(json.dumps(tuple(row), ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8"))
        digest.update(b"\n")
        count += 1
    return count, digest.hexdigest()


def digest_cursor(cur, sql, *params):
    cur.execute(sql, *params)
    digest = hashlib.sha256()
    count = 0
    while rows := cur.fetchmany(10000):
        for row in rows:
            digest.update(
                json.dumps(tuple(row), ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
            )
            digest.update(b"\n")
            count += 1
    return count, digest.hexdigest()


def reviewed_phone_inventory(rows):
    """Return exact duplicate account groups and a private digest of phone inventory."""
    from collections import defaultdict

    grouped = defaultdict(list)
    digest_rows = []
    for phone, user_id in rows:
        grouped[str(phone)].append(int(user_id))
        digest_rows.append((str(phone), int(user_id)))
    groups = {tuple(sorted(ids)) for ids in grouped.values() if len(ids) > 1}
    return groups, digest_records(sorted(digest_rows))


def validate_legacy_duplicate_inventory(phone_groups, setting_groups, *, compatibility_enabled):
    """Default strict behavior; rehearsal mode accepts only the supplied reviewed inventories."""
    if not compatibility_enabled:
        require(not phone_groups and not setting_groups, "Duplicate phone/settings groups require explicit review.")
        return "PRODUCTION_READY"
    require(
        phone_groups == EXPECTED_INITIAL_PHONE_GROUPS,
        "Legacy rehearsal phone duplicate inventory differs from reviewed groups.",
    )
    require(
        setting_groups == {EXPECTED_SETTING_GROUP},
        "Legacy rehearsal setting duplicate inventory differs from the reviewed pair.",
    )
    return "REHEARSAL_WITH_LEGACY_EXCEPTIONS"


def validate_post_account_inventory(phone_groups, setting_groups, *, compatibility_enabled):
    if not compatibility_enabled:
        require(
            not phone_groups and not setting_groups,
            "Strict post-reconciliation inventory contains unresolved duplicate keys.",
        )
        return "PRODUCTION_READY"
    require(
        phone_groups == EXPECTED_PHONE_GROUPS,
        "Post-reconciliation phone groups differ from the two protected legacy exceptions.",
    )
    require(
        setting_groups == {EXPECTED_SETTING_GROUP},
        "The exact reviewed setting pair must remain for the guarded setting repair.",
    )
    return "REHEARSAL_WITH_LEGACY_EXCEPTIONS"


def legacy_duplicate_snapshot(cur):
    phone_rows = cur.execute(
        "SELECT phone,user_id FROM dbo.users WHERE phone IS NOT NULL ORDER BY phone,user_id"
    ).fetchall()
    phone_groups, phone_digest = reviewed_phone_inventory(phone_rows)
    account_digest = digest_cursor(cur, "SELECT user_id,phone,password,role FROM dbo.users ORDER BY user_id")
    setting_columns = {
        str(row[0]).casefold()
        for row in cur.execute(
            "SELECT name FROM sys.columns WHERE object_id=OBJECT_ID(N'dbo.setting') ORDER BY column_id"
        ).fetchall()
    }
    require(
        {"setting_id", "user_id", "quiz_id", "description", "voice", "editor_id"} <= setting_columns,
        "Legacy dbo.setting lacks columns required to inspect the reviewed duplicate.",
    )
    package_projection = "package_name" if "package_name" in setting_columns else "CAST('AG' AS varchar(25))"
    package_group = "package_name," if "package_name" in setting_columns else ""
    created_projection = "created_time" if "created_time" in setting_columns else "CAST(NULL AS datetime)"
    edited_projection = "edited_time" if "edited_time" in setting_columns else "CAST(NULL AS datetime)"
    setting_rows = cur.execute(
        "SELECT setting_id,user_id,"
        f"{package_projection} AS package_name,quiz_id,description,voice,editor_id,"
        f"{created_projection} AS created_time,{edited_projection} AS edited_time "
        "FROM dbo.setting ORDER BY setting_id"
    ).fetchall()
    dup_rows = cur.execute(
        "SELECT user_id,"
        f"{package_projection} AS package_name,quiz_id,COUNT_BIG(*) FROM dbo.setting "
        f"GROUP BY user_id,{package_group}quiz_id HAVING COUNT_BIG(*)>1"
    ).fetchall()
    setting_groups = set()
    for uid, package, quiz, _ in dup_rows:
        ids = tuple(int(row[0]) for row in setting_rows if row[1] == uid and row[2] == package and row[3] == quiz)
        setting_groups.add((uid, package, quiz, ids))
    return {
        "phone_groups": phone_groups,
        "phone_inventory": phone_digest,
        "phone_account_inventory": account_digest,
        "setting_groups": setting_groups,
        "setting_rows": setting_rows,
        "setting_inventory": digest_records(setting_rows),
    }


def validate_setting_repair_snapshot(snapshot):
    group = snapshot["setting_groups"]
    require(group == {EXPECTED_SETTING_GROUP}, "Reviewed setting key/IDs changed; stop for manual review.")
    rows = [row for row in snapshot["setting_rows"] if _is_reviewed_setting_row(row)]
    require(
        len(rows) == 2 and {int(row[0]) for row in rows} == {1072, 1073},
        "Reviewed setting pair is incomplete or has unexpected rows.",
    )
    reviewed_setting_repair_plan(rows)
    survivor = next(row for row in rows if int(row[0]) == 1072)
    return digest_records([tuple(survivor)])


def reviewed_setting_repair_plan(rows, dependencies=()):
    """Plan the sole reviewed deletion only after content and dependency checks."""
    normalized = sorted((int(row[0]), int(row[1]), str(row[2]), int(row[3]), row[4], row[5], row[6]) for row in rows)
    require(len(normalized) == 2, "Reviewed setting repair requires exactly two rows.")
    require(
        {(row[0], row[1], row[2], row[3]) for row in normalized} == {(1072, 4768, "AG", 3), (1073, 4768, "AG", 3)},
        "Reviewed setting IDs/key differ; stop for manual review.",
    )
    require(normalized[0][4:] == normalized[1][4:], "Reviewed setting content differs; stop for manual review.")
    require(not dependencies, "Setting references or dependencies require manual review.")
    return {"keep_id": 1072, "delete_id": 1073, "key": (4768, "AG", 3)}


def reviewed_setting_source_digest(snapshot):
    rows = [row for row in snapshot["setting_rows"] if _is_reviewed_setting_row(row)]
    return digest_records(rows)


def _is_reviewed_setting_row(row):
    return len(row) >= 4 and row[1] == 4768 and row[2] == "AG" and row[3] == 3


def setting_pair_after_snapshot(cur):
    row = cur.execute(
        "SELECT setting_id,user_id,package_name,quiz_id,description,voice,editor_id,created_time,edited_time "
        "FROM dbo.setting WHERE setting_id=1072"
    ).fetchone()
    require(row is not None and tuple(row[1:4]) == (4768, "AG", 3), "Reviewed setting survivor changed or is missing.")
    return digest_records([tuple(row)])


def setting_full_snapshot(cur):
    return digest_cursor(
        cur,
        "SELECT setting_id,user_id,package_name,quiz_id,description,voice,editor_id,created_time,edited_time "
        "FROM dbo.setting ORDER BY setting_id",
    )


def validate_legacy_post_migration_snapshot(cur, snapshot, compatibility_enabled):
    groups, phones = reviewed_phone_inventory(
        cur.execute("SELECT phone,user_id FROM dbo.users WHERE phone IS NOT NULL ORDER BY phone,user_id").fetchall()
    )
    require(groups == snapshot["phone_groups"], "Phone duplicate account groups changed during migration.")
    require(phones == snapshot["phone_inventory"], "Phone values or user membership changed during migration.")
    accounts = digest_cursor(cur, "SELECT user_id,phone,password,role FROM dbo.users ORDER BY user_id")
    require(accounts == snapshot["phone_account_inventory"], "User credentials or roles changed during migration.")
    if compatibility_enabled:
        expected_survivor = validate_setting_repair_snapshot(snapshot)
        require(
            setting_pair_after_snapshot(cur) == expected_survivor,
            "Reviewed setting survivor differs from the original identical pair.",
        )
    else:
        require(not snapshot["setting_groups"], "Strict rebuild began with duplicate setting groups.")
    require(
        not cur.execute(
            "SELECT 1 FROM dbo.setting GROUP BY user_id,package_name,quiz_id HAVING COUNT_BIG(*)>1"
        ).fetchall(),
        "Duplicate setting keys remain after repair.",
    )


def verify_legacy_evidence(cur, *, require_row=True):
    require(exists(cur, LEGACY_EVIDENCE_TABLE), "Durable legacy exception evidence is missing.")
    columns = {
        str(name).casefold(): (str(type_name).casefold(), int(max_length), bool(nullable))
        for name, type_name, max_length, nullable in cur.execute(
            "SELECT c.name,TYPE_NAME(c.user_type_id),c.max_length,c.is_nullable "
            "FROM sys.columns c WHERE c.object_id=OBJECT_ID(N'dbo.rebuild_legacy_evidence')"
        ).fetchall()
    }
    checks = cur.execute(
        "SELECT definition,is_disabled,is_not_trusted FROM sys.check_constraints "
        "WHERE parent_object_id=OBJECT_ID(N'dbo.rebuild_legacy_evidence')"
    ).fetchall()
    primary = cur.execute(
        """SELECT c.name,i.is_disabled FROM sys.key_constraints k
           JOIN sys.index_columns ic ON ic.object_id=k.parent_object_id AND ic.index_id=k.unique_index_id
           JOIN sys.indexes i ON i.object_id=k.parent_object_id AND i.index_id=k.unique_index_id
           JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id
           WHERE k.parent_object_id=OBJECT_ID(N'dbo.rebuild_legacy_evidence') AND k.type='PK'
             AND ic.key_ordinal>0 ORDER BY ic.key_ordinal"""
    ).fetchall()
    require(
        len(checks) == 1
        and validate_legacy_evidence_schema(
            columns,
            checks[0][0],
            tuple(str(item[0]).casefold() for item in primary),
            check_enabled=not bool(checks[0][1]),
            check_trusted=not bool(checks[0][2]),
            pk_enabled=bool(primary) and not any(bool(item[1]) for item in primary),
        ),
        "Durable legacy evidence table schema differs from the expected private digest inventory.",
    )
    if not require_row:
        return None
    require(
        int(scalar(cur, f"SELECT COUNT_BIG(*) FROM dbo.{LEGACY_EVIDENCE_TABLE}")) == 1
        and int(scalar(cur, f"SELECT COUNT_BIG(*) FROM dbo.{LEGACY_EVIDENCE_TABLE} WHERE evidence_id=1")) == 1,
        "Durable legacy evidence must contain exactly the single reviewed evidence_id=1 row.",
    )
    row = cur.execute(
        "SELECT compatibility_mode,phone_group_count,phone_account_count,phone_rows,phone_hash,"
        "account_rows,account_hash,setting_repair_count,setting_survivor_rows,setting_survivor_hash,"
        "setting_source_rows,setting_source_hash,setting_rows,setting_hash "
        "FROM dbo.rebuild_legacy_evidence WHERE evidence_id=1"
    ).fetchone()
    require(row is not None, "Durable legacy exception evidence row is missing.")
    actual_groups, actual_phone_digest = reviewed_phone_inventory(
        cur.execute("SELECT phone,user_id FROM dbo.users WHERE phone IS NOT NULL ORDER BY phone,user_id").fetchall()
    )
    require(
        not actual_groups or actual_groups == EXPECTED_PHONE_GROUPS, "Phone duplicate groups changed after rebuild."
    )
    require(
        actual_phone_digest == (int(row[3]), str(row[4]).strip().casefold()),
        "Phone inventory changed after the completed rebuild.",
    )
    account_digest = digest_cursor(cur, "SELECT user_id,phone,password,role FROM dbo.users ORDER BY user_id")
    require(
        account_digest == (int(row[5]), str(row[6]).strip().casefold()),
        "Reviewed account identity, role, or credential values changed after rebuild.",
    )
    require(
        setting_full_snapshot(cur) == (int(row[12]), str(row[13]).strip().casefold()),
        "Setting rows changed after the completed rebuild.",
    )
    if bool(row[0]):
        require(
            actual_groups == EXPECTED_PHONE_GROUPS, "Rehearsal phone exceptions no longer match reviewed inventory."
        )
        require(
            int(row[1]) == len(EXPECTED_PHONE_GROUPS) and int(row[2]) == sum(map(len, EXPECTED_PHONE_GROUPS)),
            "Durable phone exception counts differ from the approved inventory.",
        )
        require(int(row[7]) == 1, "Reviewed setting repair evidence is missing.")
        require(
            int(row[10]) == 2 and len(str(row[11]).strip()) == 64,
            "Durable source digest for both reviewed setting rows is missing.",
        )
        archived_setting_rows = reviewed_setting_archive_rows(cur)
        require(
            digest_records(list(archived_setting_rows)) == (int(row[10]), str(row[11]).strip().casefold()),
            "Archived setting 1073 and surviving setting 1072 do not match durable pre-repair source evidence.",
        )
        require(
            re.fullmatch(r"[0-9a-f]{64}", str(row[11]).strip().casefold()) is not None,
            "Durable reviewed setting digest is malformed.",
        )
        require(
            setting_pair_after_snapshot(cur) == (int(row[8]), str(row[9]).strip().casefold()),
            "Reviewed setting survivor evidence differs.",
        )
        if TARGET == "AGB2B_COPY":
            return "FINAL_COPY_PASS_WITH_REVIEWED_PHONE_EXCEPTIONS"
        return "REHEARSAL_PASS_WITH_LEGACY_EXCEPTIONS"
    require(
        not actual_groups and int(row[1]) == 0 and int(row[7]) == 0 and int(row[10]) == 0,
        "Strict rebuild evidence contains legacy uniqueness exceptions.",
    )
    return "PRODUCTION_READY_VERIFICATION"


def verify_setting_old_repair_evidence(cur):
    verify_setting_repair_evidence_schema(cur)
    validate_setting_old_identity_exception(cur)
    evidence = cur.execute(
        "SELECT evidence_id,historical_rows,historical_sha256 "
        "FROM dbo.reviewed_setting_repair_evidence ORDER BY evidence_id"
    ).fetchall()
    require(len(evidence) == 1, "Exactly one historical setting preservation record is required.")
    evidence_id, expected_rows, expected_hash = evidence[0]
    current = cur.execute(
        """SELECT COUNT_BIG(*),
                  CONVERT(char(64),HASHBYTES('SHA2_256',CONVERT(varbinary(max),
                    COALESCE((SELECT * FROM dbo.setting_old ORDER BY setting_id
                              FOR JSON PATH, INCLUDE_NULL_VALUES),N'[]'))),2)
           FROM dbo.setting_old"""
    ).fetchone()
    current_rows = int(current[0])
    current_hash = str(current[1]).strip().casefold()
    require(
        int(evidence_id) == 1
        and current_rows == int(expected_rows)
        and current_hash == str(expected_hash).strip().casefold()
        and re.fullmatch(r"[0-9a-f]{64}", str(expected_hash).strip().casefold()) is not None,
        "Historical setting_old row count or content differs from committed repair evidence.",
    )
    return current_rows, current_hash


def save_legacy_evidence(conn, snapshot, compatibility_enabled):
    cur = conn.cursor()
    try:
        cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        cur.execute("BEGIN TRANSACTION")
        existing = cur.execute("SELECT COUNT_BIG(*) FROM dbo.rebuild_legacy_evidence").fetchone()[0]
        if existing:
            require(bool(verify_legacy_evidence(cur)), "Existing durable legacy evidence failed verification.")
            cur.execute("COMMIT TRANSACTION")
            return
        post_setting = setting_full_snapshot(cur)
        survivor = setting_pair_after_snapshot(cur) if compatibility_enabled else (0, hashlib.sha256(b"").hexdigest())
        cur.execute(
            """INSERT INTO dbo.rebuild_legacy_evidence
               (evidence_id,compatibility_mode,phone_group_count,phone_account_count,phone_rows,phone_hash,
                account_rows,account_hash,setting_repair_count,setting_survivor_rows,setting_survivor_hash,
                setting_source_rows,setting_source_hash,setting_rows,setting_hash)
               VALUES (1,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            int(compatibility_enabled),
            len(snapshot["phone_groups"]),
            sum(map(len, snapshot["phone_groups"])),
            snapshot["phone_inventory"][0],
            snapshot["phone_inventory"][1],
            snapshot["phone_account_inventory"][0],
            snapshot["phone_account_inventory"][1],
            int(compatibility_enabled),
            survivor[0],
            survivor[1],
            reviewed_setting_source_digest(snapshot)[0] if compatibility_enabled else 0,
            reviewed_setting_source_digest(snapshot)[1] if compatibility_enabled else hashlib.sha256(b"").hexdigest(),
            post_setting[0],
            post_setting[1],
        )
        verify_legacy_evidence(cur)
        cur.execute("COMMIT TRANSACTION")
    except BaseException:
        try:
            cur.execute("IF XACT_STATE() <> 0 ROLLBACK TRANSACTION")
        except Exception:
            pass
        raise
    finally:
        cur.close()


def capacity_evidence(cur):
    queries = (
        ("capacity", "SELECT capacity_id,user_id FROM dbo.capacity ORDER BY capacity_id"),
        (
            "packages",
            "SELECT capacity_package_id,capacity_id,user_id,package_name,allowed,used,total_allowed "
            "FROM dbo.capacity_package ORDER BY capacity_package_id",
        ),
        (
            "audit",
            "SELECT id,user_id,capacity_id,capacity_package_id,package_name,allowed,used,[change],created_time,edited_time "
            "FROM dbo.capacity_logs ORDER BY id",
        ),
    )
    evidence = {name: digest_cursor(cur, sql) for name, sql in queries}
    package_values = ",".join("(?)" for _ in PSY)
    for key, roles, role_sql in (
        ("ins_ocon_grants", ("ins", "ocon"), "u.role IN (?,?)"),
        ("sch_grants", ("sch",), "u.role=?"),
    ):
        sql = f"""SELECT u.user_id,q.package_name,p.capacity_package_id,p.allowed,p.used,
                         latest.id,latest.[change],latest.allowed,latest.used,latest.created_time,latest.edited_time
                  FROM dbo.users u CROSS JOIN (VALUES {package_values}) q(package_name)
                  LEFT JOIN dbo.capacity_package p ON p.user_id=u.user_id AND p.package_name=q.package_name
                  OUTER APPLY (SELECT TOP (1) l.id,l.[change],l.allowed,l.used,l.created_time,l.edited_time FROM dbo.capacity_logs l
                               WHERE l.user_id=u.user_id AND l.package_name=q.package_name ORDER BY l.id DESC) latest
                  WHERE {role_sql} ORDER BY u.user_id,q.package_name"""
        evidence[key] = digest_cursor(cur, sql, *PSY, *roles)
    return evidence


def capacity_evidence_matches(stored, current):
    return stored == current


def validate_capacity_evidence_schema(
    columns, check_definition, primary_key, *, check_enabled, check_trusted, pk_enabled
):
    expected = {
        "evidence_id": ("tinyint", 1, False),
        "capacity_rows": ("bigint", 8, False),
        "capacity_hash": ("char", 64, False),
        "package_rows": ("bigint", 8, False),
        "package_hash": ("char", 64, False),
        "audit_rows": ("bigint", 8, False),
        "audit_hash": ("char", 64, False),
        "ins_ocon_grant_rows": ("bigint", 8, False),
        "ins_ocon_grant_hash": ("char", 64, False),
        "sch_grant_rows": ("bigint", 8, False),
        "sch_grant_hash": ("char", 64, False),
    }
    normalize = lambda value: re.sub(r"[\[\]()]|\s+", "", str(value)).casefold()
    return (
        columns == expected
        and tuple(primary_key) == ("evidence_id",)
        and check_definition is not None
        and normalize(check_definition) == "evidence_id=1"
        and check_enabled
        and check_trusted
        and pk_enabled
    )


def validate_legacy_evidence_schema(
    columns, check_definition, primary_key, *, check_enabled, check_trusted, pk_enabled
):
    expected = {
        "evidence_id": ("tinyint", 1, False),
        "compatibility_mode": ("bit", 1, False),
        "phone_group_count": ("bigint", 8, False),
        "phone_account_count": ("bigint", 8, False),
        "phone_rows": ("bigint", 8, False),
        "phone_hash": ("char", 64, False),
        "account_rows": ("bigint", 8, False),
        "account_hash": ("char", 64, False),
        "setting_repair_count": ("bigint", 8, False),
        "setting_survivor_rows": ("bigint", 8, False),
        "setting_survivor_hash": ("char", 64, False),
        "setting_source_rows": ("bigint", 8, False),
        "setting_source_hash": ("char", 64, False),
        "setting_rows": ("bigint", 8, False),
        "setting_hash": ("char", 64, False),
    }
    normalize = lambda value: re.sub(r"[\[\]()]|\s+", "", str(value)).casefold()
    return (
        columns == expected
        and tuple(primary_key) == ("evidence_id",)
        and check_definition is not None
        and normalize(check_definition) == "evidence_id=1"
        and check_enabled
        and check_trusted
        and pk_enabled
    )


def verify_capacity_evidence(cur, *, require_row=True):
    require(exists(cur, CAPACITY_EVIDENCE_TABLE), "Durable capacity rebuild evidence is missing.")
    columns = {
        str(name).casefold(): (str(type_name).casefold(), int(max_length), bool(nullable))
        for name, type_name, max_length, nullable in cur.execute(
            """SELECT c.name,TYPE_NAME(c.user_type_id),c.max_length,c.is_nullable
               FROM sys.columns c WHERE c.object_id=OBJECT_ID(N'dbo.rebuild_capacity_evidence')"""
        ).fetchall()
    }
    check = cur.execute(
        "SELECT definition,is_disabled,is_not_trusted FROM sys.check_constraints "
        "WHERE parent_object_id=OBJECT_ID(N'dbo.rebuild_capacity_evidence')"
    ).fetchall()
    pk = cur.execute(
        """SELECT c.name,i.is_disabled FROM sys.key_constraints k
           JOIN sys.index_columns ic ON ic.object_id=k.parent_object_id AND ic.index_id=k.unique_index_id
           JOIN sys.indexes i ON i.object_id=k.parent_object_id AND i.index_id=k.unique_index_id
           JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id
           WHERE k.parent_object_id=OBJECT_ID(N'dbo.rebuild_capacity_evidence') AND k.type='PK'
             AND ic.key_ordinal>0 ORDER BY ic.key_ordinal"""
    ).fetchall()
    require(
        len(check) == 1
        and validate_capacity_evidence_schema(
            columns,
            check[0][0],
            tuple(str(row[0]).casefold() for row in pk),
            check_enabled=not bool(check[0][1]),
            check_trusted=not bool(check[0][2]),
            pk_enabled=bool(pk) and not any(bool(row[1]) for row in pk),
        ),
        "Durable capacity evidence table schema differs from the expected private digest inventory.",
    )
    if not require_row:
        return None
    require(
        int(scalar(cur, f"SELECT COUNT_BIG(*) FROM dbo.{CAPACITY_EVIDENCE_TABLE}")) == 1
        and int(scalar(cur, f"SELECT COUNT_BIG(*) FROM dbo.{CAPACITY_EVIDENCE_TABLE} WHERE evidence_id=1")) == 1,
        "Durable capacity evidence must contain exactly the single reviewed evidence_id=1 row.",
    )
    stored_rows = cur.execute(
        """SELECT capacity_rows,capacity_hash,package_rows,package_hash,audit_rows,audit_hash,
                  ins_ocon_grant_rows,ins_ocon_grant_hash,sch_grant_rows,sch_grant_hash
           FROM dbo.rebuild_capacity_evidence WHERE evidence_id=1"""
    ).fetchall()
    require(len(stored_rows) == 1, "Durable capacity rebuild evidence must contain exactly one row.")
    stored = {
        "capacity": (int(stored_rows[0][0]), str(stored_rows[0][1]).strip().casefold()),
        "packages": (int(stored_rows[0][2]), str(stored_rows[0][3]).strip().casefold()),
        "audit": (int(stored_rows[0][4]), str(stored_rows[0][5]).strip().casefold()),
        "ins_ocon_grants": (int(stored_rows[0][6]), str(stored_rows[0][7]).strip().casefold()),
        "sch_grants": (int(stored_rows[0][8]), str(stored_rows[0][9]).strip().casefold()),
    }
    require(
        capacity_evidence_matches(stored, capacity_evidence(cur)),
        "Capacity balances, package inventory, or audit records changed since rebuild completion.",
    )


def save_capacity_evidence(conn):
    cur = conn.cursor()
    try:
        cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        cur.execute("BEGIN TRANSACTION")
        existing = cur.execute("SELECT COUNT_BIG(*) FROM dbo.rebuild_capacity_evidence").fetchone()[0]
        if existing:
            verify_capacity_evidence(cur)
            cur.execute("COMMIT TRANSACTION")
            return
        evidence = capacity_evidence(cur)
        cur.execute(
            """INSERT INTO dbo.rebuild_capacity_evidence
               (evidence_id,capacity_rows,capacity_hash,package_rows,package_hash,audit_rows,audit_hash,
                ins_ocon_grant_rows,ins_ocon_grant_hash,sch_grant_rows,sch_grant_hash)
               VALUES (1,?,?,?,?,?,?,?,?,?,?)""",
            evidence["capacity"][0],
            evidence["capacity"][1],
            evidence["packages"][0],
            evidence["packages"][1],
            evidence["audit"][0],
            evidence["audit"][1],
            evidence["ins_ocon_grants"][0],
            evidence["ins_ocon_grants"][1],
            evidence["sch_grants"][0],
            evidence["sch_grants"][1],
        )
        verify_capacity_evidence(cur)
        cur.execute("COMMIT TRANSACTION")
    except BaseException:
        try:
            cur.execute("IF XACT_STATE() <> 0 ROLLBACK TRANSACTION")
        except Exception:
            pass
        raise
    finally:
        cur.close()


def capacity_baseline_snapshot(cur):
    from helper.db.capacity_evidence import (
        CAPACITY_BASELINE_PROJECTIONS,
        CAPACITY_RECONCILIATION_PROJECTIONS,
        reconciliation_digests_from_baseline,
    )

    rows = {}
    full_digests = {}
    for name, sql in CAPACITY_BASELINE_PROJECTIONS.items():
        values = [tuple(row) for row in cur.execute(sql).fetchall()]
        rows[name] = values
        full_digests[name] = digest_records(values)
    # Query both canonical projections and prove that the narrow view derived
    # from the saved full rows is byte-for-byte identical.
    from helper.db.capacity_evidence import projection_digests

    narrow_digests = projection_digests(cur, CAPACITY_RECONCILIATION_PROJECTIONS)
    require(
        narrow_digests == reconciliation_digests_from_baseline(rows),
        "Canonical reconciliation projection differs from the row-level baseline projection.",
    )
    return rows, narrow_digests, full_digests


def validate_capacity_baseline_schema(columns, check_definition, primary_key, *, check_enabled, check_trusted, pk_enabled):
    expected = {
        "baseline_id": ("tinyint", 1, False),
        "pregrant_capacity_hash": ("char", 64, False),
        "snapshot_sha256": ("char", 64, False),
        "capacity_rows": ("bigint", 8, False),
        "package_rows": ("bigint", 8, False),
        "audit_rows": ("bigint", 8, False),
        "capacity_archive_rows": ("bigint", 8, False),
        "snapshot_json": ("nvarchar", -1, False),
    }
    normalize = lambda value: re.sub(r"[\[\]()]|\s+", "", str(value)).casefold()
    return (
        columns == expected
        and tuple(primary_key) == ("baseline_id",)
        and check_definition is not None
        and normalize(check_definition) == "baseline_id=1"
        and check_enabled
        and check_trusted
        and pk_enabled
    )


def verify_capacity_baseline_schema(cur):
    columns = {
        str(name).casefold(): (str(type_name).casefold(), int(max_length), bool(nullable))
        for name, type_name, max_length, nullable in cur.execute(
            f"SELECT c.name,TYPE_NAME(c.user_type_id),c.max_length,c.is_nullable FROM sys.columns c "
            f"WHERE c.object_id=OBJECT_ID(N'dbo.{CAPACITY_BASELINE_TABLE}')"
        ).fetchall()
    }
    check = cur.execute(
        "SELECT definition,is_disabled,is_not_trusted FROM sys.check_constraints "
        "WHERE parent_object_id=OBJECT_ID(?)",
        "dbo." + CAPACITY_BASELINE_TABLE,
    ).fetchall()
    pk = cur.execute(
        """SELECT c.name,i.is_disabled FROM sys.key_constraints k
           JOIN sys.index_columns ic ON ic.object_id=k.parent_object_id AND ic.index_id=k.unique_index_id
           JOIN sys.indexes i ON i.object_id=k.parent_object_id AND i.index_id=k.unique_index_id
           JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id
           WHERE k.parent_object_id=OBJECT_ID(?) AND k.type='PK' AND ic.key_ordinal>0
           ORDER BY ic.key_ordinal""",
        "dbo." + CAPACITY_BASELINE_TABLE,
    ).fetchall()
    require(
        len(check) == 1
        and validate_capacity_baseline_schema(
            columns,
            check[0][0],
            tuple(str(row[0]).casefold() for row in pk),
            check_enabled=not bool(check[0][1]),
            check_trusted=not bool(check[0][2]),
            pk_enabled=bool(pk) and not any(bool(row[1]) for row in pk),
        ),
        "Durable pre-grant capacity baseline schema differs from the exact required catalog shape.",
    )


def capacity_baseline_upgrade_action(existing_columns, row_count):
    old_columns = {
        "baseline_id",
        "pregrant_capacity_hash",
        "capacity_rows",
        "package_rows",
        "audit_rows",
        "capacity_archive_rows",
        "snapshot_json",
    }
    if not existing_columns:
        return "create"
    if set(existing_columns) == old_columns:
        require(row_count == 0, "Older baseline has rows but lacks its full-snapshot digest; stop for review.")
        return "add_snapshot_digest"
    return "validate_exact_schema"


def capacity_baseline_matches(rows, narrow_digests, full_digests, *, reconciliation_hash, snapshot_hash, counts):
    from helper.db.capacity_evidence import canonical_sha256, combined_capacity_hash

    full_counts = tuple(full_digests[name][0] for name in ("capacity", "packages", "audit", "archives"))
    narrow_counts = tuple(narrow_digests[name][0] for name in ("capacity", "packages", "logs", "archives"))
    return (
        combined_capacity_hash(narrow_digests) == reconciliation_hash
        and canonical_sha256(full_digests) == snapshot_hash
        and full_counts == tuple(counts)
        and narrow_counts == tuple(counts)
        and set(rows) == {"capacity", "packages", "audit", "archives"}
    )


def verify_capacity_baseline(conn, *, require_live_pregrant=True):
    """Verify stored row data, reconciliation hash, and optionally pre-grant live equality."""
    from helper.db.capacity_evidence import (
        canonical_sha256,
        combined_capacity_hash,
        reconciliation_digests_from_baseline,
    )

    cur = conn.cursor()
    try:
        verify_capacity_baseline_schema(cur)
        stored = cur.execute(
            f"""SELECT pregrant_capacity_hash,snapshot_sha256,capacity_rows,package_rows,audit_rows,
                       capacity_archive_rows,snapshot_json
                FROM dbo.{CAPACITY_BASELINE_TABLE} WHERE baseline_id=1"""
        ).fetchall()
        require(len(stored) == 1, "Exactly one committed pre-grant capacity baseline is required.")
        stored = stored[0]
        rows = json.loads(stored[6])
        require(set(rows) == {"capacity", "packages", "audit", "archives"}, "Baseline snapshot keys differ.")
        stored_rows = {name: [tuple(row) for row in values] for name, values in rows.items()}
        full_digests = {name: digest_records(values) for name, values in stored_rows.items()}
        baseline_narrow_digests = reconciliation_digests_from_baseline(stored_rows)
        require(
            canonical_sha256(full_digests) == str(stored[1]).strip().casefold(),
            "Stored full capacity snapshot digest does not match its row-level inventory.",
        )
        if require_live_pregrant:
            current_rows, current_narrow, current_full = capacity_baseline_snapshot(cur)
            require(
                json.dumps(current_rows, ensure_ascii=False, separators=(",", ":"), default=str)
                == json.dumps(stored_rows, ensure_ascii=False, separators=(",", ":"), default=str)
                and canonical_sha256(current_full) == str(stored[1]).strip().casefold()
                and current_narrow == baseline_narrow_digests,
                "Live capacity inventory or timestamps changed after baseline capture.",
            )
        counts = tuple(int(stored[index]) for index in (2, 3, 4, 5))
        require(
            capacity_baseline_matches(
                stored_rows,
                baseline_narrow_digests,
                full_digests,
                reconciliation_hash=str(stored[0]).strip().casefold(),
                snapshot_hash=str(stored[1]).strip().casefold(),
                counts=counts,
            ),
            "Narrow reconciliation digest or full row-level baseline inventory is inconsistent.",
        )
        account_hash = cur.execute(
            "SELECT capacity_after_hash FROM dbo.account_reconciliation_evidence WHERE evidence_id=1"
        ).fetchone()
        require(
            account_hash is not None
            and combined_capacity_hash(baseline_narrow_digests) == str(account_hash[0]).strip().casefold(),
            "Pre-grant baseline no longer matches committed account reconciliation evidence.",
        )
        return {
            "counts": counts,
            "reconciliation_sha256": str(stored[0]).strip().casefold(),
            "snapshot_sha256": str(stored[1]).strip().casefold(),
            "snapshot": stored_rows,
        }
    finally:
        cur.close()


def save_capacity_baseline(conn):
    """Persist the exact post-account, pre-grant capacity inventory once."""
    from helper.db.capacity_evidence import combined_capacity_hash, canonical_sha256

    cur = conn.cursor()
    try:
        cur.execute(
            f"""IF OBJECT_ID(N'dbo.{CAPACITY_BASELINE_TABLE}',N'U') IS NULL
                CREATE TABLE dbo.{CAPACITY_BASELINE_TABLE} (
                    baseline_id TINYINT NOT NULL PRIMARY KEY CHECK (baseline_id=1),
                    pregrant_capacity_hash CHAR(64) NOT NULL,
                    snapshot_sha256 CHAR(64) NOT NULL,
                    capacity_rows BIGINT NOT NULL, package_rows BIGINT NOT NULL,
                    audit_rows BIGINT NOT NULL, capacity_archive_rows BIGINT NOT NULL,
                    snapshot_json NVARCHAR(MAX) NOT NULL)"""
        )
        existing_columns = {
            str(row[0]).casefold()
            for row in cur.execute(
                f"SELECT name FROM sys.columns WHERE object_id=OBJECT_ID(N'dbo.{CAPACITY_BASELINE_TABLE}')"
            ).fetchall()
        }
        action = capacity_baseline_upgrade_action(
            existing_columns,
            int(scalar(cur, f"SELECT COUNT_BIG(*) FROM dbo.{CAPACITY_BASELINE_TABLE}")) if existing_columns else 0,
        )
        if action == "add_snapshot_digest":
            cur.execute(f"ALTER TABLE dbo.{CAPACITY_BASELINE_TABLE} ADD snapshot_sha256 CHAR(64) NOT NULL")
        verify_capacity_baseline_schema(cur)
        cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        cur.execute("BEGIN TRANSACTION")
        rows, digests, full_digests = capacity_baseline_snapshot(cur)
        calculated_hash = combined_capacity_hash(digests)
        full_snapshot_hash = canonical_sha256(full_digests)
        evidence = cur.execute(
            "SELECT capacity_after_hash FROM dbo.account_reconciliation_evidence WHERE evidence_id=1"
        ).fetchone()
        require(evidence is not None, "Account reconciliation capacity evidence is missing before grants.")
        require(
            calculated_hash == str(evidence[0]).strip().casefold(),
            "Pre-grant capacity inventory does not match committed account reconciliation evidence.",
        )
        snapshot_json = json.dumps(rows, ensure_ascii=False, separators=(",", ":"), default=str)
        prior = cur.execute(
            f"""SELECT pregrant_capacity_hash,snapshot_sha256,capacity_rows,package_rows,audit_rows,capacity_archive_rows,snapshot_json
                FROM dbo.{CAPACITY_BASELINE_TABLE} WHERE baseline_id=1"""
        ).fetchone()
        counts = tuple(digests[name][0] for name in ("capacity", "packages", "logs", "archives"))
        expected = (calculated_hash, full_snapshot_hash, *counts, snapshot_json)
        if prior is None:
            cur.execute(
                f"""INSERT dbo.{CAPACITY_BASELINE_TABLE}
                    (baseline_id,pregrant_capacity_hash,snapshot_sha256,capacity_rows,package_rows,audit_rows,capacity_archive_rows,snapshot_json)
                    VALUES (1,?,?,?,?,?,?,?)""",
                *expected,
            )
        else:
            require(tuple(prior) == expected, "Existing durable pre-grant capacity baseline differs from live inventory.")
        cur.execute("COMMIT TRANSACTION")
    except BaseException:
        try:
            cur.execute("IF XACT_STATE() <> 0 ROLLBACK TRANSACTION")
        except Exception:
            pass
        raise
    finally:
        cur.close()


def verify(conn, counts, *, require_complete=True, require_capacity_evidence=None, legacy_snapshot=None):
    cur = conn.cursor()
    if require_capacity_evidence is None:
        require_capacity_evidence = require_complete
    expected_markers = expected_migration_markers(require_complete=require_complete)
    require(markers(cur) == expected_markers, "Migration markers differ from the exact completed rebuild set.")
    if SETTING_REPAIR in expected_markers:
        verify_setting_old_repair_evidence(cur)
    from helper.db.account_reconciliation import verify_sql_reconciliation

    # Subsequent approved PSY grants and setting duplicate repair have their
    # own durable final inventories, so the pre-grant hashes are not compared
    # to post-grant/package-repair state on completed verification.
    verify_sql_reconciliation(cur, verify_capacity=False, verify_settings=False)
    require(duplicate_groups(cur) == (set(), set()), "Duplicate capacity keys remain.")
    require(
        not scalar(
            cur,
            "SELECT COUNT_BIG(*) FROM dbo.capacity c LEFT JOIN dbo.users u ON c.user_id=u.user_id WHERE u.user_id IS NULL",
        ),
        "Orphan capacity parent.",
    )
    require(
        not scalar(
            cur,
            """SELECT COUNT_BIG(*) FROM dbo.capacity_package p
        LEFT JOIN dbo.capacity c ON p.capacity_id=c.capacity_id AND p.user_id=c.user_id
        LEFT JOIN dbo.users u ON u.user_id=p.user_id
        WHERE c.capacity_id IS NULL OR u.user_id IS NULL OR p.allowed IS NULL OR p.used IS NULL
        OR p.total_allowed IS NULL OR p.allowed<0 OR p.used<0
        OR CAST(p.total_allowed AS bigint)<>CAST(p.allowed AS bigint)+CAST(p.used AS bigint)""",
        ),
        "Invalid capacity counters or references.",
    )
    placeholders = ",".join("?" for _ in PSY)
    require(
        not scalar(
            cur,
            f"""SELECT COUNT_BIG(*) FROM dbo.users u
        WHERE role IN ('ins','ocon','sch') AND (SELECT COUNT_BIG(*) FROM dbo.capacity_package p
        WHERE p.user_id=u.user_id AND p.package_name IN ({placeholders}))<>14""",
            *PSY,
        ),
        "Missing PSY package pairs.",
    )
    if require_capacity_evidence:
        verify_capacity_evidence(cur)
    baseline = verify_capacity_baseline(conn, require_live_pregrant=False)
    grant_inventory, _capacity_delta = verify_post_grant_capacity_state(cur, baseline["snapshot"])
    require(all(exists(cur, t) for t in TABLES), "Purchase schema incomplete.")
    require(PRODUCT in markers(cur), "Canonical product migration marker is missing.")
    verify_product_schema(cur)
    purchase_sql = (DB_DIR / "migrations" / "2026_12_02_purchase_orders.sql").read_text(encoding="utf-8-sig")
    verify_purchase_columns(cur, purchase_sql)
    verify_purchase_constraints(cur, purchase_sql)
    require(
        all(scalar(cur, f"SELECT COUNT_BIG(*) FROM dbo.[{t}]") == 0 for t in TABLES),
        "Rehearsal payment tables are not empty.",
    )
    require(
        validate_index_definition(
            index_definition(cur, "capacity", "ux_capacity_user_id"),
            keys=("user_id",),
            filter_expression="user_id IS NOT NULL",
        ),
        "Capacity parent index definition differs from the required filtered unique key.",
    )
    require(
        validate_index_definition(
            index_definition(cur, "capacity_package", "uq_capacity_package_user_package"),
            keys=("user_id", "package_name"),
            filter_expression="user_id IS NOT NULL AND package_name IS NOT NULL",
        ),
        "Capacity package index definition differs from the required filtered unique key.",
    )
    phone_index = index_definition(cur, "users", "ux_users_phone")
    if require_capacity_evidence:
        verification_class = verify_legacy_evidence(cur)
    else:
        require(legacy_snapshot is not None, "Pre-completion verification requires the reviewed legacy snapshot.")
        compatibility = legacy_snapshot["compatibility_enabled"]
        snapshot = legacy_snapshot["snapshot"]
        validate_post_account_inventory(
            snapshot["phone_groups"], snapshot["setting_groups"], compatibility_enabled=compatibility
        )
        verification_class = (
            "REHEARSAL_PASS_WITH_LEGACY_EXCEPTIONS" if compatibility else "PRODUCTION_READY_VERIFICATION"
        )
    if verification_class in {
        "REHEARSAL_PASS_WITH_LEGACY_EXCEPTIONS",
        "FINAL_COPY_PASS_WITH_REVIEWED_PHONE_EXCEPTIONS",
    }:
        require(phone_index is None, "Phone index is present despite reviewed duplicate phone groups.")
        print(
            "LEGACY_SCHEMA_EXCEPTION users.phone unique index omitted; reviewed duplicate accounts retained.",
            flush=True,
        )
    else:
        require(
            validate_index_definition(phone_index, keys=("phone",), filter_expression="phone IS NOT NULL"),
            "Users phone uniqueness is missing; review duplicate phones before completing the rebuild.",
        )
    require(
        validate_index_definition(
            index_definition(cur, "setting", "ux_setting_user_package_quiz"),
            keys=("user_id", "package_name", "quiz_id"),
            filter_expression="",
        ),
        "Setting uniqueness is missing; review duplicate settings before completing the rebuild.",
    )
    verify_purchase_triggers(cur)
    verify_fresh_schema_parity(cur)
    require(scalar(cur, "SELECT COUNT_BIG(*) FROM dbo.quiz_attempt") == counts[0], "Attempt count mismatch.")
    require(scalar(cur, "SELECT COUNT_BIG(*) FROM dbo.quiz_question_answer") == counts[1], "Answer count mismatch.")
    require(
        not scalar(
            cur,
            """SELECT COUNT_BIG(*) FROM dbo.quiz_question_answer q LEFT JOIN dbo.quiz_attempt a ON a.id=q.attempt_id WHERE a.id IS NULL OR a.user_id<>q.user_id OR a.quiz_id<>q.quiz_id OR a.quiz_kind<>q.quiz_kind""",
        ),
        "Orphan or mismatched quiz answers.",
    )
    print("PSY_GRANT_COUNTS " + json.dumps(grant_inventory["roles"], sort_keys=True), flush=True)
    print(
        verification_class
        if verification_class
        in {"REHEARSAL_PASS_WITH_LEGACY_EXCEPTIONS", "FINAL_COPY_PASS_WITH_REVIEWED_PHONE_EXCEPTIONS"}
        else "DATABASE_VERIFY_PASS",
        flush=True,
    )


def rebuild_legacy_snapshot_after_setting_repair(cur, compatibility_enabled):
    from helper.db.account_reconciliation import verify_sql_reconciliation

    verify_sql_reconciliation(cur, verify_capacity=False, verify_settings=False)
    snapshot = legacy_duplicate_snapshot(cur)
    validate_post_account_inventory(
        snapshot["phone_groups"],
        {EXPECTED_SETTING_GROUP} if compatibility_enabled else snapshot["setting_groups"],
        compatibility_enabled=compatibility_enabled,
    )
    settings_after_hash = cur.execute(
        "SELECT settings_after_hash,preview_sha256 FROM dbo.account_reconciliation_evidence WHERE evidence_id=1"
    ).fetchone()
    require(settings_after_hash is not None, "Committed account reconciliation setting evidence is missing.")
    if compatibility_enabled:
        archived_preview = cur.execute(
            """SELECT preview_sha256 FROM dbo.account_reconciliation_archive
               WHERE source_table=N'setting' AND source_key=N'1073'
                 AND record_type=N'reviewed_setting_duplicate' ORDER BY archive_id"""
        ).fetchall()
        require(
            len(archived_preview) == 1
            and str(archived_preview[0][0]).strip().casefold() == str(settings_after_hash[1]).strip().casefold(),
            "Archived setting 1073 is not bound to committed account reconciliation evidence.",
        )
        survivor, archived = reviewed_setting_archive_rows(cur)
        current_survivor = next(
            (row for row in snapshot["setting_rows"] if int(row[0]) == 1072), None
        )
        require(
            current_survivor is not None
            and int(archived[0]) == 1073
            and digest_records([tuple(current_survivor)]) == digest_records([tuple(survivor)]),
            "Active setting 1072 or its archived duplicate differs from reviewed source evidence.",
        )
        require(
            not any(int(row[0]) == 1073 for row in snapshot["setting_rows"]),
            "Archived setting 1073 is still active.",
        )
        snapshot["setting_rows"] = sorted(snapshot["setting_rows"] + [archived], key=lambda row: int(row[0]))
        snapshot["setting_groups"] = {EXPECTED_SETTING_GROUP}
    reconstructed_settings = digest_records(snapshot["setting_rows"])
    require(
        reconstructed_settings[1] == str(settings_after_hash[0]).strip().casefold(),
        "Reconstructed pre-repair setting inventory differs from committed account reconciliation evidence.",
    )
    snapshot["setting_inventory"] = reconstructed_settings
    validate_setting_repair_snapshot(snapshot) if compatibility_enabled else None
    validate_legacy_post_migration_snapshot(cur, snapshot, compatibility_enabled)
    return snapshot


def validate_post_backfill_state(args, conn):
    current = markers(conn.cursor())
    require(
        current == expected_migration_markers(require_complete=False),
        "Post-backfill finalization requires the exact pre-completion migration marker inventory.",
    )
    require(args.legacy_rehearsal_compatibility, "Post-backfill continuation requires reviewed rehearsal compatibility mode.")
    counts = quiz_plan(conn.cursor())
    supplied = (args.expected_attempts, args.expected_answers, args.expected_skipped, args.expected_duplicates)
    require(supplied == counts, "Finalization requires the approved exact quiz inventory counts.")
    from helper.db.account_reconciliation import verify_sql_reconciliation

    verify_sql_reconciliation(conn.cursor(), verify_capacity=False, verify_settings=False)
    baseline = verify_capacity_baseline(conn, require_live_pregrant=False)
    grant_inventory, capacity_delta = verify_post_grant_capacity_state(conn.cursor(), baseline["snapshot"])
    legacy_snapshot = rebuild_legacy_snapshot_after_setting_repair(
        conn.cursor(), args.legacy_rehearsal_compatibility
    )
    verify_setting_old_repair_evidence(conn.cursor())
    evidence_cursor = conn.cursor()
    require(
        exists(evidence_cursor, CAPACITY_EVIDENCE_TABLE) and exists(evidence_cursor, LEGACY_EVIDENCE_TABLE),
        "Expected migration-internal evidence tables are missing at the post-backfill checkpoint.",
    )
    capacity_evidence_count = int(scalar(evidence_cursor, f"SELECT COUNT_BIG(*) FROM dbo.{CAPACITY_EVIDENCE_TABLE}"))
    legacy_evidence_count = int(scalar(evidence_cursor, f"SELECT COUNT_BIG(*) FROM dbo.{LEGACY_EVIDENCE_TABLE}"))
    verify_capacity_evidence(evidence_cursor, require_row=bool(capacity_evidence_count))
    verify_legacy_evidence(evidence_cursor, require_row=bool(legacy_evidence_count))
    verify(
        conn,
        counts,
        require_complete=False,
        require_capacity_evidence=False,
        legacy_snapshot={"compatibility_enabled": True, "snapshot": legacy_snapshot},
    )
    return {
        "counts": counts,
        "legacy_snapshot": legacy_snapshot,
        "baseline": {key: value for key, value in baseline.items() if key != "snapshot"},
        "grant_inventory": grant_inventory,
        "capacity_delta": capacity_delta,
    }


def diagnose_post_backfill(args, conn):
    state = validate_post_backfill_state(args, conn)
    run_script(args.expected_server, "migrate_quiz_answers.py", "--verify-only", *options(state["counts"]))
    report = {
        "status": "POST_BACKFILL_FINALIZATION_VALIDATED_NO_WRITES",
        "markers": sorted(expected_migration_markers(require_complete=False)),
        "quiz_counts": state["counts"],
        "baseline": state["baseline"],
        "grant_inventory": state["grant_inventory"],
        "capacity_delta": state["capacity_delta"],
        "writes_performed": False,
    }
    print(json.dumps(report, sort_keys=True), flush=True)
    return report


def finalize_post_backfill(args, conn):
    state = validate_post_backfill_state(args, conn)
    counts = state["counts"]
    legacy_snapshot = state["legacy_snapshot"]
    run_script(args.expected_server, "migrate_quiz_answers.py", "--verify-only", *options(counts))
    save_capacity_evidence(conn)
    save_legacy_evidence(conn, legacy_snapshot, args.legacy_rehearsal_compatibility)

    independent = connect(args.expected_server)
    try:
        require(
            markers(independent.cursor()) == expected_migration_markers(require_complete=False),
            "Migration markers changed before evidence verification.",
        )
        verify(
            independent,
            counts,
            require_complete=False,
            require_capacity_evidence=True,
            legacy_snapshot={"compatibility_enabled": True, "snapshot": legacy_snapshot},
        )
    finally:
        independent.close()

    commit_error = None
    writer = connect(args.expected_server)
    try:
        require(
            markers(writer.cursor()) == expected_migration_markers(require_complete=False),
            "Completion marker commit requires the exact pre-completion marker inventory.",
        )
        execute_batch(
            writer,
            f"BEGIN TRANSACTION; INSERT dbo.schema_migrations(name) VALUES (N'{COMPLETE}'); COMMIT TRANSACTION;",
        )
    except BaseException as exc:
        commit_error = exc
    finally:
        writer.close()

    final_conn = connect_for_verification(args.expected_server)
    try:
        verify(final_conn, counts)
    except BaseException as verify_error:
        if commit_error is not None:
            raise RuntimeError(
                "Post-backfill completion marker outcome is uncertain; independent verification failed. "
                "Do not rerun grants, repairs, DDL, or quiz backfill."
            ) from commit_error
        raise verify_error
    finally:
        final_conn.close()
    if commit_error is not None:
        print("REBUILD_COMPLETION_COMMIT_CONFIRMED_BY_FRESH_CONNECTION", flush=True)
    print("POST_BACKFILL_FINALIZATION_PASS; no prior migrations or quiz backfill were run.", flush=True)


def expected_migration_markers(*, require_complete=True):
    required = set(
        LIVE_MARKERS + GRANTS + (REPAIR, SETTING_REPAIR, PRODUCT, PAYMENT, STARTED, PREPARED, ACCOUNT_RECONCILIATION)
    )
    if require_complete:
        required.add(COMPLETE)
    return required


def validate_pre_grant_checkpoint(current):
    expected = pre_grant_checkpoint_markers()
    require(
        set(current) == expected, "Rebuild is not at the exact reviewed pre-grant checkpoint; stop for recovery review."
    )


def pre_grant_checkpoint_markers():
    return set(LIVE_MARKERS + (REPAIR, STARTED, PREPARED, ACCOUNT_RECONCILIATION))


def post_grant_checkpoint_markers():
    return pre_grant_checkpoint_markers() | set(GRANTS)


def classify_rebuild_checkpoint(current):
    current = set(current)
    before_grants = pre_grant_checkpoint_markers()
    if current == before_grants:
        return "pre_grant"
    if current == before_grants | {GRANTS[0]} or current == before_grants | {GRANTS[1]}:
        return "partial_grant_recovery_required"
    if current == post_grant_checkpoint_markers():
        return "post_grant_pre_setting"
    if current == expected_migration_markers(require_complete=False):
        return "post_backfill_pre_finalization"
    return "unknown_checkpoint"


def validate_final_copy_marker_order(current):
    current = set(current)
    allowed = expected_migration_markers(require_complete=False)
    require(current <= allowed | {COMPLETE}, "COPY contains unrecognized migration markers.")
    schema_complete = set(LIVE_MARKERS)
    if REPAIR in current:
        require(
            STARTED in current and schema_complete <= current,
            "Capacity repair marker exists before the started and complete live-schema checkpoints.",
        )
    if PREPARED in current:
        require(
            STARTED in current and REPAIR in current and schema_complete <= current,
            "Prepared marker exists before architecture/live schema and capacity repair completion.",
        )
    if ACCOUNT_RECONCILIATION in current:
        require(PREPARED in current, "Account reconciliation marker exists before preparation completed.")
    if current.intersection(GRANTS):
        require(ACCOUNT_RECONCILIATION in current, "PSY grant marker exists before account reconciliation.")
    if SETTING_REPAIR in current:
        require(set(GRANTS) <= current, "Setting repair marker exists before both PSY grants.")
    if PRODUCT in current:
        require(SETTING_REPAIR in current, "Product schema marker exists before setting repair.")
    if PAYMENT in current:
        require(PRODUCT in current, "Purchase schema marker exists before product schema.")
    if COMPLETE in current:
        require(current == expected_migration_markers(), "Completion marker exists with a non-exact marker inventory.")


def validate_grant_inventory(role_rows, package_rows, audit_rows):
    """Prove each current purchaser/package row and grant audit row exactly once."""
    purchasers = {}
    for user_id, raw_role in role_rows:
        role = str(raw_role).casefold()
        if role == "wcon":
            role = "ocon"
        require(role in ROLES, f"Unexpected purchaser role {role!r} in grant inventory.")
        require(int(user_id) not in purchasers, "Duplicate purchaser identity in grant inventory.")
        purchasers[int(user_id)] = role
    expected = {(user_id, package) for user_id in purchasers for package in PSY}
    actual_packages = {}
    for row in package_rows:
        user_id, role, package, package_id, capacity_id, parent_user_id, allowed, used, total = row
        key = (int(user_id), str(package))
        require(key in expected and purchasers[key[0]] == str(role).casefold(), "Unexpected grant package row.")
        require(key not in actual_packages, f"Duplicate current purchaser/package row: {key}.")
        require(
            package_id is not None
            and capacity_id is not None
            and parent_user_id is not None
            and int(parent_user_id) == key[0]
            and int(allowed) == 1
            and int(used) == 0
            and int(total) == 1,
            f"Purchaser/package capacity is missing or differs from the initial grant: {key}.",
        )
        actual_packages[key] = (int(capacity_id), int(package_id), int(allowed), int(used), int(total))
    require(set(actual_packages) == expected, "Purchaser/package grant coverage is incomplete.")

    actual_logs = {}
    for user_id, package, capacity_id, package_id, allowed, used, change in audit_rows:
        key = (int(user_id), str(package))
        require(key in expected and int(change) == 1, f"Unexpected initial grant audit row: {key}.")
        require(key not in actual_logs, f"Multiple initial grant audit rows exist for {key}.")
        expected_package = actual_packages[key]
        require(
            int(capacity_id) == expected_package[0]
            and int(package_id) == expected_package[1]
            and int(allowed) == 1
            and int(used) == 0,
            f"Grant audit does not match the current package row: {key}.",
        )
        actual_logs[key] = True
    require(set(actual_logs) == expected, "Initial grant audit coverage is incomplete.")
    role_grant_counts = {}
    for role in ROLES:
        eligible_count = sum(value == role for value in purchasers.values())
        expected_count = eligible_count * len(PSY)
        actual_package_count = sum(purchasers[key[0]] == role for key in actual_packages)
        actual_audit_count = sum(purchasers[key[0]] == role for key in actual_logs)
        require(
            actual_package_count == expected_count and actual_audit_count == expected_count,
            f"{role.upper()} PSY grant inventory differs: expected {expected_count}, "
            f"found {actual_package_count} package rows and {actual_audit_count} audit rows.",
        )
        role_grant_counts[role] = {
            "users": eligible_count,
            "expected_grants": expected_count,
            "actual_package_grants": actual_package_count,
            "actual_audit_grants": actual_audit_count,
            "remaining": sum(actual_packages[key][2] for key in actual_packages if purchasers[key[0]] == role),
            "used": sum(actual_packages[key][3] for key in actual_packages if purchasers[key[0]] == role),
        }
    return {
        "purchasers": len(purchasers),
        "package_rows": len(actual_packages),
        "grant_logs": len(actual_logs),
        "roles": role_grant_counts,
    }


def _record_token(row):
    return json.dumps(tuple(row), ensure_ascii=False, separators=(",", ":"), default=str)


def _baseline_datetime(value):
    from datetime import datetime

    return datetime.fromisoformat(value) if isinstance(value, str) else value


def validate_post_grant_capacity_delta(baseline, current, role_rows, *, granted_user_ids=None):
    """Prove only the approved purchaser grants changed from the durable baseline.

    ``granted_user_ids`` narrows the proof to an interrupted, single-family
    checkpoint. With no argument, both committed migrations must be present.
    """
    baseline_parents = [tuple(row) for row in baseline["capacity"]]
    current_parents = [tuple(row) for row in current["capacity"]]
    baseline_packages = [tuple(row) for row in baseline["packages"]]
    current_packages = [tuple(row) for row in current["packages"]]
    baseline_logs = [tuple(row) for row in baseline["audit"]]
    current_logs = [tuple(row) for row in current["audit"]]
    baseline_archives = [tuple(row) for row in baseline["archives"]]
    current_archives = [tuple(row) for row in current["archives"]]

    purchasers = {}
    for user_id, raw_role in role_rows:
        role = str(raw_role).casefold()
        if role == "wcon":
            role = "ocon"
        require(role in ROLES, f"Unexpected purchaser role {role!r} in post-grant comparison.")
        require(int(user_id) not in purchasers, "Duplicate purchaser identity in post-grant comparison.")
        purchasers[int(user_id)] = role
    approved_grantees = set(purchasers) if granted_user_ids is None else {int(value) for value in granted_user_ids}
    require(approved_grantees <= set(purchasers), "Grant delta includes a non-purchaser identity.")
    grant_keys = {(user_id, package) for user_id in approved_grantees for package in PSY}

    def keyed(rows, key_fn, label):
        result = {}
        for row in rows:
            key = key_fn(row)
            require(key not in result, f"Duplicate {label} inventory key: {key}.")
            result[key] = row
        return result

    before_parents = keyed(baseline_parents, lambda row: int(row[0]), "pre-grant capacity parent")
    after_parents = keyed(current_parents, lambda row: int(row[0]), "post-grant capacity parent")
    before_parent_users = {int(row[1]) for row in baseline_parents}
    require(len(before_parent_users) == len(baseline_parents), "Pre-grant capacity parents are duplicated by user.")
    current_parent_users = {int(row[1]) for row in current_parents}
    require(len(current_parent_users) == len(current_parents), "Post-grant capacity parents are duplicated by user.")
    expected_new_parent_users = approved_grantees - before_parent_users
    new_parent_rows = [row for key, row in after_parents.items() if key not in before_parents]
    require(
        {int(row[1]) for row in new_parent_rows} == expected_new_parent_users
        and len(new_parent_rows) == len(expected_new_parent_users)
        and all(row[2] is not None and row[3] is not None for row in new_parent_rows),
        "New capacity parents do not exactly cover purchaser users that lacked a pre-grant parent.",
    )
    require(
        all(_record_token(after_parents.get(key, ())) == _record_token(row) for key, row in before_parents.items()),
        "A pre-existing capacity parent was deleted or changed by the grant migrations.",
    )
    require(
        set(after_parents) == set(before_parents) | {int(row[0]) for row in new_parent_rows},
        "Unexpected capacity parent insertion or deletion.",
    )
    parent_owner = {int(row[0]): int(row[1]) for row in current_parents}

    before_by_key = keyed(baseline_packages, lambda row: (int(row[2]), str(row[3])), "pre-grant package")
    after_by_key = keyed(current_packages, lambda row: (int(row[2]), str(row[3])), "post-grant package")
    require(
        len({int(row[0]) for row in baseline_packages}) == len(baseline_packages)
        and len({int(row[0]) for row in current_packages}) == len(current_packages),
        "Capacity package identity is duplicated.",
    )
    require(
        all(
            parent_owner.get(int(row[1])) == int(row[2])
            for row in current_packages
        ),
        "A capacity package refers to a missing or differently owned capacity parent.",
    )
    expected_keys = set(before_by_key) | grant_keys
    require(set(after_by_key) == expected_keys, "Unexpected package insertion or deletion after grants.")
    before_package_ids = {int(row[0]) for row in baseline_packages}
    expected_grants = {}
    for key in sorted(grant_keys):
        after = after_by_key[key]
        require(
            int(after[1]) in parent_owner and parent_owner[int(after[1])] == key[0],
            f"Post-grant package has an unexpected parent: {key}.",
        )
        before = before_by_key.get(key)
        if before is None:
            require(
                int(after[4]) == 1 and int(after[5]) == 0 and int(after[6]) == 1
                and after[7] is not None and after[8] is not None,
                f"New purchaser package does not match the exact initial grant: {key}.",
            )
        else:
            require(
                int(before[0]) == int(after[0])
                and int(before[1]) == int(after[1])
                and int(before[2]) == int(after[2])
                and str(before[3]) == str(after[3])
                and _record_token((before[7],)) == _record_token((after[7],)),
                f"Existing granted package identity or creation timestamp changed: {key}.",
            )
            require(
                before[4] is not None and before[5] is not None and before[6] is not None
                and int(before[4]) >= 0 and int(before[5]) >= 0 and int(before[6]) >= 0,
                f"Pre-grant package counters are invalid: {key}.",
            )
            expected_allowed = int(before[4]) + 1
            expected_total = max(int(before[6]), int(before[4]) + int(before[5])) + 1
            require(
                expected_allowed <= 2**31 - 1 and expected_total <= 2**31 - 1
                and
                int(after[4]) == expected_allowed
                and int(after[5]) == int(before[5])
                and int(after[6]) == expected_total
                and after[8] is not None,
                f"Granted package balance differs from the exact migration delta: {key}.",
            )
            require(
                before[8] is not None and _baseline_datetime(after[8]) >= _baseline_datetime(before[8]),
                f"Granted package edited timestamp moved backwards or is missing: {key}.",
            )
        expected_grants[key] = after

    for key, before in before_by_key.items():
        if key not in grant_keys:
            require(
                _record_token(after_by_key[key]) == _record_token(before),
                f"Unrelated capacity package changed during grants: {key}.",
            )
    new_package_ids = {int(row[0]) for key, row in after_by_key.items() if key not in before_by_key}
    require(new_package_ids.isdisjoint(before_package_ids), "New capacity package reused a historical identity.")

    before_logs_by_id = keyed(baseline_logs, lambda row: int(row[0]), "pre-grant audit log")
    after_logs_by_id = keyed(current_logs, lambda row: int(row[0]), "post-grant audit log")
    require(
        all(_record_token(after_logs_by_id.get(log_id, ())) == _record_token(row)
            for log_id, row in before_logs_by_id.items()),
        "Historical capacity audit rows were deleted or changed.",
    )
    new_logs = [row for log_id, row in after_logs_by_id.items() if log_id not in before_logs_by_id]
    logs_by_key = keyed(new_logs, lambda row: (int(row[1]), str(row[4])), "new grant audit")
    require(set(logs_by_key) == grant_keys, "New capacity audit rows do not exactly cover purchaser/package grants.")
    for key, log in logs_by_key.items():
        package = expected_grants[key]
        require(
            int(log[2]) == int(package[1])
            and int(log[3]) == int(package[0])
            and int(log[5]) == int(package[4])
            and int(log[6]) == int(package[5])
            and int(log[7]) == 1,
            f"New audit record does not match its granted package: {key}.",
        )
        require(
            log[8] is not None and log[9] is not None
            and _baseline_datetime(log[8]) >= _baseline_datetime(package[8])
            and _baseline_datetime(log[9]) >= _baseline_datetime(package[8]),
            f"Grant audit timestamp predates its package update: {key}.",
        )
    require(len(new_logs) == len(grant_keys), "Additional or missing capacity audit records were found.")
    require(
        [_record_token(row) for row in current_archives]
        == [_record_token(row) for row in baseline_archives],
        "Historical capacity archive records changed during grants.",
    )
    return {
        "purchasers": len(purchasers),
        "grant_packages": len(grant_keys),
        "new_capacity_parents": len(new_parent_rows),
        "new_capacity_packages": len(new_package_ids),
        "new_grant_audit_rows": len(new_logs),
    }


def diagnose_post_grant_checkpoint(conn, *, compatibility_enabled):
    """Read-only validation of the exact post-grant/pre-setting continuation point."""
    cur = conn.cursor()
    current = markers(cur)
    require(
        classify_rebuild_checkpoint(current) == "post_grant_pre_setting",
        "Read-only post-grant diagnosis requires the exact two-grant/pre-setting marker checkpoint.",
    )
    from helper.db.account_reconciliation import verify_sql_reconciliation

    verify_sql_reconciliation(cur, verify_capacity=False, verify_settings=True)
    legacy = legacy_duplicate_snapshot(cur)
    validate_post_account_inventory(
        legacy["phone_groups"], legacy["setting_groups"], compatibility_enabled=compatibility_enabled
    )
    baseline_evidence = verify_capacity_baseline(conn, require_live_pregrant=False)
    grant_inventory, delta_inventory = verify_post_grant_capacity_state(cur, baseline_evidence["snapshot"])
    target_counts = (int(scalar(cur, "SELECT COUNT_BIG(*) FROM dbo.quiz_attempt")),
                     int(scalar(cur, "SELECT COUNT_BIG(*) FROM dbo.quiz_question_answer")))
    require(target_counts == (0, 0), "Post-grant checkpoint has nonempty quiz destinations; stage differs.")
    require(not exists(cur, "product") and not any(exists(cur, table) for table in TABLES),
            "Product or purchase schema exists outside the exact post-grant checkpoint.")
    capacity_evidence_rows = (
        int(scalar(cur, f"SELECT COUNT_BIG(*) FROM dbo.{CAPACITY_EVIDENCE_TABLE}"))
        if exists(cur, CAPACITY_EVIDENCE_TABLE)
        else None
    )
    report = {
        "status": "POST_GRANT_RECOVERY_VALIDATED_NO_WRITES",
        "markers": sorted(current),
        "account_evidence_capacity_sha256": baseline_evidence["reconciliation_sha256"],
        "baseline_snapshot_sha256": baseline_evidence["snapshot_sha256"],
        "grant_inventory": grant_inventory,
        "capacity_delta_inventory": delta_inventory,
        "quiz_destination_counts": target_counts,
        "capacity_evidence_rows": capacity_evidence_rows,
        "writes_performed": False,
    }
    print(json.dumps(report, sort_keys=True), flush=True)
    return report


def verify_post_grant_capacity_state(cur, baseline):
    current_rows, _narrow, _full = capacity_baseline_snapshot(cur)
    role_rows = cur.execute(
        "SELECT user_id,role FROM dbo.users WHERE role IN ('ins','sch','ocon') ORDER BY user_id"
    ).fetchall()
    delta_inventory = validate_post_grant_capacity_delta(baseline, current_rows, role_rows)
    values = ",".join("(?)" for _ in PSY)
    package_rows = cur.execute(
        f"""SELECT u.user_id,u.role,p.package_name,p.capacity_package_id,p.capacity_id,c.user_id,
                   p.allowed,p.used,p.total_allowed
            FROM dbo.users u CROSS JOIN (VALUES {values}) q(package_name)
            LEFT JOIN dbo.capacity_package p ON p.user_id=u.user_id AND p.package_name=q.package_name
            LEFT JOIN dbo.capacity c ON c.capacity_id=p.capacity_id
            WHERE u.role IN ('ins','ocon','sch') ORDER BY u.user_id,q.package_name""",
        *PSY,
    ).fetchall()
    grant_rows = cur.execute(
        f"""SELECT l.user_id,l.package_name,l.capacity_id,l.capacity_package_id,l.allowed,l.used,l.[change]
            FROM dbo.capacity_logs l
            WHERE l.package_name IN ({','.join('?' for _ in PSY)})
              AND l.[change]=1 ORDER BY l.user_id,l.package_name,l.id""",
        *PSY,
    ).fetchall()
    grant_inventory = validate_grant_inventory(role_rows, package_rows, grant_rows)
    return grant_inventory, delta_inventory


def diagnose_partial_grant_checkpoint(conn):
    """Validate the committed role-family grant and prove the other is untouched."""
    cur = conn.cursor()
    current = markers(cur)
    require(
        classify_rebuild_checkpoint(current) == "partial_grant_recovery_required",
        "Partial-grant diagnosis requires exactly one grant marker.",
    )
    from helper.db.account_reconciliation import verify_sql_reconciliation

    verify_sql_reconciliation(cur, verify_capacity=False, verify_settings=True)
    grants_present = set(GRANTS) & current
    grant_rows = cur.execute(
        f"""SELECT l.user_id,l.package_name,l.capacity_id,l.capacity_package_id,l.allowed,l.used,l.[change]
            FROM dbo.capacity_logs l
            WHERE l.package_name IN ({','.join('?' for _ in PSY)})
              AND l.[change]=1 ORDER BY l.user_id,l.package_name,l.id""",
        *PSY,
    ).fetchall()
    role_rows = cur.execute(
        "SELECT user_id,role FROM dbo.users WHERE role IN ('ins','ocon','sch') ORDER BY user_id"
    ).fetchall()
    package_values = ",".join("(?)" for _ in PSY)
    package_rows = cur.execute(
        f"""SELECT u.user_id,u.role,p.package_name,p.capacity_package_id,p.capacity_id,c.user_id,
                   p.allowed,p.used,p.total_allowed
            FROM dbo.users u CROSS JOIN (VALUES {package_values}) q(package_name)
            LEFT JOIN dbo.capacity_package p ON p.user_id=u.user_id AND p.package_name=q.package_name
            LEFT JOIN dbo.capacity c ON c.capacity_id=p.capacity_id
            WHERE u.role IN ('ins','ocon','sch') ORDER BY u.user_id,q.package_name""",
        *PSY,
    ).fetchall()
    # Validate exactly the role family whose marker is present. The missing
    # family is intentionally not assumed to be safe to run automatically.
    granted_roles = {"ins", "ocon"} if GRANTS[0] in grants_present else {"sch"}
    selected_roles = [row for row in role_rows if str(row[1]).casefold() in granted_roles]
    selected_ids = {int(row[0]) for row in selected_roles}
    selected_packages = [row for row in package_rows if int(row[0]) in selected_ids]
    selected_logs = [row for row in grant_rows if int(row[0]) in selected_ids]
    grant_inventory = validate_grant_inventory(selected_roles, selected_packages, selected_logs)
    ungranted_ids = {int(row[0]) for row in role_rows} - selected_ids
    require(
        all(
            int(row[6]) == 0 and int(row[7]) == 0 and int(row[8]) == 0
            for row in package_rows
            if int(row[0]) in ungranted_ids
        )
        and len([row for row in package_rows if int(row[0]) in ungranted_ids]) == len(ungranted_ids) * len(PSY)
        and not [row for row in grant_rows if int(row[0]) in ungranted_ids],
        "Unmarked purchaser role family already has grant changes or incomplete structural PSY rows.",
    )
    require(
        (int(scalar(cur, "SELECT COUNT_BIG(*) FROM dbo.quiz_attempt")),
         int(scalar(cur, "SELECT COUNT_BIG(*) FROM dbo.quiz_question_answer"))) == (0, 0),
        "Partial-grant checkpoint has quiz destination writes.",
    )
    baseline = verify_capacity_baseline(conn, require_live_pregrant=False)
    current_capacity, _narrow, _full = capacity_baseline_snapshot(cur)
    delta_inventory = validate_post_grant_capacity_delta(
        baseline["snapshot"],
        current_capacity,
        role_rows,
        granted_user_ids=selected_ids,
    )
    report = {
        "status": "PARTIAL_GRANT_CHECKPOINT_VALIDATED_FOR_IDEMPOTENT_RESUME",
        "markers": sorted(current),
        "validated_grant_markers": sorted(grants_present),
        "validated_grant_inventory": grant_inventory,
        "validated_capacity_delta": delta_inventory,
        "writes_performed": False,
        "committed_grant_will_be_skipped_by_migration_markers": True,
    }
    print(json.dumps(report, sort_keys=True), flush=True)
    return report


def prepare_account_reconciliation(conn, server):
    cur = conn.cursor()
    current = markers(cur)
    preparatory_markers = set(LIVE_MARKERS + (REPAIR, STARTED, PREPARED))
    require(
        current <= preparatory_markers,
        "Preparation has unknown or post-grant markers; use checkpoint diagnostics.",
    )
    schema_migrations_committed = set(LIVE_MARKERS) <= current
    started = STARTED in current
    if not started:
        if not schema_migrations_committed:
            require(not exists(cur, "ocon") and exists(cur, "wCon"), "Preparation requires the original legacy schema.")
        require(
            not exists(cur, CAPACITY_EVIDENCE_TABLE)
            and not exists(cur, CAPACITY_BASELINE_TABLE)
            and not exists(cur, LEGACY_EVIDENCE_TABLE),
            "Unexpected rebuild evidence tables on the legacy source.",
        )
    execute_batch(
        conn,
        f"""BEGIN TRANSACTION;
        IF OBJECT_ID(N'dbo.schema_migrations', N'U') IS NULL
            CREATE TABLE dbo.schema_migrations ([name] NVARCHAR(255) NOT NULL PRIMARY KEY,
                [applied_at] DATETIME NOT NULL DEFAULT GETDATE());
        IF OBJECT_ID(N'dbo.rebuild_capacity_evidence', N'U') IS NULL
            CREATE TABLE dbo.rebuild_capacity_evidence (
                evidence_id TINYINT NOT NULL PRIMARY KEY CHECK (evidence_id=1),
                capacity_rows BIGINT NOT NULL, capacity_hash CHAR(64) NOT NULL,
                package_rows BIGINT NOT NULL, package_hash CHAR(64) NOT NULL,
                audit_rows BIGINT NOT NULL, audit_hash CHAR(64) NOT NULL,
                ins_ocon_grant_rows BIGINT NOT NULL, ins_ocon_grant_hash CHAR(64) NOT NULL,
                sch_grant_rows BIGINT NOT NULL, sch_grant_hash CHAR(64) NOT NULL);
        IF OBJECT_ID(N'dbo.rebuild_capacity_baseline', N'U') IS NULL
            CREATE TABLE dbo.rebuild_capacity_baseline (
                baseline_id TINYINT NOT NULL PRIMARY KEY CHECK (baseline_id=1),
                pregrant_capacity_hash CHAR(64) NOT NULL,
                snapshot_sha256 CHAR(64) NOT NULL,
                capacity_rows BIGINT NOT NULL, package_rows BIGINT NOT NULL,
                audit_rows BIGINT NOT NULL, capacity_archive_rows BIGINT NOT NULL,
                snapshot_json NVARCHAR(MAX) NOT NULL);
        IF OBJECT_ID(N'dbo.rebuild_legacy_evidence', N'U') IS NULL
            CREATE TABLE dbo.rebuild_legacy_evidence (
                evidence_id TINYINT NOT NULL PRIMARY KEY CHECK (evidence_id=1),
                compatibility_mode BIT NOT NULL, phone_group_count BIGINT NOT NULL,
                phone_account_count BIGINT NOT NULL, phone_rows BIGINT NOT NULL, phone_hash CHAR(64) NOT NULL,
                account_rows BIGINT NOT NULL, account_hash CHAR(64) NOT NULL,
                setting_repair_count BIGINT NOT NULL, setting_survivor_rows BIGINT NOT NULL,
                setting_survivor_hash CHAR(64) NOT NULL, setting_source_rows BIGINT NOT NULL,
                setting_source_hash CHAR(64) NOT NULL, setting_rows BIGINT NOT NULL, setting_hash CHAR(64) NOT NULL);
        IF NOT EXISTS (SELECT 1 FROM dbo.schema_migrations WHERE name=N'{STARTED}')
            INSERT dbo.schema_migrations(name) VALUES (N'{STARTED}');
        COMMIT TRANSACTION;""",
    )
    conn.close()
    if schema_migrations_committed:
        print("PREPARATION_RESUME architecture_and_live_schema_already_committed; skipping completed stages.", flush=True)
    else:
        run_script(server, "architecture_migration.py")
        run_script(server, "live_migration.py", "--stop-before-grants")
    conn = connect(server)
    try:
        require(
            set(LIVE_MARKERS).issubset(markers(conn.cursor())),
            "Architecture and all Live schema markers must complete before reconciliation.",
        )
        repair(conn)
        require(REPAIR in markers(conn.cursor()), "Reviewed capacity repair marker is missing.")
        if PREPARED not in markers(conn.cursor()):
            execute_batch(
                conn,
                f"BEGIN TRANSACTION; INSERT dbo.schema_migrations(name) VALUES (N'{PREPARED}'); COMMIT TRANSACTION;",
            )
    finally:
        conn.close()


def continue_after_account_reconciliation(
    args, conn, *, grants_already_applied=False, partial_grant_resume=False,
    partial_grant_validated=False,
):
    from helper.db.account_reconciliation import verify_sql_reconciliation

    cur = conn.cursor()
    current = markers(cur)
    if partial_grant_resume:
        require(
            classify_rebuild_checkpoint(current) == "partial_grant_recovery_required",
            "Partial-grant resume requires exactly one durable grant marker.",
        )
        require(ACCOUNT_RECONCILIATION in current, "Partial-grant resume lacks durable account reconciliation.")
        verify_sql_reconciliation(cur, verify_capacity=False, verify_settings=True)
        baseline = verify_capacity_baseline(conn, require_live_pregrant=False)
        if not partial_grant_validated:
            diagnose_partial_grant_checkpoint(conn)
        snapshot = legacy_duplicate_snapshot(cur)
        validate_post_account_inventory(
            snapshot["phone_groups"], snapshot["setting_groups"],
            compatibility_enabled=args.legacy_rehearsal_compatibility,
        )
        legacy_snapshot = snapshot
        print("STAGE_START missing_psy_grant_only; committed grant is marker-skipped.", flush=True)
        conn.close()
        run_script(args.expected_server, "live_migration.py")
        conn = connect(args.expected_server)
        cur = conn.cursor()
        require(set(GRANTS) <= markers(cur), "Both PSY grant markers must be committed after resume.")
        verify_post_grant_capacity_state(cur, baseline["snapshot"])
        grants_already_applied = True
    elif grants_already_applied:
        require(
            set(GRANTS) <= current <= expected_migration_markers(require_complete=False),
            "Resume markers are not a supported committed post-grant stage.",
        )
        require(ACCOUNT_RECONCILIATION in current, "Post-grant resume lacks durable account reconciliation.")
        require(not (current & set(GRANTS)) or set(GRANTS) <= current,
                "Only one grant marker exists; run read-only partial-grant diagnosis and stop for review.")
        if classify_rebuild_checkpoint(current) == "post_grant_pre_setting":
            diagnose_post_grant_checkpoint(conn, compatibility_enabled=args.legacy_rehearsal_compatibility)
        verify_sql_reconciliation(
            cur,
            verify_capacity=False,
            verify_settings=SETTING_REPAIR not in current,
        )
        baseline = verify_capacity_baseline(conn, require_live_pregrant=False)
        verify_post_grant_capacity_state(cur, baseline["snapshot"])
    else:
        validate_pre_grant_checkpoint(current)
        verify_sql_reconciliation(cur)
    if grants_already_applied and SETTING_REPAIR in current:
        legacy_snapshot = rebuild_legacy_snapshot_after_setting_repair(
            cur, args.legacy_rehearsal_compatibility
        )
    else:
        snapshot = legacy_duplicate_snapshot(cur)
        validate_post_account_inventory(
            snapshot["phone_groups"],
            snapshot["setting_groups"],
            compatibility_enabled=args.legacy_rehearsal_compatibility,
        )
        if args.legacy_rehearsal_compatibility:
            validate_setting_repair_snapshot(snapshot)
        if grants_already_applied:
            legacy_snapshot = snapshot
        else:
            legacy_snapshot = None
    if not grants_already_applied:
        before = balance_snapshot(cur)
        audit_before = grant_audit_snapshot(cur)
        role_rows = cur.execute("SELECT user_id,role FROM dbo.users WHERE role IN ('ins','sch','ocon')").fetchall()
        grant_users = users_requiring_grants(role_rows, current)
        # A row-level baseline is committed and independently matched to
        # account evidence before the first irreversible grant stage can start.
        save_capacity_baseline(conn)
        conn.close()
        baseline_conn = connect(args.expected_server)
        try:
            baseline_report = verify_capacity_baseline(baseline_conn)
            print(
                "PREGRANT_CAPACITY_BASELINE_COMMIT_VERIFIED "
                + json.dumps({key: value for key, value in baseline_report.items() if key != "snapshot"}, sort_keys=True),
                flush=True,
            )
        finally:
            baseline_conn.close()

        run_script(args.expected_server, "live_migration.py")
        conn = connect(args.expected_server)
        cur = conn.cursor()
        require(set(GRANTS).issubset(markers(cur)), "Both purchaser grant migrations must be present.")
        verify_grant_audit_delta(audit_before, grant_audit_snapshot(cur), grant_users)
        legacy_snapshot = legacy_duplicate_snapshot(cur)
    elif legacy_snapshot is None:
        legacy_snapshot = legacy_duplicate_snapshot(cur)
    repaired_setting_snapshot = repair_reviewed_setting(conn, args.legacy_rehearsal_compatibility)
    if not grants_already_applied:
        expected = expected_balances(before, grant_users)
        observed = balance_snapshot(cur)
        require(
            all(observed.get(key) == value for key, value in expected.items())
            and all(value == (0, 0) for key, value in observed.items() if key not in expected),
            "Capacity aggregate changed beyond the approved grants; stop.",
        )
    ensure_remaining_application_schema(conn)
    cur = conn.cursor()
    verify_fresh_schema_parity(cur)
    counts = quiz_plan(cur)
    supplied = (args.expected_attempts, args.expected_answers, args.expected_skipped, args.expected_duplicates)
    require(supplied == counts, "Reviewed dynamic quiz source counts are required and must match.")
    conn.close()

    conn = connect(args.expected_server)
    try:
        run_quiz_backfill(args.expected_server, conn.cursor(), counts)
    finally:
        conn.close()
    conn = connect(args.expected_server)
    try:
        verify(
            conn,
            counts,
            require_complete=False,
            legacy_snapshot={
                "compatibility_enabled": args.legacy_rehearsal_compatibility,
                "snapshot": repaired_setting_snapshot,
            },
        )
        save_capacity_evidence(conn)
        save_legacy_evidence(conn, legacy_snapshot, args.legacy_rehearsal_compatibility)
    finally:
        conn.close()

    # Evidence is committed before the completion marker. Verify it from a new
    # guarded connection so an uncommitted transaction cannot produce a pass.
    conn = connect_for_verification(args.expected_server)
    try:
        verify(
            conn,
            counts,
            require_complete=False,
            require_capacity_evidence=True,
            legacy_snapshot={
                "compatibility_enabled": args.legacy_rehearsal_compatibility,
                "snapshot": repaired_setting_snapshot,
            },
        )
    finally:
        conn.close()

    commit_error = None
    conn = connect(args.expected_server)
    try:
        require(COMPLETE not in markers(conn.cursor()), "Completion marker already exists before finalization.")
        execute_batch(
            conn,
            f"BEGIN TRANSACTION; INSERT dbo.schema_migrations(name) VALUES (N'{COMPLETE}'); COMMIT TRANSACTION;",
        )
    except BaseException as exc:
        commit_error = exc
    finally:
        conn.close()

    # A fresh session resolves success, rollback, and uncertain commit outcomes.
    final_conn = connect_for_verification(args.expected_server)
    try:
        verify(final_conn, counts)
    except BaseException as verify_error:
        if commit_error is not None:
            raise RuntimeError(
                "Completion-marker commit outcome is uncertain; independent verification did not confirm a "
                "durable completed rebuild. Do not rerun grants or continue automatically."
            ) from commit_error
        raise verify_error
    finally:
        final_conn.close()
    if commit_error is not None:
        print("REBUILD_COMPLETION_COMMIT_CONFIRMED_BY_FRESH_CONNECTION", flush=True)
    final_conn = connect_for_verification(args.expected_server)
    try:
        verify_quiz_target(args.expected_server, final_conn.cursor(), counts)
    finally:
        final_conn.close()
    print("REBUILD_COMPLETE; independent verification passed.", flush=True)


def generated_sql_syntax_batches(compatibility_enabled):
    from helper.db.migrate_quiz_answers import BATCH_SQL, DATE_CHECK_SQL, VERIFY_BATCH_SQL

    def literalize_diagnostic_json(sql, expected):
        token = "CAST(? AS nvarchar(max))"
        require(sql.count(token) == expected, "SQL syntax diagnostic JSON placeholder count changed.")
        # PARSEONLY over an ODBC parameterized RPC raised 8180. Parsing an
        # equivalent Unicode JSON literal avoids RPC parameter metadata while
        # leaving the real parameterized migration SQL untouched.
        return sql.replace(token, "CAST(N'[]' AS nvarchar(max))")

    batches = [
        ("reviewed_setting_repair", reviewed_setting_repair_batch(compatibility_enabled), ()),
        ("quiz_batch", literalize_diagnostic_json(BATCH_SQL, 2), ()),
        ("quiz_verify_batch", literalize_diagnostic_json(VERIFY_BATCH_SQL, 2), ()),
        ("quiz_date_check", literalize_diagnostic_json(DATE_CHECK_SQL, 1), ()),
        ("completion_marker", f"BEGIN TRANSACTION; INSERT dbo.schema_migrations(name) VALUES (N'{COMPLETE}'); COMMIT TRANSACTION;", ()),
    ]

    capacity_sql = bind_repair_sql_target(
        (DB_DIR / "repair_reviewed_capacity_duplicates.sql").read_text(encoding="utf-8-sig")
    )
    require(capacity_sql.count("DECLARE @Apply bit = 0;") == 1, "Unexpected capacity repair script.")
    capacity_sql = capacity_sql.replace("DECLARE @Apply bit = 0;", "DECLARE @Apply bit = 1;")
    require(capacity_sql.count("DECLARE @SclPolicy nvarchar(20) = NULL;") == 1,
            "Unexpected capacity repair policy declaration.")
    capacity_sql = capacity_sql.replace(
        "DECLARE @SclPolicy nvarchar(20) = NULL;", "DECLARE @SclPolicy nvarchar(20) = N'preserve_sum';"
    )
    batches.append(("reviewed_capacity_repair", add_marker_before_commit(capacity_sql, REPAIR), ()))

    product_sql = product_table_ddl()
    batches.append(
        (
            "product_schema",
            f"BEGIN TRANSACTION; {product_sql}; INSERT dbo.schema_migrations(name) VALUES (N'{PRODUCT}'); COMMIT TRANSACTION;",
            (),
        )
    )
    purchase_sql = (DB_DIR / "migrations" / "2026_12_02_purchase_orders.sql").read_text(encoding="utf-8-sig")
    batches.append(("purchase_schema", add_marker_before_commit(purchase_sql, PAYMENT), ()))
    # PARSEONLY sees EXEC(N'...') as an opaque string, so parse each exact
    # dynamic trigger body separately after applying SQL string unescaping.
    dynamic_bodies = re.findall(r"EXEC\(N'((?:''|[^'])*)'\);", purchase_sql, re.S | re.I)
    require(len(dynamic_bodies) == 3, "Expected the three canonical purchase trigger bodies.")
    batches.extend((f"purchase_trigger_{index}", body.replace("''", "'"), ()) for index, body in enumerate(dynamic_bodies, 1))
    return batches


def syntax_validation_state(cur):
    return (
        tuple(sorted(markers(cur))),
        int(scalar(cur, "SELECT COUNT_BIG(*) FROM dbo.setting")),
        int(scalar(cur, "SELECT COUNT_BIG(*) FROM dbo.quiz_attempt")),
        int(scalar(cur, "SELECT COUNT_BIG(*) FROM dbo.quiz_question_answer")),
        int(scalar(cur, "SELECT @@TRANCOUNT")),
    )


def validate_sql_syntax(conn, compatibility_enabled):
    """Use SQL Server PARSEONLY on generated batches; this does not execute them."""
    cur = conn.cursor()
    before = syntax_validation_state(cur)
    validated = []
    parse_only_enabled = False
    try:
        cur.execute("SET PARSEONLY ON")
        parse_only_enabled = True
        for name, sql, params in generated_sql_syntax_batches(compatibility_enabled):
            cur.execute(sql, *params)
            validated.append(name)
            print(f"SQL_PARSEONLY_PASS {name}", flush=True)
        cur.execute("SET PARSEONLY OFF")
        parse_only_enabled = False
    finally:
        if parse_only_enabled:
            try:
                cur.execute("SET PARSEONLY OFF")
            except Exception:
                pass
        cur.close()
    after_cur = conn.cursor()
    try:
        after = syntax_validation_state(after_cur)
    finally:
        after_cur.close()
    require(before == after, "SQL syntax validation changed database state; stop for review.")
    print(
        "SQL_SYNTAX_VALIDATION_PASS; PARSEONLY checked generated batches without execution.",
        flush=True,
    )
    return validated


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--dry-run", action="store_true")
    modes.add_argument("--prepare-account-reconciliation", action="store_true")
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--verify", action="store_true")
    modes.add_argument("--diagnose-post-grant", action="store_true")
    modes.add_argument("--diagnose-post-backfill", action="store_true")
    modes.add_argument("--diagnose-purchase-schema", action="store_true")
    modes.add_argument("--finalize-post-backfill", action="store_true")
    modes.add_argument("--validate-sql-syntax", action="store_true")
    modes.add_argument(
        "--final-copy",
        action="store_true",
        help="Run the complete guarded workflow on AGB2B_COPY; pause for current account approval when needed.",
    )
    parser.add_argument(
        "--target-database", required=True, help="Must be an explicitly authorized copy target."
    )
    parser.add_argument("--expected-server", required=True)
    parser.add_argument("--confirm-offline-and-verified-backup", action="store_true")
    parser.add_argument("--runtime-manifest", help="Private account approval and verified phone corrections JSON.")
    parser.add_argument("--approval-policy", help="Private reusable decision policy; never commit this file.")
    parser.add_argument("--preview-file", help="Private current account preview output.")
    parser.add_argument("--approval-template", help="Private current account approval template output.")
    parser.add_argument(
        "--legacy-rehearsal-compatibility",
        action="store_true",
        help="Allow only the exact reviewed duplicate phone and setting inventory for isolated rehearsal.",
    )
    for name in ("attempts", "answers", "skipped", "duplicates"):
        parser.add_argument("--expected-" + name, type=int)
    args = parser.parse_args()
    global TARGET
    TARGET = args.target_database
    validate_target(args.target_database, os.environ.get("AG_DB_DATABASE"))
    if args.final_copy:
        require(TARGET == "AGB2B_COPY", "--final-copy is exclusively authorized for AGB2B_COPY.")
        os.environ["AG_FINAL_COPY_MODE"] = "1"
    conn = connect(args.expected_server)
    workflow_lock_conn = None
    try:
        if args.final_copy:
            workflow_lock_conn = connect(args.expected_server)
            lock_status = scalar(
                workflow_lock_conn.cursor(),
                """DECLARE @result int;
                   EXEC @result=sys.sp_getapplock @Resource=N'AGB2B_COPY_REFRESH_MIGRATION',
                     @LockMode='Exclusive',@LockOwner='Session',@LockTimeout=0,@DbPrincipal='public';
                   SELECT @result""",
            )
            require(int(lock_status) >= 0, "Another cooperating AGB2B_COPY migration runner holds the SQL lock.")
        cur = conn.cursor()
        current = markers(cur)
        if args.final_copy:
            run_final_copy(args, conn)
            return
        if args.diagnose_purchase_schema:
            diagnose_purchase_schema(conn)
            return
        if args.diagnose_post_backfill:
            diagnose_post_backfill(args, conn)
            return
        if args.finalize_post_backfill:
            require(
                args.legacy_rehearsal_compatibility,
                "Post-backfill finalization requires reviewed rehearsal compatibility mode.",
            )
            require(args.confirm_offline_and_verified_backup, "Explicit offline/backup confirmation required.")
            require(
                classify_rebuild_checkpoint(current) == "post_backfill_pre_finalization",
                "Finalization requires the exact post-backfill/pre-completion checkpoint.",
            )
            finalize_post_backfill(args, conn)
            return
        if args.verify or COMPLETE in current:
            require(
                current == expected_migration_markers(),
                "Completed verification requires the exact complete migration marker set.",
            )
            counts = quiz_plan(cur)
            verify(conn, counts)
            run_script(args.expected_server, "migrate_quiz_answers.py", "--verify-only", *options(counts))
            print("NO_SCHEMA_OR_CAPACITY_WRITES", flush=True)
            return
        if args.validate_sql_syntax:
            require(
                classify_rebuild_checkpoint(current) == "post_grant_pre_setting",
                "SQL syntax validation requires the exact post-grant/pre-setting checkpoint.",
            )
            require(args.legacy_rehearsal_compatibility, "SQL validation requires reviewed rehearsal compatibility mode.")
            validate_sql_syntax(conn, compatibility_enabled=True)
            return
        if args.apply:
            from helper.db.account_reconciliation import verify_sql_reconciliation

            require(
                PREPARED in current and ACCOUNT_RECONCILIATION in current,
                "Run --prepare-account-reconciliation and obtain exact account approval before --apply.",
            )
            checkpoint = classify_rebuild_checkpoint(current)
            if checkpoint == "post_grant_pre_setting":
                require(args.legacy_rehearsal_compatibility, "Post-grant recovery requires the exact reviewed legacy mode.")
                require(args.confirm_offline_and_verified_backup, "Explicit offline/backup confirmation required.")
                continue_after_account_reconciliation(args, conn, grants_already_applied=True)
                return
            if checkpoint == "partial_grant_recovery_required":
                diagnose_partial_grant_checkpoint(conn)
            require(checkpoint == "pre_grant", "Apply is not at an exact supported migration checkpoint.")
            verify_sql_reconciliation(cur, verify_capacity=True, verify_settings=True)
            require(args.confirm_offline_and_verified_backup, "Explicit offline/backup confirmation required.")
            continue_after_account_reconciliation(args, conn)
            return
        if args.diagnose_post_grant:
            require(args.legacy_rehearsal_compatibility, "Read-only diagnosis requires explicit reviewed legacy mode.")
            diagnose_post_grant_checkpoint(conn, compatibility_enabled=True)
            return
        require(
            current <= set(LIVE_MARKERS + GRANTS) and not exists(cur, "ocon") and exists(cur, "wCon"),
            "Not a fresh legacy restore or it contains unknown migration markers; inspect before proceeding.",
        )
        parents, packages = duplicate_groups(cur)
        print("CAPACITY_DUPLICATE_GROUPS", sorted(parents), sorted(packages), flush=True)
        approved_duplicates(parents, packages)
        legacy_snapshot = legacy_duplicate_snapshot(cur)
        validate_legacy_duplicate_inventory(
            legacy_snapshot["phone_groups"],
            legacy_snapshot["setting_groups"],
            compatibility_enabled=args.legacy_rehearsal_compatibility,
        )
        if args.legacy_rehearsal_compatibility:
            validate_setting_repair_snapshot(legacy_snapshot)
            print("LEGACY_DUPLICATE_INVENTORY_APPROVED groups=16 accounts=34 setting_ids=1072,1073", flush=True)
        require(not any(exists(cur, t) for t in TABLES), "Unexpected purchase schema on restored source.")
        require(not exists(cur, CAPACITY_EVIDENCE_TABLE), "Unexpected durable rebuild evidence on restored source.")
        require(not exists(cur, LEGACY_EVIDENCE_TABLE), "Unexpected legacy exception evidence on restored source.")
        if args.dry_run:
            repair_preview(conn)
            print("SETTING_REPAIR_PREVIEW read-only; exact reviewed setting pair validated.", flush=True)
            run_script(args.expected_server, "architecture_migration.py", "--dry-run")
            counts = quiz_plan(cur)
            print(
                f"QUIZ_PLAN attempts={counts[0]} answers={counts[1]} skipped={counts[2]} duplicates={counts[3]}",
                flush=True,
            )
            print("REBUILD_PLAN_COMPLETE; no writes. Reconciliation approval is required before grants.", flush=True)
            return
        require(args.confirm_offline_and_verified_backup, "Explicit offline/backup confirmation required.")
        legacy_snapshot = legacy_duplicate_snapshot(cur)
        validate_legacy_duplicate_inventory(
            legacy_snapshot["phone_groups"],
            legacy_snapshot["setting_groups"],
            compatibility_enabled=args.legacy_rehearsal_compatibility,
        )
        prepare_account_reconciliation(conn, args.expected_server)
        print("ACCOUNT_RECONCILIATION_PREPARED; review the private reconciliation preview before grants.", flush=True)
        return
    finally:
        if workflow_lock_conn is not None:
            try:
                workflow_lock_conn.cursor().execute(
                    "EXEC sys.sp_releaseapplock @Resource=N'AGB2B_COPY_REFRESH_MIGRATION',"
                    "@LockOwner='Session',@DbPrincipal='public'"
                )
            except Exception:
                pass
            workflow_lock_conn.close()
        try:
            conn.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
