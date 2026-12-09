"""Guarded, batched legacy quiz backfill for explicitly authorized COPY databases.
Run from the repository root as helper/db/migrate_quiz_answers.py. Requires already-migrated schema and an offline test app.
No legacy rows are changed. Existing target rows are verified, never overwritten.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import json
from datetime import datetime
from itertools import groupby

SOURCE_SQL = """
SELECT user_id, quiz_id, quiz_kind, answers, state, ins_id, con_id,
       created_time, edited_time
FROM dbo.quiz_answer
ORDER BY user_id, UPPER(COALESCE(NULLIF(quiz_kind,''),'AG')), quiz_id
"""

BATCH_SQL = """
SET NOCOUNT ON;
SET XACT_ABORT ON;
DECLARE @a TABLE (
 user_id int NOT NULL, quiz_kind varchar(25) NOT NULL, quiz_id int NOT NULL,
 state int NOT NULL, owner_user_id int NULL, consultant_user_id int NULL,
 created_time datetime NULL, edited_time datetime NULL,
 PRIMARY KEY(user_id,quiz_kind,quiz_id)
);
DECLARE @q TABLE (
 user_id int NOT NULL, quiz_kind varchar(25) NOT NULL, quiz_id int NOT NULL,
 question_id int NOT NULL, answer_value nvarchar(max) NOT NULL,
 PRIMARY KEY(user_id,quiz_kind,quiz_id,question_id)
);
INSERT INTO @a
SELECT user_id,quiz_kind,quiz_id,state,owner_user_id,consultant_user_id,
       CONVERT(datetime, CONVERT(datetime2(6), created_time, 126)),
       CONVERT(datetime, CONVERT(datetime2(6), edited_time, 126))
FROM OPENJSON(CAST(? AS nvarchar(max))) WITH (
 user_id int, quiz_kind varchar(25), quiz_id int, state int,
 owner_user_id int, consultant_user_id int,
 created_time nvarchar(40), edited_time nvarchar(40)
);
INSERT INTO @q
SELECT user_id,quiz_kind,quiz_id,question_id,answer_value
FROM OPENJSON(CAST(? AS nvarchar(max))) WITH (
 user_id int, quiz_kind varchar(25), quiz_id int, question_id int, answer_value nvarchar(max)
);
-- Reject a pre-existing attempt with different metadata or non-legacy version.
IF EXISTS (
 SELECT a.user_id,a.quiz_kind,a.quiz_id,a.state,a.owner_user_id,a.consultant_user_id,
        a.created_time,a.edited_time,'legacy-v1','legacy-v1'
 FROM @a a JOIN dbo.quiz_attempt t WITH (UPDLOCK,HOLDLOCK)
 ON t.user_id=a.user_id AND t.quiz_kind=a.quiz_kind AND t.quiz_id=a.quiz_id
 EXCEPT
 SELECT t.user_id,t.quiz_kind,t.quiz_id,t.state,t.owner_user_id,t.consultant_user_id,
        t.created_time,t.edited_time,t.definition_version,t.scoring_version
 FROM dbo.quiz_attempt t JOIN @a a
 ON t.user_id=a.user_id AND t.quiz_kind=a.quiz_kind AND t.quiz_id=a.quiz_id
) BEGIN ;THROW 51020, 'Existing quiz attempt differs from legacy snapshot.', 1; END;
INSERT INTO dbo.quiz_attempt
 (user_id,quiz_kind,quiz_id,definition_version,scoring_version,state,
  owner_user_id,consultant_user_id,created_time,edited_time)
SELECT a.user_id,a.quiz_kind,a.quiz_id,'legacy-v1','legacy-v1',a.state,
       a.owner_user_id,a.consultant_user_id,a.created_time,a.edited_time
FROM @a a
WHERE NOT EXISTS (SELECT 1 FROM dbo.quiz_attempt t WITH (UPDLOCK,HOLDLOCK)
 WHERE t.user_id=a.user_id AND t.quiz_kind=a.quiz_kind AND t.quiz_id=a.quiz_id);
