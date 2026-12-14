import base64
import json
from decimal import Decimal
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from uuid6 import uuid7

from app.platform.annotation.annotations import annotate, detector_agreement, validate_annotation
from app.platform.api import balance, reserve_compute_slot
from app.platform.datasets.dataset_artifacts import export_candidates
from app.platform.execution.orchestrator import finalize, report, settle_hold
from app.platform.identity.security import Db, User, resource, workspace
from app.platform.integrations.events import change_state, enqueue, locked_job
from app.platform.persistence import storage
from app.platform.persistence.database import all_rows, one, query
from app.platform.planning.inference_budget import verification_scope
from app.platform.review.acceptance import image_acceptance
from app.platform.shared.contracts import Contract, Split, TaskOverrides
from app.platform.shared.errors import problem
from app.platform.views import ExportView, ImageList, ImageView, ReportView

router = APIRouter()


async def refresh_review_counts(db, image):
    if image.get("stage_run_id"):
        await query(
            db,
            """UPDATE stage_runs SET accepted_count=c.accepted,
            review_count=c.review,rejected_count=c.rejected FROM (
            SELECT count(*) FILTER(WHERE status='accepted') AS accepted,
                count(*) FILTER(WHERE status='review') AS review,
                count(*) FILTER(WHERE status='rejected') AS rejected
            FROM images WHERE stage_run_id=:run) c WHERE id=:run""",
            run=image["stage_run_id"],
        )


@router.get("/jobs/{jid}/audit-sample")
async def audit_sample(
    jid: UUID,
    db: Db,
    user: User,
    limit: int = Query(default=30, ge=1, le=200),
    seed: int = 42,
    blinded: bool = True,
):
    await resource(db, user, "jobs", jid, "editor")
    images = await all_rows(
        db,
        """SELECT id,storage_key,sha256,status,params,is_preview,count(*) OVER() AS cohort_size
        FROM images WHERE job_id=:id AND origin='generated' AND storage_purged_at IS NULL
        ORDER BY md5(CAST(:seed AS text)||id::text),id LIMIT :limit""",
        id=jid,
        seed=str(seed),
        limit=limit,
    )
    return {
        "schema_version": "1.0",
        "job_id": jid,
        "seed": seed,
        "cohort_size": images[0]["cohort_size"] if images else 0,
        "sample_size": min(limit, len(images)),
        "blinded": blinded,
        "includes_rejected_candidates": True,
        "quality_validated": False,
        "items": [
            {
                "image_id": row["id"],
                "url": storage.url(row["storage_key"]),
                "artifact_sha256": bytes(row["sha256"]).hex(),
                **(
                    {"system_status": row["status"], "params": row["params"]} if not blinded else {}
                ),
            }
            for row in images[:limit]
        ],
        "notice": "Human judgments required; sampling does not certify quality.",
    }


@router.get("/jobs/{jid}/inference")
async def inference_evidence(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid)
    rows = await all_rows(
        db,
        """SELECT purpose,evidence,created_at FROM inference_records
        WHERE job_id=:id ORDER BY created_at,id""",
        id=jid,
    )
    traces = await all_rows(
        db,
        """SELECT route,request_hash,trace,status,created_at FROM planning_runs
        WHERE job_id=:id ORDER BY created_at,id""",
        id=jid,
    )
    known_costs = [
        Decimal(r["evidence"]["cost"]) for r in rows if r["evidence"].get("cost") is not None
    ]
    accepted = len({r["id"] for r in await export_candidates(db, jid)})
    return {
        "calls": len(rows),
        "records": [
            {
                **dict(row),
                "evidence": {
                    k: v
                    for k, v in row["evidence"].items()
                    if k not in {"response", "cache_response"}
                },
            }
            for row in rows
        ],
        "traces": traces,
        "known_tokens": sum(r["evidence"].get("actual_tokens", 0) for r in rows),
        "unknown_usage_calls": sum("actual_tokens" not in r["evidence"] for r in rows),
        "cost": str(sum(known_costs)) if len(known_costs) == len(rows) else None,
        "known_cost_usd": str(sum(known_costs)),
        "unknown_cost_calls": len(rows) - len(known_costs),
        "accepted_images": accepted,
        "cost_per_accepted_image_usd": str(sum(known_costs) / accepted)
        if accepted and len(known_costs) == len(rows)
        else None,
        "cost_basis": "operator_configured_rates"
        if rows and len(known_costs) == len(rows)
        else "incomplete_or_unknown",
    }


@router.get("/jobs/{jid}/stages")
async def stages(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid)
    return {
        "items": await all_rows(
            db, "SELECT * FROM stage_runs WHERE job_id=:id ORDER BY stage_index", id=jid
        )
    }


@router.get("/jobs/{jid}/metrics")
async def metrics(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid)
    return {
        "items": await all_rows(
            db, "SELECT * FROM job_metrics WHERE job_id=:id ORDER BY ts DESC LIMIT 200", id=jid
        )
    }


@router.post("/jobs/{jid}/cancel")
async def cancel(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid, "editor")
    job = await locked_job(db, jid)
    job = await change_state(db, job, "cancelled", "user:" + str(user["id"]), "Cancelled by user")
    await settle_hold(db, job)
    return job


@router.post("/jobs/{jid}/stop")
async def stop(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid, "editor")
    job = await locked_job(db, jid)
    if job["state"] not in {"awaiting_checkpoint", "paused_budget"}:
        problem(
            409, "invalid_state_transition", "Stop is available at a checkpoint or budget pause"
        )
    await finalize(db, job, allow_partial=True)
    return {"state": "completed"}


