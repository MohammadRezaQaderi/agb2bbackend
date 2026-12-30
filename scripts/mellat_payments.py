"""List Bank Mellat payments that did not finish, and complete those the bank has confirmed.

Listing is the default and changes nothing. ``--resume`` continues one order from the last step
recorded for it; it may ask the bank to confirm or settle, and adds the purchased capacity when that
succeeds. Only the bank's "0" counts.

When the bank's answer stays unclear, look the payment up in the merchant panel by its bank order id
and record what the panel shows. Without ``--apply`` nothing is changed.

  --settled   paid and settled: the capacity is added, without asking the bank again
  --verified  paid and verified, not settled: the bank is asked to settle, then the capacity is added
  --not-paid  absent, failed or reversed: the account can pay again. This does not close the old
              bank link: if it is paid later, that payment is completed as well
  --paid      paid, but the purchaser never returned: the bank is asked to verify and settle it

Each line ends with what to do next; PRICING_PAYMENT_PHASE3_MELLAT.md explains the review.

    python scripts/mellat_payments.py
    python scripts/mellat_payments.py --resume <order_id>
    python scripts/mellat_payments.py --settled <order_id> --bank-reference <n> --amount-rial <n>
        --operator <name> --note <what the panel shows> [--apply]
    python scripts/mellat_payments.py --not-paid <order_id> --operator <name> --note <text> [--apply]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import and_, select  # noqa: E402

import config  # noqa: E402
from helper.db.sqlalchemy import create_session, session_scope  # noqa: E402
from helper.db.sqlalchemy.models import ApiLog, PaymentAttempt, PaymentVerification, PurchaseOrder  # noqa: E402
from services.purchase_gateway import resume_payment  # noqa: E402
from services.purchase_orders import (  # noqa: E402
    PAYMENT_LOG_ENDPOINT,
    PaymentReview,
    payment_transaction_with_retry,
    record_payment_review,
)


NOT_PAID_WARNING = (
    "note: this releases the account only. Whether the old bank link can still be paid is not known; "
    "if it is, both payments are taken and each adds its own capacity"
)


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


def next_action(
    settled: bool,
    confirmed: bool,
    event: tuple[str, str | None] | None,
    uncertain: bool = False,
    open_minutes: float | None = None,
) -> str:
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
    if uncertain:
        return "OPERATOR REVIEW: the bank's result is unknown; --resume asks the bank again"
    if open_minutes is not None:
        if open_minutes < 30:
            return "WAIT: the purchaser may still be paying"
        if step == "callback_not_paid":
            return f"OPERATOR REVIEW: the purchaser returned unpaid with code {bank_code}, which proves nothing"
        return "OPERATOR REVIEW: the bank page was opened and no result arrived"
    if step in (None, "callback_not_paid", "operator_not_paid"):
        return "NONE: released by an operator; look again if the purchaser reports a charge"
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
            ),
        )
        .where(PurchaseOrder.state == "pending", PaymentAttempt.state.in_(("initialized", "verified")))
        .order_by(PurchaseOrder.id)
    )
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with session_scope() as session:
        rows = session.execute(query).all()
        # api_logs uses the server's local time, orders use UTC: leave a day of margin.
        events = last_events(session, rows[0][0].created_time - timedelta(days=1)) if rows else {}
        return [
            {
                "step": "settled, not allocated"
                if attempt.state == "verified"
                else "confirmed, settlement not recorded"
                if verification and verification.verified
                else "uncertain, the account can't pay again"
                if verification
                else "released by an operator, the old bank link may still be payable"
                if attempt.completed_at
                else "bank page open, the account can only continue this order",
                "order_id": order.order_id,
                "user_id": order.purchaser_user_id,
                "amount_toman": order.total_amount_toman,
                "bank_order_id": attempt.id,
                "started": attempt.created_time,
                "next": next_action(
                    attempt.state == "verified",
                    verification is not None and verification.verified,
                    events.get(attempt.id),
                    verification is not None,
                    None
                    if verification or attempt.completed_at
                    else (now - attempt.edited_time).total_seconds() / 60,
                ),
            }
            for order, attempt, verification in rows
        ]


def review_payment(order_id: str, review: PaymentReview, *, apply: bool) -> int:
    def work(session):
        record_payment_review(session, order_id, review)
        if not apply:
            session.rollback()

    try:
        payment_transaction_with_retry(create_session, work)
    except ValueError as exc:
        print(f"{order_id}: refused, nothing changed: {exc}")
        return 1
    if review.finding == "not_paid":
        print(NOT_PAID_WARNING)
    if not apply:
        print(f"{order_id}: can be recorded as {review.finding}; nothing changed, add --apply to record it")
        return 0
    print(f"{order_id}: recorded as {review.finding}")
    if review.finding == "not_paid":
        return 0
    status = resume_payment(order_id)
    print(f"{order_id}: {status}")
    return 0 if status == "paid" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False
    )
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--resume", metavar="ORDER_ID", help="continue this order from its last recorded step")
    for finding in ("paid", "settled", "verified", "not-paid"):
        action.add_argument(f"--{finding}", metavar="ORDER_ID", help=f"the merchant panel shows it {finding}")
    parser.add_argument("--bank-reference", help="SaleReferenceId shown by the panel")
    parser.add_argument("--amount-rial", type=int, help="amount shown by the panel, in rials")
    parser.add_argument("--bank-order-id", type=int, help="needed when the purchaser never returned, or with another reference")
    parser.add_argument("--operator", default="", help="who looked it up")
    parser.add_argument("--note", default="", help="what the panel shows")
    parser.add_argument("--apply", action="store_true", help="record the finding; without it nothing is changed")
    args = parser.parse_args(argv)
    order_id = args.resume
    print(f"database: {config.DB_DATABASE}")
    for finding in ("paid", "settled", "verified", "not_paid"):
        if getattr(args, finding):
            review = PaymentReview(
                finding, args.operator, args.note, args.bank_reference, args.amount_rial, args.bank_order_id
            )
            return review_payment(getattr(args, finding), review, apply=args.apply)
    if order_id:
        try:
            status = resume_payment(order_id)
        except ValueError:
            print(f"{order_id}: not resumable; nobody has returned from the bank with a payment for it; see --paid")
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
