"""Run actual purchase domain services on an explicitly authorized COPY; always roll back.
Run from the repository root. Stop COPY writers first.
No external bank request, schema change, or permanent purchase is intended.
SQL Server IDENTITY gaps may remain after rollback.
"""
import argparse
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import text
from sqlalchemy.orm import Session

import config
from helper.db.sqlalchemy.engine import get_engine
from services import purchase_orders as po
from services.payment_foundation import VerifiedPayment

PRODUCTS = {"AG": 10, "PSY_EQ_IQ": 10}
ITEMS = [{"category": "AG" if p == "AG" else "PSY", "product_id": p, "quantity": q}
         for p, q in PRODUCTS.items()]
TABLES = ("purchase_order", "purchase_order_item", "payment_attempt", "payment_verification", "capacity_allocation", "capacity_logs")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def counts(conn):
    return {t: int(conn.execute(text(f"SELECT COUNT_BIG(*) FROM dbo.[{t}]")).scalar_one()) for t in TABLES}


def balances(conn, uid):
    rows = conn.execute(text("""
        SELECT package_name, allowed, used, total_allowed, capacity_id
        FROM dbo.capacity_package WHERE user_id = :uid
        AND package_name IN ('AG', 'PSY_EQ_IQ')
    """), {"uid": uid}).all()
    require(len(rows) == 2, "Expected two existing capacity rows")
    result = {r[0]: tuple(r[1:]) for r in rows}
    require(set(result) == set(PRODUCTS), "Unexpected package inventory")
    return result


def choose(conn, role):
    table = {"ins": "ins", "sch": "sch", "ocon": "ocon"}[role]
    return conn.execute(text(f"""
        SELECT TOP (1) u.user_id FROM dbo.users u
        WHERE u.role = :role
          AND (SELECT COUNT(*) FROM dbo.[{table}] p WHERE p.user_id = u.user_id) = 1
          AND (SELECT COUNT(*) FROM dbo.capacity c WHERE c.user_id = u.user_id) = 1
          AND (SELECT COUNT(*) FROM dbo.capacity_package cp
               JOIN dbo.capacity c ON c.capacity_id = cp.capacity_id AND c.user_id = u.user_id
               WHERE cp.user_id = u.user_id AND cp.package_name IN ('AG', 'PSY_EQ_IQ')
                 AND cp.allowed >= 0 AND cp.used >= 0 AND cp.total_allowed = cp.allowed + cp.used) = 2
        ORDER BY u.user_id
    """), {"role": role}).scalar_one_or_none()


def check_balance(before, after, granted):
    for p, qty in PRODUCTS.items():
        a, u, total, parent = before[p]
        inc = qty if granted else 0
        require(after[p] == (a + inc, u, total + inc, parent), f"Unexpected balance for {p}: {after[p]}")


def run(expected_server):
    require(not config.MELLAT_ENABLED, "Disable AG_MELLAT_ENABLED first")
    target = os.environ.get("AG_REBUILD_EXPECTED_DATABASE")
    require(target in {"AGB2B_REHEARSAL_COPY", "AGB2B_COPY"}, "Explicit copied database target required")
    require(target == os.environ.get("AG_DB_DATABASE") == config.DB_DATABASE, "Configured smoke target mismatch")
    engine = get_engine()
    initial = None
    snapshots = {}
    with engine.connect() as conn:
        from helper.db.rebuild_guards import verify_rebuild_connection

        verify_rebuild_connection(conn.connection.driver_connection)
        tx = conn.begin()
        session = None
        try:
            server, database = conn.execute(text(
                "SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')), DB_NAME()"
            )).one()
            require(database == target and database != "AGB2B", "Wrong or protected database; refused")
            require(server.casefold() == expected_server.casefold(), "Wrong SQL Server instance; refused")
            initial = counts(conn)
            print(f"TARGET={target}; real gateway disabled", flush=True)
            session = Session(bind=conn, autoflush=False, expire_on_commit=False, join_transaction_mode="rollback_only")
            for role in ("ins", "sch", "ocon"):
                uid = choose(conn, role)
                require(uid is not None, f"No suitable existing purchaser for {role}")
                before = balances(conn, uid)
                snapshots[uid] = before
                purchaser = {"user_id": int(uid), "role": role}
                key = "sql-smoke-" + uuid4().hex
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                print(f"START role={role}", flush=True)
                order = po.create_purchase_order(session, purchaser, ITEMS, key, now=now)
                require(order.state == "draft", "Unexpected draft state")
                same = po.create_purchase_order(session, purchaser, ITEMS, key, now=now)
                require(same.order_id == order.order_id, "Duplicate order created")
                attempt = po.create_payment_attempt(session, order.order_id, purchaser, key, now=now)
                ref = "mock-" + uuid4().hex
                po.record_payment_initialization(session, order.order_id, attempt.attempt_id, purchaser,
                    po.PaymentInitialization(provider="mock", provider_payment_id=ref, redirect_url="https://sandbox.example.test/pay/"+ref),
                    provider_redirect_hosts={"mock": {"sandbox.example.test"}}, now=now)
                check_balance(before, balances(conn, uid), False)
                ev = po.VerifiedPaymentEvidence(payment=VerifiedPayment(verified=True, amount_toman=order.total_amount_toman,
                    currency=order.currency, provider_reference=ref), provider="mock", order_id=order.order_id,
                    payment_attempt_id=attempt.attempt_id, verified_at=now)
                paid = po.finalize_verified_payment(session, ev)
                require(paid.state == "paid", "Order did not reach paid")
                check_balance(before, balances(conn, uid), True)
                paid_again = po.finalize_verified_payment(session, ev)
                require(paid_again.order_id == order.order_id, "Replay returned another order")
                check_balance(before, balances(conn, uid), True)
                for table, expected in (("purchase_order_item",2),("payment_attempt",1),("payment_verification",1),("capacity_allocation",2)):
                    actual = conn.execute(text(f"SELECT COUNT_BIG(*) FROM dbo.[{table}] WHERE order_id=:oid"), {"oid": order.order_id}).scalar_one()
                    require(actual == expected, f"Unexpected {table} count: {actual}")
                print(f"PASS role={role} order/retry/allocation/replay", flush=True)
        finally:
            if session is not None:
                session.close()
            if tx.is_active:
                tx.rollback()
            print("ROLLBACK_FINISHED", flush=True)
    with engine.connect() as conn:
        from helper.db.rebuild_guards import verify_rebuild_connection

        verify_rebuild_connection(conn.connection.driver_connection)
        server, database = conn.execute(text(
            "SELECT CONVERT(nvarchar(128),SERVERPROPERTY('ServerName')), DB_NAME()"
        )).one()
        require(database == target and database != "AGB2B", "Wrong or protected database on verification")
        require(server.casefold() == expected_server.casefold(), "Wrong server on verification")
        require(counts(conn) == initial, "Counts differ after rollback (or concurrent writer)")
        for uid, before in snapshots.items():
            require(balances(conn, uid) == before, "Balance differs after rollback")
    print("SQLSERVER_PURCHASE_SMOKE_PASS; rows and balances restored", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expected-server", required=True)
    run(parser.parse_args().expected_server)
