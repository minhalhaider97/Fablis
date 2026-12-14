"""Regenerate a completed job's derived report; never changes labels or generation."""

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.platform.execution.orchestrator import report
from app.platform.integrations.events import locked_job
from app.platform.persistence.database import factory, set_tenant


async def regenerate(workspace, job, apply):
    async with factory()() as db, db.begin():
        await set_tenant(db, workspace)
        row = await locked_job(db, job)
        if row["state"] != "completed":
            raise ValueError("Only completed datasets can have their report regenerated")
        if apply:
            await report(db, row)
            print("Derived report regenerated; images, labels, approvals and credits unchanged")
        else:
            print("Completed job found; no changes without --apply")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workspace", type=UUID, required=True)
    p.add_argument("--job", type=UUID, required=True)
    p.add_argument("--apply", action="store_true")
    a = p.parse_args()
    asyncio.run(regenerate(a.workspace, a.job, a.apply))
