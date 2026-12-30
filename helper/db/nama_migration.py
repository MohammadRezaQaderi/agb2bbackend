"""Additive NAMA schema (NAMA-02). Not part of the regular live-migration list.

Creates the five NAMA tables and a default policy row for every ins/sch/ocon account. It
alters no existing table, so the running application is unaffected until AG_NAMA_ENABLED
is switched on at the coordinated cutover. Each step is idempotent and recorded in
``schema_migrations``; nothing here converts legacy capacity (that is NAMA-04).

Usage (only against an authorised copy database, never production AGB2B):
    python helper/db/nama_migration.py --dry-run
    python helper/db/nama_migration.py
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from helper.db.live_migration import (  # noqa: E402
    Migration,
    column_exists,
    ensure_migration_log_table,
    get_table_schema,
    is_migration_applied,
    mark_migration_applied,
    quote_identifier,
)

ALLOWED_TARGETS = frozenset({"AGB2B_REHEARSAL_COPY", "AGB2B_COPY"})

TABLES = {
    "nama_account_policy": """
        CREATE TABLE {schema}.[nama_account_policy] (
            [owner_user_id] INT NOT NULL PRIMARY KEY,
            [ag_allowed] BIT NOT NULL DEFAULT 1,
            [scl_allowed] BIT NOT NULL DEFAULT 1,
            [psy_default_allowed] BIT NOT NULL DEFAULT 1,
            [psy_rules_json] NVARCHAR(MAX) NOT NULL DEFAULT N'{{}}',
            [version] INT NOT NULL DEFAULT 1,
            [created_time] DATETIME NULL DEFAULT GETDATE(),
            [edited_time] DATETIME NULL DEFAULT GETDATE(),
            CONSTRAINT [fk_nama_account_policy_user] FOREIGN KEY ([owner_user_id]) REFERENCES {schema}.[users]([user_id]),
            CONSTRAINT [ck_nama_account_policy_rules] CHECK (ISJSON([psy_rules_json]) = 1)
        )
    """,
    "nama_request": """
        CREATE TABLE {schema}.[nama_request] (
            [id] INT IDENTITY(1, 1) PRIMARY KEY,
            [actor_kind] VARCHAR(10) NOT NULL,
            [actor_id] INT NOT NULL,
            [request_key] VARCHAR(100) NOT NULL,
            [action] VARCHAR(40) NOT NULL,
            [target] VARCHAR(100) NOT NULL,
            [owner_user_id] INT NULL,
            [stu_user_id] INT NULL,
            [capacity_log_id] INT NULL,
            [result_json] NVARCHAR(MAX) NULL,
            [created_time] DATETIME NULL DEFAULT GETDATE(),
            [edited_time] DATETIME NULL DEFAULT GETDATE(),
            CONSTRAINT [uq_nama_request_actor_key] UNIQUE ([actor_kind], [actor_id], [request_key]),
            CONSTRAINT [ck_nama_request_actor_kind] CHECK ([actor_kind] IN ('admin', 'user', 'system')),
            CONSTRAINT [ck_nama_request_result] CHECK ([result_json] IS NULL OR ISJSON([result_json]) = 1)
        )
    """,
    "nama_assignment": """
        CREATE TABLE {schema}.[nama_assignment] (
            [id] INT IDENTITY(1, 1) PRIMARY KEY,
            [stu_user_id] INT NOT NULL,
            [owner_user_id] INT NOT NULL,
            [source] VARCHAR(20) NOT NULL,
            [request_id] INT NULL,
            [snapshot_json] NVARCHAR(MAX) NOT NULL,
            [future_psy_attempts] INT NOT NULL DEFAULT 0,
            [created_by] INT NULL,
            [created_time] DATETIME NULL DEFAULT GETDATE(),
            [edited_time] DATETIME NULL DEFAULT GETDATE(),
            CONSTRAINT [uq_nama_assignment_student] UNIQUE ([stu_user_id]),
            CONSTRAINT [fk_nama_assignment_student] FOREIGN KEY ([stu_user_id]) REFERENCES {schema}.[stu]([user_id]),
            CONSTRAINT [fk_nama_assignment_owner] FOREIGN KEY ([owner_user_id]) REFERENCES {schema}.[users]([user_id]),
            CONSTRAINT [fk_nama_assignment_request] FOREIGN KEY ([request_id]) REFERENCES {schema}.[nama_request]([id]),
            CONSTRAINT [ck_nama_assignment_source]
                CHECK ([source] IN ('ordinary', 'legacy_migrated')),
            CONSTRAINT [ck_nama_assignment_future] CHECK ([future_psy_attempts] >= 0),
            CONSTRAINT [ck_nama_assignment_snapshot] CHECK (ISJSON([snapshot_json]) = 1)
        )
    """,
    "nama_entitlement": """
        CREATE TABLE {schema}.[nama_entitlement] (
            [id] INT IDENTITY(1, 1) PRIMARY KEY,
            [assignment_id] INT NOT NULL,
            [stu_user_id] INT NOT NULL,
            [package_name] NVARCHAR(50) NOT NULL,
            [attempts_allowed] INT NOT NULL,
            [attempts_used] INT NOT NULL DEFAULT 0,
            [origin] VARCHAR(20) NOT NULL DEFAULT 'allocation',
            [restart_after_attempt] INT NULL,
            [created_time] DATETIME NULL DEFAULT GETDATE(),
            [edited_time] DATETIME NULL DEFAULT GETDATE(),
            CONSTRAINT [uq_nama_entitlement_student_package] UNIQUE ([stu_user_id], [package_name]),
            CONSTRAINT [fk_nama_entitlement_assignment]
                FOREIGN KEY ([assignment_id]) REFERENCES {schema}.[nama_assignment]([id]),
            CONSTRAINT [fk_nama_entitlement_student] FOREIGN KEY ([stu_user_id]) REFERENCES {schema}.[stu]([user_id]),
            CONSTRAINT [ck_nama_entitlement_attempts]
                CHECK ([attempts_allowed] >= 0 AND [attempts_used] >= 0 AND [attempts_used] <= [attempts_allowed])
        )
    """,
    "nama_package_attempt": """
        CREATE TABLE {schema}.[nama_package_attempt] (
            [id] INT IDENTITY(1, 1) PRIMARY KEY,
            [stu_user_id] INT NOT NULL,
            [package_name] NVARCHAR(50) NOT NULL,
            [attempt_no] INT NOT NULL,
            [storage_kind] VARCHAR(25) NOT NULL,
            [entitlement_id] INT NOT NULL,
            [origin] VARCHAR(20) NOT NULL DEFAULT 'nama',
            [state] VARCHAR(12) NOT NULL DEFAULT 'in_progress',
            [started_at] DATETIME NULL,
            [completed_at] DATETIME NULL,
            [report_status] VARCHAR(12) NOT NULL DEFAULT 'none',
            [report_requested_at] DATETIME NULL,
            [report_enqueued_at] DATETIME NULL,
            [report_updated_at] DATETIME NULL,
            [created_time] DATETIME NULL DEFAULT GETDATE(),
            [edited_time] DATETIME NULL DEFAULT GETDATE(),
            CONSTRAINT [uq_nama_package_attempt_no] UNIQUE ([stu_user_id], [package_name], [attempt_no]),
            CONSTRAINT [uq_nama_package_attempt_storage] UNIQUE ([stu_user_id], [storage_kind]),
            CONSTRAINT [fk_nama_package_attempt_student] FOREIGN KEY ([stu_user_id]) REFERENCES {schema}.[stu]([user_id]),
            CONSTRAINT [fk_nama_package_attempt_entitlement]
                FOREIGN KEY ([entitlement_id]) REFERENCES {schema}.[nama_entitlement]([id]),
            CONSTRAINT [ck_nama_package_attempt_no] CHECK ([attempt_no] >= 1),
            CONSTRAINT [ck_nama_package_attempt_state] CHECK ([state] IN ('in_progress', 'completed')),
            CONSTRAINT [ck_nama_package_attempt_report]
                CHECK ([report_status] IN ('none', 'pending', 'queued', 'generating', 'ready', 'failed'))
        );
        CREATE UNIQUE INDEX [uq_nama_package_attempt_open]
            ON {schema}.[nama_package_attempt] ([stu_user_id], [package_name])
            WHERE [state] = 'in_progress'
    """,
    "nama_conversion_run": """
        CREATE TABLE {schema}.[nama_conversion_run] (
            [id] INT IDENTITY(1, 1) PRIMARY KEY,
            [singleton] INT NOT NULL DEFAULT 1,
            [run_key] VARCHAR(64) NOT NULL,
            [source_database] NVARCHAR(128) NOT NULL,
            [target_database] NVARCHAR(128) NOT NULL,
            [source_fingerprint] VARCHAR(64) NOT NULL,
            [state] VARCHAR(12) NOT NULL,
            [summary_json] NVARCHAR(MAX) NOT NULL,
            [applied_at] DATETIME NULL,
            [verified_at] DATETIME NULL,
            [created_time] DATETIME NULL DEFAULT GETDATE(),
            [edited_time] DATETIME NULL DEFAULT GETDATE(),
            CONSTRAINT [uq_nama_conversion_run_singleton] UNIQUE ([singleton]),
            CONSTRAINT [uq_nama_conversion_run_key] UNIQUE ([run_key]),
            CONSTRAINT [ck_nama_conversion_run_singleton] CHECK ([singleton] = 1),
            CONSTRAINT [ck_nama_conversion_run_state] CHECK ([state] IN ('applied', 'verified'))
        )
    """,
}
TABLE_ORDER = (
    "nama_account_policy",
    "nama_request",
    "nama_assignment",
    "nama_entitlement",
    "nama_package_attempt",
    "nama_conversion_run",
)
REQUIRED_TABLES = frozenset(TABLE_ORDER)


def table_exists(cursor, table_name: str) -> bool:
    try:
        get_table_schema(cursor, table_name)
    except RuntimeError:
        return False
    return True


def migration_nama_tables(conn, cursor, dry_run: bool) -> None:
    schema = quote_identifier(get_table_schema(cursor, "users"))
    for table_name in TABLE_ORDER:
        if table_exists(cursor, table_name):
            print(f"SKIP: {table_name} already exists")
            continue
        sql = TABLES[table_name].format(schema=schema)
        if dry_run:
            print(f"DRY RUN: create {table_name}")
            print(sql.strip())
            continue
        cursor.execute(sql)
        print(f"APPLIED: created {table_name}")
    if not dry_run:
        conn.commit()


ADMIN_SESSION_SQL = """
    CREATE TABLE {schema}.[admin_session] (
        [id] INT IDENTITY(1, 1) PRIMARY KEY,
        [admin_id] INT NOT NULL,
        [token_hash] VARCHAR(64) NOT NULL,
        [created_time] DATETIME NOT NULL DEFAULT GETDATE(),
        [expires_at] DATETIME NOT NULL,
        [revoked_at] DATETIME NULL,
        [last_seen_at] DATETIME NULL,
        CONSTRAINT [uq_admin_session_token] UNIQUE ([token_hash]),
        CONSTRAINT [fk_admin_session_admin] FOREIGN KEY ([admin_id]) REFERENCES {schema}.[admins]([id])
    )