@router.post("/jobs/{jid}/retry", status_code=202)
async def retry(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid, "editor")
    job = await locked_job(db, jid)
    if job["state"] != "failed":
        problem(409, "invalid_state_transition", "Only failed jobs can be retried")
    failure = job.get("error") or {}
    provider = failure.get("provider_details", {})
    if (
        provider.get("permanent")
        or provider.get("requires_usage_review")
        or "Cloudflare generation failed (HTTP 400)" in failure.get("message", "")
    ):
        problem(
            409,
            "provider_request_requires_revision",
            "Correct the provider request and create a revised plan; permanent validation "
            "errors are not retried unchanged. Existing images remain reviewable.",
        )
    if job["current_plan_id"] is None:
        problem(409, "planner_retry_requires_clone", "Clone this request to retry planning")
    if job["approved_plan_id"] is None:
        problem(409, "approval_required", "Approve a current plan before running")
    if job["approved_plan_id"] != job["current_plan_id"]:
        problem(409, "stale_plan", "Approve the current plan before retrying")
    approval = await one(
        db,
        """SELECT kind FROM plan_approvals WHERE job_id=:job
        AND plan_id=:plan AND kind IN ('preview','plan') AND decision='approved'
        ORDER BY created_at DESC,id DESC LIMIT 1""",
        job=jid,
        plan=job["approved_plan_id"],
    )
    if not approval:
        problem(409, "approval_required", "A compute approval is required before retrying")
    preview = approval["kind"] == "preview"
    await reserve_compute_slot(db, job["workspace_id"], jid)
    # Reuse the original approval cap, reserving only unspent candidate capacity.
    await query(db, "SELECT pg_advisory_xact_lock(hashtext(:wid))", wid=str(job["workspace_id"]))
    await settle_hold(db, job)
    remaining = await one(
        db,
        """SELECT COALESCE(sum(GREATEST(0,candidates_cap-generated_count)),0) AS n
        FROM stage_runs WHERE job_id=:id AND run_kind=CAST(:kind AS run_kind)
        AND plan_stage_id IN (SELECT id FROM plan_stages WHERE plan_id=:plan)""",
        id=jid,
        kind="preview" if preview else "full",
        plan=job["approved_plan_id"],
    )
    hold = min(job["budget_cap_credits"] - job["credits_spent"], Decimal(remaining["n"]))
    if hold < 1:
        problem(409, "retry_budget_exhausted", "No approved unspent candidate budget remains")
    available = (await balance(db))["available"]
    if available < hold:
        problem(402, "insufficient_credits", "Insufficient credits to reserve remaining candidates")
    await query(
        db,
        """INSERT INTO credit_ledger(workspace_id,entry_type,amount,balance_after,
        job_id,description)
        VALUES (:wid,'hold',:amount,:balance,:jid,'Retry remaining approved candidates')""",
        wid=job["workspace_id"],
        amount=-hold,
        balance=available - hold,
        jid=jid,
    )
    await query(db, "UPDATE jobs SET credits_held=:hold WHERE id=:id", hold=hold, id=jid)
    job = await change_state(
        db,
        job,
        "preview_running" if preview else "queued",
        "user:" + str(user["id"]),
        "Retry approved preview" if preview else "Retry approved run",
    )
    await query(db, "UPDATE jobs SET error=NULL WHERE id=:id", id=jid)
    await enqueue(db, job["workspace_id"], jid, "run", {"preview": preview})
    return job


@router.post("/jobs/{jid}/clone", status_code=201)
async def clone(jid: UUID, db: Db, user: User):
    source = await resource(db, user, "jobs", jid, "editor")
    template = await one(
        db,
        "SELECT task_spec FROM plans WHERE id=:id AND job_id=:job",
        id=source["current_plan_id"],
        job=jid,
    )
    overrides = (
        {
            key: value
            for key, value in template["task_spec"].items()
            if key in TaskOverrides.model_fields and value is not None
        }
        if template
        else source.get("request_overrides", {})
    )
    identifier = uuid7()
    job = await one(
        db,
        """INSERT INTO jobs(id,workspace_id,project_id,created_by,title,prompt,parent_job_id,
        request_overrides) VALUES (:id,:wid,:pid,:user,:title,:prompt,:parent,
        CAST(:overrides AS jsonb)) RETURNING *""",
        id=identifier,
        wid=source["workspace_id"],
        pid=source["project_id"],
        user=user["id"],
        title=source["title"],
        prompt=source["prompt"],
        parent=jid,
        overrides=json.dumps(overrides),
    )
    await query(
        db,
        """INSERT INTO job_assets(workspace_id,job_id,asset_id,role)
        SELECT workspace_id,:new,asset_id,role FROM job_assets WHERE job_id=:old""",
        new=identifier,
        old=jid,
    )
    job = await change_state(db, job, "planning", "user:" + str(user["id"]), "Cloned request")
    await enqueue(
        db,
        job["workspace_id"],
        identifier,
        "plan",
        {
            "overrides": {} if template else overrides,
            "template_plan_id": str(source["current_plan_id"]) if template else None,
        },
    )
    return job


