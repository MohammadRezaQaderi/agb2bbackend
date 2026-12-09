"""
Apply incremental database changes to an existing AGB2B database.

This module is intentionally additive and idempotent. It must not drop,
rename, truncate, or rebuild existing tables because production data already
exists in the current schema.

Usage:
    python helper/db/live_migration.py
    python helper/db/live_migration.py --dry-run
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from config import DB_CONN_STRING
from quiz_packages.psy.generated_manifest import PACKAGE_NAMES as PSY_PACKAGE_NAMES

if TYPE_CHECKING:
    import pyodbc


@dataclass(frozen=True)
class Migration:
    name: str
    apply: Callable[[pyodbc.Connection, pyodbc.Cursor, bool], None]


def quote_identifier(identifier: str) -> str:
    return f"[{identifier.replace(']', ']]')}]"


def get_table_schema(cursor: pyodbc.Cursor, table_name: str) -> str:
    cursor.execute(
        """
        SELECT TABLE_SCHEMA
        FROM INFORMATION_SCHEMA.TABLES
        WHERE TABLE_NAME = ? AND TABLE_TYPE = 'BASE TABLE'
        ORDER BY CASE WHEN TABLE_SCHEMA = 'dbo' THEN 0 ELSE 1 END
        """,
        table_name,
    )
    row = cursor.fetchone()
    if row is None:
        raise RuntimeError(f"Required table '{table_name}' does not exist.")
    return row.TABLE_SCHEMA


def column_exists(cursor: pyodbc.Cursor, schema_name: str, table_name: str, column_name: str) -> bool:
    cursor.execute(
        """
        SELECT 1
        FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = ? AND TABLE_NAME = ? AND COLUMN_NAME = ?
        """,
        schema_name,
        table_name,
        column_name,
    )
    return cursor.fetchone() is not None


def ensure_migration_log_table(conn: pyodbc.Connection, cursor: pyodbc.Cursor, dry_run: bool) -> None:
    sql = """
    IF OBJECT_ID(N'[dbo].[schema_migrations]', N'U') IS NULL
    BEGIN
        CREATE TABLE [dbo].[schema_migrations] (
            [name] NVARCHAR(255) NOT NULL PRIMARY KEY,
            [applied_at] DATETIME NOT NULL DEFAULT GETDATE()
        )
    END
    """
    if dry_run:
        print("DRY RUN: ensure [dbo].[schema_migrations] exists")
        return
    cursor.execute(sql)
    conn.commit()


def migration_ocon_logo(conn: pyodbc.Connection, cursor: pyodbc.Cursor, dry_run: bool) -> None:
    try:
        table_name = "ocon"
        schema_name = get_table_schema(cursor, table_name)
    except RuntimeError:
        table_name = "wCon"
        schema_name = get_table_schema(cursor, table_name)

    column_name = "logo"

    if column_exists(cursor, schema_name, table_name, column_name):
        print(f"SKIP: {schema_name}.{table_name}.{column_name} already exists")
        return

    table_ref = f"{quote_identifier(schema_name)}.{quote_identifier(table_name)}"
    sql = f"ALTER TABLE {table_ref} ADD {quote_identifier(column_name)} VARCHAR(MAX) NULL"

    if dry_run:
        print(f"DRY RUN: {sql}")
        return

    cursor.execute(sql)
    conn.commit()
    print(f"APPLIED: added {schema_name}.{table_name}.{column_name}")


def migration_student_education(conn: pyodbc.Connection, cursor: pyodbc.Cursor, dry_run: bool) -> None:
    schema_name = get_table_schema(cursor, "stu")
    table_ref = f"{quote_identifier(schema_name)}.[stu]"
    for column_name, sql_type in (("education_level", "NVARCHAR(10)"), ("education_field", "NVARCHAR(30)")):
        if column_exists(cursor, schema_name, "stu", column_name):
            print(f"SKIP: {schema_name}.stu.{column_name} already exists")
            continue
        sql = f"ALTER TABLE {table_ref} ADD {quote_identifier(column_name)} {sql_type} NULL"
        if dry_run:
            print(f"DRY RUN: {sql}")
        else:
            cursor.execute(sql)

    # Historical rows are assigned by the birth year cutoff. The field cannot
    # be inferred from birth_date and intentionally remains NULL for existing rows.
    cutoff = int(os.getenv("AG_STUDENT_SECOND_PERIOD_MAX_BIRTH_YEAR", "1390"))
    if dry_run:
        print(f"DRY RUN: backfill dbo.stu.education_level using birth_date cutoff {cutoff}")
        return

    cursor.execute(f"SELECT [user_id], [birth_date] FROM {table_ref} WHERE [education_level] IS NULL")
    persian_digits = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    updates = []
    for row in cursor.fetchall():
        try:
            birth_year = int(str(row.birth_date).translate(persian_digits))
        except (TypeError, ValueError):
            continue
        if 1000 <= birth_year <= 9999:
            updates.append(("second" if birth_year <= cutoff else "first", row.user_id))
    if updates:
        cursor.executemany(
            f"UPDATE {table_ref} SET [education_level] = ? WHERE [user_id] = ? AND [education_level] IS NULL",
            updates,
        )
    conn.commit()
    print(f"APPLIED: added education columns and backfilled {len(updates)} student rows")


def migration_student_archiving(conn: pyodbc.Connection, cursor: pyodbc.Cursor, dry_run: bool) -> None:
    schema_name = get_table_schema(cursor, "stu")
    table_ref = f"{quote_identifier(schema_name)}.[stu]"
    columns = (
        ("is_archived", "BIT NOT NULL DEFAULT 0"),
        ("archived_at", "DATETIME NULL"),
        ("archived_by", "INT NULL"),
    )

    changed = False
    for column_name, sql_type in columns:
        if column_exists(cursor, schema_name, "stu", column_name):
            print(f"SKIP: {schema_name}.stu.{column_name} already exists")
            continue

        sql = f"ALTER TABLE {table_ref} ADD {quote_identifier(column_name)} {sql_type}"
        if dry_run:
            print(f"DRY RUN: {sql}")
        else:
            cursor.execute(sql)
            changed = True

    if not dry_run and changed:
        conn.commit()
        print("APPLIED: student archiving columns")


def migration_quiz_labels(conn: pyodbc.Connection, cursor: pyodbc.Cursor, dry_run: bool) -> None:
    try:
        existing_schema = get_table_schema(cursor, "quiz_labels")
    except RuntimeError:
        existing_schema = None
    if existing_schema:
        print(f"SKIP: {existing_schema}.quiz_labels already exists")
        return

    schema_name = get_table_schema(cursor, "users")
    table_ref = f"{quote_identifier(schema_name)}.[quiz_labels]"
    user_ref = f"{quote_identifier(schema_name)}.[users]"
    sql = f"""
        CREATE TABLE {table_ref} (
            [id] INT IDENTITY(1, 1) PRIMARY KEY,
            [user_id] INT NOT NULL,
            [quiz_kind] VARCHAR(50) NOT NULL,
            [labels_json] NVARCHAR(MAX) NOT NULL,
            [metadata_json] NVARCHAR(MAX) NULL,
            [definition_version] VARCHAR(50) NOT NULL,
            [scoring_version] VARCHAR(50) NOT NULL,
            [created_time] DATETIME DEFAULT GETDATE(),
            [edited_time] DATETIME DEFAULT GETDATE(),
            CONSTRAINT [uq_quiz_labels_user_kind] UNIQUE ([user_id], [quiz_kind]),
            CONSTRAINT [fk_quiz_labels_user]
                FOREIGN KEY ([user_id]) REFERENCES {user_ref}([user_id]),
            CONSTRAINT [ck_quiz_labels_json] CHECK (ISJSON([labels_json]) = 1),
            CONSTRAINT [ck_quiz_labels_metadata_json]
                CHECK ([metadata_json] IS NULL OR ISJSON([metadata_json]) = 1)
        )
    """
    if dry_run:
        print(f"DRY RUN: create {schema_name}.quiz_labels")
        print(sql.strip())
        return

    cursor.execute(sql)
    conn.commit()
    print(f"APPLIED: created {schema_name}.quiz_labels")


def migration_psy_capacity_packages(conn: pyodbc.Connection, cursor: pyodbc.Cursor, dry_run: bool) -> None:
    capacity_schema = get_table_schema(cursor, "capacity")
    package_schema = get_table_schema(cursor, "capacity_package")
    capacity_ref = f"{quote_identifier(capacity_schema)}.[capacity]"
    package_ref = f"{quote_identifier(package_schema)}.[capacity_package]"
    has_total_allowed = column_exists(
        cursor,
        package_schema,
        "capacity_package",
        "total_allowed",
    )
    package_values = ", ".join("(?)" for _ in PSY_PACKAGE_NAMES)
    columns = "[capacity_id], [package_name], [user_id], [allowed], [used], [created_time], [edited_time]"
    values = "c.[capacity_id], p.[package_name], c.[user_id], 0, 0, GETDATE(), GETDATE()"
    if has_total_allowed:
        columns = columns.replace("[allowed]", "[total_allowed], [allowed]")
        values = values.replace("c.[user_id], 0", "c.[user_id], 0, 0", 1)

    sql = f"""
        INSERT INTO {package_ref} ({columns})
        SELECT {values}
        FROM (
            SELECT [user_id], MIN([capacity_id]) AS [capacity_id]
            FROM {capacity_ref}
            WHERE [user_id] IS NOT NULL
            GROUP BY [user_id]
        ) AS c
        CROSS JOIN (VALUES {package_values}) AS p([package_name])
        WHERE NOT EXISTS (
              SELECT 1
              FROM {package_ref} AS existing
              WHERE existing.[user_id] = c.[user_id]
                AND existing.[package_name] = p.[package_name]
          )
    """

    if dry_run:
        print(f"DRY RUN: add missing zero-capacity rows for {len(PSY_PACKAGE_NAMES)} PSY packages")
        return

    cursor.execute(sql, *PSY_PACKAGE_NAMES)
    inserted_rows = cursor.rowcount
    conn.commit()
    print(f"APPLIED: added {inserted_rows} missing PSY capacity rows")


def migration_grant_psy_capacity_to_ins_ocon(
    conn: pyodbc.Connection,
    cursor: pyodbc.Cursor,
    dry_run: bool,
    *,
    role_parameters: tuple[str, ...] = ("ins", "ocon"),
) -> None:
    """
    Grant one unit of each PSY package to existing accounts in the supplied roles.
    Default scope is ins/ocon; the separately marked school migration passes
    only sch. Together the two migrations cover every eligible existing
    purchaser in all three roles without replaying either role family.

    Existing balances are incremented, never replaced. Missing capacity
    parents are created only when absent, and missing package rows are
    inserted with one unit. The migration marker is committed by
    mark_migration_applied(), in the same transaction as these changes.

    Operational order: run this migration before deploying the new signup
    behavior. Otherwise, accounts created after that deployment would receive
    the PSY signup grant and then be included in this existing-account grant.
    """
    if not dry_run:
        # End the read-only migration-marker lookup transaction first, then
        # run preflight, grants, audit logs, and the marker in one serializable
        # transaction.
        conn.commit()
        cursor.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")

    users_schema = get_table_schema(cursor, "users")
    capacity_schema = get_table_schema(cursor, "capacity")
    package_schema = get_table_schema(cursor, "capacity_package")
    logs_schema = get_table_schema(cursor, "capacity_logs")

    users_ref = f"{quote_identifier(users_schema)}.[users]"
    capacity_ref = f"{quote_identifier(capacity_schema)}.[capacity]"
    package_ref = f"{quote_identifier(package_schema)}.[capacity_package]"
    logs_ref = f"{quote_identifier(logs_schema)}.[capacity_logs]"

    has_total_allowed = column_exists(
        cursor,
        package_schema,
        "capacity_package",
        "total_allowed",
    )
    required_log_columns = (
        "user_id",
        "capacity_id",
        "capacity_package_id",
        "package_name",
        "allowed",
        "used",
        "change",
    )
    missing_log_columns = [
        name for name in required_log_columns if not column_exists(cursor, logs_schema, "capacity_logs", name)
    ]
    if missing_log_columns:
        raise RuntimeError(
            "Cannot grant initial PSY capacity: capacity_logs is missing "
            f"required audit columns: {', '.join(missing_log_columns)}"
        )

    package_values = ", ".join("(?)" for _ in PSY_PACKAGE_NAMES)
    package_placeholders = ", ".join("?" for _ in PSY_PACKAGE_NAMES)
    if role_parameters not in (("ins", "ocon"), ("sch",)):
        raise ValueError("Unsupported initial PSY grant role scope.")
    role_placeholders = ", ".join("?" for _ in role_parameters)
    role_label = "/".join(role_parameters)

    cursor.execute(
        f"SELECT COUNT_BIG(*) FROM {users_ref} WHERE [role] IN ({role_placeholders})",
        *role_parameters,
    )
    eligible_users = int(cursor.fetchone()[0] or 0)

    cursor.execute(
        f"""
        SELECT COUNT_BIG(*)
        FROM {users_ref} AS u
        WHERE u.[role] IN ({role_placeholders})
          AND NOT EXISTS (
              SELECT 1
              FROM {capacity_ref} AS c
              WHERE c.[user_id] = u.[user_id]
          )
        """,
        *role_parameters,
    )
    users_without_capacity_parent = int(cursor.fetchone()[0] or 0)

    duplicate_sql = f"""
        SELECT TOP (1)
            cp.[user_id],
            cp.[package_name],
            COUNT_BIG(*) AS [duplicate_count]
        FROM {package_ref} AS cp WITH (UPDLOCK, HOLDLOCK)
        INNER JOIN {users_ref} AS u
            ON u.[user_id] = cp.[user_id]
        WHERE u.[role] IN ({role_placeholders})
          AND cp.[package_name] IN ({package_placeholders})
        GROUP BY cp.[user_id], cp.[package_name]
        HAVING COUNT_BIG(*) > 1
    """
    cursor.execute(duplicate_sql, *role_parameters, *PSY_PACKAGE_NAMES)
    duplicate_row = cursor.fetchone()
    if duplicate_row is not None:
        raise RuntimeError(
            "Cannot grant initial PSY capacity: duplicate user/package rows "
            f"exist for a {role_label} account. Reconcile those rows separately."
        )

    missing_rows_sql = f"""
        SELECT COUNT_BIG(*)
        FROM {users_ref} AS u
        CROSS JOIN (VALUES {package_values}) AS p([package_name])
        WHERE u.[role] IN ({role_placeholders})
          AND NOT EXISTS (
              SELECT 1
              FROM {package_ref} AS cp
              WHERE cp.[user_id] = u.[user_id]
                AND cp.[package_name] = p.[package_name]
          )
    """
    cursor.execute(missing_rows_sql, *PSY_PACKAGE_NAMES, *role_parameters)
    missing_package_rows = int(cursor.fetchone()[0] or 0)
    existing_package_rows = eligible_users * len(PSY_PACKAGE_NAMES) - missing_package_rows

    if dry_run:
        print(
            "DRY RUN: grant one unit of each of "
            f"{len(PSY_PACKAGE_NAMES)} PSY packages to {eligible_users} {role_label} users; "
            f"create {users_without_capacity_parent} missing capacity parents, "
            f"increment {existing_package_rows} existing rows, "
            f"insert {missing_package_rows} missing rows, "
            f"write {eligible_users * len(PSY_PACKAGE_NAMES)} capacity audit logs"
        )
        return

    # Create local temporary tables in unparameterized statements at session
    # scope. A parameterized ODBC batch can create them in a nested scope that
    # ends before subsequent cursor.execute() calls.
    cursor.execute("""
        CREATE TABLE #EligiblePsyUsers (
            [user_id] INT NOT NULL PRIMARY KEY,
            [capacity_id] INT NOT NULL
        )
    """)
    cursor.execute("""
        CREATE TABLE #ExistingPsyRows (
            [capacity_package_id] INT NOT NULL PRIMARY KEY
        )
    """)
    cursor.execute("""
        CREATE TABLE #GrantedPsyRows (
            [capacity_package_id] INT NOT NULL,
            [user_id] INT NOT NULL,
            [capacity_id] INT NULL,
            [package_name] NVARCHAR(50) NOT NULL,
            [allowed] INT NOT NULL,
            [used] INT NULL
        )
    """)

    cursor.execute(
        f"""
        INSERT INTO {capacity_ref} ([user_id], [created_time], [edited_time])
        SELECT u.[user_id], GETDATE(), GETDATE()
        FROM {users_ref} AS u
        WHERE u.[role] IN ({role_placeholders})
          AND NOT EXISTS (
              SELECT 1
              FROM {capacity_ref} AS c WITH (UPDLOCK, HOLDLOCK)
              WHERE c.[user_id] = u.[user_id]
          )
        """,
        *role_parameters,
    )
    cursor.execute(
        f"""
        INSERT INTO #EligiblePsyUsers ([user_id], [capacity_id])
        SELECT u.[user_id], MIN(c.[capacity_id])
        FROM {users_ref} AS u
        INNER JOIN {capacity_ref} AS c WITH (UPDLOCK, HOLDLOCK)
            ON c.[user_id] = u.[user_id]
        WHERE u.[role] IN ({role_placeholders})
        GROUP BY u.[user_id]
        """,
        *role_parameters,
    )
    cursor.execute(
        f"""
        INSERT INTO #ExistingPsyRows ([capacity_package_id])
        SELECT cp.[capacity_package_id]
        FROM {package_ref} AS cp WITH (UPDLOCK, HOLDLOCK)
        INNER JOIN #EligiblePsyUsers AS eu
            ON eu.[user_id] = cp.[user_id]
        WHERE cp.[package_name] IN ({package_placeholders})
        """,
        *PSY_PACKAGE_NAMES,
    )

    cursor.execute("SELECT COUNT_BIG(*) FROM #EligiblePsyUsers")
    prepared_users = int(cursor.fetchone()[0] or 0)
    if prepared_users != eligible_users:
        raise RuntimeError(f"Initial PSY capacity migration could not prepare every {role_label} account.")

    if has_total_allowed:
        update_existing_sql = f"""
            UPDATE cp
            SET
                cp.[allowed] = ISNULL(cp.[allowed], 0) + 1,
                cp.[total_allowed] =
                    CASE
                        WHEN ISNULL(cp.[total_allowed], 0) <
                             ISNULL(cp.[allowed], 0) + ISNULL(cp.[used], 0)
                        THEN ISNULL(cp.[allowed], 0) + ISNULL(cp.[used], 0)
                        ELSE ISNULL(cp.[total_allowed], 0)
                    END + 1,
                cp.[edited_time] = GETDATE()
            OUTPUT
                inserted.[capacity_package_id],
                inserted.[user_id],
                inserted.[capacity_id],
                inserted.[package_name],
                inserted.[allowed],
                inserted.[used]
            INTO #GrantedPsyRows
            FROM {package_ref} AS cp
            INNER JOIN #ExistingPsyRows AS existing
                ON existing.[capacity_package_id] = cp.[capacity_package_id]
        """
        insert_columns = (
            "[capacity_id], [package_name], [user_id], [total_allowed], "
            "[allowed], [used], [created_time], [edited_time]"
        )
        insert_values = "eu.[capacity_id], p.[package_name], eu.[user_id], 1, 1, 0, GETDATE(), GETDATE()"
    else:
        update_existing_sql = f"""
            UPDATE cp
            SET
                cp.[allowed] = ISNULL(cp.[allowed], 0) + 1,
                cp.[edited_time] = GETDATE()
            OUTPUT
                inserted.[capacity_package_id],
                inserted.[user_id],
                inserted.[capacity_id],
                inserted.[package_name],
                inserted.[allowed],
                inserted.[used]
            INTO #GrantedPsyRows
            FROM {package_ref} AS cp
            INNER JOIN #ExistingPsyRows AS existing
                ON existing.[capacity_package_id] = cp.[capacity_package_id]
        """
        insert_columns = "[capacity_id], [package_name], [user_id], [allowed], [used], [created_time], [edited_time]"
        insert_values = "eu.[capacity_id], p.[package_name], eu.[user_id], 1, 0, GETDATE(), GETDATE()"

    cursor.execute(update_existing_sql)

    insert_missing_sql = f"""
        INSERT INTO {package_ref} ({insert_columns})
        OUTPUT
            inserted.[capacity_package_id],
            inserted.[user_id],
            inserted.[capacity_id],
            inserted.[package_name],
            inserted.[allowed],
            inserted.[used]
        INTO #GrantedPsyRows
        SELECT {insert_values}
        FROM #EligiblePsyUsers AS eu
        CROSS JOIN (VALUES {package_values}) AS p([package_name])
        WHERE NOT EXISTS (
            SELECT 1
            FROM {package_ref} AS existing WITH (UPDLOCK, HOLDLOCK)
            WHERE existing.[user_id] = eu.[user_id]
              AND existing.[package_name] = p.[package_name]
        )
    """
    cursor.execute(insert_missing_sql, *PSY_PACKAGE_NAMES)

    cursor.execute("SELECT COUNT_BIG(*) FROM #GrantedPsyRows")
    granted_rows = int(cursor.fetchone()[0] or 0)
    expected_rows = eligible_users * len(PSY_PACKAGE_NAMES)
    if granted_rows != expected_rows:
        raise RuntimeError(
            f"Initial PSY capacity grant count mismatch: expected {expected_rows}, changed {granted_rows}."
        )

    final_package_check_sql = f"""
        SELECT TOP (1) eu.[user_id], p.[package_name], COUNT_BIG(cp.[capacity_package_id])
        FROM #EligiblePsyUsers AS eu
        CROSS JOIN (VALUES {package_values}) AS p([package_name])
        LEFT JOIN {package_ref} AS cp
            ON cp.[user_id] = eu.[user_id]
           AND cp.[package_name] = p.[package_name]
        GROUP BY eu.[user_id], p.[package_name]
        HAVING COUNT_BIG(cp.[capacity_package_id]) <> 1
    """
    cursor.execute(final_package_check_sql, *PSY_PACKAGE_NAMES)
    if cursor.fetchone() is not None:
        raise RuntimeError(
            f"Initial PSY capacity grant validation failed: every {role_label} "
            "account must have exactly one row for each PSY package."
        )

    log_columns = "[user_id], [capacity_id], [capacity_package_id], [package_name], [allowed], [used], [change]"
    log_values = "g.[user_id], g.[capacity_id], g.[capacity_package_id], g.[package_name], g.[allowed], g.[used], 1"
    if column_exists(cursor, logs_schema, "capacity_logs", "created_time"):
        log_columns += ", [created_time]"
        log_values += ", GETDATE()"
    if column_exists(cursor, logs_schema, "capacity_logs", "edited_time"):
        log_columns += ", [edited_time]"
        log_values += ", GETDATE()"

    cursor.execute(
        f"""
        INSERT INTO {logs_ref} ({log_columns})
        SELECT {log_values}
        FROM #GrantedPsyRows AS g
        """
    )
    cursor.execute("DROP TABLE #GrantedPsyRows")
    cursor.execute("DROP TABLE #ExistingPsyRows")
    cursor.execute("DROP TABLE #EligiblePsyUsers")
    cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
    print(
        "APPLIED: granted one unit of each of "
        f"{len(PSY_PACKAGE_NAMES)} PSY packages to {eligible_users} {role_label} users; "
        f"updated or inserted {granted_rows} package rows and wrote matching audit logs"
    )


def migration_grant_psy_capacity_to_sch(
    conn: pyodbc.Connection,
    cursor: pyodbc.Cursor,
    dry_run: bool,
) -> None:
    """One-time school grant; never regrant ins/ocon capacity."""
    migration_grant_psy_capacity_to_ins_ocon(
        conn,
        cursor,
        dry_run,
        role_parameters=("sch",),
    )


MIGRATIONS: tuple[Migration, ...] = (
    Migration("2026_08_10_add_ocon_logo", migration_ocon_logo),
    Migration("2026_11_03_add_student_education", migration_student_education),
    Migration("2026_11_06_add_psy_capacity_packages", migration_psy_capacity_packages),
    Migration("2026_11_16_add_student_archiving", migration_student_archiving),
    Migration("2026_11_17_add_quiz_labels", migration_quiz_labels),
    Migration("2026_12_04_grant_psy_capacity_to_ins_ocon", migration_grant_psy_capacity_to_ins_ocon),
    Migration("2026_12_05_grant_psy_capacity_to_sch", migration_grant_psy_capacity_to_sch),
)
INITIAL_GRANT_MIGRATIONS = frozenset(
    {
        "2026_12_04_grant_psy_capacity_to_ins_ocon",
        "2026_12_05_grant_psy_capacity_to_sch",
    }
)


def migrations_for_run(*, stop_before_grants: bool) -> tuple[Migration, ...]:
    names = {migration.name for migration in MIGRATIONS}
    if not INITIAL_GRANT_MIGRATIONS <= names:
        raise RuntimeError("Both reviewed PSY grant migrations must remain registered.")
    if not stop_before_grants:
        return MIGRATIONS
    return tuple(migration for migration in MIGRATIONS if migration.name not in INITIAL_GRANT_MIGRATIONS)


def validate_rehearsal_grant_order(
    target_database: str | None, *, stop_before_grants: bool, dry_run: bool, applied: set[str]
) -> None:
    if target_database == "AGB2B":
        raise RuntimeError("Production AGB2B is never a migration write target.")
    if target_database not in {"AGB2B_REHEARSAL_COPY", "AGB2B_COPY"}:
        raise RuntimeError("Live migrations require an explicitly authorized copy target.")
    if not stop_before_grants and not dry_run:
        if "2026_12_06_reconcile_reviewed_accounts" not in applied:
            raise RuntimeError("Reviewed account reconciliation must complete before initial PSY capacity grants.")


def is_migration_applied(cursor: pyodbc.Cursor, migration_name: str) -> bool:
    cursor.execute("SELECT 1 FROM [dbo].[schema_migrations] WHERE [name] = ?", migration_name)
    return cursor.fetchone() is not None


def mark_migration_applied(conn: pyodbc.Connection, cursor: pyodbc.Cursor, migration_name: str, dry_run: bool) -> None:
    if dry_run:
        print(f"DRY RUN: mark migration '{migration_name}' as applied")
        return
    cursor.execute("INSERT INTO [dbo].[schema_migrations] ([name]) VALUES (?)", migration_name)
    conn.commit()


def run_migrations(dry_run: bool = False, stop_before_grants: bool = False) -> None:
    try:
        import pyodbc
    except ModuleNotFoundError as exc:
        raise RuntimeError("pyodbc is required to run live database migrations.") from exc

    conn = pyodbc.connect(DB_CONN_STRING)
    cursor = conn.cursor()
    try:
        from helper.db.rebuild_guards import verify_rebuild_connection

        verify_rebuild_connection(conn)
        ensure_migration_log_table(conn, cursor, dry_run)
        has_migration_log = cursor.execute("SELECT OBJECT_ID(N'dbo.schema_migrations',N'U')").fetchone()[0] is not None
        applied = (
            {str(row[0]) for row in cursor.execute("SELECT [name] FROM [dbo].[schema_migrations]").fetchall()}
            if has_migration_log
            else set()
        )
        validate_rehearsal_grant_order(
            os.environ.get("AG_DB_DATABASE"),
            stop_before_grants=stop_before_grants,
            dry_run=dry_run,
            applied=applied,
        )
        migrations = migrations_for_run(stop_before_grants=stop_before_grants)
        for migration in migrations:
            if not dry_run and is_migration_applied(cursor, migration.name):
                print(f"SKIP: migration '{migration.name}' already applied")
                continue

            print(f"RUN: {migration.name}")
            migration.apply(conn, cursor, dry_run)
            mark_migration_applied(conn, cursor, migration.name, dry_run)
            if not dry_run:
                verify_rebuild_connection(conn)

        print(
            "Live schema migrations finished; grant phase pending."
            if stop_before_grants
            else "Live migrations finished successfully."
        )
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Apply safe live database migrations.")
    parser.add_argument("--dry-run", action="store_true", help="Print planned changes without applying them.")
    parser.add_argument(
        "--stop-before-grants", action="store_true", help="Apply schema migrations and stop before initial PSY grants."
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    run_migrations(dry_run=args.dry_run, stop_before_grants=args.stop_before_grants)
