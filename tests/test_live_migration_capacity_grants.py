from types import SimpleNamespace

import pytest

from helper.db import rebuild_database
from helper.db.account_reconciliation import REVIEWED_RETIREMENT_PSY_PACKAGE_NAMES
from helper.db.live_migration import PSY_PACKAGE_NAMES as PACKAGE_NAMES
from helper.db.live_migration import migration_grant_psy_capacity_to_ins_ocon
from quiz_packages.psy import generated_manifest


class DryRunCursor:
    def __init__(self, *, eligible_users=2, missing_capacity_parents=0, duplicate_row=None, missing_rows=0):
        self.eligible_users = eligible_users
        self.missing_capacity_parents = missing_capacity_parents
        self.duplicate_row = duplicate_row
        self.missing_rows = missing_rows
        self.current_row = None
        self.statements = []

    def execute(self, statement, *params):
        self.statements.append((statement, params))
        normalized = " ".join(statement.split())

        if "INFORMATION_SCHEMA.TABLES" in statement:
            self.current_row = SimpleNamespace(TABLE_SCHEMA="dbo")
        elif "INFORMATION_SCHEMA.COLUMNS" in statement:
            self.current_row = (1,)
        elif "CROSS JOIN (VALUES" in normalized and "COUNT_BIG(*)" in normalized:
            self.current_row = (self.missing_rows,)
        elif "SELECT COUNT_BIG(*)" in normalized and "FROM [dbo].[users]" in normalized:
            if "NOT EXISTS" in normalized and "[dbo].[capacity]" in normalized:
                self.current_row = (self.missing_capacity_parents,)
            else:
                self.current_row = (self.eligible_users,)
        elif "SELECT TOP (1)" in normalized and "[dbo].[capacity_package]" in normalized:
            self.current_row = self.duplicate_row
        else:
            raise AssertionError(f"Unexpected dry-run SQL: {statement}")

        return self

    def fetchone(self):
        return self.current_row


def test_live_migration_dry_run_plans_one_of_each_psy_package_for_ins_and_ocon(capsys):
    cursor = DryRunCursor(eligible_users=2, missing_capacity_parents=1, missing_rows=len(PACKAGE_NAMES))

    migration_grant_psy_capacity_to_ins_ocon(None, cursor, dry_run=True)

    output = capsys.readouterr().out
    assert f"{len(PACKAGE_NAMES)} PSY packages to 2 ins/ocon users" in output
    assert "create 1 missing capacity parents" in output
    assert f"increment {len(PACKAGE_NAMES)} existing rows" in output
    assert f"insert {len(PACKAGE_NAMES)} missing rows" in output
    assert f"write {2 * len(PACKAGE_NAMES)} capacity audit logs" in output
    assert all(
        not any(
            token in statement.upper() for token in ("INSERT INTO", "UPDATE ", "DELETE ", "CREATE TABLE", "ALTER TABLE")
        )
        for statement, _ in cursor.statements
    )
    assert any("u.[role] IN (?, ?)" in statement for statement, _ in cursor.statements)
    assert any(params[-2:] == ("ins", "ocon") for _, params in cursor.statements)


def test_live_migration_stops_before_writes_when_psy_package_rows_are_duplicated():
    cursor = DryRunCursor(duplicate_row=(1684, "PSY_ANX", 2))

    with pytest.raises(RuntimeError, match="duplicate user/package rows"):
        migration_grant_psy_capacity_to_ins_ocon(None, cursor, dry_run=True)

    assert all(
        not any(
            token in statement.upper() for token in ("INSERT INTO", "UPDATE ", "DELETE ", "CREATE TABLE", "ALTER TABLE")
        )
        for statement, _ in cursor.statements
    )


def test_school_grant_dry_run_explicitly_targets_sch_users(capsys):
    cursor = DryRunCursor(eligible_users=3)

    migration_grant_psy_capacity_to_ins_ocon(
        None,
        cursor,
        dry_run=True,
        role_parameters=("sch",),
    )

    output = capsys.readouterr().out
    assert f"{len(PACKAGE_NAMES)} PSY packages to 3 sch users" in output
    assert any("u.[role] IN (?)" in statement and params == ("sch",) for statement, params in cursor.statements)


def test_one_time_grants_stay_on_the_reviewed_packages():
    """A full refresh creates exactly the rows that the rebuild and reconciliation checks expect."""
    assert set(PACKAGE_NAMES) == set(rebuild_database.PSY) == REVIEWED_RETIREMENT_PSY_PACKAGE_NAMES
    assert len(PACKAGE_NAMES) == 14
    assert set(generated_manifest.PACKAGE_NAMES) - set(PACKAGE_NAMES) == {"PSY_PARENTS"}
