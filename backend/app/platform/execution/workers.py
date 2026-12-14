import asyncio
import hashlib
import json
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from threading import Event, Thread
from uuid import UUID

import redis
from billiard.exceptions import SoftTimeLimitExceeded
from celery import Celery
from uuid6 import uuid7

from app.core.settings import get_settings
from app.platform.generation.registry import generator_registry
from app.platform.integrations.events import change_state, locked_job
from app.platform.persistence import storage
from app.platform.persistence.database import all_rows, factory, one, query, set_tenant
from app.platform.planning.inference_budget import inference_context
from app.platform.planning.planner import PlannerError, propose
from app.platform.planning.planning_evidence import REFERENCE_SCHEMA, record_graph, record_inference
from app.platform.planning.planning_intelligence import capability_assessment, consistent_estimate
from app.platform.planning.reference_understanding import cache_schema
from app.platform.shared.contracts import Risk
from app.platform.verification.verification import verifier_status

settings = get_settings()
celery = Celery("fablis", broker=settings.redis_url, backend=settings.redis_url)
celery.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_transport_options={"visibility_timeout": 3600},
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    beat_schedule={
        "dispatch-outbox": {"task": "fablis.dispatch", "schedule": 2.0},
        "prune-expired-caches": {"task": "fablis.prune_caches", "schedule": 300.0},
    },
    task_routes={
        "fablis.plan": {"queue": "planner"},
        "fablis.run": {"queue": "generate_cpu"},
        "fablis.export": {"queue": "export"},
        "fablis.dispatch": {"queue": "maintenance"},
        "fablis.prune_caches": {"queue": "maintenance"},
        "fablis.webhook": {"queue": "maintenance"},
    },
)


async def publish_outbox():
    async with factory()() as db, db.begin():
        rows = await all_rows(db, "SELECT * FROM unpublished_tasks()")
        stream = redis.Redis.from_url(settings.redis_url, decode_responses=True)
        for row in rows:
            await set_tenant(db, row["workspace_id"])
            if row["task_name"] == "event":
                event = row["payload"]
                values = {"type": event["type"], "data": json.dumps(event["data"])}
                stream.xadd(f"job:{row['job_id']}", values, maxlen=10000)
                stream.xadd(f"workspace:{row['workspace_id']}", values, maxlen=10000)
                event_type = "job." + str(event["data"].get("to", ""))
                endpoints = await all_rows(
                    db,
                    """SELECT id FROM webhook_endpoints
                    WHERE enabled AND :event=ANY(events)""",
                    event=event_type,
                )
                for endpoint in endpoints:
                    delivery = await one(
                        db,
                        """INSERT INTO webhook_deliveries
                        (id,workspace_id,endpoint_id,event_id,event_type,payload)
                        VALUES (:id,:wid,:endpoint,:eventid,:type,CAST(:payload AS jsonb))
                        ON CONFLICT(endpoint_id,event_id) DO NOTHING RETURNING id""",
                        id=uuid7(),
                        wid=row["workspace_id"],
                        endpoint=endpoint["id"],
                        eventid=row["id"],
                        type=event_type,
                        payload=json.dumps(event["data"]),
                    )
                    if delivery:
                        from app.platform.integrations.events import enqueue

                        await enqueue(
                            db,
                            row["workspace_id"],
                            row["job_id"],
                            "webhook",
                            {"delivery_id": str(delivery["id"])},
                        )
            else:
                celery.send_task(
                    "fablis." + row["task_name"],
                    kwargs={
                        "workspace_id": str(row["workspace_id"]),
                        "job_id": str(row["job_id"]),
                        **row["payload"],
                    },
                    task_id=str(row["id"]),
                )
            await query(db, "UPDATE task_outbox SET published_at=now() WHERE id=:id", id=row["id"])


@celery.task(name="fablis.dispatch")
def dispatch():
    asyncio.run(publish_outbox())


async def prune_expired_caches():
    async with factory()() as db, db.begin():
        return (await one(db, "SELECT prune_expired_caches() AS pruned"))["pruned"]


