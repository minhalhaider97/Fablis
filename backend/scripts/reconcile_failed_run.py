"""Operator maintenance: release unused failed-run holds; never enqueue compute."""

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import UUID

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.platform.execution.orchestrator import settle_hold
from app.platform.integrations.events import locked_job
from app.platform.persistence.database import factory, query, set_tenant


async def reconcile(workspace, job, apply):
    async with factory()() as db, db.begin():
        await set_tenant(db, workspace)
        row = await locked_job(db, job)
        if row["state"] != "failed":
            raise ValueError("Only failed runs can be reconciled by this command")
        held = row["credits_held"]
        if apply:
            await settle_hold(db, row)
            await query(
                db,
                """UPDATE stage_runs SET status='failed',finished_at=now()
                WHERE job_id=:id AND status='running'""",
                id=job,
            )
        print(
            f"Spent retained: {row['credits_spent']}; "
            f"unused hold {'released' if apply else 'releasable'}: {held}"
        )
        print("Images, seeds, labels, evidence and decisions unchanged; no compute enqueued")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=UUID, required=True)
    parser.add_argument("--job", type=UUID, required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    asyncio.run(reconcile(args.workspace, args.job, args.apply))
