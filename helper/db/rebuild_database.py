"""Candidate guarded rehearsal runner; requires a separately restored legacy DB.
Never targets AGB2B or the existing AGB2B_COPY. No gateway access.
An interrupted run is intentionally not automatically restarted.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
DB_DIR = Path(__file__).resolve().parent
TARGET = "AGB2B_REHEARSAL_COPY"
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
COMPLETE = "2026_12_05_rehearsal_rebuild_complete"
STARTED = "2026_12_06_rehearsal_rebuild_started"
EXPECTED_PARENT_GROUPS = {(1684, 2), (3896, 4)}
EXPECTED_PACKAGE_GROUPS = {(1684, "AG", 2), (1684, "SCL", 2), (3896, "AG", 4), (3896, "SCL", 4)}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def validate_target(target, configured):
    require(target == TARGET, "Only the explicitly named rehearsal database is allowed.")
    require(configured == TARGET, "AG_DB_DATABASE must exactly match the explicit target.")
    return target


def connect(server):
    import pyodbc

    import config

    validate_target(TARGET, os.environ.get("AG_DB_DATABASE"))
    require(not config.MELLAT_ENABLED, "Disable Mellat before migration.")
    conn = pyodbc.connect(config.DB_CONN_STRING, autocommit=True)
    try:
        actual, database = (
            conn.cursor().execute("SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')), DB_NAME()").fetchone()
        )
        require(
            database == TARGET and actual.casefold() == server.casefold(),
            "Actual server/database does not match the approved rehearsal target.",
        )
        return conn
    except BaseException:
        conn.close()
        raise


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


def quiz_plan(cur):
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


def run_script(server, name, *args):
    with_connection = connect(server)
    with_connection.close()
    child_env = os.environ.copy()
    child_env.update(
        {
            "AG_DB_DATABASE": TARGET,
            "AG_REBUILD_EXPECTED_DATABASE": TARGET,
            "AG_REBUILD_EXPECTED_SERVER": server,
            "AG_MELLAT_ENABLED": "false",
        }
    )
    subprocess.run([sys.executable, "-u", str(DB_DIR / name), *args], cwd=ROOT, env=child_env, check=True)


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
    sql = (DB_DIR / "repair_reviewed_capacity_duplicates.sql").read_text(encoding="utf-8-sig")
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
                r"\s*\[([^]]+)\]\s+([A-Z]+)\b(?:\((MAX|\d+(?:,\s*\d+)?)\))?.*?\b(NOT NULL|NULL)\b",
                line.strip(),
                re.I,
            )
            if match:
                col, type_name, size, nullability = match.groups()
                if type_name.casefold() == "datetime2" and size is None:
                    size = "7"
                columns[col.casefold()] = (type_name.casefold(), size, nullability.casefold() == "null")
        manifest[table.casefold()] = columns
    return manifest


def verify_purchase_columns(cur, sql):
    manifest = purchase_column_manifest(sql)
    require(set(manifest) == set(TABLES), "Purchase migration column manifest is incomplete.")
    for table, expected in manifest.items():
        rows = cur.execute(
            """SELECT c.name, TYPE_NAME(c.user_type_id), c.max_length, c.precision, c.scale, c.is_nullable
               FROM sys.columns c WHERE c.object_id=OBJECT_ID(?)""",
            "dbo." + table,
        ).fetchall()
        actual = {}
        for name, type_name, max_length, precision, scale, nullable in rows:
            type_name = str(type_name).casefold()
            if type_name in {"nvarchar", "nchar"} and max_length != -1:
                size = str(max_length // 2)
            elif type_name in {"varchar", "char", "varbinary", "binary"}:
                size = "max" if max_length == -1 else str(max_length)
            elif type_name in {"decimal", "numeric"}:
                size = f"{precision},{scale}"
            elif type_name in {"datetime2", "time", "datetimeoffset"}:
                size = str(scale)
            else:
                size = None
            actual[str(name).casefold()] = (type_name, size, bool(nullable))
        require(actual == expected, f"Purchase table dbo.{table} columns/types/nullability differ from migration DDL.")


def purchase_constraint_manifest(sql):
    result = {}
    normalized = lambda value: re.sub(r"[\[\]()]|\s+", "", value).casefold()
    for name, child, parent, referenced in re.findall(
        r"CONSTRAINT\s+\[([^]]+)\]\s+FOREIGN KEY\s*\(([^)]*)\)\s*REFERENCES\s+\[dbo\]\.\[([^]]+)\]\s*\(([^)]*)\)",
        sql,
        re.I | re.S,
    ):
        result[name] = (
            "FOREIGN_KEY_CONSTRAINT",
            tuple(re.findall(r"\[([^]]+)\]", child)),
            parent.casefold(),
            tuple(re.findall(r"\[([^]]+)\]", referenced)),
        )
    for name, columns in re.findall(r"CONSTRAINT\s+\[([^]]+)\]\s+UNIQUE\s*\(([^)]*)\)", sql, re.I | re.S):
        result[name] = ("UNIQUE_CONSTRAINT", tuple(re.findall(r"\[([^]]+)\]", columns)))
    for match in re.finditer(r"CONSTRAINT\s+\[([^]]+)\]\s+CHECK\s*\(", sql, re.I):
        depth = 1
        end = match.end()
        while end < len(sql) and depth:
            if sql[end] == "(":
                depth += 1
            elif sql[end] == ")":
                depth -= 1
            end += 1
        result[match.group(1)] = ("CHECK_CONSTRAINT", normalized(sql[match.end() : end - 1]))
    for name in re.findall(r"CONSTRAINT\s+\[([^]]+)\]\s+DEFAULT\b", sql, re.I):
        result[name] = ("DEFAULT_CONSTRAINT",)
    return result


def verify_purchase_constraints(cur, sql):
    manifest = purchase_constraint_manifest(sql)
    for name, expected in manifest.items():
        actual = cur.execute("SELECT type_desc, parent_object_id FROM sys.objects WHERE name=?", name).fetchone()
        require(
            actual is not None and str(actual[0]) == expected[0],
            f"Purchase constraint {name} has the wrong type or is missing.",
        )
        if expected[0] == "FOREIGN_KEY_CONSTRAINT":
            rows = cur.execute(
                """SELECT pc.name, OBJECT_NAME(fkc.referenced_object_id), rc.name, fkc.constraint_column_id
                   FROM sys.foreign_key_columns fkc
                   JOIN sys.columns pc ON pc.object_id=fkc.parent_object_id AND pc.column_id=fkc.parent_column_id
                   JOIN sys.columns rc ON rc.object_id=fkc.referenced_object_id AND rc.column_id=fkc.referenced_column_id
                   WHERE fkc.constraint_object_id=OBJECT_ID(?) ORDER BY fkc.constraint_column_id""",
                "dbo." + name,
            ).fetchall()
            require(
                tuple(str(row[0]).casefold() for row in rows) == tuple(value.casefold() for value in expected[1])
                and tuple(str(row[1]).casefold() for row in rows) == (expected[2],) * len(rows)
                and tuple(str(row[2]).casefold() for row in rows) == tuple(value.casefold() for value in expected[3]),
                f"Purchase foreign key {name} differs from migration DDL.",
            )
        elif expected[0] == "UNIQUE_CONSTRAINT":
            rows = cur.execute(
                """SELECT c.name, ic.key_ordinal FROM sys.key_constraints k
                   JOIN sys.index_columns ic ON ic.object_id=k.parent_object_id AND ic.index_id=k.unique_index_id
                   JOIN sys.columns c ON c.object_id=ic.object_id AND c.column_id=ic.column_id
                   WHERE k.name=? AND ic.key_ordinal>0 ORDER BY ic.key_ordinal""",
                name,
            ).fetchall()
            require(
                tuple(str(row[0]).casefold() for row in rows) == tuple(value.casefold() for value in expected[1]),
                f"Purchase unique constraint {name} has different key columns or order.",
            )
        elif expected[0] == "CHECK_CONSTRAINT":
            actual_definition = cur.execute(
                "SELECT definition FROM sys.check_constraints WHERE name=?", name
            ).fetchone()
            normalize = lambda value: re.sub(r"[\[\]()]|\s+", "", str(value)).casefold()
            require(
                actual_definition is not None and normalize(actual_definition[0]) == expected[1],
                f"Purchase check constraint {name} definition differs from migration DDL.",
            )


LEGACY_SCHEMA_EXCEPTIONS = {"quiz_answer", "capacity_old", "schema_migrations"}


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
            nullable = not bool(re.search(r"\bNOT\s+NULL\b|\bPRIMARY\s+KEY\b", line, re.I))
            if type_name.casefold() == "datetime2" and size is None:
                size = "7"
            columns[column_name.casefold()] = (type_name.casefold(), size, nullable)
        require(columns, f"Fresh schema DDL for {table} has no parsed columns.")
        manifest[table.casefold()] = columns
    return manifest


def physical_column_signature(type_name, max_length, precision, scale, nullable):
    type_name = str(type_name).casefold()
    if type_name in {"nvarchar", "nchar"} and max_length != -1:
        size = str(max_length // 2)
    elif type_name in {"varchar", "char", "varbinary", "binary"}:
        size = "max" if max_length == -1 else str(max_length)
    elif type_name in {"decimal", "numeric"}:
        size = f"{precision},{scale}"
    elif type_name in {"datetime2", "time", "datetimeoffset"}:
        size = str(scale)
    else:
        size = None
    return type_name, size, bool(nullable)


def verify_fresh_schema_parity(cur):
    manifest = fresh_schema_column_manifest()
    actual_tables = {
        str(row[0]).casefold()
        for row in cur.execute("SELECT name FROM sys.tables WHERE schema_id=SCHEMA_ID('dbo')").fetchall()
    }
    expected_tables = set(manifest) | set(TABLES) | LEGACY_SCHEMA_EXCEPTIONS
    missing = set(manifest) - actual_tables
    extras = {
        table
        for table in actual_tables - expected_tables
        if table not in LEGACY_SCHEMA_EXCEPTIONS and not table.endswith("_old")
    }
    require(not missing, f"Migrated schema is missing fresh-creator tables: {sorted(missing)}")
    require(not extras, f"Unexpected migrated tables outside documented legacy exceptions: {sorted(extras)}")
    for table, expected_columns in manifest.items():
        rows = cur.execute(
            """SELECT c.name, TYPE_NAME(c.user_type_id), c.max_length, c.precision, c.scale, c.is_nullable
               FROM sys.columns c WHERE c.object_id=OBJECT_ID(?)""",
            "dbo." + table,
        ).fetchall()
        actual_columns = {
            str(name).casefold(): physical_column_signature(type_name, max_length, precision, scale, nullable)
            for name, type_name, max_length, precision, scale, nullable in rows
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


def verify(conn, counts, *, require_complete=True):
    cur = conn.cursor()
    expected_markers = set(LIVE_MARKERS + GRANTS + (REPAIR, PAYMENT, STARTED))
    if require_complete:
        expected_markers.add(COMPLETE)
    require(markers(cur) == expected_markers, "Migration markers differ from the exact completed rebuild set.")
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
    require(
        not scalar(
            cur,
            """SELECT COUNT_BIG(*) FROM dbo.capacity_package p
               OUTER APPLY (SELECT TOP (1) l.allowed, l.used FROM dbo.capacity_logs l
                           WHERE l.capacity_package_id=p.capacity_package_id ORDER BY l.id DESC) latest
               WHERE latest.allowed IS NULL OR latest.used IS NULL
                  OR p.allowed<>latest.allowed OR p.used<>latest.used""",
        ),
        "Capacity balance differs from its latest grant audit record.",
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
    require(
        not scalar(
            cur,
            f"""SELECT COUNT_BIG(*) FROM dbo.users u
                JOIN dbo.schema_migrations m ON m.name=CASE WHEN u.role='sch' THEN ? ELSE ? END
                CROSS JOIN (VALUES {",".join("(?)" for _ in PSY)}) packages(package_name)
                OUTER APPLY (
                    SELECT COUNT_BIG(*) AS grant_count FROM dbo.capacity_logs l
                    WHERE l.user_id=u.user_id AND l.package_name=packages.package_name AND l.[change]=1
                      AND l.created_time>=DATEADD(second,-2,m.applied_at)
                ) audit
                WHERE u.role IN ('ins','ocon','sch') AND audit.grant_count<>1""",
            GRANTS[1],
            GRANTS[0],
            *PSY,
        ),
        "Initial purchaser grant audit records are missing or duplicated.",
    )
    require(all(exists(cur, t) for t in TABLES), "Purchase schema incomplete.")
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
    expected_triggers = {
        "trg_purchase_order_item_immutable": "purchase_order_item",
        "trg_purchase_order_snapshot_immutable": "purchase_order",
        "trg_purchase_order_no_delete": "purchase_order",
    }
    for trigger, parent in expected_triggers.items():
        actual = cur.execute(
            """SELECT s.name, t.name, OBJECT_SCHEMA_NAME(tr.object_id), tr.is_disabled,
                      OBJECT_DEFINITION(tr.object_id)
               FROM sys.triggers tr JOIN sys.tables t ON t.object_id=tr.parent_id
               JOIN sys.schemas s ON s.schema_id=t.schema_id WHERE tr.name=?""",
            trigger,
        ).fetchone()
        require(
            actual is not None
            and str(actual[0]).casefold() == "dbo"
            and str(actual[1]).casefold() == parent
            and str(actual[2]).casefold() == "dbo"
            and not bool(actual[3])
            and actual[4] is not None,
            f"Purchase trigger {trigger} is missing, disabled, or owned by the wrong table/schema.",
        )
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
    print("DATABASE_VERIFY_PASS", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--dry-run", action="store_true")
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--verify", action="store_true")
    parser.add_argument(
        "--target-database", required=True, help="Must be the newly restored AGB2B_REHEARSAL_COPY target."
    )
    parser.add_argument("--expected-server", required=True)
    parser.add_argument("--confirm-offline-and-verified-backup", action="store_true")
    for name in ("attempts", "answers", "skipped", "duplicates"):
        parser.add_argument("--expected-" + name, type=int)
    args = parser.parse_args()
    validate_target(args.target_database, os.environ.get("AG_DB_DATABASE"))
    conn = connect(args.expected_server)
    try:
        cur = conn.cursor()
        current = markers(cur)
        counts = quiz_plan(cur)
        if args.verify or COMPLETE in current:
            verify(conn, counts)
            run_script(args.expected_server, "migrate_quiz_answers.py", "--verify-only", *options(counts))
            print("NO_SCHEMA_OR_CAPACITY_WRITES", flush=True)
            return
        require(
            current <= set(LIVE_MARKERS + GRANTS) and not exists(cur, "ocon") and exists(cur, "wCon"),
            "Not a fresh legacy restore or it contains unknown migration markers; inspect before proceeding.",
        )
        parents, packages = duplicate_groups(cur)
        print("CAPACITY_DUPLICATE_GROUPS", sorted(parents), sorted(packages), flush=True)
        approved_duplicates(parents, packages)
        require(not any(exists(cur, t) for t in TABLES), "Unexpected purchase schema on restored source.")
        if args.dry_run:
            repair_preview(conn)
            run_script(args.expected_server, "architecture_migration.py", "--dry-run")
            print("REBUILD_PLAN_COMPLETE; no writes. Later stages require the converted schema.", flush=True)
            return
        require(args.confirm_offline_and_verified_backup, "Explicit offline/backup confirmation required.")
        supplied = (args.expected_attempts, args.expected_answers, args.expected_skipped, args.expected_duplicates)
        require(supplied == counts, "Reviewed source counts required and must match.")
        require(
            not scalar(cur, "SELECT COUNT_BIG(*) FROM dbo.capacity WHERE user_id IS NULL")
            and not scalar(
                cur,
                "SELECT COUNT_BIG(*) FROM dbo.capacity_package WHERE user_id IS NULL OR package_name IS NULL OR allowed IS NULL OR used IS NULL OR allowed<0 OR used<0",
            ),
            "Unexpected capacity key/counter before migration.",
        )
        before = balance_snapshot(cur)
        audit_before = grant_audit_snapshot(cur)
        role_rows = cur.execute(
            "SELECT user_id, role FROM dbo.users WHERE role IN ('ins','sch','ocon','wCon')"
        ).fetchall()
        grant_users = users_requiring_grants(role_rows, current)
        execute_batch(
            conn,
            f"""
            BEGIN TRANSACTION;
            IF OBJECT_ID(N'dbo.schema_migrations', N'U') IS NULL
                CREATE TABLE dbo.schema_migrations ([name] NVARCHAR(255) NOT NULL PRIMARY KEY, [applied_at] DATETIME NOT NULL DEFAULT GETDATE());
            INSERT INTO dbo.schema_migrations(name) VALUES (N'{STARTED}');
            COMMIT TRANSACTION;
            """,
        )
        cur.close()
        conn.close()
        run_script(args.expected_server, "architecture_migration.py")
        run_script(args.expected_server, "live_migration.py")
        conn = connect(args.expected_server)
        require(set(GRANTS).issubset(markers(conn.cursor())), "Both grant migrations must be present and applied.")
        verify_grant_audit_delta(audit_before, grant_audit_snapshot(conn.cursor()), grant_users)
        repair(conn)
        expected = expected_balances(before, grant_users)
        observed = balance_snapshot(conn.cursor())
        require(
            all(observed.get(k) == v for k, v in expected.items())
            and all(v == (0, 0) for k, v in observed.items() if k not in expected),
            "Capacity aggregate changed beyond the approved grants; stop.",
        )
        purchase_schema(conn)
        conn.close()
        run_script(args.expected_server, "migrate_quiz_answers.py", "--dry-run", *options(counts))
        run_script(args.expected_server, "migrate_quiz_answers.py", "--apply", *options(counts))
        conn = connect(args.expected_server)
        run_script(args.expected_server, "migrate_quiz_answers.py", "--verify-only", *options(counts))
        verify(conn, counts, require_complete=False)
        execute_batch(
            conn,
            f"BEGIN TRANSACTION; INSERT INTO dbo.schema_migrations(name) VALUES (N'{COMPLETE}'); COMMIT TRANSACTION;",
        )
        verify(conn, counts)
        print("REBUILD_COMPLETE; run rollback-only purchase smoke separately.", flush=True)
    finally:
        try:
            conn.close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