@router.post("/images/{iid}/regenerate", status_code=201)
async def regenerate(iid: UUID, db: Db, user: User):
    """Plan an independent replacement; retain the image and require new approval."""
    image = await resource(db, user, "images", iid, "editor")
    source = await locked_job(db, image["job_id"])
    if source["state"] not in {
        "completed",
        "awaiting_checkpoint",
        "preview_ready",
        "paused_budget",
        "failed",
    }:
        problem(
            409, "review_required", "Regenerate persisted candidates at a reviewable checkpoint"
        )
    if image["origin"] != "generated":
        problem(422, "generated_image_required", "Select a generated candidate")
    plan = await one(db, "SELECT * FROM plans WHERE id=:id", id=source["current_plan_id"])
    if not plan:
        problem(409, "plan_required", "Create a new plan for this historical candidate")
    child = await clone(source["id"], db, user)
    classes = [c["name"] for c in plan["task_spec"]["classes"]]
    target = image["params"].get("target_class") or classes[0]
    if target not in classes:
        target = classes[0]
    patch = {"target_count": 1, "class_allocation": {c: int(c == target) for c in classes}}
    last = await one(
        db, "SELECT max(stage_index) AS n FROM plan_stages WHERE plan_id=:id", id=plan["id"]
    )
    patch["stages"] = [{"index": last["n"], "params": {"replacement_context": str(child["id"])}}]
    await query(
        db,
        "UPDATE task_outbox SET payload=payload||CAST(:patch AS jsonb) "
        "WHERE job_id=:id AND task_name='plan' AND published_at IS NULL",
        id=child["id"],
        patch=json.dumps({"overrides": patch}),
    )
    return child


@router.post("/jobs/{jid}/checkpoints/{stage}/approve", status_code=202)
async def checkpoint(jid: UUID, stage: int, db: Db, user: User):
    await resource(db, user, "jobs", jid, "editor")
    job = await locked_job(db, jid)
    if job["state"] != "awaiting_checkpoint" or job["stage_cursor"] != stage + 1:
        problem(409, "invalid_state_transition", "This checkpoint is not current")
    current = await one(
        db,
        """SELECT ps.gates,
        count(i.id) AS generated,count(i.id) FILTER(WHERE i.status='accepted') AS accepted
        FROM plan_stages ps LEFT JOIN stage_runs sr ON sr.plan_stage_id=ps.id AND sr.run_kind='full'
        LEFT JOIN images i ON i.stage_run_id=sr.id AND i.origin='generated'
        WHERE ps.plan_id=:plan AND ps.stage_index=:stage GROUP BY ps.id,ps.gates""",
        plan=job["approved_plan_id"],
        stage=stage,
    )
    if (
        not current
        or not current["generated"]
        or current["accepted"] / current["generated"]
        < current["gates"].get("min_accept_rate", 0.35)
    ):
        problem(
            409,
            "checkpoint_acceptance_gate",
            "Review and accept enough current-stage images, or stop with a partial dataset",
        )
    await query(
        db,
        """INSERT INTO plan_approvals(id,workspace_id,job_id,plan_id,kind,
        stage_index,decision,decided_by)
        VALUES (:id,:wid,:jid,:pid,'checkpoint',:stage,'approved',:user)""",
        id=uuid7(),
        wid=job["workspace_id"],
        jid=jid,
        pid=job["approved_plan_id"],
        stage=stage,
        user=user["id"],
    )
    job = await change_state(db, job, "running", "user:" + str(user["id"]), "Checkpoint approved")
    await enqueue(db, job["workspace_id"], jid, "run", {"preview": False})
    return job


class Budget(BaseModel):
    budget_cap_credits: Decimal = Field(gt=0)


@router.patch("/jobs/{jid}/budget")
async def budget(jid: UUID, body: Budget, db: Db, user: User):
    await resource(db, user, "jobs", jid, "editor")
    job = await locked_job(db, jid)
    if job["state"] not in {
        "queued",
        "running",
        "preview_running",
        "paused_budget",
        "awaiting_checkpoint",
    }:
        problem(
            409, "invalid_state_transition", "Change compute reservations only for an active run"
        )
    plan = await one(db, "SELECT task_spec FROM plans WHERE id=:id", id=job["approved_plan_id"])
    hard_cap = plan["task_spec"].get("constraints", {}).get("max_budget_credits") if plan else None
    if hard_cap is not None and body.budget_cap_credits > Decimal(str(hard_cap)):
        problem(
            409,
            "plan_budget_limit",
            "Revise the plan before exceeding its requested maximum budget",
        )
    if body.budget_cap_credits < job["credits_spent"]:
        problem(422, "validation_failed", "Cap cannot be less than spent credits")
    config = await one(db, "SELECT settings FROM workspaces WHERE id=:id", id=job["workspace_id"])
    member = await workspace(db, user, job["workspace_id"], "editor")
    threshold = config["settings"].get("approval_requires_admin_above")
    if (
        threshold is not None
        and body.budget_cap_credits > Decimal(str(threshold))
        and member["role"] not in {"owner", "admin"}
    ):
        problem(403, "forbidden", "This budget requires an administrator")
    extra = body.budget_cap_credits - job["credits_spent"] - job["credits_held"]
    await query(db, "SELECT pg_advisory_xact_lock(hashtext(:wid))", wid=str(job["workspace_id"]))
    available = (await balance(db))["available"]
    if extra > available:
        problem(402, "insufficient_credits", "Insufficient credits to raise the cap")
    if extra:
        await query(
            db,
            """INSERT INTO credit_ledger(workspace_id,entry_type,amount,balance_after,job_id)
            VALUES (:wid,CAST(:kind AS ledger_entry_type),:amount,:balance,:jid)""",
            wid=job["workspace_id"],
            kind="hold" if extra > 0 else "release",
            amount=-extra,
            balance=available - extra,
            jid=jid,
        )
    await query(
        db,
        "UPDATE jobs SET budget_cap_credits=:cap,credits_held=credits_held+:extra WHERE id=:id",
        cap=body.budget_cap_credits,
        extra=extra,
        id=jid,
    )
    if job["state"] == "paused_budget" and extra > 0:
        await reserve_compute_slot(db, job["workspace_id"], jid)
        preview = job.get("resume_preview", False)
        job = await change_state(
            db,
            job,
            "preview_running" if preview else "running",
            "user:" + str(user["id"]),
            "Budget raised",
        )
        await enqueue(db, job["workspace_id"], jid, "run", {"preview": preview})
    return job


