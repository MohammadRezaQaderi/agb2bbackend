"""List Bank Mellat payments that did not finish, and complete those the bank has confirmed.

Listing is the default and changes nothing. ``--resume`` continues one order from the last step
recorded for it; it may ask the bank to settle, and adds the purchased capacity when that succeeds.
It cannot complete a payment the bank never confirmed to this application.

    python scripts/mellat_payments.py
    python scripts/mellat_payments.py --resume <order_id>
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import and_, select  # noqa: E402

import config  # noqa: E402
from helper.db.sqlalchemy import session_scope  # noqa: E402
from helper.db.sqlalchemy.models import PaymentAttempt, PaymentVerification, PurchaseOrder  # noqa: E402
from services.purchase_gateway import resume_confirmed_payment  # noqa: E402
from services.purchase_orders import verified_payment_predicate  # noqa: E402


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
                "sale_reference_id": verification.provider_reference if verification else None,
                "started": attempt.created_time,
            }
            for order, attempt, verification in session.execute(query).all()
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
