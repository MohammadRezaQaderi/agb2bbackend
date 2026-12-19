"""Grant newly registered PSY packages to existing ordinary NAMA assignments.

Run this explicitly after deploying a new PSY package (it never runs on start-up or per
request). Dry run is the default; every batch is its own short transaction, and a second
run changes nothing because existing entitlement rows are never touched.

    python scripts/nama_sync_packages.py            # report only
    python scripts/nama_sync_packages.py --apply    # write the missing entitlements
"""

from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from helper import nama  # noqa: E402
from helper.db.sqlalchemy import session_scope  # noqa: E402


def run(apply: bool, batch: int = 500) -> dict:
    after_id, checked, granted = 0, 0, 0
    while True:
        with session_scope() as session:
            result = nama.sync_future_packages(session, apply=apply, limit=batch, after_id=after_id)
        checked += result["checked"]
        granted += len(result["granted"])
        for item in result["granted"]:
            print(f"{'GRANT' if apply else 'WOULD GRANT'} assignment={item['assignment_id']} package={item['package']}")
        if result["next_after_id"] is None:
            break
        after_id = result["next_after_id"]
    print(f"checked {checked} ordinary assignments; {'granted' if apply else 'would grant'} {granted} entitlements")
    return {"checked": checked, "granted": granted}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write the entitlements (default: dry run)")
    parser.add_argument("--batch", type=int, default=500)
    args = parser.parse_args()
    run(args.apply, args.batch)