"""


PRICING_TABLES = {
    "nama_price_schedule": """
        CREATE TABLE {schema}.[nama_price_schedule] (
            [id] INT IDENTITY(1, 1) PRIMARY KEY,
            [created_by_admin_id] INT NOT NULL,
            [note] NVARCHAR(200) NULL,
            [created_time] DATETIME NOT NULL DEFAULT GETDATE(),
            CONSTRAINT [fk_nama_price_schedule_admin] FOREIGN KEY ([created_by_admin_id]) REFERENCES {schema}.[admins]([id])
        )
    """,
    "nama_price_tier": """
        CREATE TABLE {schema}.[nama_price_tier] (
            [id] INT IDENTITY(1, 1) PRIMARY KEY,
            [schedule_id] INT NOT NULL,
            [position] INT NOT NULL,
            [min_quantity] INT NOT NULL,
            [unit_price_toman] BIGINT NOT NULL,
            CONSTRAINT [fk_nama_price_tier_schedule] FOREIGN KEY ([schedule_id]) REFERENCES {schema}.[nama_price_schedule]([id]),
            CONSTRAINT [uq_nama_price_tier_position] UNIQUE ([schedule_id], [position]),
            CONSTRAINT [uq_nama_price_tier_min] UNIQUE ([schedule_id], [min_quantity]),
            CONSTRAINT [ck_nama_price_tier_min] CHECK ([min_quantity] >= 1),
            CONSTRAINT [ck_nama_price_tier_price] CHECK ([unit_price_toman] > 0)
        )
    """,
    "nama_price_state": """
        CREATE TABLE {schema}.[nama_price_state] (
            [id] INT NOT NULL PRIMARY KEY,
            [active_schedule_id] INT NULL,
            [revision] INT NOT NULL DEFAULT 0,
            [updated_time] DATETIME NULL,
            [updated_by_admin_id] INT NULL,
            CONSTRAINT [ck_nama_price_state_singleton] CHECK ([id] = 1),
            CONSTRAINT [fk_nama_price_state_schedule] FOREIGN KEY ([active_schedule_id]) REFERENCES {schema}.[nama_price_schedule]([id]),
            CONSTRAINT [fk_nama_price_state_admin] FOREIGN KEY ([updated_by_admin_id]) REFERENCES {schema}.[admins]([id])
        )
    """,
    "nama_price_activation": """
        CREATE TABLE {schema}.[nama_price_activation] (
            [id] INT IDENTITY(1, 1) PRIMARY KEY,
            [request_key] VARCHAR(100) NOT NULL,
            [revision] INT NOT NULL,
            [previous_schedule_id] INT NULL,
            [new_schedule_id] INT NULL,
            [admin_id] INT NOT NULL,
            [created_time] DATETIME NOT NULL DEFAULT GETDATE(),
            CONSTRAINT [uq_nama_price_activation_key] UNIQUE ([request_key]),
            CONSTRAINT [uq_nama_price_activation_revision] UNIQUE ([revision]),
            CONSTRAINT [fk_nama_price_activation_previous] FOREIGN KEY ([previous_schedule_id]) REFERENCES {schema}.[nama_price_schedule]([id]),
            CONSTRAINT [fk_nama_price_activation_new] FOREIGN KEY ([new_schedule_id]) REFERENCES {schema}.[nama_price_schedule]([id]),
            CONSTRAINT [fk_nama_price_activation_admin] FOREIGN KEY ([admin_id]) REFERENCES {schema}.[admins]([id])
        )
    """,
}


def migration_nama_pricing(conn, cursor, dry_run: bool) -> None:
    """Admin-managed NAMA pricing (NAMA-07.1). Additive. Seeds the state row unconfigured
    (no active schedule, checkout closed); no price is ever inserted by the migration."""
    schema = quote_identifier(get_table_schema(cursor, "admins"))
    for table_name, ddl in PRICING_TABLES.items():
        if table_exists(cursor, table_name):
            print(f"SKIP: {table_name} already exists")
            continue
        sql = ddl.format(schema=schema)
        if dry_run:
            print(f"DRY RUN: create {table_name}")
            print(sql.strip())
            continue
        cursor.execute(sql)
        print(f"APPLIED: created {table_name}")
    seed = f"""
        INSERT INTO {schema}.[nama_price_state] ([id], [active_schedule_id], [revision])
        SELECT 1, NULL, 0 WHERE NOT EXISTS (SELECT 1 FROM {schema}.[nama_price_state] WHERE [id] = 1)
    """
    if dry_run:
        print("DRY RUN: seed nama_price_state (unconfigured)")
        return
    cursor.execute(seed)
    conn.commit()
    print("APPLIED: nama_price_state ready (unconfigured unless already set)")


ATTEMPT_QUALITY_SQL = """
    CREATE TABLE {schema}.[nama_attempt_quality] (
        [id] INT IDENTITY(1, 1) PRIMARY KEY,
        [attempt_id] INT NOT NULL,
        [stu_user_id] INT NOT NULL,
        [package_name] NVARCHAR(50) NOT NULL,
        [attempt_no] INT NOT NULL,
        [status] VARCHAR(20) NOT NULL,
        [fast_responses] BIT NOT NULL DEFAULT 0,
        [repeated_answers] BIT NOT NULL DEFAULT 0,
        [rule_version] VARCHAR(40) NULL,
        [details_json] NVARCHAR(MAX) NOT NULL DEFAULT N'{{}}',
        [evaluated_at] DATETIME NULL,
        [created_time] DATETIME NULL DEFAULT GETDATE(),
        [edited_time] DATETIME NULL DEFAULT GETDATE(),
        CONSTRAINT [uq_nama_attempt_quality_attempt] UNIQUE ([attempt_id]),
        CONSTRAINT [uq_nama_attempt_quality_identity] UNIQUE ([stu_user_id], [package_name], [attempt_no]),
        CONSTRAINT [fk_nama_attempt_quality_attempt]
            FOREIGN KEY ([attempt_id]) REFERENCES {schema}.[nama_package_attempt]([id]),
        CONSTRAINT [fk_nama_attempt_quality_student] FOREIGN KEY ([stu_user_id]) REFERENCES {schema}.[stu]([user_id]),
        CONSTRAINT [ck_nama_attempt_quality_status]
            CHECK ([status] IN ('confirmed_clear', 'flagged', 'not_evaluated')),
        CONSTRAINT [ck_nama_attempt_quality_details] CHECK (ISJSON([details_json]) = 1)
    );
    CREATE INDEX [ix_nama_attempt_quality_status] ON {schema}.[nama_attempt_quality] ([status], [stu_user_id])