@celery.task(name="fablis.prune_caches")
def prune_caches():
    return asyncio.run(prune_expired_caches())


async def create_plan(workspace_id, job_id, overrides=None, revision=None, template_plan_id=None):
    async with factory()() as db, db.begin():
        await set_tenant(db, workspace_id)
        job = await locked_job(db, job_id)
        if job["state"] != "planning":
            return
        previous = await one(db, "SELECT * FROM plans WHERE id=:id", id=job["current_plan_id"])
        registry = await generator_registry(db, UUID(workspace_id))
        assets = await all_rows(
            db,
            """SELECT a.id,a.storage_key,a.original_filename FROM assets a
            JOIN job_assets j ON j.asset_id=a.id WHERE j.job_id=:jid
            AND a.status='ready' AND a.deleted_at IS NULL""",
            jid=UUID(job_id),
        )
        refs = [
            {
                "id": a["id"],
                "filename": a["original_filename"],
                "bytes": storage.get(a["storage_key"]),
            }
            for a in assets
        ]
        reference_schema = (
            cache_schema(
                job["prompt"]
                + json.dumps(
                    {"overrides": overrides, "revision": revision}, sort_keys=True, default=str
                ),
                settings,
            )
            if settings.vlm_enabled
            else REFERENCE_SCHEMA
        )
        for reference in refs:
            reference["hash"] = hashlib.sha256(reference["bytes"]).hexdigest()
            cached = await one(
                db,
                """SELECT observation FROM reference_observation_cache
                WHERE image_hash=:hash AND model=:model AND schema_version=:schema
                AND expires_at>now()""",
                hash=reference["hash"],
                model=settings.vlm_model if settings.vlm_enabled else settings.planner_model,
                schema=reference_schema,
            )
            if cached and (not settings.vlm_enabled or settings.vlm_model_revision):
                observation = dict(cached["observation"])
                provenance = observation.pop("_vlm", None)
                if provenance:
                    reference["vlm_evidence"] = {**provenance, "cache_hit": True}
                reference["observation"] = observation
        previous_payload = dict(previous) if previous else None
        readiness = await verifier_status(db)
        if previous_payload is not None:
            previous_payload["stages"] = [
                dict(row)
                for row in await all_rows(
                    db,
                    "SELECT * FROM plan_stages WHERE plan_id=:id ORDER BY stage_index",
                    id=previous["id"],
                )
            ]
        try:
            context = inference_context.set(
                {
                    "workspace_id": workspace_id,
                    "job_id": job_id,
                    "request_key": hashlib.sha256(
                        json.dumps(
                            [
                                job["prompt"],
                                overrides,
                                revision,
                                str(job["current_plan_id"]),
                                [(str(r["id"]), r["hash"]) for r in refs],
                                settings.planner_model,
                            ],
                            sort_keys=True,
                            default=str,
                        ).encode()
                    ).hexdigest(),
                }
            )
            try:
                if template_plan_id and previous_payload is None:
                    from app.platform.planning.planning_graph import patch_existing_plan

                    template = await one(
                        db,
                        """SELECT p.* FROM plans p JOIN jobs j ON j.id=p.job_id
                        WHERE p.id=:id AND j.id=:parent AND j.project_id=:project""",
                        id=UUID(template_plan_id),
                        parent=job["parent_job_id"],
                        project=job["project_id"],
                    )
                    if not template or set(template["task_spec"].get("references", [])) != {
                        str(r["id"]) for r in refs
                    }:
                        raise PlannerError(
                            "template_invalid",
                            "Clone source assets or plan are no longer available",
                        )
                    template = dict(template)
                    template["stages"] = [
                        dict(row)
                        for row in await all_rows(
                            db,
                            "SELECT * FROM plan_stages WHERE plan_id=:id ORDER BY stage_index",
                            id=template["id"],
                        )
                    ]
                    if not overrides and any(
                        q["id"] == "reference-transfer" for q in template["questions"]
                    ):
                        from app.platform.planning.compact import resume_reference_transfer

                        proposal, _ = await asyncio.to_thread(
                            resume_reference_transfer, template, refs, registry, False
                        )
                    else:
                        proposal = await asyncio.to_thread(
                            patch_existing_plan, template, overrides or {}, registry
                        )
                    if proposal is None:
                        raise PlannerError(
                            "template_invalid", "This historical plan needs a new explicit request"
                        )
                    proposal.orchestration["template_plan_id"] = str(template["id"])
                    audit = []
                else:
                    if (
                        previous_payload
                        and revision
                        and revision.get("answers", {}).get("reference-transfer")
                        in {
                            "Approve approximate semantic reference transfer",
                            "Keep direct conditioning (blocked)",
                        }
                        and any(
                            q["id"] == "reference-transfer" for q in previous_payload["questions"]
                        )
                    ):
                        from app.platform.planning.compact import resume_reference_transfer

                        proposal, audit = await asyncio.to_thread(
                            resume_reference_transfer,
                            previous_payload,
                            refs,
                            registry,
                            revision["answers"]["reference-transfer"]
                            == "Approve approximate semantic reference transfer",
                        )
                    else:
                        proposal, audit = await asyncio.to_thread(
                            propose,
                            job["prompt"],
                            refs,
                            registry,
                            overrides,
                            previous_payload,
                            revision,
                            readiness,
                        )
            finally:
                inference_context.reset(context)
            if not proposal.policy_allowed:
                raise PlannerError(
                    "policy_violation", "Request did not pass the content policy screen"
                )
            for stage in proposal.stages:
                if not registry.get(stage.adapter_id, {}).get("enabled"):
                    proposal.risks.append(
                        Risk(
                            id="adapter-" + str(stage.index),
                            severity="high",
                            text=f"{stage.adapter_id} requires a configured generation worker.",
                            mitigation="Connect the required worker before approving this plan.",
                        )
                    )
            for risk in proposal.risks:
                if risk.severity == "high" and risk.requires_review:
                    for index in risk.mitigation_stage_indices or [len(proposal.stages) - 1]:
                        proposal.stages[index].checkpoint_after = True
            pid = uuid7()
            version = previous["version"] + 1 if previous else 1
            spec = proposal.task_spec.model_dump(mode="json")
            fit = capability_assessment(proposal, registry, readiness["ready"])
            # Runtime readiness is rechecked at approval, not answered through a paid replan.
            proposal.questions = [q for q in proposal.questions if q.kind != "runtime"]
            observed = await all_rows(
                db,
                """SELECT ps.adapter_id,
                extract(epoch FROM (t.completed_at-t.created_at)) AS seconds FROM gpu_tasks t
                JOIN stage_runs sr ON sr.id=t.stage_run_id
                JOIN plan_stages ps ON ps.id=sr.plan_stage_id
                WHERE t.status='completed' AND t.completed_at>t.created_at
                ORDER BY t.completed_at DESC LIMIT 100""",
            )
            timings = {}
            for item in observed:
                timings.setdefault(item["adapter_id"], []).append(float(item["seconds"]))
            estimates = consistent_estimate(
                proposal.stages,
                registry,
                proposal.refinement.model_dump(),
                timings,
                preview_count=settings.preview_count,
            )
            intelligence = {
                "intelligence_version": "2",
                "orchestration": proposal.orchestration,
                "reference_analysis": [
                    r.model_dump(mode="json") for r in proposal.reference_analysis
                ],
                "visual_requirements": [
                    r.model_dump(mode="json") for r in proposal.visual_requirements
                ],
                "strategy": proposal.strategy.model_dump(),
                "refinement": proposal.refinement.model_dump(),
                "verification": readiness,
                "plan_refinement_round": (
                    previous["understanding"].get("plan_refinement_round", 0) if previous else 0
                )
                + (1 if revision and revision.get("preview_feedback") else 0),
            }
            expires = datetime.now(UTC) + timedelta(hours=settings.plan_ttl_hours)
            diff = (
                None
                if previous is None
                else {
                    key: {"before": previous["task_spec"].get(key), "after": value}
                    for key, value in spec.items()
                    if previous["task_spec"].get(key) != value
                }
            )
            if previous_payload is not None:
                old_params = {row["stage_index"]: row["params"]
                              for row in previous_payload["stages"]}
                stage_diff = [
                    {"index": stage.index, "params": {
                        "before": old_params.get(stage.index), "after": stage.params}}
                    for stage in proposal.stages if old_params.get(stage.index) != stage.params
                ]
                if stage_diff:
                    diff["stages"] = stage_diff
            if previous:
                await query(
                    db, "UPDATE plans SET status='superseded' WHERE id=:id", id=previous["id"]
                )
            await query(
                db,
                """INSERT INTO plans(id,workspace_id,job_id,version,task_spec,
                understanding,feasibility,estimates,risks,questions,assumptions,expires_at,
                parent_plan_id,diff_from_prev) VALUES (:id,:wid,:jid,:version,CAST(:spec AS jsonb),
                CAST(:understanding AS jsonb),CAST(:fit AS jsonb),CAST(:estimates AS jsonb),
                CAST(:risks AS jsonb),CAST(:questions AS jsonb),CAST(:assumptions AS jsonb),
                :expires,:parent,CAST(:diff AS jsonb))""",
                id=pid,
                wid=UUID(workspace_id),
                jid=UUID(job_id),
                version=version,
                spec=json.dumps(spec),
                understanding=json.dumps(
                    {
                        "summary": proposal.summary,
                        "task_spec": spec,
                        "reference_visual_evidence": [
                            {"asset_id": str(r["id"]), **r["vlm_evidence"]}
                            for r in refs
                            if r.get("vlm_evidence")
                        ],
                        **intelligence,
                    }
                ),
                fit=json.dumps(fit),
                estimates=json.dumps(estimates),
                risks=json.dumps([r.model_dump() for r in proposal.risks]),
                questions=json.dumps([q.model_dump() for q in proposal.questions]),
                assumptions=json.dumps([a.model_dump() for a in proposal.assumptions]),
                expires=expires,
                parent=previous["id"] if previous else None,
                diff=json.dumps(diff) if diff is not None else None,
            )
            for stage in proposal.stages:
                active_ids = stage.params.get("generation_requirement_ids", [])
                stage_requirements = intelligence["visual_requirements"]
                if active_ids and stage.index != len(proposal.stages) - 1:
                    stage_requirements = [r for r in stage_requirements if r["id"] in active_ids]
                await query(
                    db,
                    """INSERT INTO plan_stages(id,workspace_id,plan_id,stage_index,
                    type,name,adapter_id,params,input_from,target_outputs,checkpoint_after,gates)
                    VALUES (:id,:wid,:pid,:index,CAST(:type AS stage_type),:name,:adapter,
                    CAST(:params AS jsonb),:input,:target,:checkpoint,CAST(:gates AS jsonb))""",
                    id=uuid7(),
                    wid=UUID(workspace_id),
                    pid=pid,
                    index=stage.index,
                    type=stage.type,
                    name=stage.name,
                    adapter=stage.adapter_id,
                    params=json.dumps(
                        {
                            **stage.params,
                            "visual_requirements": stage_requirements,
                            "reference_analysis": intelligence["reference_analysis"],
                            "refinement": intelligence["refinement"],
                            "classes": [c.name for c in proposal.task_spec.classes],
                            "views": proposal.task_spec.multi_view.views
                            if proposal.task_spec.multi_view.enabled
                            else [],
                            "variation_axes": {
                                name: values
                                for name, values in {
                                    "lighting": proposal.task_spec.variations.lighting,
                                    "severity": proposal.task_spec.variations.severity,
                                    **{
                                        v.name: v.values
                                        for v in proposal.task_spec.variations.custom
                                    },
                                }.items()
                                if values
                            },
                            "class_allocation": {
                                name: count
                                * (
                                    len(proposal.task_spec.multi_view.views)
                                    if proposal.task_spec.count_semantics == "items"
                                    and proposal.task_spec.multi_view.enabled
                                    else 1
                                )
                                for name, count in proposal.task_spec.class_allocation.items()
                            },
                        }
                    ),
                    input=str(stage.input_from),
                    target=stage.target_outputs,
                    checkpoint=stage.checkpoint_after,
                    gates=json.dumps(stage.gates),
                )
            await record_inference(
                db,
                UUID(workspace_id),
                UUID(job_id),
                proposal.orchestration.get("inference", []),
                pid,
            )
            await record_graph(db, UUID(workspace_id), UUID(job_id), proposal.orchestration, pid)
            for observation in proposal.reference_analysis:
                source = next(r for r in refs if r["id"] == observation.asset_id)
                await query(
                    db,
                    """INSERT INTO reference_observation_cache
                    (workspace_id,image_hash,model,schema_version,observation,expires_at)
                    VALUES (:wid,:hash,:model,:schema,CAST(:observation AS jsonb),
                        now()+interval '24 hours')
                    ON CONFLICT (workspace_id,image_hash,model,schema_version) DO UPDATE
                    SET observation=EXCLUDED.observation,expires_at=EXCLUDED.expires_at""",
                    wid=UUID(workspace_id),
                    hash=source["hash"],
                    model=settings.vlm_model if settings.vlm_enabled else settings.planner_model,
                    schema=reference_schema,
                    observation=json.dumps(
                        {
                            **observation.model_dump(mode="json", exclude={"asset_id"}),
                            **(
                                {"_vlm": source["vlm_evidence"]}
                                if source.get("vlm_evidence")
                                else {}
                            ),
                        }
                    ),
                )
            for call in audit:
                await query(
                    db,
                    """INSERT INTO planner_calls(id,workspace_id,job_id,plan_id,
                    purpose,provider,model,request_hash,prompt_tokens,completion_tokens,
                    latency_ms,status) VALUES (:id,:wid,:jid,:pid,:purpose,:provider,:model,
                    :request_hash,:prompt_tokens,:completion_tokens,:latency_ms,:status)""",
                    id=uuid7(),
                    wid=UUID(workspace_id),
                    jid=UUID(job_id),
                    pid=pid,
                    purpose="revise" if previous else "plan",
                    **call,
                )
            await query(
                db,
                """UPDATE jobs SET current_plan_id=:pid,plan_expires_at=:expires,
                target_count=:target,quality_level=CAST(:quality AS quality_level),error=NULL
                WHERE id=:jid""",
                pid=pid,
                expires=expires,
                target=spec["target_count"],
                quality=spec["quality_level"],
                jid=UUID(job_id),
            )
            # Retain class IDs referenced by older preview labels, but retire removed
            # classes and release positions before applying the new plan's ordering.
            await query(
                db, "UPDATE job_classes SET active=false WHERE job_id=:jid", jid=UUID(job_id)
            )
            for index, cls in enumerate(proposal.task_spec.classes):
                await query(
                    db,
                    """INSERT INTO job_classes(id,workspace_id,job_id,name,kind,
                        description,position,is_negative)
                        VALUES (:id,:wid,:jid,:name,:kind,:description,:index,:negative)
                        ON CONFLICT (job_id,name) DO UPDATE SET kind=EXCLUDED.kind,
                        description=EXCLUDED.description,position=EXCLUDED.position,active=true,
                        is_negative=EXCLUDED.is_negative""",
                    id=uuid7(),
                    wid=UUID(workspace_id),
                    jid=UUID(job_id),
                    name=cls.name,
                    kind=cls.kind,
                    description=cls.description,
                    index=index,
                    negative=cls.presence == "absent",
                )
            state = "needs_input" if any(q.blocking for q in proposal.questions) else "plan_ready"
            await change_state(db, job, state, reason="Validated planning complete")
            await query(
                db,
                """INSERT INTO notifications(id,workspace_id,user_id,type,job_id,payload)
                VALUES (:id,:wid,:user,:type,:jid,'{}'::jsonb)""",
                id=uuid7(),
                wid=UUID(workspace_id),
                user=job["created_by"],
                type=state,
                jid=UUID(job_id),
            )
        except PlannerError as error:
            await record_inference(
                db, UUID(workspace_id), UUID(job_id), getattr(error, "inference_records", [])
            )
            await query(
                db,
                "UPDATE jobs SET error=CAST(:error AS jsonb) WHERE id=:id",
                error=json.dumps({"code": error.code, "message": error.message}),
                id=UUID(job_id),
            )
            await change_state(
                db,
                job,
                "preview_ready"
                if revision and revision.get("preview_feedback") and previous
                else "failed",
                reason=error.code,
            )