-- Reject conflicting or extra answers rather than overwriting them.
IF EXISTS (
 SELECT t.user_id,t.quiz_kind,t.quiz_id,r.question_id,
        CONVERT(varbinary(max),r.answer_value),r.user_id,r.quiz_kind,r.quiz_id,
        r.created_time,r.edited_time
 FROM @a a JOIN dbo.quiz_attempt t
 ON t.user_id=a.user_id AND t.quiz_kind=a.quiz_kind AND t.quiz_id=a.quiz_id
 JOIN dbo.quiz_question_answer r WITH (UPDLOCK,HOLDLOCK) ON r.attempt_id=t.id
 EXCEPT
 SELECT q.user_id,q.quiz_kind,q.quiz_id,q.question_id,
        CONVERT(varbinary(max),q.answer_value),q.user_id,q.quiz_kind,q.quiz_id,
        a.created_time,a.edited_time
 FROM @q q JOIN @a a
 ON a.user_id=q.user_id AND a.quiz_kind=q.quiz_kind AND a.quiz_id=q.quiz_id
) BEGIN ;THROW 51021, 'Existing quiz answer differs from legacy snapshot.', 1; END;
INSERT INTO dbo.quiz_question_answer
 (attempt_id,user_id,quiz_kind,quiz_id,question_id,answer_value,created_time,edited_time)
SELECT t.id,q.user_id,q.quiz_kind,q.quiz_id,q.question_id,q.answer_value,
       a.created_time,a.edited_time
FROM @q q JOIN @a a
 ON a.user_id=q.user_id AND a.quiz_kind=q.quiz_kind AND a.quiz_id=q.quiz_id
 JOIN dbo.quiz_attempt t
 ON t.user_id=q.user_id AND t.quiz_kind=q.quiz_kind AND t.quiz_id=q.quiz_id
WHERE NOT EXISTS (SELECT 1 FROM dbo.quiz_question_answer r WITH (UPDLOCK,HOLDLOCK)
 WHERE r.attempt_id=t.id AND r.question_id=q.question_id);
IF (SELECT COUNT_BIG(*) FROM @a) <> (
 SELECT COUNT_BIG(*) FROM @a a JOIN dbo.quiz_attempt t
 ON t.user_id=a.user_id AND t.quiz_kind=a.quiz_kind AND t.quiz_id=a.quiz_id
) BEGIN ;THROW 51022, 'Batch attempt count mismatch.', 1; END;
IF (SELECT COUNT_BIG(*) FROM @q) <> (
 SELECT COUNT_BIG(*) FROM @a a JOIN dbo.quiz_attempt t
 ON t.user_id=a.user_id AND t.quiz_kind=a.quiz_kind AND t.quiz_id=a.quiz_id
 JOIN dbo.quiz_question_answer r ON r.attempt_id=t.id
) BEGIN ;THROW 51023, 'Batch answer count mismatch.', 1; END;
"""

VERIFY_BATCH_SQL = """
DECLARE @a TABLE (
 user_id int NOT NULL, quiz_kind varchar(25) NOT NULL, quiz_id int NOT NULL,
 state int NOT NULL, owner_user_id int NULL, consultant_user_id int NULL,
 created_time datetime NULL, edited_time datetime NULL,
 PRIMARY KEY(user_id,quiz_kind,quiz_id)
);
DECLARE @q TABLE (
 user_id int NOT NULL, quiz_kind varchar(25) NOT NULL, quiz_id int NOT NULL,
 question_id int NOT NULL, answer_value nvarchar(max) NOT NULL,
 PRIMARY KEY(user_id,quiz_kind,quiz_id,question_id)
);
INSERT INTO @a
SELECT user_id,quiz_kind,quiz_id,state,owner_user_id,consultant_user_id,
       CONVERT(datetime, CONVERT(datetime2(6), created_time, 126)),
       CONVERT(datetime, CONVERT(datetime2(6), edited_time, 126))
