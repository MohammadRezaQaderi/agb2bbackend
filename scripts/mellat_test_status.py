"""Show whether the restricted Mellat test is ready. Reads only; never prints a phone number.

    python scripts/mellat_test_status.py

Exit code 0: open and every listed account can buy. 1: something is missing or closed.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import select, text  # noqa: E402

import config  # noqa: E402
from helper import mellat_test_mode  # noqa: E402
from helper.assessment_pricing import PURCHASER_ROLES  # noqa: E402
from helper.db.sqlalchemy import session_scope  # noqa: E402
from helper.db.sqlalchemy.models import User  # noqa: E402


def listed_accounts(session) -> list[str]:
    """Roles of the accounts the list matches."""
    allowed = mellat_test_mode.allowed_phones()
    if not allowed:
        return []
    # Compared like a purchase is, whatever format is stored.
    rows = session.execute(select(User.phone, User.role)).all()
    return sorted(role or "none" for phone, role in rows if mellat_test_mode.normalize_phone(phone) in allowed)


def main() -> int:
    found = mellat_test_mode.problems()
    print(f"settings: {'OK' if not found else 'CHECK ' + ', '.join(found)}")
    print(f"AG_MELLAT_ENABLED: {'on' if config.MELLAT_ENABLED else 'off'}")
    print(f"approved purchase: {mellat_test_mode.quantity() or '-'} NAMA for {mellat_test_mode.TOTAL_TOMAN} toman")
    with session_scope() as session:
        if session.get_bind().dialect.name == "mssql":
            connected = session.execute(text("SELECT DB_NAME()")).scalar_one()
            print(f"connected database: {connected}")
            if connected.casefold() != mellat_test_mode.TEST_DATABASE.casefold():
                found.append("database")
        roles = listed_accounts(session)
    listed = len(mellat_test_mode.allowed_phones())
    print(f"accounts: {listed} listed, {len(roles)} found ({', '.join(roles) or '-'})")
    ready = not found and len(roles) == listed and set(roles) <= PURCHASER_ROLES
    print(f"MELLAT_TEST {'READY' if ready else 'NOT READY'}")
    return 0 if ready else 1


if __name__ == "__main__":
    sys.exit(main())
