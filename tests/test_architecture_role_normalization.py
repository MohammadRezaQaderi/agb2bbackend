from helper.db import architecture_migration


def test_ocon_role_normalization_preserves_historical_timestamps(monkeypatch):
    statements = []
    monkeypatch.setattr(architecture_migration, "table_exists", lambda cursor, table: True)
    monkeypatch.setattr(architecture_migration, "column_exists", lambda cursor, table, column: True)
    monkeypatch.setattr(
        architecture_migration,
        "run_sql",
        lambda conn, cursor, sql, dry_run, description: statements.append(sql),
    )

    architecture_migration.normalize_ocon_role_names(object(), object(), False)

    assert len(statements) == 6
    assert all("edited_time" not in sql.casefold() for sql in statements)
    assert "SET [role] = 'ocon'" in statements[0]
    assert "REPLACE(REPLACE(REPLACE" in statements[-1]
