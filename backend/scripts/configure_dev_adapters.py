"""Operator-only, idempotent adapter bootstrap; no implicit override of disabled rows."""

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.settings import get_settings
from app.platform.persistence.database import factory, one, query
from app.platform.planning.planning_intelligence import OPERATIONS


async def configure(ids, apply, enable_disabled):
    if get_settings().environment not in {"development", "test"}:
        raise ValueError("Development operator command only")
    if any(i not in OPERATIONS for i in ids):
        raise ValueError("Only implemented adapters may be configured")
    async with factory()() as db, db.begin():
        for identifier in ids:
            row = await one(
                db, "SELECT enabled FROM adapters WHERE id=:id FOR UPDATE", id=identifier
            )
            if not row:
                raise ValueError("Apply schema migrations before bootstrap")
            if row["enabled"]:
                print(identifier, "already enabled; unchanged")
            elif not enable_disabled:
                print(identifier, "disabled; preserved (explicit --enable-disabled required)")
            elif apply:
                await query(db, "UPDATE adapters SET enabled=true WHERE id=:id", id=identifier)
                print(
                    identifier,
                    "enabled by explicit operator instruction; workspace settings preserved",
                )
            else:
                print(identifier, "would enable; no changes without --apply")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("adapters", nargs="+", choices=sorted(OPERATIONS))
    p.add_argument("--apply", action="store_true")
    p.add_argument("--enable-disabled", action="store_true")
    a = p.parse_args()
    asyncio.run(configure(a.adapters, a.apply, a.enable_disabled))
