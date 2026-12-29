"""Offline checks of policy and guard helpers; no SQL Server connection."""

import importlib.util
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace


def load(name):
    spec = importlib.util.spec_from_file_location(
        name, Path(__file__).resolve().parents[1] / "helper" / "db" / (name + ".py")
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


runner = load("rebuild_database")
backfill = load("migrate_quiz_answers")


class RebuildTests(unittest.TestCase):
    def test_clean_duplicate_inventory(self):
        self.assertEqual(runner.approved_duplicates(set(), set()), "clean")

    def test_reviewed_duplicates_only(self):
        self.assertEqual(
            runner.approved_duplicates(runner.EXPECTED_PARENT_GROUPS, runner.EXPECTED_PACKAGE_GROUPS), "reviewed"
        )
        with self.assertRaises(RuntimeError):
            runner.approved_duplicates({(22, 2)}, {(22, "AG", 2)})

    def test_balance_delta_and_no_ag_scl_grant(self):
        before = {(10, "AG"): (0, 3), (10, "SCL"): (2, 0), (10, "PSY_ANX"): (7, 2), (99, "PSY_ANX"): (0, 0)}
        after = runner.expected_balances(before, {10, 11})
        self.assertEqual(after[(10, "AG")], (0, 3))
        self.assertEqual(after[(10, "SCL")], (2, 0))
        self.assertEqual(after[(10, "PSY_ANX")], (8, 2))
        self.assertEqual(after[(11, "PSY_NEO")], (1, 0))
        self.assertEqual(after[(99, "PSY_ANX")], (0, 0))
        self.assertEqual(len(after), 3 + 2 * len(runner.PSY))  # AG, SCL, the other account + every package twice

    def test_marker_atomic_anchor(self):
        sql = runner.add_marker_before_commit("BEGIN TRANSACTION;\nCOMMIT TRANSACTION;", "test_marker")
        self.assertIn("INSERT INTO dbo.schema_migrations(name) VALUES (N'test_marker');\nCOMMIT TRANSACTION;", sql)
        for bad in ("SELECT 1;", "COMMIT TRANSACTION;\nCOMMIT TRANSACTION;", "GO\nCOMMIT TRANSACTION;"):
            with self.assertRaises(RuntimeError):
                runner.add_marker_before_commit(bad, "test_marker")

    def test_no_hardcoded_counts_in_cli_options(self):
        self.assertEqual(
            runner.options((1, 2, 3, 4)),
            [
                "--expected-attempts",
                "1",
                "--expected-answers",
                "2",
                "--expected-skipped",
                "3",
                "--expected-duplicates",
                "4",
            ],
        )

    def test_quiz_identical_duplicate_and_conflict(self):
        base = dict(
            user_id=1,
            quiz_id=2,
            quiz_kind="AG",
            answers='{"1":3}',
            state=2,
            ins_id=4,
            con_id=None,
            created_time=None,
            edited_time=None,
        )
        row = SimpleNamespace(**base)
        result = list(backfill.scan([row, row]))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0][3], 2)
        changed = SimpleNamespace(**{**base, "answers": '{"1":4}'})
        with self.assertRaises(ValueError):
            list(backfill.scan([row, changed]))

    def test_quiz_payload_and_empty(self):
        self.assertEqual(backfill.parse(None), {})
        self.assertEqual(backfill.parse('{"1":"آزمون"}'), {1: '"آزمون"'})
        with self.assertRaises(ValueError):
            backfill.parse('{"1":2,"01":3}')

    def test_quiz_read_only_integrity_scan_is_batched_and_never_targets_writes(self):
        class Cursor:
            calls = 0

            def execute(self, sql, *params):
                self.calls += 1
                self.sql = sql
                self.params = params
                return self

            def nextset(self):
                return False

        rows = [
            SimpleNamespace(
                user_id=1,
                quiz_id=2,
                quiz_kind="AG",
                answers='{"1":"a","2":"b"}',
                state=2,
                ins_id=4,
                con_id=None,
                created_time=datetime(2024, 1, 1),
                edited_time=datetime(2024, 1, 2),
            )
        ]
        cursor = Cursor()
        self.assertEqual(backfill.verify_existing(cursor, rows, batch_size=1), (1, 2))
        self.assertEqual(cursor.calls, 1)
        self.assertEqual(cursor.sql, backfill.VERIFY_BATCH_SQL)
        self.assertNotRegex(cursor.sql, r"(?im)^\s*(?:UPDATE|DELETE)\s+dbo\.")
        self.assertNotRegex(cursor.sql, r"(?im)^\s*INSERT\s+INTO\s+dbo\.")


if __name__ == "__main__":
    unittest.main()