def decorate_image(row):
    return {
        **{k: v for k, v in row.items() if k not in {"sha256", "phash"}},
        "url": storage.url(row["storage_key"]),
        "thumb_url": storage.url(row["thumb_key"]) if row["thumb_key"] else None,
    }


@router.get("/jobs/{jid}/images", response_model=ImageList)
async def images(
    jid: UUID,
    db: Db,
    user: User,
    status: str | None = None,
    preview: bool = False,
    origin: Literal["generated", "reference"] = "generated",
    stage: int | None = None,
    limit: int = Query(50, ge=1, le=200),
    cursor: UUID | None = None,
    score_min: float | None = None,
    score_max: float | None = None,
):
    job = await resource(db, user, "jobs", jid)
    rows = await all_rows(
        db,
        """SELECT i.* FROM images i LEFT JOIN stage_runs sr ON sr.id=i.stage_run_id
        WHERE i.job_id=:id AND origin=CAST(:origin AS image_origin) AND is_preview=:preview
        AND (NOT :preview OR :origin='reference' OR sr.plan_stage_id IN
          (SELECT id FROM plan_stages WHERE plan_id=:plan))
        AND (CAST(:status AS text) IS NULL OR i.status::text=:status)
        AND (CAST(:stage AS int) IS NULL OR sr.stage_index=:stage)
        AND (CAST(:min AS real) IS NULL OR quality_score>=:min)
        AND (CAST(:max AS real) IS NULL OR quality_score<=:max)
        AND (CAST(:cursor AS uuid) IS NULL OR i.id<:cursor) ORDER BY i.id DESC LIMIT :limit""",
        id=jid,
        preview=preview,
        origin=origin,
        plan=job["current_plan_id"],
        status=status,
        stage=stage,
        min=score_min,
        max=score_max,
        cursor=cursor,
        limit=limit + 1,
    )
    return {
        "items": [decorate_image(r) for r in rows[:limit]],
        "next_cursor": str(rows[limit - 1]["id"]) if len(rows) > limit else None,
    }


@router.get("/jobs/{jid}/images/facets")
async def facets(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid)
    return {
        "status": await all_rows(
            db,
            """SELECT status,count(*) AS count FROM images
        WHERE job_id=:id AND origin='generated' AND NOT is_preview GROUP BY status""",
            id=jid,
        ),
        "classes": await all_rows(
            db,
            """SELECT c.name,count(l.id) AS count FROM job_classes c
        LEFT JOIN labels l ON l.class_id=c.id AND l.is_current
        WHERE c.job_id=:id AND c.active GROUP BY c.name""",
            id=jid,
        ),
    }


@router.get("/images/{iid}", response_model=ImageView)
async def image_detail(iid: UUID, db: Db, user: User):
    row = await resource(db, user, "images", iid)
    parent = await one(
        db,
        "SELECT storage_key FROM images WHERE id=:id AND job_id=:job",
        id=row["parent_image_id"],
        job=row["job_id"],
    )

    def input_url(name):
        key = row["params"].get(name)
        return (
            storage.url(key)
            if isinstance(key, str) and key.startswith(str(row["workspace_id"]) + "/")
            else None
        )

    labels = await all_rows(
        db,
        """SELECT l.*,c.name AS class_name FROM labels l
        JOIN job_classes c ON c.id=l.class_id WHERE l.image_id=:id ORDER BY l.version DESC""",
        id=iid,
    )
    labels = [
        {**dict(label), "mask_url": storage.url(label["mask_key"]) if label["mask_key"] else None}
        for label in labels
    ]
    return {
        **decorate_image(row),
        "parent_url": storage.url(parent["storage_key"]) if parent else None,
        "conditioned_source_url": input_url("image_key"),
        "edit_mask_url": input_url("mask_key"),
        "labels": labels,
        "checks": await all_rows(
            db,
            """SELECT DISTINCT ON(check_id) * FROM verification_results
            WHERE image_id=:id ORDER BY check_id,created_at DESC,id DESC""",
            id=iid,
        ),
        "decisions": await all_rows(
            db, "SELECT * FROM image_decisions WHERE image_id=:id ORDER BY id DESC", id=iid
        ),
    }


class Decision(BaseModel):
    decision: Literal["accepted", "rejected", "review"]
    reviewed_requirements: list[str] | None = None
    content_safe: bool | None = Field(default=None, strict=True)
    review_note: str | None = Field(default=None, max_length=1000)


class HumanLabel(Contract):
    class_id: UUID
    type: Literal["classification", "bbox", "mask"]
    box: list[float] | None = Field(default=None, min_length=4, max_length=4)
    mask_png: str | None = Field(default=None, max_length=4_000_000)
    existing_label_id: UUID | None = None


class HumanLabels(Contract):
    labels: list[HumanLabel] = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=5, max_length=1000)


@router.get("/jobs/{jid}/classes")
async def job_classes(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid)
    return {
        "items": await all_rows(
            db,
            "SELECT id,name,kind,is_negative FROM job_classes "
            "WHERE job_id=:id AND active ORDER BY position",
            id=jid,
        )
    }


