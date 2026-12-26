"""List Bank Mellat payments that did not finish, and complete those the bank has confirmed.

Listing is the default and changes nothing. ``--resume`` continues one order from the last step
recorded for it; it may ask the bank to settle, and adds the purchased capacity when that succeeds.
It cannot complete a payment the bank never confirmed to this application.

Each line ends with what to do next; PRICING_PAYMENT_PHASE3_MELLAT.md explains the review.

    python scripts/mellat_payments.py
    python scripts/mellat_payments.py --resume <order_id>
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import and_, select  # noqa: E402

import config  # noqa: E402
from helper.db.sqlalchemy import session_scope  # noqa: E402
from helper.db.sqlalchemy.models import ApiLog, PaymentAttempt, PaymentVerification, PurchaseOrder  # noqa: E402
from services.purchase_gateway import PAYMENT_LOG_ENDPOINT, resume_confirmed_payment  # noqa: E402
from services.purchase_orders import verified_payment_predicate  # noqa: E402


def last_events(session, since) -> dict[int, tuple[str, str | None]]:
    """The latest logged stop of each payment attempt: {bank order id: (step, bank code)}."""
    events = {}
    for step, data in session.execute(
        select(ApiLog.func_name, ApiLog.data)
        .where(ApiLog.end_point == PAYMENT_LOG_ENDPOINT, ApiLog.created_time >= since)
        .order_by(ApiLog.id)
    ):
        details = json.loads(data or "{}")
        event = (step, details.get("bank_code"))
        if step == "callback_not_paid":  # unauthenticated: must not hide an answer from the bank
            events.setdefault(details.get("bank_order_id"), event)
        else:
            events[details.get("bank_order_id")] = event
    return events


def next_action(settled: bool, confirmed: bool, event: tuple[str, str | None] | None) -> str:
    step, bank_code = event or (None, None)
    if step == "check_products":
        return "OWNER DECISION: the product was closed by a NAMA change"
    if settled:
        return "RESUME: the bank settled; only the capacity is missing"
    if confirmed:
        if step == "bank_settle" and bank_code:
            return f"OPERATOR REVIEW: the bank answered settlement with code {bank_code}"
        return "RESUME: the bank confirmed; settlement can be requested"
    if step == "bank_verify" and bank_code:
        return f"OPERATOR REVIEW: the bank answered verification with code {bank_code}"
    if step in (None, "callback_not_paid"):
        return "NONE: unpaid or abandoned, unless the purchaser reports a charge"
    return "OPERATOR REVIEW: the bank's result is unknown"


def unfinished_payments() -> list[dict]:
    """Every order still pending after its purchaser was sent to the bank, oldest first."""
    query = (
        select(PurchaseOrder, PaymentAttempt, PaymentVerification)
        .join(PaymentAttempt, PaymentAttempt.order_id == PurchaseOrder.order_id)
        .outerjoin(
            PaymentVerification,
            and_(
                PaymentVerification.payment_attempt_id == PaymentAttempt.id,
                PaymentVerification.outcome == "succeeded",
                verified_payment_predicate(),
            ),
        )
        .where(PurchaseOrder.state == "pending", PaymentAttempt.state.in_(("initialized", "verified")))
        .order_by(PurchaseOrder.id)
    )
    with session_scope() as session:
        rows = session.execute(query).all()
        # api_logs uses the server's local time, orders use UTC: leave a day of margin.
        events = last_events(session, rows[0][0].created_time - timedelta(days=1)) if rows else {}
        return [
            {
                "step": "settled, not allocated"
                if attempt.state == "verified"
                else "confirmed, settlement not recorded"
                if verification
                else "no confirmation from the bank",
                "order_id": order.order_id,
                "user_id": order.purchaser_user_id,
                "amount_toman": order.total_amount_toman,
                "bank_order_id": attempt.id,
                "started": attempt.created_time,
                "next": next_action(attempt.state == "verified", verification is not None, events.get(attempt.id)),
            }
            for order, attempt, verification in rows
        ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--resume", metavar="ORDER_ID", help="complete this order from its last recorded step")
    order_id = parser.parse_args(argv).resume
    print(f"database: {config.DB_DATABASE}")
    if order_id:
        try:
            status = resume_confirmed_payment(order_id)
        except ValueError:
            print(f"{order_id}: not resumable; no unfinished payment confirmed by the bank is recorded")
            return 1
        print(f"{order_id}: {status}")
        return 0 if status == "paid" else 1
    rows = unfinished_payments()
    for row in rows:
        print(" | ".join(f"{key}={value}" for key, value in row.items()))
    print(f"{len(rows)} unfinished payments")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