FROM OPENJSON(CAST(? AS nvarchar(max))) WITH (
 user_id int, quiz_kind varchar(25), quiz_id int, state int,
 owner_user_id int, consultant_user_id int, created_time nvarchar(40), edited_time nvarchar(40)
);
INSERT INTO @q
SELECT user_id,quiz_kind,quiz_id,question_id,answer_value
FROM OPENJSON(CAST(? AS nvarchar(max))) WITH (
 user_id int, quiz_kind varchar(25), quiz_id int, question_id int, answer_value nvarchar(max)
);
IF EXISTS (
 SELECT a.user_id,a.quiz_kind,a.quiz_id,a.state,a.owner_user_id,a.consultant_user_id,a.created_time,a.edited_time,'legacy-v1','legacy-v1'
 FROM @a a
 EXCEPT
 SELECT t.user_id,t.quiz_kind,t.quiz_id,t.state,t.owner_user_id,t.consultant_user_id,t.created_time,t.edited_time,t.definition_version,t.scoring_version
 FROM @a a JOIN dbo.quiz_attempt t ON t.user_id=a.user_id AND t.quiz_kind=a.quiz_kind AND t.quiz_id=a.quiz_id
) BEGIN ;THROW 51030, 'Quiz attempt differs from the legacy source snapshot.', 1; END;
IF EXISTS (
 SELECT t.user_id,t.quiz_kind,t.quiz_id,t.state,t.owner_user_id,t.consultant_user_id,t.created_time,t.edited_time,t.definition_version,t.scoring_version
 FROM @a a JOIN dbo.quiz_attempt t ON t.user_id=a.user_id AND t.quiz_kind=a.quiz_kind AND t.quiz_id=a.quiz_id
 EXCEPT
 SELECT a.user_id,a.quiz_kind,a.quiz_id,a.state,a.owner_user_id,a.consultant_user_id,a.created_time,a.edited_time,'legacy-v1','legacy-v1'
 FROM @a a
) BEGIN ;THROW 51031, 'Quiz attempt target contains changed metadata.', 1; END;
IF EXISTS (
 SELECT q.user_id,q.quiz_kind,q.quiz_id,q.question_id,CONVERT(varbinary(max),q.answer_value),a.created_time,a.edited_time
 FROM @q q JOIN @a a ON a.user_id=q.user_id AND a.quiz_kind=q.quiz_kind AND a.quiz_id=q.quiz_id
 EXCEPT
 SELECT r.user_id,r.quiz_kind,r.quiz_id,r.question_id,CONVERT(varbinary(max),r.answer_value),r.created_time,r.edited_time
 FROM @a a JOIN dbo.quiz_attempt t ON t.user_id=a.user_id AND t.quiz_kind=a.quiz_kind AND t.quiz_id=a.quiz_id
 JOIN dbo.quiz_question_answer r ON r.attempt_id=t.id
) BEGIN ;THROW 51032, 'Quiz answer target is missing or differs from the legacy snapshot.', 1; END;
IF EXISTS (
 SELECT r.user_id,r.quiz_kind,r.quiz_id,r.question_id,CONVERT(varbinary(max),r.answer_value),r.created_time,r.edited_time
 FROM @a a JOIN dbo.quiz_attempt t ON t.user_id=a.user_id AND t.quiz_kind=a.quiz_kind AND t.quiz_id=a.quiz_id
 JOIN dbo.quiz_question_answer r ON r.attempt_id=t.id
 EXCEPT
 SELECT q.user_id,q.quiz_kind,q.quiz_id,q.question_id,CONVERT(varbinary(max),q.answer_value),a.created_time,a.edited_time
 FROM @q q JOIN @a a ON a.user_id=q.user_id AND a.quiz_kind=q.quiz_kind AND a.quiz_id=q.quiz_id
) BEGIN ;THROW 51033, 'Quiz answer target contains extra or changed answers.', 1; END;
"""


# Validate the JSON-to-SQL date path on the real server even during dry-run.
# SQL datetime accepts only millisecond precision directly; datetime2 accepts
# six fractional digits, then conversion to datetime rounds to the target type.
DATE_CHECK_SQL = """
SELECT COUNT_BIG(*),
       COALESCE(SUM(CONVERT(bigint, CASE WHEN
         (created_time IS NOT NULL AND TRY_CONVERT(datetime, TRY_CONVERT(datetime2(6), created_time, 126)) IS NULL)
         OR (edited_time IS NOT NULL AND TRY_CONVERT(datetime, TRY_CONVERT(datetime2(6), edited_time, 126)) IS NULL)
         THEN 1 ELSE 0 END)), 0)