async def fail_planning(workspace_id, job_id, code, message, restore_preview=False):
    async with factory()() as db, db.begin():
        await set_tenant(db, workspace_id)
        job = await locked_job(db, job_id)
        if job["state"] == "planning":
            await query(
                db,
                "UPDATE jobs SET error=CAST(:error AS jsonb) WHERE id=:id",
                error=json.dumps({"code": code, "message": message}),
                id=UUID(job_id),
            )
            await change_state(
                db,
                job,
                "preview_ready" if restore_preview and job["current_plan_id"] else "failed",
                reason=code,
            )


@celery.task(name="fablis.plan", bind=True, max_retries=0, soft_time_limit=540, time_limit=600)
def plan(self, workspace_id, job_id, overrides=None, revision=None, template_plan_id=None):
    try:
        asyncio.run(create_plan(workspace_id, job_id, overrides, revision, template_plan_id))
    except SoftTimeLimitExceeded:
        asyncio.run(
            fail_planning(
                workspace_id,
                job_id,
                "planning_deadline",
                "Planning exceeded its 9-minute deadline; previous artifacts are retained. "
                "Check local Ollama load and retry the request.",
                restore_preview=bool(revision and revision.get("preview_feedback")),
            )
        )
    except PlannerError as error:
        # The provider retries the current request in place. Restarting create_plan
        # here repeats already-successful calls and consumes the same quota again.
        asyncio.run(
            fail_planning(
                workspace_id,
                job_id,
                error.code,
                error.message,
                restore_preview=bool(revision and revision.get("preview_feedback")),
            )
        )
    except Exception:
        asyncio.run(
            fail_planning(
                workspace_id,
                job_id,
                "planner_error",
                "Planning failed. Clone the request to try again.",
                restore_preview=bool(revision and revision.get("preview_feedback")),
            )
        )
        raise


