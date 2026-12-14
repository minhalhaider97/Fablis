import json
from contextlib import suppress
from uuid import UUID

from uuid6 import uuid7

from app.core.settings import get_settings
from app.domain.jobs import JobState, ensure_transition
from app.platform.persistence.database import one, query
from app.platform.shared.errors import problem
from app.platform.shared.rate_limits import quota_exceeded


async def enqueue(db, workspace_id, job_id, task_name, payload=None):
    if task_name == "plan":
        # The request and its quota reservation commit together; pending outbox
        # requests count too, so concurrent callers cannot overbook the workspace.
        await query(db, "SELECT pg_advisory_xact_lock(hashtext(:wid))", wid=str(workspace_id))
        quota = await one(
            db,
            """SELECT count(*) AS used,
            GREATEST(1,ceil(extract(epoch FROM (
                min(created_at)+interval '1 hour'-clock_timestamp())))) AS retry_after
            FROM task_outbox WHERE workspace_id=:wid AND task_name='plan'
            AND created_at>clock_timestamp()-interval '1 hour'""",
            wid=workspace_id,
        )
        if quota["used"] >= get_settings().plan_creations_per_workspace_per_hour:
            quota_exceeded("Workspace planning quota reached", quota["retry_after"])
    await query(
        db,
        """INSERT INTO task_outbox(id,workspace_id,job_id,task_name,payload)
        VALUES (:id,:wid,:jid,:name,CAST(:payload AS jsonb))""",
        id=uuid7(),
        wid=workspace_id,
        jid=job_id,
        name=task_name,
        payload=json.dumps(payload or {}, default=str),
    )


async def change_state(db, job, target, actor="system", reason=None):
    try:
        ensure_transition(JobState(job["state"]), JobState(target))
    except ValueError:
        problem(409, "invalid_state_transition", f"Cannot move {job['state']} to {target}")
    event = await one(
        db,
        """INSERT INTO job_state_events
        (workspace_id,job_id,from_state,to_state,actor,reason)
        VALUES (:wid,:jid,:from_state,:target,:actor,:reason) RETURNING id""",
        wid=job["workspace_id"],
        jid=job["id"],
        from_state=job["state"],
        target=target,
        actor=actor,
        reason=reason,
    )
    await query(
        db,
        """UPDATE jobs SET state=CAST(:state AS job_state),state_changed_at=now()
        WHERE id=:id""",
        state=target,
        id=job["id"],
    )
    if target in {"planning", "plan_ready", "queued", "running", "preview_running"}:
        await query(db, "UPDATE jobs SET error=NULL WHERE id=:id", id=job["id"])
    actor_id = None
    if actor.startswith("user:"):
        with suppress(ValueError):
            actor_id = UUID(actor[5:])
    await query(
        db,
        """INSERT INTO audit_log(workspace_id,actor_user_id,actor_api_key_id,
        action,target_type,target_id,metadata) VALUES (:wid,:actor,
        nullif(current_setting('app.api_key_id',true),'')::uuid,
        'job.state_changed','job',:id,CAST(:metadata AS jsonb))""",
        wid=job["workspace_id"],
        actor=actor_id,
        id=job["id"],
        metadata=json.dumps(
            {
                "from_state": job["state"],
                "to_state": target,
                "reason_code": job["state"] + "_to_" + target,
                "state_event_id": event["id"],
                "actor_kind": "user" if actor_id else "system",
            }
        ),
    )
    await enqueue(
        db,
        job["workspace_id"],
        job["id"],
        "event",
        {
            "id": event["id"],
            "type": "job.state_changed",
            "data": {
                "job_id": str(job["id"]),
                "from": job["state"],
                "to": target,
                "reason": reason,
            },
        },
    )
    return {**job, "state": target}


async def locked_job(db, identifier):
    result = await one(
        db,
        "SELECT * FROM jobs WHERE id=:id AND deleted_at IS NULL FOR NO KEY UPDATE",
        id=UUID(str(identifier)),
    )
    if not result:
        problem(404, "not_found", "Job not found")
    return result