@router.put("/images/{iid}/labels")
async def edit_labels(iid: UUID, body: HumanLabels, db: Db, user: User):
    image = await resource(db, user, "images", iid, "editor")
    job = await locked_job(db, image["job_id"])
    if job["state"] not in {
        "completed",
        "preview_ready",
        "awaiting_checkpoint",
        "paused_budget",
        "failed",
    }:
        problem(409, "invalid_state_transition", "Edit labels during review or after completion")
    if sum(len(label.mask_png or "") for label in body.labels) > 32_000_000:
        problem(422, "label_payload_too_large", "Upload fewer masks per request")
    categories = await all_rows(
        db, "SELECT id,name,is_negative FROM job_classes WHERE job_id=:id AND active", id=job["id"]
    )
    names = {c["id"]: c["name"] for c in categories}
    negative_classes = {c["id"] for c in categories if c["is_negative"]}
    previous = await all_rows(db, "SELECT * FROM labels WHERE image_id=:id", id=iid)
    version = max((r["version"] for r in previous), default=0) + 1
    old_classes = {r["class_id"] for r in previous if r["is_current"]}
    plan = await one(
        db,
        "SELECT task_spec FROM plans WHERE id=:id",
        id=job["approved_plan_id"] or job["current_plan_id"],
    )
    expected = plan["task_spec"]["label_type"] if plan else "classification"
    prepared = []
    try:
        for label in body.labels:
            negative = label.class_id in negative_classes and label.type == "classification"
            if label.class_id not in names or (label.type != expected and not negative):
                raise ValueError("Use active job classes and the requested label type")
            if expected == "classification" or negative:
                if len(body.labels) != 1:
                    raise ValueError("This workflow supports single-label classification")
                prepared.append((label, None))
                continue
            data = {"class_name": names[label.class_id], "confidence": 1.0, "box": label.box or []}
            if expected == "mask":
                encoded = label.mask_png
                if not encoded and label.existing_label_id:
                    old = next(
                        (
                            r
                            for r in previous
                            if r["id"] == label.existing_label_id and r["mask_key"]
                        ),
                        None,
                    )
                    if old:
                        encoded = base64.b64encode(storage.get(old["mask_key"])).decode()
                if not encoded:
                    raise ValueError("Mask labels require an actual binary mask")
                data["mask_png"] = encoded
            checked = validate_annotation(
                data, list(names.values()), (image["width"], image["height"]), expected
            )
            prepared.append((label, checked))
    except (ValueError, OSError) as error:
        problem(422, "invalid_annotation", str(error))
    await query(db, "UPDATE labels SET is_current=false WHERE image_id=:id", id=iid)
    for label, checked in prepared:
        mask_key, area = None, None
        box = checked["box"] if checked else [None] * 4
        if checked and checked.get("mask_bytes"):
            mask_key = f"{job['workspace_id']}/jobs/{job['id']}/labels/{iid}/{uuid7()}.png"
            storage.put(mask_key, checked["mask_bytes"])
            area = checked["mask_area_ratio"]
        await query(
            db,
            """INSERT INTO labels(id,workspace_id,job_id,image_id,class_id,type,
            bbox_x,bbox_y,bbox_w,bbox_h,mask_key,mask_area_ratio,source,version,created_by)
            VALUES (:id,:wid,:jid,:iid,:class,CAST(:type AS label_type),:x,:y,:w,:h,:mask,:area,
                'human',:version,:user)""",
            id=uuid7(),
            wid=job["workspace_id"],
            jid=job["id"],
            iid=iid,
            **{"class": label.class_id, "type": label.type},
            x=box[0],
            y=box[1],
            w=box[2],
            h=box[3],
            mask=mask_key,
            area=area,
            version=version,
            user=user["id"],
        )
    for check, outcome, evidence in (
        [
            (
                "V12",
                "pass",
                {"source": "human", "reviewer": str(user["id"]), "label_version": version},
            ),
            (
                "V06",
                "pass",
                {
                    "source": "human",
                    "reason": body.reason,
                    "notice": "Human annotation, not model inference",
                },
            ),
        ]
        + (
            [
                (
                    check,
                    "warn",
                    {
                        "reason": "Human labels changed; spatial evidence requires re-evaluation",
                        "label_version": version,
                    },
                )
                for check in ("V07", "V08", "V10")
            ]
            if expected != "classification"
            else []
        )
        + (
            [("S01", "warn", {"reason": "Class changed; re-evaluate semantic evidence"})]
            if old_classes != {label.class_id for label in body.labels}
            else []
        )
    ):
        await query(
            db,
            """INSERT INTO verification_results(workspace_id,job_id,image_id,
            check_id,check_version,outcome,details) VALUES (:wid,:jid,:iid,:check,3,
            CAST(:outcome AS check_outcome),CAST(:details AS jsonb))""",
            wid=job["workspace_id"],
            jid=job["id"],
            iid=iid,
            check=check,
            outcome=outcome,
            details=json.dumps(evidence),
        )
    await query(
        db,
        "UPDATE images SET status='review',decision_reason=:reason WHERE id=:id",
        reason=body.reason,
        id=iid,
    )
    await refresh_review_counts(db, image)
    return {"image_id": iid, "label_version": version, "status": "review"}