"""

# Existing completed attempts start as confirmed_clear: no calculation and no answer scan.
# Attempts whose report job is in flight are evaluated by the report workflow instead.
ATTEMPT_QUALITY_SEED_SQL = """
    INSERT INTO {schema}.[nama_attempt_quality]
        ([attempt_id], [stu_user_id], [package_name], [attempt_no], [status],
         [fast_responses], [repeated_answers], [details_json], [created_time], [edited_time])
    SELECT a.[id], a.[stu_user_id], a.[package_name], a.[attempt_no], 'confirmed_clear',
           0, 0, '{{}}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
    FROM {schema}.[nama_package_attempt] AS a
    WHERE a.[state] = 'completed'
      AND a.[report_status] NOT IN ('pending', 'queued', 'generating')
      AND NOT EXISTS (SELECT 1 FROM {schema}.[nama_attempt_quality] AS q WHERE q.[attempt_id] = a.[id])
"""

STUDENT_GAMES_ACCESS_SQL = """
    CREATE TABLE {schema}.[student_games_access] (
        [stu_user_id] INT NOT NULL PRIMARY KEY,
        [enabled] BIT NOT NULL DEFAULT 1,
        [changed_by] INT NOT NULL,
        [created_time] DATETIME NULL DEFAULT GETDATE(),
        [edited_time] DATETIME NULL DEFAULT GETDATE(),
        CONSTRAINT [fk_student_games_access_student] FOREIGN KEY ([stu_user_id]) REFERENCES {schema}.[stu]([user_id])
    )
