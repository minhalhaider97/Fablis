"""Persistence helpers reuse the caller's tenant-scoped transaction."""

import json
from uuid import UUID

from uuid6 import uuid7

from app.platform.persistence.database import query

REFERENCE_SCHEMA = "reference-v2"


async def record_inference(db, workspace_id, job_id, records, plan_id=None, purpose="planning"):
    for record in records:
        if record.get("status") == "cache_hit":
            continue
        await query(
            db,
            """INSERT INTO inference_records
            (id,workspace_id,job_id,plan_id,purpose,evidence)
            VALUES (:id,:wid,:jid,:pid,:purpose,CAST(:evidence AS jsonb))
            ON CONFLICT(id) DO UPDATE SET plan_id=EXCLUDED.plan_id,
                evidence=inference_records.evidence||EXCLUDED.evidence""",
            id=UUID(record["id"]) if record.get("id") else uuid7(),
            wid=workspace_id,
            jid=job_id,
            pid=plan_id,
            purpose=purpose,
            evidence=json.dumps(record),
        )


async def record_graph(db, workspace_id, job_id, metadata, plan_id=None, status="ok"):
    if not metadata:
        return
    await query(
        db,
        """INSERT INTO planning_runs
        (id,workspace_id,job_id,plan_id,route,request_hash,trace,status)
        VALUES (:id,:wid,:jid,:pid,:route,:hash,CAST(:trace AS jsonb),:status)""",
        id=uuid7(),
        wid=workspace_id,
        jid=job_id,
        pid=plan_id,
        route=metadata.get("route", "legacy"),
        hash=metadata.get("request_hash", "unknown"),
        trace=json.dumps(metadata.get("trace", [])),
        status=status,
    )


def planning_progress(stage):
    """Best-effort transient stage status; never a substitute for persisted job state."""
    import logging

    import redis

    from app.core.settings import get_settings
    from app.platform.planning.inference_budget import inference_context

    context = inference_context.get()
    logging.getLogger(__name__).info("planning_stage=%s", stage)
    if context:
        try:
            client = redis.Redis.from_url(
                get_settings().redis_url, socket_timeout=1, socket_connect_timeout=1
            )
            client.setex("fablis:planning:" + context["job_id"], 600, stage)
            client.close()
        except redis.RedisError:
            pass
