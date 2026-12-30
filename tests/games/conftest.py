"""Tests never touch a configured database.

Default: a temporary SQLite file. For the real engine give a throwaway SQL Server database:
GAMES_TEST_MSSQL="Driver=...;Server=...;Database=games_test;..." python -m pytest tests/games
"""

import os
from datetime import timedelta
from urllib.parse import quote_plus

import pytest
from sqlalchemy import create_engine, event, select, text

os.environ.setdefault("AG_GAMES_TEST_MODE", "0")

from games import service, settings  # noqa: E402
from games.models import GameBase, Round, utcnow  # noqa: E402
from games.seed import import_content  # noqa: E402
from helper.db.sqlalchemy import session as db_session  # noqa: E402
from helper.db.sqlalchemy.models import (  # noqa: E402
    Consultant,
    OwnerConsultant,
    QuizLabel,
    SclScore,
    Student,
    StudentGamesAccess,
    Token,
    User,
)

MSSQL = os.getenv("GAMES_TEST_MSSQL")
HOST_TABLES = [
    m.__table__ for m in (User, Student, StudentGamesAccess, Consultant, OwnerConsultant, Token, QuizLabel, SclScore)
]


def _guard(connection):
    name = connection.execute(text("SELECT DB_NAME()")).scalar()
    if "test" not in name.lower():
        raise RuntimeError(f"{name} does not look like a throwaway test database")


@pytest.fixture(scope="package")
def engine(tmp_path_factory):
    if MSSQL:
        engine = create_engine(f"mssql+pyodbc:///?odbc_connect={quote_plus(MSSQL)}")
        with engine.connect() as connection:
            _guard(connection)
    else:
        engine = create_engine(f"sqlite:///{tmp_path_factory.mktemp('db')}/games.db", connect_args={"timeout": 20})

        @event.listens_for(engine, "connect")
        def _foreign_keys(connection, _):
            connection.isolation_level = None

        @event.listens_for(engine, "begin")
        def _begin(connection):
            connection.exec_driver_sql("BEGIN IMMEDIATE")

    patch = pytest.MonkeyPatch()
    patch.setattr(db_session, "get_engine", lambda: engine)
    patch.setattr(settings, "ENABLED", True)
    User.metadata.create_all(engine, tables=HOST_TABLES)
    if MSSQL:
        from games import install

        install.rollback("DELETE GAMES")
        assert install.install(dry_run=False) == 0
    else:
        GameBase.metadata.create_all(engine)
        import_content.import_all(import_content.load_files())
    yield engine
    patch.undo()
    engine.dispose()


_next_user = iter(range(1000, 10**6))


@pytest.fixture
def db(engine):
    with db_session.session_scope() as session:
        yield session


@pytest.fixture
def make_user(engine):
    base = int(utcnow().timestamp()) % 10**6 * 1000

    def make(
        role="stu", *, owner=None, consultant=None, name="سارا", report=None, field="experimental", archived=False
    ):
        """Like the panel does: a counselor works for one institute, and so do the students given to them."""
        if role == "con" and owner is None:
            owner = make("ins")
        if role == "stu" and owner is None and consultant is not None:
            with db_session.session_scope() as session:
                owner = session.scalar(select(Consultant.owner_user_id).where(Consultant.user_id == consultant))
        user_id = base + next(_next_user)
        with db_session.session_scope() as session:
            session.add(User(user_id=user_id, phone=str(user_id)[-11:], password="x", role=role))
            session.flush()
            session.add(Token(user_id=user_id, token=f"t{user_id}"))
            if role == "con":
                session.add(Consultant(user_id=user_id, first_name="مشاور", last_name="آزمون", owner_user_id=owner))
            if role == "ocon":
                session.add(OwnerConsultant(user_id=user_id, first_name="مشاور", last_name="آزمون"))
            if role == "stu":
                session.add(
                    Student(
                        user_id=user_id,
                        first_name=name,
                        last_name="آزمون",
                        education_level="second",
                        is_archived=archived,
                        education_field=field,
                        owner_user_id=owner,
                        consultant_user_id=consultant,
                    )
                )
            if report is not None:
                import json

                session.add(
                    SclScore(
                        scores_id=user_id,
                        user_id=user_id,
                        scl_date=json.dumps({key: {"value": value} for key, value in report.items()}),
                    )
                )
        return user_id

    return make


@pytest.fixture
def student(make_user):
    return make_user(report={"depression": 0, "anxiety": 1, "truma": 0})


_round = iter(range(1, 10**9))


@pytest.fixture
def play():
    """Start a round, pretend the time passed, finish it."""

    def run(user_id, game_id, counts=None, ms=None, finish=True, **start):
        pack = service.round_start(
            user_id, {"game_id": game_id, "client_round_id": f"test-round-{next(_round)}", **start}
        )
        with db_session.session_scope() as session:
            row = session.get(Round, pack["round_id"])
            row.started_at = utcnow() - timedelta(hours=1)
        if not finish:
            return pack
        body = counts(pack["params"]) if callable(counts) else counts
        ms = ms(pack["params"]) if callable(ms) else ms or 60000
        return service.round_finish(user_id, {"round_id": pack["round_id"], "counts": body, "duration_ms": ms})

    return run


def rows(session, model, **where):
    return session.scalars(select(model).filter_by(**where)).all()


assert settings.PAYWALL is False
