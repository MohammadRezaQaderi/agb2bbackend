"""Read-only classification of NAMA conversion blockers on synthetic SQLite data."""

from __future__ import annotations

import sqlite3

import pytest

from helper.db import nama_conversion_diagnose as diagnose
from helper.db.nama_conversion import ConversionError, ReadOnlySource

ANSWERS = '{"1": 1}'


def _db(path, *, copy: bool):
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE users (user_id INTEGER PRIMARY KEY, role TEXT);
        CREATE TABLE quiz_answer (user_id INTEGER, quiz_kind TEXT, quiz_id INTEGER, state INTEGER, answers TEXT);
        """
    )
    if copy:
        db.executescript(
            """
            CREATE TABLE quiz_attempt (user_id INTEGER, quiz_kind TEXT, quiz_id INTEGER, state INTEGER);
            CREATE TABLE account_reconciliation_archive (source_user_id INTEGER, keeper_user_id INTEGER, record_type TEXT);
            """
        )
    return db


@pytest.fixture()
def dbs(tmp_path):
    source, target = _db(tmp_path / "live.db", copy=False), _db(tmp_path / "copy.db", copy=True)
    # Owners: 3 was wCon in legacy AGB2B, ocon on the copy; 6 is a consultant on both.
    source.executemany(
        "INSERT INTO users VALUES (?, ?)",
        [(3, "wCon"), (6, "con"), (90, "sch"), (100, "stu"), (101, "stu"), (200, "stu")],
    )
    target.executemany("INSERT INTO users VALUES (?, ?)", [(3, "ocon"), (6, "con"), (100, "stu"), (101, "stu")])
    target.execute("INSERT INTO account_reconciliation_archive VALUES (90, NULL, 'retirement_capacity_package')")
    # 100: answered more in production after the backup. 101: identical everywhere.
    for db in (source, target):
        db.execute("INSERT INTO quiz_answer VALUES (100, NULL, 1, 2, ?)", (ANSWERS,))
        db.execute("INSERT INTO quiz_answer VALUES (101, NULL, 1, 2, ?)", (ANSWERS,))
    source.execute("INSERT INTO quiz_answer VALUES (100, NULL, 2, 1, ?)", (ANSWERS,))
    target.execute("INSERT INTO quiz_attempt VALUES (100, 'AG', 1, 2)")
    target.execute("INSERT INTO quiz_attempt VALUES (101, 'AG', 1, 1)")  # migration differs from its own snapshot
    source.commit()
    target.commit()
    yield source, target
    source.close()
    target.close()


ISSUES = [
    {"code": "capacity_on_ineligible_role", "blocking": True, "user_id": 3},
    {"code": "capacity_on_ineligible_role", "blocking": True, "user_id": 6},
    {"code": "source_account_missing_in_destination", "blocking": True, "user_id": 90},
    {"code": "student_missing_in_destination", "blocking": True, "stu_id": 200},
    {"code": "quiz_state_differs", "blocking": True, "stu_id": 100, "package": "AG"},
    {"code": "quiz_state_differs", "blocking": True, "stu_id": 101, "package": "AG"},
    {"code": "report_only_without_activation", "blocking": False, "stu_id": 101},
]


def test_every_blocker_is_classified(dbs):
    source, target = dbs
    result = diagnose.explain(ISSUES, ReadOnlySource(source), ReadOnlySource(target))
    blocking = result["blocking"]
    assert blocking["capacity_on_ineligible_role"] == {
        "con->con": 1,
        "wcon->ocon (legacy role name; converted after the wCon fix)": 1,
    }
    assert blocking["source_account_missing_in_destination"] == {"reviewed_retirement_capacity_archived": 1}
    assert blocking["student_missing_in_destination"] == {"created_in_source_after_copy": 1}
    assert blocking["quiz_state_differs"] == {"changed_in_source_after_copy": 1, "copy_migration_mismatch": 1}
    assert "report_only_without_activation" not in blocking
    assert result["details"]["quiz_state_differs"]["changed_in_source_after_copy"] == [[100, "AG"]]


def test_output_counts_hold_no_ids(dbs, tmp_path, monkeypatch):
    source, target = dbs
    result = diagnose.explain(ISSUES, ReadOnlySource(source), ReadOnlySource(target))
    text = str(result["blocking"])
    assert "200" not in text and "100" not in text


def test_diagnosis_only_reads(dbs):
    source, target = dbs
    with pytest.raises(ConversionError):
        ReadOnlySource(target).rows("DELETE FROM users")
    before = target.execute("SELECT COUNT(*) FROM users").fetchone()
    diagnose.explain(ISSUES, ReadOnlySource(source), ReadOnlySource(target))
    assert target.execute("SELECT COUNT(*) FROM users").fetchone() == before
    assert not target.in_transaction


def test_details_file_must_stay_outside_the_repository(tmp_path):
    plan = tmp_path / "plan.json"
    plan.write_text('{"issues": []}', encoding="utf-8")
    with pytest.raises(ConversionError, match="outside the repository"):
        diagnose.main(
            [
                "--plan-file",
                str(plan),
                "--target-database",
                "AGB2B_COPY",
                "--expected-server",
                "X",
                "--details-file",
                "details.json",
            ]
        )