"""

# Staged tables outside the NAMA readiness gate (created by their own migration step).
EXTRA_TABLES = {
    "admin_session": ADMIN_SESSION_SQL,
    "nama_attempt_quality": ATTEMPT_QUALITY_SQL,
    "student_games_access": STUDENT_GAMES_ACCESS_SQL,
    **PRICING_TABLES,
}


def migration_admin_session(conn, cursor, dry_run: bool) -> None:
    """Admin panel sessions (NAMA-07). Additive; not part of the NAMA readiness gate."""
    if table_exists(cursor, "admin_session"):
        print("SKIP: admin_session already exists")
        return
    sql = ADMIN_SESSION_SQL.format(schema=quote_identifier(get_table_schema(cursor, "admins")))
    if dry_run:
        print("DRY RUN: create admin_session")
        print(sql.strip())
        return
    cursor.execute(sql)
    conn.commit()
    print("APPLIED: created admin_session")


def migration_nama_attempt_quality(conn, cursor, dry_run: bool) -> None:
    """Attempt quality indicators (NAMA-10): the table, then the historical initialisation.

    Additive and idempotent. On a database converted earlier (AGB2B_COPY) this seeds every
    completed attempt; in a full refresh it runs before the conversion, which seeds its own.
    """
    schema = quote_identifier(get_table_schema(cursor, "nama_package_attempt"))
    if table_exists(cursor, "nama_attempt_quality"):
        print("SKIP: nama_attempt_quality already exists")
    elif dry_run:
        print("DRY RUN: create nama_attempt_quality")
        print(ATTEMPT_QUALITY_SQL.format(schema=schema).strip())
    else:
        cursor.execute(ATTEMPT_QUALITY_SQL.format(schema=schema))
        conn.commit()
        print("APPLIED: created nama_attempt_quality")
    if dry_run:
        print("DRY RUN: initialise completed attempts without a quality row as confirmed_clear")
        return
    cursor.execute(ATTEMPT_QUALITY_SEED_SQL.format(schema=schema))
    print(f"APPLIED: {cursor.rowcount} existing completed attempts initialised as confirmed_clear")
    conn.commit()


def migration_nama_restart_permission(conn, cursor, dry_run: bool) -> None:
    """Counselor permission for the next attempt after a completed one. NULL: not enabled."""
    schema_name = get_table_schema(cursor, "nama_entitlement")
    if column_exists(cursor, schema_name, "nama_entitlement", "restart_after_attempt"):
        print("SKIP: nama_entitlement.restart_after_attempt already exists")
        return
    schema = quote_identifier(schema_name)
    sql = f"ALTER TABLE {schema}.[nama_entitlement] ADD [restart_after_attempt] INT NULL"
    if dry_run:
        print(f"DRY RUN: {sql}")
        return
    cursor.execute(sql)
    conn.commit()
    print("APPLIED: added nama_entitlement.restart_after_attempt")


def migration_student_games_access(conn, cursor, dry_run: bool) -> None:
    """Per-student games switch. Empty after creation: every active student keeps the games."""
    if table_exists(cursor, "student_games_access"):
        print("SKIP: student_games_access already exists")
        return
    sql = STUDENT_GAMES_ACCESS_SQL.format(schema=quote_identifier(get_table_schema(cursor, "stu")))
    if dry_run:
        print("DRY RUN: create student_games_access")
        print(sql.strip())
        return
    cursor.execute(sql)
    conn.commit()
    print("APPLIED: created student_games_access")


def migration_nama_default_policies(conn, cursor, dry_run: bool) -> None:
    """Default policy (everything allowed, future PSY allowed) for each capacity account."""
    schema = quote_identifier(get_table_schema(cursor, "users"))
    sql = f"""
        INSERT INTO {schema}.[nama_account_policy] ([owner_user_id])
        SELECT u.[user_id] FROM {schema}.[users] AS u
        WHERE u.[role] IN ('ins', 'sch', 'ocon')
          AND NOT EXISTS (SELECT 1 FROM {schema}.[nama_account_policy] AS p WHERE p.[owner_user_id] = u.[user_id])
    """
    if dry_run:
        print("DRY RUN: insert default NAMA policy rows for ins/sch/ocon accounts without one")
        return
    cursor.execute(sql)
    print(f"APPLIED: {cursor.rowcount} default NAMA policy rows")
    conn.commit()


def migration_widen_redis_log_kind(conn, cursor, dry_run: bool) -> None:
    """redis_logs.kind NVARCHAR(20) is shorter than PSY_COPING_STRATEGIES (21); widen it."""
    schema = get_table_schema(cursor, "redis_logs")
    cursor.execute(
        "SELECT CHARACTER_MAXIMUM_LENGTH FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_SCHEMA = ? AND TABLE_NAME = 'redis_logs' AND COLUMN_NAME = 'kind'",
        schema,
    )
    row = cursor.fetchone()
    if row is not None and row[0] is not None and (row[0] == -1 or row[0] >= 50):
        print("SKIP: redis_logs.kind is already wide enough")
        return
    sql = f"ALTER TABLE {quote_identifier(schema)}.[redis_logs] ALTER COLUMN [kind] NVARCHAR(50) NULL"
    if dry_run:
        print(f"DRY RUN: {sql}")
        return
    cursor.execute(sql)
    conn.commit()
    print("APPLIED: widened redis_logs.kind to NVARCHAR(50)")


def migration_allow_nama_order_items(conn, cursor, dry_run: bool) -> None:
    """purchase_order_item.category accepts NAMA; the audit triggers stay untouched."""
    schema = quote_identifier(get_table_schema(cursor, "purchase_order_item"))
    cursor.execute(
        "SELECT definition FROM sys.check_constraints WHERE name = 'ck_purchase_order_item_category'"
    )
    row = cursor.fetchone()
    if row is not None and "NAMA" in str(row[0]):
        print("SKIP: purchase_order_item already accepts NAMA")
        return
    sql = (
        f"ALTER TABLE {schema}.[purchase_order_item] DROP CONSTRAINT [ck_purchase_order_item_category]; "
        f"ALTER TABLE {schema}.[purchase_order_item] WITH CHECK ADD CONSTRAINT [ck_purchase_order_item_category] "
        "CHECK ([category] IN ('AG','SCL','PSY','NAMA'))"
    )
    if dry_run:
        print(f"DRY RUN: {sql}")
        return
    cursor.execute(sql)
    conn.commit()
    print("APPLIED: purchase_order_item.category accepts NAMA")


NAMA_MIGRATIONS: tuple[Migration, ...] = (
    Migration("2027_01_10_create_nama_tables", migration_nama_tables),
    Migration("2027_01_10_seed_nama_default_policies", migration_nama_default_policies),
    Migration("2027_01_20_create_nama_package_attempts", migration_nama_tables),
    Migration("2027_01_20_widen_redis_log_kind", migration_widen_redis_log_kind),
    Migration("2027_02_01_create_nama_conversion_run", migration_nama_tables),
    Migration("2027_02_01_allow_nama_purchase_items", migration_allow_nama_order_items),
    Migration("2027_03_01_create_admin_session", migration_admin_session),
    Migration("2027_03_10_create_nama_pricing", migration_nama_pricing),
    Migration("2027_04_01_create_nama_attempt_quality", migration_nama_attempt_quality),
    Migration("2027_05_01_add_nama_restart_permission", migration_nama_restart_permission),
    Migration("2027_05_01_create_student_games_access", migration_student_games_access),
)


def run(dry_run: bool) -> None:
    target = os.environ.get("AG_DB_DATABASE")
    if target not in ALLOWED_TARGETS:
        raise RuntimeError("NAMA schema migration requires AG_DB_DATABASE to be an authorised copy database.")
    import pyodbc

    from config import DB_CONN_STRING
    from helper.db.rebuild_guards import verify_rebuild_connection

    conn = pyodbc.connect(DB_CONN_STRING)
    cursor = conn.cursor()
    try:
        verify_rebuild_connection(conn)
        ensure_migration_log_table(conn, cursor, dry_run)
        for migration in NAMA_MIGRATIONS:
            if not dry_run and is_migration_applied(cursor, migration.name):
                print(f"SKIP: migration '{migration.name}' already applied")
                continue
            print(f"RUN: {migration.name}")
            migration.apply(conn, cursor, dry_run)
            mark_migration_applied(conn, cursor, migration.name, dry_run)
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Create the additive NAMA schema.")
    parser.add_argument("--dry-run", action="store_true")
    run(parser.parse_args().dry_run)
