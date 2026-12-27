"""The installer: target checks everywhere, and the real scripts on a throwaway SQL Server."""

import os
from contextlib import nullcontext
from unittest.mock import Mock

import pytest
from sqlalchemy import text

from games import install
from games.models import GameBase

needs_sql_server = pytest.mark.skipif(not os.getenv("GAMES_TEST_MSSQL"), reason="needs a throwaway SQL Server")


@pytest.fixture
def connected_to(monkeypatch):
    def use(name):
        connection = Mock()
        connection.execute.return_value.scalar.return_value = name
        monkeypatch.setattr(install, "_engine", lambda: Mock(connect=lambda: nullcontext(connection)))
        for step in ("install", "rollback", "orphans", "cleanup"):
            monkeypatch.setattr(install, step, Mock(return_value=0, name=step))

    return use


WRITES = ([], ["--rollback", "--confirm", "DELETE GAMES"], ["--cleanup", "--apply"])
REPORTS = (["--dry-run"], ["--orphans"], ["--cleanup"])


@pytest.mark.parametrize("arguments", WRITES)
def test_production_is_never_written(connected_to, arguments):
    connected_to("AGB2B")
    with pytest.raises(SystemExit, match="never a write target"):
        install.main(["--database", "AGB2B", *arguments])
    for step in ("install", "rollback", "cleanup"):
        getattr(install, step).assert_not_called()


@pytest.mark.parametrize("arguments", REPORTS)
def test_reports_may_read_production(connected_to, arguments):
    connected_to("AGB2B")
    assert install.main(["--database", "AGB2B", *arguments]) == 0


@pytest.mark.parametrize("arguments", [*WRITES, *REPORTS])
def test_another_database_than_the_named_one_stops_the_run(connected_to, arguments):
    connected_to("AGB2B")
    with pytest.raises(SystemExit, match="not to AGB2B_COPY"):
        install.main(["--database", "AGB2B_COPY", *arguments])


@pytest.mark.parametrize(
    "version, create, alter, problems", [("15.0.4382.1", 1, 1, 0), ("12.0.6024.0", 1, 1, 1), ("15.0.1.1", 0, 1, 1)]
)
def test_the_dry_run_finds_what_would_stop_the_installation(capsys, version, create, alter, problems):
    connection = Mock()
    connection.execute.return_value.one.return_value = (version, create, alter)
    assert len(install.blockers(connection)) == problems
    assert capsys.readouterr().out.isascii()


def test_the_last_line_is_readable_in_a_windows_console(connected_to, capsys):
    connected_to("AGB2B_COPY")
    assert install.main(["--database", "AGB2B_COPY", "--dry-run"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "GAMES_RESULT OK mode=dry_run database=AGB2B_COPY"


def test_the_database_must_be_named():
    with pytest.raises(SystemExit):
        install.main([])


def test_scripts_and_models_describe_the_same_tables():
    created = set(install.expected_tables())
    assert created - {"game_schema_migration"} == set(GameBase.metadata.tables)
    dropped = set(install.re.findall(r"DROP TABLE IF EXISTS dbo\.(\w+)", install._sql("001_rollback")))
    assert dropped == created
    assert all(name.startswith("game_") for name in created | dropped)


def test_a_refresh_accepts_the_games_tables_and_nothing_else(monkeypatch):
    from helper.db import rebuild_database

    class Cursor:
        def __init__(self, tables):
            self.tables = tables

        def execute(self, sql, *_):
            assert "sys.tables" in sql
            return Mock(fetchall=lambda: [(name,) for name in self.tables])

    monkeypatch.setattr(rebuild_database, "fresh_schema_column_manifest", lambda: {})
    monkeypatch.setattr(rebuild_database, "verify_setting_repair_evidence_schema", lambda cur: None)
    rebuild_database.verify_fresh_schema_parity(Cursor(install.expected_tables()))
    with pytest.raises(RuntimeError, match="game_unknown"):
        rebuild_database.verify_fresh_schema_parity(Cursor(["game_unknown"]))


@needs_sql_server
def test_installing_again_changes_nothing(engine, capsys):
    with engine.connect() as connection:
        before = connection.execute(text("SELECT COUNT(*), MAX(edited_time) FROM dbo.game_content_item")).one()
    assert install.install(dry_run=False) == 0
    assert "'new': 0" in capsys.readouterr().out
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*), MAX(edited_time) FROM dbo.game_content_item")).one() == before


@needs_sql_server
def test_rollback_removes_only_the_games_tables(engine):
    names = "SELECT name FROM sys.tables"
    with engine.connect() as connection:
        before = set(connection.execute(text(names)).scalars())
    assert install.rollback("no") == 1
    assert install.rollback("DELETE GAMES") == 0
    with engine.connect() as connection:
        assert set(connection.execute(text(names)).scalars()) == before - set(install.expected_tables())
    assert install.install(dry_run=False) == 0


@needs_sql_server
def test_dry_run_creates_nothing(engine):
    assert install.rollback("DELETE GAMES") == 0
    assert install.install(dry_run=True) == 0
    with engine.connect() as connection:
        assert not install.existing_tables(connection)
    assert install.install(dry_run=False) == 0