FROM OPENJSON(CAST(? AS nvarchar(max))) WITH (
 created_time nvarchar(40), edited_time nvarchar(40)
);
"""


def encode_datetime(value):
    if value is None:
        return None
    if not isinstance(value, datetime) or value.tzinfo is not None:
        raise ValueError("Expected a naive SQL datetime or NULL.")
    return value.isoformat(timespec="microseconds")


def validate_dates(cur, rows):
    # Read-only validation, before any destination data can be committed.
    checked = 0
    for start in range(0, len(rows), 1000):
        chunk = rows[start : start + 1000]
        data = [
            dict(created_time=encode_datetime(r.created_time), edited_time=encode_datetime(r.edited_time))
            for r in chunk
        ]
        count, invalid = cur.execute(DATE_CHECK_SQL, json.dumps(data)).fetchone()
        if count != len(chunk) or invalid:
            raise RuntimeError(
                f"Date conversion check failed at source offset {start}: rows={count}, invalid={invalid}"
            )
        checked += count
    print(f"DATE_CONVERSION_CHECK_OK rows={checked}", flush=True)


def key(row):
    if row.user_id is None or row.quiz_id is None or row.state is None:
        raise ValueError("Null required legacy key/state.")
    kind = str(row.quiz_kind or "AG").upper()
    if len(kind) > 25 or not kind.isascii():
        raise ValueError("Unsupported quiz kind.")
    return row.user_id, kind, row.quiz_id


def parse(raw):
    if raw is None or raw == "":
        return {}
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("Unexpected non-object legacy answers.")
    result = {}
    for k, v in value.items():
        q = int(k)
        if q in result or not -(2**31) <= q < 2**31:
            raise ValueError("Duplicate normalized or out-of-range question ID.")
        result[q] = json.dumps(v, ensure_ascii=False, allow_nan=False)
    return result


def scan(rows):
    """Select only identical duplicate snapshots, fail before any write otherwise."""
    seen = set()
    for k, group in groupby(rows, key):
        if k in seen:
            raise ValueError("Source ordering differs from normalized keys.")
        seen.add(k)
        group = list(group)
        r = group[0]
        a = parse(r.answers)
        meta = (r.state, r.ins_id, r.con_id, r.created_time, r.edited_time)
        for other in group[1:]:
            if (other.state, other.ins_id, other.con_id, other.created_time, other.edited_time) != meta or parse(
                other.answers
            ) != a:
                raise ValueError("Non-identical duplicate quiz snapshots; no automatic resolution.")
        yield k, r, a, len(group)


def payload(groups):
    attempts, answers = [], []
    for (uid, kind, qid), r, values, _ in groups:
        base = dict(user_id=uid, quiz_kind=kind, quiz_id=qid)
        attempts.append(
            dict(
                base,
                state=r.state,
                owner_user_id=r.ins_id,
                consultant_user_id=r.con_id,
                created_time=encode_datetime(r.created_time),
                edited_time=encode_datetime(r.edited_time),
            )
        )
        answers.extend(dict(base, question_id=q, answer_value=v) for q, v in values.items())
    return (
        json.dumps(attempts, ensure_ascii=False, allow_nan=False),
        json.dumps(answers, ensure_ascii=False, allow_nan=False),
    )


def target_counts(cur):
    return tuple(
        int(v)
        for v in cur.execute(
            "SELECT (SELECT COUNT_BIG(*) FROM dbo.quiz_attempt), (SELECT COUNT_BIG(*) FROM dbo.quiz_question_answer)"
        ).fetchone()
    )


def verify_existing(cur, rows, batch_size, conn=None):
    batch = []
    verified_attempts = verified_answers = 0
    next_progress = 1000

    def check_batch():
        nonlocal verified_attempts, verified_answers, next_progress
        if not batch:
            return
        if conn is not None:
            from helper.db.rebuild_guards import verify_rebuild_connection

            verify_rebuild_connection(conn)
        cur.execute(VERIFY_BATCH_SQL, *payload(batch))
        while cur.nextset():
            pass
        verified_attempts += len(batch)
        verified_answers += sum(len(group[2]) for group in batch)
        batch.clear()
        if conn is not None:
            verify_rebuild_connection(conn)
        while verified_attempts >= next_progress:
            print(
                f"VERIFY_PROGRESS attempts={next_progress} answers={verified_answers}",
                flush=True,
            )
            next_progress += 1000

    for group in scan(rows):
        if not group[2]:
            continue
        batch.append(group)
        if len(batch) >= batch_size:
            check_batch()
    check_batch()
    return verified_attempts, verified_answers


def run(args):
    import pyodbc

    from config import DB_CONN_STRING

    conn = pyodbc.connect(DB_CONN_STRING, autocommit=False)
    cur = conn.cursor()
    try:
        from helper.db.rebuild_guards import verify_rebuild_connection

        verify_rebuild_connection(conn)
        target = os.environ.get("AG_DB_DATABASE", "")
        if target not in {"AGB2B_REHEARSAL_COPY", "AGB2B_COPY"} or cur.execute("SELECT DB_NAME()").fetchone()[0] != target:
            raise RuntimeError("STOP: explicitly configured rehearsal or final COPY target required.")
        if target == "AGB2B":
            raise RuntimeError("STOP: production AGB2B is never a quiz migration write target.")
        if cur.execute("SELECT compatibility_level FROM sys.databases WHERE database_id=DB_ID()").fetchone()[0] < 130:
            raise RuntimeError("OPENJSON requires compatibility level >= 130.")
        for table, index in [
            ("quiz_attempt", "ux_quiz_attempt_user_kind_quiz"),
            ("quiz_question_answer", "ux_quiz_question_answer_attempt_question"),
        ]:
            if not cur.execute(
                "SELECT 1 FROM sys.indexes WHERE object_id=OBJECT_ID(?) AND name=? AND is_unique=1 AND is_disabled=0",
                "dbo." + table,
                index,
            ).fetchone():
                raise RuntimeError("Required unique index missing: " + index)
        if cur.execute(
            "SELECT COUNT_BIG(*) FROM dbo.quiz_answer q LEFT JOIN dbo.users u ON u.user_id=q.user_id WHERE u.user_id IS NULL"
        ).fetchone()[0]:
            raise RuntimeError("Legacy user reference missing.")
        before = target_counts(cur)
        print("target_before=", before, flush=True)
        # Same bounded-by-source read as original migration; do not retain parsed
        # answer maps for the entire database at once.
        rows = cur.execute(SOURCE_SQL).fetchall()
        conn.rollback()
        source = attempts = questions = skipped = duplicates = 0
        for k, r, a, n in scan(rows):
            source += n
            duplicates += n - 1
            if not a:
                skipped += n
                continue
            attempts += 1
            questions += len(a)
        print(
            f"source={source} duplicate_excess={duplicates} skipped={skipped} expected_attempts={attempts} expected_answers={questions}",
            flush=True,
        )
        if args.expected_attempts is not None and (attempts, questions) != (
            args.expected_attempts,
            args.expected_answers,
        ):
            raise RuntimeError("Source counts differ from approved preflight.")
        if args.expected_skipped is not None and (
            skipped != args.expected_skipped or duplicates != args.expected_duplicates
        ):
            raise RuntimeError("Source skip/duplicate counts differ from approved preflight.")
        if before[0] > attempts or before[1] > questions:
            raise RuntimeError("Target already exceeds approved source counts.")
        validate_dates(cur, rows)
        conn.rollback()
        if args.dry_run:
            print("DRY_RUN_COMPLETE; no data written", flush=True)
            return
        if args.verify_only:
            if before != (attempts, questions):
                raise RuntimeError("Completed quiz target counts differ from the legacy source.")
            integrity = verify_existing(cur, rows, args.batch_size, conn)
            if integrity != (attempts, questions):
                raise RuntimeError("Quiz target integrity scan was incomplete.")
            print(f"VERIFY_ONLY_PASS attempts={integrity[0]} answers={integrity[1]}; no writes", flush=True)
            return
        cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
        batch = []
        done_a = done_q = 0

        def flush():
            nonlocal done_a, done_q
            if not batch:
                return
            cur.execute(BATCH_SQL, *payload(batch))
            while cur.nextset():
                pass
            conn.commit()
            from helper.db.rebuild_guards import verify_rebuild_connection

            verify_rebuild_connection(conn)
            done_a += len(batch)
            done_q += sum(len(g[2]) for g in batch)
            batch.clear()
            print(f"COMMITTED attempts={done_a}/{attempts} answers={done_q}/{questions}", flush=True)

        for group in scan(rows):
            if not group[2]:
                continue
            batch.append(group)
            if len(batch) >= args.batch_size:
                flush()
        flush()
        after = target_counts(cur)
        if after != (attempts, questions):
            raise RuntimeError(f"Final target count mismatch: {after}")
        print(f"BACKFILL_COMPLETE attempts={after[0]} answers={after[1]}", flush=True)
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.rollback()
        cur.close()
        conn.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--verify-only", action="store_true")
    p.add_argument("--expected-attempts", type=int)
    p.add_argument("--expected-answers", type=int)
    p.add_argument("--expected-skipped", type=int)
    p.add_argument("--expected-duplicates", type=int)
    p.add_argument("--batch-size", type=int, default=100)
    args = p.parse_args()
    expected = (args.expected_attempts, args.expected_answers, args.expected_skipped, args.expected_duplicates)
    if (args.apply or args.verify_only or any(v is not None for v in expected)) and any(
        v is None or v < 0 for v in expected
    ):
        p.error("Apply/verify requires all four nonnegative counts from reviewed dry-run.")
    if not 1 <= args.batch_size <= 500:
        p.error("batch size must be 1..500")
    run(args)


if __name__ == "__main__":
    main()
