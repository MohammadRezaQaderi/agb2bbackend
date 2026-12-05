"""Candidate guarded rehearsal runner; requires a separately restored legacy DB.
Never targets AGB2B or the existing AGB2B_COPY. No gateway access.
An interrupted run is intentionally not automatically restarted.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
DB_DIR = Path(__file__).resolve().parent
TARGET = 'AGB2B_REHEARSAL_COPY'
ROLES = ('ins', 'ocon', 'sch')
PSY = ('PSY_ANX', 'PSY_COPING_STRATEGIES', 'PSY_DEP', 'PSY_EQ_IQ', 'PSY_GARDNER',
       'PSY_INTERNET', 'PSY_MBTI', 'PSY_MOTIVATION', 'PSY_NEEDS', 'PSY_NEO',
       'PSY_OCD', 'PSY_SCL90', 'PSY_SOCIAL', 'PSY_STUDY_SKILLS')
TABLES = ('purchase_order', 'purchase_order_item', 'payment_attempt',
          'payment_verification', 'capacity_allocation')
LIVE_MARKERS = ('2026_08_10_add_ocon_logo', '2026_11_03_add_student_education', '2026_11_06_add_psy_capacity_packages', '2026_11_16_add_student_archiving', '2026_11_17_add_quiz_labels')
GRANTS = ('2026_12_04_grant_psy_capacity_to_ins_ocon', '2026_12_05_grant_psy_capacity_to_sch')
REPAIR = '2026_12_05_repair_reviewed_capacity_duplicates'
PAYMENT = '2026_12_05_create_purchase_order_schema'
COMPLETE = '2026_12_05_rehearsal_rebuild_complete'
EXPECTED_PARENT_GROUPS = {(1684, 2), (3896, 4)}
EXPECTED_PACKAGE_GROUPS = {(1684, 'AG', 2), (1684, 'SCL', 2), (3896, 'AG', 4), (3896, 'SCL', 4)}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def validate_target(target, configured):
    require(target == TARGET, 'Only the explicitly named rehearsal database is allowed.')
    require(configured == TARGET, 'AG_DB_DATABASE must exactly match the explicit target.')
    return target


def connect(server):
    import pyodbc

    import config
    validate_target(TARGET, os.environ.get('AG_DB_DATABASE'))
    require(not config.MELLAT_ENABLED, 'Disable Mellat before migration.')
    conn = pyodbc.connect(config.DB_CONN_STRING, autocommit=True)
    try:
        actual, database = conn.cursor().execute("SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')), DB_NAME()").fetchone()
        require(database == TARGET and actual.casefold() == server.casefold(), 'Actual server/database does not match the approved rehearsal target.')
        return conn
    except BaseException:
        conn.close()
        raise


def scalar(cur, sql, *args):
    return cur.execute(sql, *args).fetchone()[0]


def exists(cur, table):
    return scalar(cur, "SELECT OBJECT_ID(?, 'U')", 'dbo.' + table) is not None


def markers(cur):
    if not exists(cur, 'schema_migrations'):
        return set()
    return {r[0] for r in cur.execute('SELECT name FROM dbo.schema_migrations').fetchall()}


def duplicate_groups(cur):
    parents = {tuple(r) for r in cur.execute('SELECT user_id,COUNT_BIG(*) FROM dbo.capacity GROUP BY user_id HAVING COUNT_BIG(*)>1').fetchall()}
    packages = {tuple(r) for r in cur.execute('SELECT user_id,package_name,COUNT_BIG(*) FROM dbo.capacity_package GROUP BY user_id,package_name HAVING COUNT_BIG(*)>1').fetchall()}
    return parents, packages


def approved_duplicates(parents, packages):
    if not parents and not packages:
        return 'clean'
    require(parents == EXPECTED_PARENT_GROUPS and packages == EXPECTED_PACKAGE_GROUPS,
            'Unreviewed duplicate groups: stop for a new repair plan.')
    return 'reviewed'


def quiz_plan(cur):
    from helper.db.migrate_quiz_answers import SOURCE_SQL, scan, validate_dates
    require(scalar(cur, 'SELECT compatibility_level FROM sys.databases WHERE database_id=DB_ID()') >= 130, 'OPENJSON requires compatibility >= 130.')
    require(not scalar(cur, 'SELECT COUNT_BIG(*) FROM dbo.quiz_answer q LEFT JOIN dbo.users u ON u.user_id=q.user_id WHERE u.user_id IS NULL'), 'Missing quiz user.')
    rows = cur.execute(SOURCE_SQL).fetchall()
    attempts = answers = skipped = duplicates = 0
    for _, _, values, n in scan(rows):
        duplicates += n-1
        if not values:
            skipped += n
            continue
        attempts += 1
        answers += len(values)
    validate_dates(cur, rows)
    counts = (attempts, answers, skipped, duplicates)
    print(f'QUIZ_PLAN attempts={attempts} answers={answers} skipped={skipped} duplicates={duplicates}', flush=True)
    return counts


def options(counts):
    flags = ('--expected-attempts', '--expected-answers', '--expected-skipped', '--expected-duplicates')
    return [str(v) for name, count in zip(flags, counts) for v in (name, count)]


def run_script(server, name, *args):
    with_connection = connect(server)
    with_connection.close()
    subprocess.run([sys.executable, '-u', str(DB_DIR / name), *args], cwd=ROOT, check=True)


def execute_batch(conn, sql):
    cur = conn.cursor()
    try:
        cur.execute(sql)
        while True:
            if cur.description:
                for row in cur.fetchall():
                    print(tuple(row), flush=True)
            if not cur.nextset():
                break
    except BaseException:
        # SQL batches manage explicit transactions under autocommit=True.
        try:
            conn.cursor().execute('IF @@TRANCOUNT > 0 ROLLBACK TRANSACTION;')
        finally:
            raise
    finally:
        cur.close()


def add_marker_before_commit(sql, marker):
    require(re.fullmatch(r'[a-z0-9_]+', marker), 'Invalid marker.')
    require(sql.count('COMMIT TRANSACTION;') == 1, 'Unexpected SQL transaction structure.')
    require(not re.search(r'^\s*GO\s*$', sql, re.M | re.I), 'Unexpected GO batch separator.')
    return sql.replace('COMMIT TRANSACTION;', f"INSERT INTO dbo.schema_migrations(name) VALUES (N'{marker}');\nCOMMIT TRANSACTION;")


def repair(conn):
    cur = conn.cursor()
    status = approved_duplicates(*duplicate_groups(cur))
    if status == 'clean':
        # Architecture creates the parent index if the data was already clean.
        require(scalar(cur, "SELECT COUNT(*) FROM sys.indexes WHERE object_id=OBJECT_ID('dbo.capacity') AND name='ux_capacity_user_id' AND is_unique=1 AND is_disabled=0") == 1, 'Clean parent index missing.')
        execute_batch(conn, f"BEGIN TRANSACTION; INSERT INTO dbo.schema_migrations(name) VALUES (N'{REPAIR}'); COMMIT TRANSACTION;")
        return
    sql = (DB_DIR / 'repair_reviewed_capacity_duplicates.sql').read_text(encoding='utf-8-sig')
    execute_batch(conn, sql)
    require(sql.count('DECLARE @Apply bit = 0;') == 1 and sql.count('DECLARE @SclPolicy nvarchar(20) = NULL;') == 1, 'Unexpected repair script.')
    sql = sql.replace('DECLARE @Apply bit = 0;', 'DECLARE @Apply bit = 1;').replace('DECLARE @SclPolicy nvarchar(20) = NULL;', "DECLARE @SclPolicy nvarchar(20) = N'preserve_sum';")
    execute_batch(conn, add_marker_before_commit(sql, REPAIR))
    require(duplicate_groups(cur) == (set(), set()), 'Duplicates remain.')


def repair_preview(conn):
    cur = conn.cursor()
    status = approved_duplicates(*duplicate_groups(cur))
    if status == 'clean':
        print('CAPACITY_REPAIR_PREVIEW clean; no rows will be changed.', flush=True)
        return
    sql = (DB_DIR / 'repair_reviewed_capacity_duplicates.sql').read_text(encoding='utf-8-sig')
    require(sql.count('DECLARE @Apply bit = 0;') == 1, 'Unexpected repair script.')
    require(sql.count('DECLARE @SclPolicy nvarchar(20) = NULL;') == 1, 'Unexpected repair script.')
    execute_batch(conn, sql)
    print('CAPACITY_REPAIR_PREVIEW complete; script rolled back and changed no rows.', flush=True)


def purchase_schema(conn):
    cur = conn.cursor()
    require(not any(exists(cur, t) for t in TABLES), 'Existing purchase tables: do not infer migration completion.')
    sql = (DB_DIR / 'migrations' / '2026_12_02_purchase_orders.sql').read_text(encoding='utf-8-sig')
    require(sql.count('BEGIN TRANSACTION;') == 1, 'Unexpected purchase transaction structure.')
    execute_batch(conn, add_marker_before_commit(sql, PAYMENT))


def balance_snapshot(cur):
    # Preserve aggregate allowed/used for all existing packages, including
    # duplicates. Do not assume their previous total_allowed was correct.
    return {(int(uid), name): (int(allowed), int(used)) for uid, name, allowed, used in cur.execute('''
        SELECT user_id,package_name,SUM(CAST(allowed AS bigint)),SUM(CAST(used AS bigint))
        FROM dbo.capacity_package GROUP BY user_id,package_name
    ''').fetchall()}


def expected_balances(before, purchasers):
    result = dict(before)
    for uid in purchasers:
        for package in PSY:
            allowed, used = result.get((uid, package), (0, 0))
            result[uid, package] = (allowed + 1, used)
    return result


def verify(conn, counts):
    cur = conn.cursor()
    require(set(LIVE_MARKERS + GRANTS + (REPAIR, PAYMENT)).issubset(markers(cur)), 'Migration markers missing.')
    require(duplicate_groups(cur) == (set(), set()), 'Duplicate capacity keys remain.')
    require(not scalar(cur, 'SELECT COUNT_BIG(*) FROM dbo.capacity c LEFT JOIN dbo.users u ON c.user_id=u.user_id WHERE u.user_id IS NULL'), 'Orphan capacity parent.')
    require(not scalar(cur, '''SELECT COUNT_BIG(*) FROM dbo.capacity_package p
        LEFT JOIN dbo.capacity c ON p.capacity_id=c.capacity_id AND p.user_id=c.user_id
        LEFT JOIN dbo.users u ON u.user_id=p.user_id
        WHERE c.capacity_id IS NULL OR u.user_id IS NULL OR p.allowed IS NULL OR p.used IS NULL
        OR p.total_allowed IS NULL OR p.allowed<0 OR p.used<0
        OR CAST(p.total_allowed AS bigint)<>CAST(p.allowed AS bigint)+CAST(p.used AS bigint)'''), 'Invalid capacity counters or references.')
    placeholders = ','.join('?' for _ in PSY)
    require(not scalar(cur, f'''SELECT COUNT_BIG(*) FROM dbo.users u
        WHERE role IN ('ins','ocon','sch') AND (SELECT COUNT_BIG(*) FROM dbo.capacity_package p
        WHERE p.user_id=u.user_id AND p.package_name IN ({placeholders}))<>14''', *PSY), 'Missing PSY package pairs.')
    require(all(exists(cur,t) for t in TABLES), 'Purchase schema incomplete.')
    require(all(scalar(cur, f'SELECT COUNT_BIG(*) FROM dbo.[{t}]')==0 for t in TABLES), 'Rehearsal payment tables are not empty.')
    for table, idx in [('capacity','ux_capacity_user_id'),('capacity_package','uq_capacity_package_user_package')]:
        require(scalar(cur, 'SELECT COUNT(*) FROM sys.indexes WHERE object_id=OBJECT_ID(?) AND name=? AND is_unique=1 AND is_disabled=0', 'dbo.'+table, idx)==1, 'Required capacity index missing or disabled.')
    for trigger in ('trg_purchase_order_item_immutable','trg_purchase_order_snapshot_immutable','trg_purchase_order_no_delete'):
        require(scalar(cur, 'SELECT COUNT(*) FROM sys.triggers WHERE name=? AND is_disabled=0', trigger)==1, 'Purchase trigger missing or disabled.')
    require(scalar(cur, 'SELECT COUNT_BIG(*) FROM dbo.quiz_attempt') == counts[0], 'Attempt count mismatch.')
    require(scalar(cur, 'SELECT COUNT_BIG(*) FROM dbo.quiz_question_answer') == counts[1], 'Answer count mismatch.')
    require(not scalar(cur, '''SELECT COUNT_BIG(*) FROM dbo.quiz_question_answer q LEFT JOIN dbo.quiz_attempt a ON a.id=q.attempt_id WHERE a.id IS NULL OR a.user_id<>q.user_id OR a.quiz_id<>q.quiz_id OR a.quiz_kind<>q.quiz_kind'''), 'Orphan or mismatched quiz answers.')
    print('DATABASE_VERIFY_PASS', flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument('--dry-run', action='store_true')
    modes.add_argument('--apply', action='store_true')
    modes.add_argument('--verify', action='store_true')
    parser.add_argument('--target-database', required=True, help='Must be the newly restored AGB2B_REHEARSAL_COPY target.')
    parser.add_argument('--expected-server', required=True)
    parser.add_argument('--confirm-offline-and-verified-backup', action='store_true')
    for name in ('attempts','answers','skipped','duplicates'):
        parser.add_argument('--expected-'+name, type=int)
    args = parser.parse_args()
    validate_target(args.target_database, os.environ.get('AG_DB_DATABASE'))
    conn = connect(args.expected_server)
    try:
        cur = conn.cursor()
        current = markers(cur)
        counts = quiz_plan(cur)
        if args.verify or COMPLETE in current:
            verify(conn, counts)
            print('NO_SCHEMA_OR_CAPACITY_WRITES', flush=True)
            return
        require(not current and not exists(cur,'ocon') and exists(cur,'wCon'), 'Not a fresh legacy restore; stop rather than replay an incomplete rebuild.')
        parents, packages = duplicate_groups(cur)
        print('CAPACITY_DUPLICATE_GROUPS', sorted(parents), sorted(packages), flush=True)
        approved_duplicates(parents, packages)
        require(not any(exists(cur,t) for t in TABLES), 'Unexpected purchase schema on restored source.')
        if args.dry_run:
            run_script(args.expected_server,'architecture_migration.py','--dry-run')
            repair_preview(conn)
            print('REBUILD_PLAN_COMPLETE; no writes. Later stages require the converted schema.', flush=True)
            return
        require(args.confirm_offline_and_verified_backup, 'Explicit offline/backup confirmation required.')
        supplied = (args.expected_attempts,args.expected_answers,args.expected_skipped,args.expected_duplicates)
        require(supplied == counts, 'Reviewed source counts required and must match.')
        require(not scalar(cur, 'SELECT COUNT_BIG(*) FROM dbo.capacity WHERE user_id IS NULL') and not scalar(cur, 'SELECT COUNT_BIG(*) FROM dbo.capacity_package WHERE user_id IS NULL OR package_name IS NULL OR allowed IS NULL OR used IS NULL OR allowed<0 OR used<0'), 'Unexpected capacity key/counter before migration.')
        before = balance_snapshot(cur)
        purchasers = {r[0] for r in cur.execute("SELECT user_id FROM dbo.users WHERE role IN ('ins','sch','ocon','wCon')").fetchall()}
        cur.close()
        conn.close()
        run_script(args.expected_server,'architecture_migration.py')
        run_script(args.expected_server,'live_migration.py')
        conn = connect(args.expected_server)
        require(set(GRANTS).issubset(markers(conn.cursor())), 'Both grant migrations must be present and applied.')
        repair(conn)
        expected = expected_balances(before,purchasers)
        observed = balance_snapshot(conn.cursor())
        require(all(observed.get(k)==v for k,v in expected.items()) and all(v==(0,0) for k,v in observed.items() if k not in expected), 'Capacity aggregate changed beyond the approved grants; stop.')
        purchase_schema(conn)
        conn.close()
        run_script(args.expected_server,'migrate_quiz_answers.py','--dry-run',*options(counts))
        run_script(args.expected_server,'migrate_quiz_answers.py','--apply',*options(counts))
        conn = connect(args.expected_server)
        verify(conn, counts)
        execute_batch(conn, f"INSERT INTO dbo.schema_migrations(name) VALUES (N'{COMPLETE}');")
        print('REBUILD_COMPLETE; run rollback-only purchase smoke separately.', flush=True)
    finally:
        try:
            conn.close()
        except Exception:
            pass


if __name__ == '__main__':
    main()