@router.post("/images/{iid}/evaluate")
async def evaluate_image(iid: UUID, db: Db, user: User):
    from app.platform.execution.orchestrator import evaluate_output

    image = await resource(db, user, "images", iid, "editor")
    job = await resource(db, user, "jobs", image["job_id"], "editor")
    job = await locked_job(db, job["id"])
    if job["state"] not in {
        "completed",
        "awaiting_checkpoint",
        "preview_ready",
        "paused_budget",
        "failed",
    }:
        problem(409, "job_active", "Wait for the run or preview to finish before re-evaluation")
    plan = await one(
        db,
        """SELECT p.* FROM plans p JOIN plan_stages ps ON ps.plan_id=p.id
        JOIN stage_runs s ON s.plan_stage_id=ps.id WHERE s.id=:id""",
        id=image["stage_run_id"],
    )
    if not plan:
        problem(422, "missing_plan", "Generated image has no plan evidence")
    classes = [c["name"] for c in plan["task_spec"]["classes"]]
    requirements = image["params"].get("visual_requirements") or plan["understanding"].get(
        "visual_requirements", []
    )
    if not requirements:
        assigned = await one(
            db,
            """SELECT c.name FROM job_classes c JOIN labels l ON l.class_id=c.id
            WHERE l.image_id=:id AND l.is_current ORDER BY l.version DESC LIMIT 1""",
            id=iid,
        )
        target = assigned["name"] if assigned else classes[0] if len(classes) == 1 else None
        requirements = (
            []
            if target is None
            else [
                {
                    "id": "legacy-class-presence",
                    "hard": True,
                    "description": "The assigned class must actually be visible",
                    "positive_prompt": "A photograph showing " + target.replace("_", " "),
                    "negative_prompt": "A photograph without " + target.replace("_", " "),
                }
            ]
        )
    current_class = await one(
        db,
        """SELECT c.name FROM labels l JOIN job_classes c ON c.id=l.class_id
        WHERE l.image_id=:id AND l.is_current
        GROUP BY c.name HAVING (SELECT count(DISTINCT class_id) FROM labels
            WHERE image_id=:id AND is_current)=1 LIMIT 1""",
        id=iid,
    )
    target = current_class["name"] if current_class else image["params"].get("target_class")
    if target:
        requirements = [
            r for r in requirements if not r.get("class_names") or target in r["class_names"]
        ]
    refs = await all_rows(
        db,
        "SELECT storage_key FROM images WHERE job_id=:jid "
        "AND origin='reference' ORDER BY id LIMIT 16",
        jid=job["id"],
    )
    raw = storage.get(image["storage_key"])
    with verification_scope(job, plan):
        label, domain, outcome, details = await evaluate_output(
            raw,
            [storage.get(r["storage_key"]) for r in refs],
            [target] if target else classes,
            requirements,
            reference_context={
                "purpose": image["params"].get("reference_purpose"),
                "change_extent": image["params"].get("change_extent"),
                "reference_transfer": image["params"].get("reference_transfer", "direct"),
                "approximate_reference_transfer": image["params"].get(
                    "approximate_reference_transfer", False
                ),
                "reference_region": image["params"].get("reference_region"),
            },
        )
    spatial = []
    if plan["task_spec"]["label_type"] != "classification":
        from app.platform.verification.verification import spatial_checks

        categories = await all_rows(
            db, "SELECT * FROM job_classes WHERE job_id=:job AND active", job=job["id"]
        )
        current = await all_rows(
            db,
            """SELECT c.name,l.bbox_x,l.bbox_y,l.bbox_w,l.bbox_h
            FROM labels l JOIN job_classes c ON c.id=l.class_id WHERE l.image_id=:id
            AND l.is_current AND l.type IN ('bbox','mask')""",
            id=iid,
        )
        current_annotations = [
            {
                "class_name": entry["name"],
                "box": [entry[k] for k in ("bbox_x", "bbox_y", "bbox_w", "bbox_h")],
            }
            for entry in current
        ]
        spatial = await spatial_checks(
            db,
            job["id"],
            raw,
            categories,
            current_annotations,
        )
        # A fresh, distinct detector prediction is compared with current human geometry.
        observed = await annotate(
            raw, [c["name"] for c in categories if not c["is_negative"]], "bbox"
        )
        agreement = detector_agreement(current_annotations, observed.get("evidence", []))
        spatial.append(("V07", "warn" if agreement.get("available") else "error", agreement))
    for check, result, evidence in [
        ("V09", domain["outcome"], domain["details"]),
        ("S01", outcome, details),
        (
            "V14",
            "error" if label.get("safe") is None else "pass" if label["safe"] else "fail",
            {"source": "independent_re_evaluation", "safe": label.get("safe")},
        ),
    ] + spatial:
        await query(
            db,
            """INSERT INTO verification_results(workspace_id,job_id,image_id,
            check_id,check_version,outcome,details,duration_ms) VALUES (:wid,:jid,:iid,:check,3,
            CAST(:outcome AS check_outcome),CAST(:details AS jsonb),:duration)""",
            wid=job["workspace_id"],
            jid=job["id"],
            iid=iid,
            check=check,
            outcome=result,
            details=json.dumps(evidence),
            duration=evidence.get("duration_ms"),
        )
    await query(
        db,
        "UPDATE images SET status=CAST(:status AS image_status) WHERE id=:id",
        status="rejected" if label.get("safe") is False else "review",
        id=iid,
    )
    await refresh_review_counts(db, image)
    if job["state"] == "completed":
        await report(db, job)
    return {
        "image_id": iid,
        "semantic_outcome": outcome,
        "domain_outcome": domain["outcome"],
        "verdict": label,
        "notice": "New evidence appended; historical checks and decisions retained",
    }


@router.get("/images/{iid}/checks/history")
async def check_history(iid: UUID, db: Db, user: User):
    await resource(db, user, "images", iid)
    return {
        "items": await all_rows(
            db,
            "SELECT * FROM verification_results "
            "WHERE image_id=:id ORDER BY created_at DESC,id DESC",
            id=iid,
        )
    }