@celery.task(name="fablis.run", acks_late=True)
def run(workspace_id, job_id, preview=False):
    from app.platform.execution.orchestrator import execute

    with execution_heartbeat(job_id):
        asyncio.run(execute(workspace_id, job_id, preview))


@contextmanager
def execution_heartbeat(job_id):
    """Keep existing Redis evidence of liveness during slow, offloaded inference."""
    stopped = Event()

    def pulse():
        with redis.Redis.from_url(settings.redis_url, socket_timeout=1) as client:
            while not stopped.is_set():
                # Redis failure alone is not proof that execution died.
                with suppress(redis.RedisError):
                    client.set(
                        "fablis:execution:" + str(job_id),
                        str(datetime.now(UTC).timestamp()), ex=86400,
                    )
                stopped.wait(10)

    thread = Thread(target=pulse, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join(timeout=2)


@celery.task(name="fablis.export", acks_late=True)
def export(workspace_id, job_id, export_id):
    from app.platform.execution.orchestrator import build_export

    asyncio.run(build_export(workspace_id, job_id, export_id))


@celery.task(name="fablis.webhook", bind=True, max_retries=None)
def webhook(self, workspace_id, job_id, delivery_id):
    from app.platform.integrations.webhooks import deliver

    delay = asyncio.run(deliver(workspace_id, delivery_id))
    if delay:
        raise self.retry(countdown=delay)
