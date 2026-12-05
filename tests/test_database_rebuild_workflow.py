from __future__ import annotations

import re
from pathlib import Path

import pytest

from helper.db import rebuild_database
from helper.db.db_creator import DEFAULT_TABLES, TABLE_DEFINITIONS
from helper.db.live_migration import MIGRATIONS
from helper.db.sqlalchemy.models import Base

ROOT = Path(__file__).resolve().parents[1]


def test_rebuild_order_and_purchase_schema_marker_are_stable():
    migration_names = [migration.name for migration in MIGRATIONS]
    assert migration_names.index("2026_12_04_grant_psy_capacity_to_ins_ocon") < migration_names.index(
        "2026_12_05_grant_psy_capacity_to_sch"
    )
    assert len(migration_names) == len(set(migration_names))


def test_rebuild_requires_exact_nonproduction_target():
    assert rebuild_database.validate_target("AGB2B_REHEARSAL_COPY", "AGB2B_REHEARSAL_COPY") == "AGB2B_REHEARSAL_COPY"
    for protected in ("AGB2B", "AGB2B_COPY", "AGB2B_REHEARSAL_OTHER"):
        with pytest.raises(RuntimeError, match="explicitly named"):
            rebuild_database.validate_target(protected, protected)
    with pytest.raises(RuntimeError, match="AG_DB_DATABASE"):
        rebuild_database.validate_target("AGB2B_REHEARSAL_COPY", "AGB2B_COPY")


def test_purchase_migration_stops_on_duplicate_entitlements_without_deleting():
    sql = (ROOT / "helper/db/migrations/2026_12_02_purchase_orders.sql").read_text(encoding="utf-8")
    assert "GROUP BY [user_id], [package_name]" in sql
    assert "HAVING COUNT_BIG(*) > 1" in sql
    assert "THROW 51000" in sql
    assert not re.search(r"(?im)^\s*DELETE\s+FROM\s+\[dbo\]\.\[capacity_package\]", sql)


def test_reviewed_capacity_repair_is_targeted_and_rejects_unknown_rows():
    sql = (ROOT / "helper/db/repair_reviewed_capacity_duplicates.sql").read_text(encoding="utf-8")
    assert "IF DB_NAME() <> N'AGB2B_REHEARSAL_COPY'" in sql
    assert "DECLARE @Apply bit = 0" in sql
    assert "Unexpected duplicate parents elsewhere" in sql
    assert "Unexpected duplicate packages elsewhere" in sql
    assert "Duplicate package rows differ from inspected evidence" in sql
    assert "Historical capacity log found; review before repair" in sql
    assert "preserve_sum" in sql


def test_fresh_creator_includes_payment_and_purchase_prerequisites():
    assert {"payment", "payment_log", "product", "quiz_labels"} <= set(DEFAULT_TABLES)
    assert {"payment", "payment_log", "product", "quiz_labels"} <= set(TABLE_DEFINITIONS)
    sql = (ROOT / "helper/db/migrations/2026_12_02_purchase_orders.sql").read_text(encoding="utf-8")
    for name in (
        "purchase_order",
        "purchase_order_item",
        "payment_attempt",
        "payment_verification",
        "capacity_allocation",
        "trg_purchase_order_item_immutable",
        "trg_purchase_order_no_delete",
    ):
        assert name in sql


def test_fresh_creator_covers_all_model_tables():
    purchase_tables = {
        "purchase_order",
        "purchase_order_item",
        "payment_attempt",
        "payment_verification",
        "capacity_allocation",
    }
    assert set(Base.metadata.tables) - purchase_tables == set(TABLE_DEFINITIONS)
    assert set(Base.metadata.tables) <= set(DEFAULT_TABLES) | purchase_tables
    for table_name, table in Base.metadata.tables.items():
        if table_name in purchase_tables:
            continue
        ddl_columns = {
            first or second
            for first, second in re.findall(
                r"^\s*(?:\[([^]]+)\]|([A-Za-z_][A-Za-z0-9_]*))\s+"
                r"(?:INT|INTEGER|VARCHAR|NVARCHAR|BIT|DATETIME|DATETIME2|FLOAT|TEXT|DECIMAL|DATE|VARBINARY)",
                TABLE_DEFINITIONS[table_name],
                re.IGNORECASE | re.MULTILINE,
            )
        }
        assert {column.name for column in table.columns} <= ddl_columns, table_name


def test_pinned_sqlserver_payment_bit_predicate_is_equality():
    source = (ROOT / "services/purchase_orders.py").read_text(encoding="utf-8")
    assert "PaymentVerification.verified == true()" in source
    assert "verified_payment_predicate()" in source


def test_rebuild_stages_repair_and_purchase_before_batched_quiz_backfill():
    source = (ROOT / "helper/db/rebuild_database.py").read_text(encoding="utf-8")
    assert (
        source.index("run_script(args.expected_server,'architecture_migration.py')")
        < source.index("run_script(args.expected_server,'live_migration.py')")
        < source.rindex("repair(conn)")
        < source.rindex("purchase_schema(conn)")
        < source.index("run_script(args.expected_server,'migrate_quiz_answers.py','--apply'")
    )
    assert "require(not current and" in source