@router.patch("/images/{iid}/decision")
async def decide(iid: UUID, body: Decision, db: Db, user: User):
    image = await resource(db, user, "images", iid, "editor")
    job = await locked_job(db, image["job_id"])
    if job["state"] not in {
        "completed",
        "awaiting_checkpoint",
        "preview_ready",
        "paused_budget",
        "failed",
    }:
        problem(
            409,
            "invalid_state_transition",
            "Review results at a checkpoint, after completion or after execution failure",
        )
    if body.decision == "accepted" and not await one(
        db, "SELECT id FROM labels WHERE image_id=:id AND is_current", id=iid
    ):
        problem(422, "label_required", "An unlabelled image cannot be accepted into an export")
    if body.decision == "accepted":
        if body.reviewed_requirements is not None:
            requirements = image["params"].get("visual_requirements", [])
            expected = {r["id"] for r in requirements}
            if (
                not expected
                or set(body.reviewed_requirements) != expected
                or len(body.reviewed_requirements) != len(expected)
                or body.content_safe is not True
            ):
                problem(
                    422,
                    "visual_review_incomplete",
                    "Explicitly review every current requirement and content safety "
                    "with observed evidence",
                )
            latest = await all_rows(
                db,
                """SELECT DISTINCT ON(check_id) check_id,outcome
                FROM verification_results WHERE image_id=:id AND check_id IN ('S01','V14')
                ORDER BY check_id,created_at DESC,id DESC""",
                id=iid,
            )
            if any(row["outcome"] == "fail" for row in latest):
                problem(
                    409,
                    "visual_review_hard_failure",
                    "A failed semantic/safety check requires correction and new evidence",
                )
            for check in ("S01", "V14", "V11"):
                await query(
                    db,
                    """INSERT INTO verification_results(workspace_id,job_id,image_id,
                    check_id,check_version,outcome,details)
                    VALUES (:wid,:job,:image,:check,3,'pass',
                    CAST(:details AS jsonb))""",
                    wid=job["workspace_id"],
                    job=job["id"],
                    image=iid,
                    check=check,
                    details=json.dumps(
                        {
                            "source": "explicit_user_visual_review",
                            "reviewer": str(user["id"]),
                            "note": body.review_note or "Structured visual and safety confirmation",
                            "reviewed_requirements": body.reviewed_requirements,
                            "safe": True,
                            "automatic_inference": False,
                        }
                    ),
                )
        failures = (await image_acceptance(db, [iid]))[iid]
        if failures:
            problem(409, "verification_required", "; ".join(failures))
    await query(
        db,
        "UPDATE images SET status=CAST(:decision AS image_status) WHERE id=:id",
        decision=body.decision,
        id=iid,
    )
    await query(
        db,
        """INSERT INTO image_decisions(workspace_id,job_id,image_id,decision,
        actor,actor_user_id,reason)
        VALUES (:wid,:jid,:iid,CAST(:decision AS decision_value),'user',:user,:note)""",
        wid=image["workspace_id"],
        jid=image["job_id"],
        iid=iid,
        decision=body.decision,
        user=user["id"],
        note=body.review_note,
    )
    await query(
        db,
        """UPDATE review_items SET status='resolved',resolution=:decision,
        resolved_by=:user,resolved_at=now() WHERE image_id=:id AND status='open'
        AND :decision<>'review'""",
        decision=body.decision,
        user=user["id"],
        id=iid,
    )
    if body.decision == "review":
        await query(
            db,
            """INSERT INTO review_items(id,workspace_id,job_id,image_id,reason)
            SELECT :id,:wid,:job,:image,'label_low_confidence' WHERE NOT EXISTS (
                SELECT 1 FROM review_items WHERE image_id=:image AND status='open')""",
            id=uuid7(),
            wid=image["workspace_id"],
            job=image["job_id"],
            image=iid,
        )
    await refresh_review_counts(db, image)
    if job["state"] == "completed":
        await report(db, job)
    return {"id": iid, "status": body.decision}


@router.get("/jobs/{jid}/review-queue")
async def review_queue(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid)
    rows = await all_rows(
        db,
        """SELECT id,image_id,reason,priority,status FROM review_items
        WHERE job_id=:id AND status='open' ORDER BY priority,created_at LIMIT 200""",
        id=jid,
    )
    return {"items": rows, "next_cursor": None}


@router.post("/review-items/{rid}/resolve")
async def resolve(rid: UUID, body: Decision, db: Db, user: User):
    item = await resource(db, user, "review_items", rid, "editor")
    return await decide(item["image_id"], body, db, user)


@router.get("/jobs/{jid}/report", response_model=ReportView)
async def job_report(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid)
    row = await one(
        db, "SELECT * FROM job_reports WHERE job_id=:id ORDER BY version DESC LIMIT 1", id=jid
    )
    if not row:
        problem(404, "report_pending", "Report will be available after finalization")
    return row


@router.get("/jobs/{jid}/gaps")
async def gaps(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid)
    return {
        "items": await all_rows(
            db, "SELECT * FROM gap_recommendations WHERE job_id=:id AND status='open'", id=jid
        )
    }


class ReplacementFeedback(BaseModel):
    feedback: str | None = Field(default=None, min_length=10, max_length=200)
    max_candidates: int = Field(default=10, ge=1, le=100, strict=True)


