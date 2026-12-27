"""Installer of the student games. It creates and removes only tables whose name starts with game_.

    python -m games.install --database AGB2B_COPY --dry-run     report only
    python -m games.install --database AGB2B_COPY               tables, content, health check (safe to repeat)
    python -m games.install --database AGB2B_COPY --rollback    remove the game_ tables (asks for an explicit yes)
    python -m games.install --database AGB2B_COPY --orphans     rows whose student no longer exists (report)
    python -m games.install --database AGB2B_COPY --cleanup     old reaction times and events (report; --apply deletes)

--database must be the database the environment connects to. Production AGB2B accepts only the reports:
a production installation needs its own reviewed change.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from sqlalchemy import text

HERE = Path(__file__).resolve().parent
MIGRATION = "001_init"
PRODUCTION = "agb2b"
TABLE = re.compile(r"CREATE TABLE dbo\.(game_\w+)")


def _sql(name: str) -> str:
    return (HERE / "migration" / f"{name}.sql").read_text(encoding="utf-8")


def expected_tables() -> list[str]:
    return TABLE.findall(_sql("001_init"))


def _engine():
    from helper.db.sqlalchemy.session import get_engine

    return get_engine()


def existing_tables(connection) -> set[str]:
    rows = connection.execute(text(
        "SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA='dbo' AND TABLE_NAME LIKE 'game[_]%'"))
    return {row[0] for row in rows}


def applied(connection, present: set[str]) -> bool:
    if "game_schema_migration" not in present:
        return False
    return bool(connection.execute(text("SELECT COUNT(*) FROM dbo.game_schema_migration WHERE name=:n"),
                                   {"n": MIGRATION}).scalar())


def blockers(connection) -> list[str]:
    """What would make the installation fail, found before anything is written."""
    version, create, alter = connection.execute(text(
        "SELECT CAST(SERVERPROPERTY('ProductVersion') AS VARCHAR(30)), "
        "HAS_PERMS_BY_NAME(DB_NAME(), 'DATABASE', 'CREATE TABLE'), HAS_PERMS_BY_NAME('dbo', 'SCHEMA', 'ALTER')")).one()
    print(f"GAMES_CHECK sql_server={version} create_table={create} alter_schema_dbo={alter}")
    found = [] if int(version.split(".")[0]) >= 13 else ["SQL Server 2016 or later is needed"]
    if not (create and alter):
        found.append("this login may not create tables in schema dbo")
    return found


def run_script(engine, script: str) -> None:
    """The scripts hold their own transaction; SET NOCOUNT keeps the driver from stopping early."""
    raw = engine.raw_connection()
    try:
        driver = raw.driver_connection       # the pool's wrapper would swallow the setting
        driver.autocommit = True
        cursor = driver.cursor()
        cursor.execute("SET NOCOUNT ON;\n" + script)
        while cursor.nextset():
            pass
        cursor.execute("SET NOCOUNT OFF")    # this connection goes back to the pool; the ORM counts rows
        cursor.close()
        driver.autocommit = False
    finally:
        raw.close()


def _lock(connection) -> None:
    result = connection.execute(text(
        "DECLARE @r INT; EXEC @r = sp_getapplock @Resource='games_install', @LockMode='Exclusive', "
        "@LockOwner='Session', @LockTimeout=0; SELECT @r")).scalar()
    if result < 0:
        raise SystemExit("یک نصب دیگر همین حالا در حال اجراست.")


def _unlock(connection) -> None:
    connection.execute(text("EXEC sp_releaseapplock @Resource='games_install', @LockOwner='Session'"))


def check_target(name: str, *, writes: bool) -> None:
    """Stop before the first statement when the connection is not the database that was asked for."""
    with _engine().connect() as connection:
        actual = str(connection.execute(text("SELECT DB_NAME()")).scalar())
    if actual.casefold() != name.casefold():
        raise SystemExit(f"STOP: the environment connects to {actual}, not to {name}. Nothing was changed.")
    if writes and actual.casefold() == PRODUCTION:
        raise SystemExit("STOP: production AGB2B is never a write target of this installer. Nothing was changed.")


def install(dry_run: bool) -> int:
    from games.seed import import_content

    engine = _engine()
    with engine.connect() as connection:
        print("دیتابیس مقصد:", connection.execute(text("SELECT DB_NAME()")).scalar())
        present, wanted = existing_tables(connection), expected_tables()
        done = applied(connection, present)
        missing = [name for name in wanted if name not in present]
        print(f"جدول‌ها: {len(wanted) - len(missing)} از {len(wanted)} موجود است.")
        print(f"GAMES_TABLES present={len(wanted) - len(missing)} expected={len(wanted)}")
        stop = blockers(connection)
        if stop:
            print("STOP:", "; ".join(stop) + ". Nothing was changed.")
            return 1
        if present and missing:
            print("نصب ناقص دیده شد؛ جدول‌های نبود:", ", ".join(missing))
            return 1
        content = import_content.load_files()
        print("محتوا در فایل‌ها:", sum(len(items) for items in content.values()), "آیتم در", len(content), "بانک")
        if dry_run:
            print("فقط گزارش بود؛ هیچ چیزی تغییر نکرد.")
            return 0
        _lock(connection)
        connection.commit()
        try:
            if not done:
                run_script(engine, _sql("001_init"))
                print("جدول‌ها ساخته شد.")
            print("ورود محتوا:", import_content.import_all(content))
            return health()
        finally:
            _unlock(connection)
            connection.commit()


def health() -> int:
    from games.content import PLAN, WHOLE

    engine, problems = _engine(), []
    with engine.connect() as connection:
        present = existing_tables(connection)
        problems += [f"جدول {name} نیست" for name in expected_tables() if name not in present]
        if not problems:
            counts = {(row[0], row[1]): row[2] for row in connection.execute(text(
                "SELECT bank, chapter, COUNT(*) FROM dbo.game_content_item WHERE status='active' GROUP BY bank, chapter"))}
            for game_id, needs in PLAN.items():
                for bank, count in needs:
                    if bank in WHOLE:
                        if not any(key[0] == bank for key in counts):
                            problems.append(f"بانک {bank} خالی است")
                    else:
                        problems += [f"{game_id}: فصل {c} بانک {bank} کم است" for c in range(1, 11)
                                     if counts.get((bank, c), 0) < count]
    print("بررسی سلامت:", "درست" if not problems else "؛ ".join(problems))
    return 1 if problems else 0


def rollback(answer: str | None) -> int:
    engine = _engine()
    with engine.connect() as connection:
        print("دیتابیس مقصد:", connection.execute(text("SELECT DB_NAME()")).scalar())
        present = sorted(existing_tables(connection) & set(expected_tables()))
        if not present:
            print("جدولی برای حذف نیست.")
            return 0
        for name in present:
            print(f"  {name}: {connection.execute(text(f'SELECT COUNT(*) FROM dbo.{name}')).scalar()} ردیف")
    question = "برای حذف همه این جدول‌ها دقیقاً بنویس DELETE GAMES: "
    if (answer if answer is not None else input(question)).strip() != "DELETE GAMES":
        print("لغو شد؛ چیزی حذف نشد.")
        return 1
    run_script(engine, _sql("001_rollback"))
    print("جدول‌های بازی حذف شد.")
    return 0


def orphans() -> int:
    with _engine().connect() as connection:
        for name in sorted(existing_tables(connection)):
            has_user = connection.execute(text(
                "SELECT COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME=:t AND COLUMN_NAME='user_id'"), {"t": name}).scalar()
            if has_user:
                count = connection.execute(text(
                    f"SELECT COUNT(*) FROM dbo.{name} g WHERE NOT EXISTS (SELECT 1 FROM dbo.users u WHERE u.user_id=g.user_id)")).scalar()
                print(f"  {name}: {count} ردیف بدون کاربر")
    return 0


def cleanup(apply: bool) -> int:
    from games.analytics import cleanup as clean
    from helper.db.sqlalchemy.session import session_scope

    with session_scope() as session:
        report = clean(session, apply=apply)
    print("زمان‌های واکنش قدیمی:", report["reaction_rows"], "| رویدادهای قدیمی:", report["event_rows"])
    print("پاک شد." if apply else "فقط گزارش بود؛ برای پاک کردن --apply را اضافه کن.")
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Installer of the games section")
    parser.add_argument("--database", required=True, help="name of the database this run is meant for")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--dry-run", action="store_true")
    group.add_argument("--rollback", action="store_true")
    group.add_argument("--orphans", action="store_true")
    group.add_argument("--cleanup", action="store_true")
    parser.add_argument("--apply", action="store_true", help="with --cleanup: really delete")
    parser.add_argument("--confirm", help="with --rollback: the confirmation sentence, for scripts")
    args = parser.parse_args(argv)
    check_target(args.database, writes=not (args.dry_run or args.orphans or (args.cleanup and not args.apply)))
    mode = next((name for name in ("rollback", "orphans", "cleanup", "dry_run") if getattr(args, name)), "install")
    code = {"rollback": lambda: rollback(args.confirm), "orphans": orphans, "cleanup": lambda: cleanup(args.apply)}.get(
        mode, lambda: install(args.dry_run))()
    # A Windows console shows Persian badly; this line is the one to check.
    print(f"GAMES_RESULT {'OK' if code == 0 else 'FAILED'} mode={mode} database={args.database}")
    return code


if __name__ == "__main__":
    sys.exit(main())