@router.post("/jobs/{jid}/gaps/{gid}/spawn", status_code=201)
async def spawn_gap(
    jid: UUID, gid: UUID, db: Db, user: User, body: ReplacementFeedback | None = None
):
    await resource(db, user, "jobs", jid, "editor")
    source = await locked_job(db, jid)
    gap = await one(
        db,
        "SELECT * FROM gap_recommendations WHERE id=:id AND job_id=:job FOR UPDATE",
        id=gid,
        job=jid,
    )
    if not gap:
        problem(404, "not_found", "Gap not found")
    if gap["status"] == "spawned":
        return await resource(db, user, "jobs", gap["spawned_job_id"], "editor")
    if (
        gap["status"] != "open"
        or source["state"] != "completed"
        or gap["dimension"] != "class_balance"
    ):
        problem(409, "gap_not_current", "Use an open class shortfall from a completed dataset")
    plan = await one(db, "SELECT * FROM plans WHERE id=:id", id=source["current_plan_id"])
    if not plan or not plan["understanding"].get("visual_requirements"):
        problem(
            409, "gap_source_replan_required", "This historical plan needs an explicit new request"
        )
    if plan["task_spec"].get("multi_view", {}).get("enabled"):
        problem(
            409,
            "gap_item_review_required",
            "Review item/view identity before replacing missing views",
        )
    allocation = {c["name"]: 0 for c in plan["task_spec"]["classes"]}
    if gap["value"] not in allocation:
        problem(409, "gap_not_current", "This class is no longer in the plan")
    count = min(gap["suggested_count"], body.max_candidates if body else 10)
    allocation[gap["value"]] = count
    child = await clone(jid, db, user)
    patch = {"target_count": count, "class_allocation": allocation}
    semantic_patch = dict(patch)
    last = await one(
        db,
        "SELECT max(stage_index) AS n FROM plan_stages WHERE plan_id=:id",
        id=source["current_plan_id"],
    )
    patch["stages"] = [
        {
            "index": last["n"],
            "params": {
                "replacement_context": str(child["id"]),
                **({"human_feedback": body.feedback} if body and body.feedback else {}),
            },
        }
    ]
    await query(
        db,
        """UPDATE task_outbox SET payload=payload||CAST(:patch AS jsonb)
        WHERE job_id=:id AND task_name='plan' AND published_at IS NULL""",
        id=child["id"],
        patch=json.dumps({"overrides": patch}),
    )
    child = await one(
        db,
        """UPDATE jobs SET title=:title,request_overrides=request_overrides||CAST(:patch AS jsonb)
        WHERE id=:id RETURNING *""",
        id=child["id"],
        title=f"Fill {count} {gap['value']} images"[:80],
        patch=json.dumps(semantic_patch),
    )
    await query(
        db,
        """UPDATE gap_recommendations SET status='spawned',spawned_job_id=:child WHERE id=:id""",
        child=child["id"],
        id=gid,
    )
    return child


class ExportInput(BaseModel):
    format: Literal["yolo", "coco", "imagefolder"]
    splits: Split = Field(default_factory=Split)
    include_review: bool = False
    seed: int = Field(default=42, ge=0, le=2**32 - 1)


@router.post("/jobs/{jid}/exports", status_code=202)
async def request_export(jid: UUID, body: ExportInput, db: Db, user: User):
    job = await resource(db, user, "jobs", jid, "editor")
    if body.include_review:
        problem(
            422,
            "accept_images_first",
            "Final dataset exports contain accepted images only; resolve pending review first",
        )
    if job["state"] != "completed":
        problem(409, "invalid_state_transition", "Complete the job before exporting")
    candidates = await export_candidates(db, jid, body.include_review)
    if not candidates:
        problem(409, "no_exportable_images", "No eligible final-stage images are available")
    failures = await image_acceptance(db, {row["id"] for row in candidates})
    if any(failures.values()):
        problem(
            409,
            "verification_required",
            "Required label/safety/semantic evidence is missing or failed",
        )
    plan = await one(db, "SELECT task_spec FROM plans WHERE id=:id", id=job["approved_plan_id"])
    if body.format == "imagefolder" and (
        (plan and plan["task_spec"]["label_type"] != "classification")
        or any(row["type"] != "classification" for row in candidates)
    ):
        problem(
            422, "export_format_incompatible", "ImageFolder requires single-label classification"
        )
    eid = uuid7()
    config = {
        "splits": body.splits.model_dump(),
        "include_review": body.include_review,
        "seed": body.seed,
    }
    row = await one(
        db,
        """INSERT INTO exports(id,workspace_id,job_id,format,config,requested_by)
        VALUES (:id,:wid,:jid,CAST(:format AS export_format),CAST(:config AS jsonb),:user)
        RETURNING *""",
        id=eid,
        wid=job["workspace_id"],
        jid=jid,
        format=body.format,
        config=json.dumps(config),
        user=user["id"],
    )
    await enqueue(db, job["workspace_id"], jid, "export", {"export_id": str(eid)})
    return row


@router.get("/exports/{eid}", response_model=ExportView)
async def export_status(eid: UUID, db: Db, user: User):
    row = await resource(db, user, "exports", eid)
    return {
        **row,
        "download_url": storage.url(row["storage_key"]) if row["status"] == "ready" else None,
    }


async def event_stream(request, workspace_id, job_id=None):
    last = request.headers.get("Last-Event-ID", "0-0")
    from redis.asyncio import Redis

    from app.core.settings import get_settings

    client = Redis.from_url(
        get_settings().redis_url, decode_responses=True, socket_timeout=20, socket_connect_timeout=5
    )
    stream = f"job:{job_id}" if job_id else f"workspace:{workspace_id}"
    try:
        while not await request.is_disconnected():
            records = await client.xread({stream: last}, count=100, block=15000)
            if not records:
                yield ": heartbeat\n\n"
            for _, entries in records:
                for identifier, entry in entries:
                    last = identifier
                    yield f"id: {identifier}\nevent: {entry['type']}\ndata: {entry['data']}\n\n"
    finally:
        await client.aclose()


@router.get("/jobs/{jid}/events")
async def job_events(jid: UUID, request: Request, db: Db, user: User):
    job = await resource(db, user, "jobs", jid)
    return StreamingResponse(
        event_stream(request, job["workspace_id"], jid),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


@router.get("/workspaces/{wid}/events")
async def workspace_events(wid: UUID, request: Request, db: Db, user: User):
    await workspace(db, user, wid)
    return StreamingResponse(
        event_stream(request, wid),
        media_type="text/event-stream",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )
