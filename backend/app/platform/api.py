import hashlib
import io
import json
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field
from uuid6 import uuid7

from app.core.settings import get_settings
from app.platform.generation.gpu import available as gpu_available
from app.platform.generation.registry import generator_registry
from app.platform.identity.security import Db, User, resource, workspace
from app.platform.integrations.events import change_state, enqueue, locked_job
from app.platform.persistence import storage
from app.platform.persistence.database import all_rows, one, query, set_tenant
from app.platform.planning.planning_intelligence import capability_assessment, capability_blockers
from app.platform.shared.contracts import Approval, JobRequest, Revision
from app.platform.shared.errors import problem
from app.platform.verification.verification import verifier_status
from app.platform.views import (
    AssetList,
    AssetView,
    JobList,
    JobView,
    PlanList,
    PlanView,
    ProjectList,
    ProjectView,
    WorkspaceList,
    WorkspaceView,
)

router = APIRouter()


def page(rows, limit):
    return {
        "items": rows[:limit],
        "next_cursor": str(rows[limit - 1]["id"]) if len(rows) > limit else None,
    }


class WorkspaceInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    slug: str = Field(min_length=2, max_length=60, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class ProjectInput(BaseModel):
    name: str = Field(min_length=1, max_length=150)
    description: str = Field(default="", max_length=2000)


@router.get("/workspaces", response_model=WorkspaceList)
async def workspaces(db: Db, user: User):
    return {
        "items": await all_rows(
            db, "SELECT workspace_id AS id,name,slug,role FROM my_memberships()"
        ),
        "next_cursor": None,
    }


@router.post("/workspaces", status_code=201, response_model=WorkspaceView)
async def create_workspace(body: WorkspaceInput, db: Db, user: User):
    if not user["email_verified_at"]:
        problem(403, "email_unverified", "Verify your email first")
    wid = uuid7()
    await set_tenant(db, wid)
    if await one(db, "SELECT id FROM workspaces WHERE slug=:slug", slug=body.slug):
        problem(409, "slug_taken", "Workspace slug is already taken")
    await query(
        db,
        """INSERT INTO workspaces(id,name,slug,created_by)
        VALUES (:id,:name,:slug,:user)""",
        id=wid,
        name=body.name,
        slug=body.slug,
        user=user["id"],
    )
    await query(
        db,
        """INSERT INTO workspace_members(workspace_id,user_id,role)
        VALUES (:wid,:user,'owner')""",
        wid=wid,
        user=user["id"],
    )
    if get_settings().environment == "development":
        await query(
            db,
            """INSERT INTO credit_ledger(workspace_id,entry_type,amount,
            balance_after,description)
            VALUES (:wid,'grant',10000,10000,'Local development grant')""",
            wid=wid,
        )
    return await one(db, "SELECT * FROM workspaces WHERE id=:id", id=wid)


@router.get("/workspaces/{wid}")
async def workspace_detail(wid: UUID, db: Db, user: User):
    member = await workspace(db, user, wid)
    row = await one(db, "SELECT * FROM workspaces WHERE id=:id", id=wid)
    return {**row, "role": member["role"]}


@router.get("/workspaces/{wid}/projects", response_model=ProjectList)
async def projects(
    wid: UUID, db: Db, user: User, limit: int = Query(50, ge=1, le=200), cursor: UUID | None = None
):
    await workspace(db, user, wid)
    rows = await all_rows(
        db,
        """SELECT * FROM projects WHERE deleted_at IS NULL
        AND (CAST(:cursor AS uuid) IS NULL OR id<CAST(:cursor AS uuid))
        ORDER BY id DESC LIMIT :limit""",
        cursor=cursor,
        limit=limit + 1,
    )
    return page(rows, limit)


@router.post("/workspaces/{wid}/projects", status_code=201, response_model=ProjectView)
async def create_project(wid: UUID, body: ProjectInput, db: Db, user: User):
    await workspace(db, user, wid, "editor")
    return await one(
        db,
        """INSERT INTO projects(id,workspace_id,name,description,created_by)
        VALUES (:id,:wid,:name,:description,:user) RETURNING *""",
        id=uuid7(),
        wid=wid,
        name=body.name.strip(),
        description=body.description,
        user=user["id"],
    )


@router.get("/projects/{pid}", response_model=ProjectView)
async def project(pid: UUID, db: Db, user: User):
    return await resource(db, user, "projects", pid)


@router.patch("/projects/{pid}")
async def update_project(pid: UUID, body: ProjectInput, db: Db, user: User):
    await resource(db, user, "projects", pid, "editor")
    return await one(
        db,
        """UPDATE projects SET name=:name,description=:description
        WHERE id=:id RETURNING *""",
        id=pid,
        name=body.name,
        description=body.description,
    )


@router.delete("/projects/{pid}")
async def archive_project(pid: UUID, db: Db, user: User):
    await resource(db, user, "projects", pid, "editor")
    await query(db, "UPDATE projects SET archived_at=now(),deleted_at=now() WHERE id=:id", id=pid)
    return {"message": "Project archived"}


class UploadInput(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    mime: str
    bytes: int = Field(gt=0, le=25 * 1024 * 1024)
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")


@router.post("/projects/{pid}/assets/uploads", status_code=201)
async def uploads(pid: UUID, body: list[UploadInput], db: Db, user: User):
    project = await resource(db, user, "projects", pid, "editor")
    if not 1 <= len(body) <= 100:
        problem(422, "validation_failed", "Upload between 1 and 100 references")
    results = []
    for item in body:
        if item.mime not in get_settings().allowed_mime_types:
            problem(422, "upload_rejected", "Only JPEG, PNG, and WebP are supported")
        aid = uuid7()
        key = f"{project['workspace_id']}/projects/{pid}/assets/{aid}/upload"
        await query(
            db,
            """INSERT INTO assets(id,workspace_id,project_id,storage_key,
            original_filename,mime_type,byte_size,sha256,created_by)
            VALUES (:id,:wid,:pid,:key,:filename,:mime,:size,:sha,:user)""",
            id=aid,
            wid=project["workspace_id"],
            pid=pid,
            key=key,
            filename=item.filename,
            mime=item.mime,
            size=item.bytes,
            sha=bytes.fromhex(item.sha256),
            user=user["id"],
        )
        results.append({"asset_id": aid, "upload_url": storage.url(key, "put_object", item.mime)})
    return {"items": results}


@router.post("/assets/{aid}/complete", response_model=AssetView)
async def complete_upload(aid: UUID, db: Db, user: User):
    asset = await resource(db, user, "assets", aid, "editor")
    if asset["status"] == "ready":
        return await decorate_asset(asset)
    try:
        raw = storage.get(asset["storage_key"])
        if len(raw) != asset["byte_size"] or len(raw) > get_settings().max_upload_bytes:
            raise ValueError("Uploaded file size does not match the declared size")
        if hashlib.sha256(raw).digest() != bytes(asset["sha256"]):
            raise ValueError("Uploaded checksum does not match")
        with Image.open(io.BytesIO(raw)) as source:
            expected = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}
            if expected.get(source.format) != asset["mime_type"] or max(source.size) > 8000:
                raise ValueError("Image format or dimensions are not allowed")
            image = ImageOps.exif_transpose(source).convert("RGB")
            data = io.BytesIO()
            image.save(data, format="PNG")
            key = asset["storage_key"].replace("/upload", "/sanitized.png")
            storage.put(key, data.getvalue())
            thumb = image.copy()
            thumb.thumbnail((256, 256))
            thumbnail = io.BytesIO()
            thumb.save(thumbnail, format="WEBP")
            thumb_key = key.replace("sanitized.png", "thumb_256.webp")
            storage.put(thumb_key, thumbnail.getvalue(), "image/webp")
            row = await one(
                db,
                """UPDATE assets SET status='ready',storage_key=:key,
                thumb_key=:thumb,width=:width,height=:height,exif_stripped=true
                WHERE id=:id RETURNING *""",
                key=key,
                thumb=thumb_key,
                width=image.width,
                height=image.height,
                id=aid,
            )
    except (ValueError, OSError, UnidentifiedImageError, Image.DecompressionBombError) as error:
        row = await one(
            db,
            """UPDATE assets SET status='rejected',rejection_reason=:reason
            WHERE id=:id RETURNING *""",
            id=aid,
            reason=str(error),
        )
    return await decorate_asset(row)


async def decorate_asset(row):
    return {
        **{k: v for k, v in row.items() if k not in {"sha256", "phash"}},
        "url": storage.url(row["storage_key"]),
        "thumb_url": storage.url(row["thumb_key"]) if row["thumb_key"] else None,
    }


@router.get("/assets/{aid}", response_model=AssetView)
async def get_asset(aid: UUID, db: Db, user: User):
    return await decorate_asset(await resource(db, user, "assets", aid))


@router.get("/assets/{aid}/mask-geometry")
async def mask_geometry(aid: UUID, db: Db, user: User):
    from app.platform.annotation.annotations import binary_mask

    asset = await resource(db, user, "assets", aid, "editor")
    if asset["status"] != "ready":
        problem(409, "mask_not_ready", "Finish uploading the binary mask first")
    try:
        with binary_mask(storage.get(asset["storage_key"]), allow_rgb=True) as mask:
            x, y, x2, y2 = mask.getbbox()
            return {
                "width": mask.width,
                "height": mask.height,
                "box": [
                    x / mask.width,
                    y / mask.height,
                    (x2 - x) / mask.width,
                    (y2 - y) / mask.height,
                ],
                "source": "measured_binary_pixels",
                "annotation": False,
            }
    except (ValueError, OSError):
        problem(
            422,
            "mask_invalid",
            "Use a nonempty black/white PNG mask matching the source dimensions",
        )


@router.get("/projects/{pid}/assets", response_model=AssetList)
async def list_assets(pid: UUID, db: Db, user: User):
    await resource(db, user, "projects", pid)
    rows = await all_rows(
        db,
        """SELECT * FROM assets WHERE project_id=:id
        AND deleted_at IS NULL ORDER BY created_at DESC LIMIT 100""",
        id=pid,
    )
    return {"items": [await decorate_asset(row) for row in rows], "next_cursor": None}


@router.delete("/assets/{aid}")
async def delete_asset(aid: UUID, db: Db, user: User):
    await resource(db, user, "assets", aid, "editor")
    await query(db, "UPDATE assets SET deleted_at=now() WHERE id=:id", id=aid)
    return {"message": "Asset removed"}


async def job_summary(db, job):
    progress = None
    if job["state"] == "planning":
        stale = await one(
            db,
            "SELECT * FROM jobs WHERE id=:id AND state='planning' "
            "AND state_changed_at<now()-interval '12 minutes' FOR UPDATE SKIP LOCKED",
            id=job["id"],
        )
        if stale:
            stale_error = {
                "code": "stale_planning_task",
                "message": "Planning task expired or lost its worker. Existing artifacts "
                "are preserved; clone/retry after checking Ollama and worker.",
            }
            await query(
                db,
                "UPDATE jobs SET error=CAST(:error AS jsonb) WHERE id=:id",
                id=job["id"],
                error=json.dumps(stale_error),
            )
            job = await change_state(db, stale, "failed", reason="stale_planning_task")
            job = {**job, "error": stale_error}
        from redis.asyncio import Redis
        from redis.exceptions import RedisError

        try:
            async with Redis.from_url(get_settings().redis_url, socket_timeout=1) as client:
                value = await client.get("fablis:planning:" + str(job["id"]))
                progress = value.decode() if value else "queued_or_starting"
        except RedisError:
            progress = "status_temporarily_unavailable"
        if job["state"] != "planning":
            progress = None
    elif job["state"] in {"running", "preview_running"}:
        from redis.asyncio import Redis
        from redis.exceptions import RedisError

        try:
            async with Redis.from_url(get_settings().redis_url, socket_timeout=1) as client:
                heartbeat = await client.get("fablis:execution:" + str(job["id"]))
            last_seen = float(heartbeat) if heartbeat else None
            expired = (
                last_seen is not None
                and last_seen >= job["state_changed_at"].timestamp() - 15
                and datetime.now(UTC).timestamp() - last_seen > 120
            )
        except (RedisError, ValueError):
            expired = False
        # Missing leases can belong to older workers. Never fail them by guessing.
        if expired:
            stale = await one(db, "SELECT * FROM jobs WHERE id=:id "
                "AND state IN ('running','preview_running') "
                "AND state_changed_at<now()-interval '2 minutes' FOR UPDATE SKIP LOCKED",
                id=job["id"])
            if stale:
                from app.platform.execution.orchestrator import settle_hold

                await query(db, "UPDATE stage_runs SET status='failed',finished_at=now() "
                    "WHERE job_id=:id AND status='running'", id=job["id"])
                job = await change_state(db, stale, "failed", reason="stale_execution_task")
                await settle_hold(db, job)
                error = {"code": "stale_execution_task", "message":
                    "Worker heartbeat expired. Successful candidates are preserved. "
                    "Review results and provider usage before retrying the unfinished candidates."}
                await query(db, "UPDATE jobs SET error=CAST(:error AS jsonb) WHERE id=:id",
                            id=job["id"], error=json.dumps(error))
                job = {**job, "error": error, "credits_held": Decimal("0")}
    plan = await plan_response(db, job["current_plan_id"]) if job["current_plan_id"] else None
    counters = await one(
        db,
        """SELECT count(*) FILTER (WHERE i.status='accepted') AS accepted,
        count(*) FILTER (WHERE i.status='rejected') AS rejected,
        count(*) FILTER (WHERE i.status='review') AS review,count(*) AS generated
        FROM images i JOIN stage_runs sr ON sr.id=i.stage_run_id
        JOIN plan_stages ps ON ps.id=sr.plan_stage_id WHERE i.job_id=:id
        AND i.origin='generated' AND NOT i.is_preview AND ps.plan_id=:plan
        AND ps.stage_index=(SELECT max(stage_index) FROM plan_stages WHERE plan_id=:plan)""",
        id=job["id"],
        plan=job["current_plan_id"] or job["approved_plan_id"],
    )
    return {**job, "current_plan": plan, "counters": counters, "planning_progress": progress}


async def plan_response(db, plan_id):
    plan = await one(db, "SELECT * FROM plans WHERE id=:id", id=plan_id)
    if not plan:
        return None
    stages = await all_rows(
        db,
        """SELECT stage_index AS index,type,name,adapter_id,
        input_from,params,target_outputs,checkpoint_after,gates FROM plan_stages
        WHERE plan_id=:id ORDER BY stage_index""",
        id=plan_id,
    )
    stages = [
        {
            **stage,
            "requirement_ids": stage["params"].get("generation_requirement_ids", []),
            "input_from": "references"
            if stage["input_from"] == "references"
            else int(stage["input_from"]),
        }
        for stage in stages
    ]
    result = {**plan, "plan_id": plan["id"], "stages": stages}
    understanding = plan["understanding"]
    if understanding.get("intelligence_version") == "2" and understanding.get("strategy"):
        # Reassess runtime only; immutable intent, prompts and approvals remain unchanged.
        strategy = understanding["strategy"]
        result["feasibility"] = capability_assessment(
            SimpleNamespace(
                stages=stages,
                strategy=SimpleNamespace(
                    reference_mode=strategy["reference_mode"],
                    limitations=strategy.get("limitations", []),
                ),
                visual_requirements=[
                    SimpleNamespace(scope=r.get("scope", "global"))
                    for r in understanding.get("visual_requirements", [])
                ],
            ),
            await generator_registry(db, plan["workspace_id"]),
            (await verifier_status(db))["ready"],
        )
    return result


@router.post("/projects/{pid}/jobs", status_code=201)
async def create_job(pid: UUID, body: JobRequest, db: Db, user: User, request: Request):
    project = await resource(db, user, "projects", pid, "editor")
    if not await one(
        db,
        "SELECT id FROM workspaces WHERE id=:id AND deleted_at IS NULL FOR SHARE",
        id=project["workspace_id"],
    ):
        problem(404, "not_found", "Workspace not found")
    assets = await all_rows(
        db,
        """SELECT id FROM assets WHERE id=ANY(CAST(:ids AS uuid[]))
        AND project_id=:pid AND status='ready' AND deleted_at IS NULL""",
        ids=body.reference_asset_ids,
        pid=pid,
    )
    if len(assets) != len(set(body.reference_asset_ids)):
        problem(422, "validation_failed", "Use ready reference assets from this project")
    key = request.headers.get("Idempotency-Key")
    hashed = hashlib.sha256(body.model_dump_json().encode()).digest()
    if key:
        await query(
            db,
            "SELECT pg_advisory_xact_lock(hashtext(:key))",
            key=str(project["workspace_id"]) + key,
        )
        previous = await one(
            db,
            """SELECT * FROM idempotency_keys WHERE workspace_id=:wid
            AND key=:key AND endpoint=:endpoint AND expires_at>now()""",
            wid=project["workspace_id"],
            key=key,
            endpoint=str(request.url.path),
        )
        if previous:
            if bytes(previous["request_hash"]) != hashed:
                problem(
                    422, "idempotency_mismatch", "The key was already used with different input"
                )
            return previous["response_body"]
    jid = uuid7()
    job = await one(
        db,
        """INSERT INTO jobs(id,workspace_id,project_id,created_by,title,prompt,request_overrides)
        VALUES (:id,:wid,:pid,:user,:title,:prompt,CAST(:overrides AS jsonb)) RETURNING *""",
        id=jid,
        wid=project["workspace_id"],
        pid=pid,
        user=user["id"],
        title=body.prompt[:80],
        prompt=body.prompt,
        overrides=json.dumps(body.overrides or {}),
    )
    for aid in set(body.reference_asset_ids):
        await query(
            db,
            """INSERT INTO job_assets(workspace_id,job_id,asset_id,role)
            VALUES (:wid,:jid,:aid,'reference')""",
            wid=project["workspace_id"],
            jid=jid,
            aid=aid,
        )
    job = await change_state(db, job, "planning", "user:" + str(user["id"]), "Request submitted")
    await enqueue(db, job["workspace_id"], jid, "plan", {"overrides": body.overrides})
    result = dict(job)
    if key:
        await query(
            db,
            """INSERT INTO idempotency_keys(workspace_id,key,endpoint,request_hash,
            response_status,response_body,expires_at) VALUES (:wid,:key,:endpoint,:hash,
            201,CAST(:body AS jsonb),now()+interval '24 hours')
            ON CONFLICT (workspace_id,key,endpoint)
            DO UPDATE SET request_hash=excluded.request_hash,
            response_body=excluded.response_body,expires_at=excluded.expires_at""",
            wid=job["workspace_id"],
            key=key,
            endpoint=str(request.url.path),
            hash=hashed,
            body=json.dumps(jsonable_encoder(result)),
        )
    return result


@router.get("/jobs/{jid}/references", response_model=AssetList)
async def job_references(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid)
    rows = await all_rows(
        db,
        """SELECT a.* FROM assets a JOIN job_assets j ON j.asset_id=a.id
        WHERE j.job_id=:id AND a.deleted_at IS NULL ORDER BY a.id""",
        id=jid,
    )
    return {"items": [await decorate_asset(row) for row in rows], "next_cursor": None}


@router.get("/workspaces/{wid}/jobs", response_model=JobList)
async def workspace_jobs(
    wid: UUID,
    db: Db,
    user: User,
    state: Annotated[list[str] | None, Query()] = None,
    needs_attention: bool = False,
    q: str | None = None,
    limit: int = Query(50, ge=1, le=200),
    cursor: UUID | None = None,
):
    await workspace(db, user, wid)
    states = state or (
        [
            "needs_input",
            "plan_ready",
            "preview_ready",
            "awaiting_checkpoint",
            "paused_budget",
            "failed",
        ]
        if needs_attention
        else None
    )
    rows = await all_rows(
        db,
        """SELECT * FROM jobs WHERE deleted_at IS NULL
        AND (CAST(:states AS text[]) IS NULL OR state::text=ANY(CAST(:states AS text[])))
        AND (CAST(:q AS text) IS NULL OR title ILIKE :q)
        AND (CAST(:cursor AS uuid) IS NULL OR id<CAST(:cursor AS uuid))
        ORDER BY id DESC LIMIT :limit""",
        states=states,
        q=f"%{q}%" if q else None,
        cursor=cursor,
        limit=limit + 1,
    )
    return page(rows, limit)


@router.get("/projects/{pid}/jobs", response_model=JobList)
async def project_jobs(pid: UUID, db: Db, user: User):
    await resource(db, user, "projects", pid)
    return {
        "items": await all_rows(
            db,
            """SELECT * FROM jobs WHERE project_id=:id
        AND deleted_at IS NULL ORDER BY id DESC LIMIT 200""",
            id=pid,
        ),
        "next_cursor": None,
    }


@router.get("/jobs/{jid}", response_model=JobView)
async def job_detail(jid: UUID, db: Db, user: User):
    return await job_summary(db, await resource(db, user, "jobs", jid))


@router.get("/jobs/{jid}/plans", response_model=PlanList)
async def plan_history(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid)
    rows = await all_rows(db, "SELECT id FROM plans WHERE job_id=:id ORDER BY version DESC", id=jid)
    return {"items": [await plan_response(db, r["id"]) for r in rows], "next_cursor": None}


@router.get("/plans/{plan_id}", response_model=PlanView)
async def get_plan(plan_id: UUID, db: Db, user: User):
    await resource(db, user, "plans", plan_id)
    return await plan_response(db, plan_id)


@router.post("/jobs/{jid}/plan/revise", status_code=202)
async def revise(jid: UUID, body: Revision, db: Db, user: User):
    await resource(db, user, "jobs", jid, "editor")
    job = await locked_job(db, jid)
    if job["state"] not in {"plan_ready", "preview_ready"}:
        problem(409, "invalid_state_transition", "Wait for a ready plan before revising")
    job = await change_state(db, job, "planning", "user:" + str(user["id"]), "Revision requested")
    await enqueue(db, job["workspace_id"], jid, "plan", {"revision": body.model_dump()})
    return job


@router.post("/jobs/{jid}/answers", status_code=202)
async def answers(jid: UUID, body: dict, db: Db, user: User):
    await resource(db, user, "jobs", jid, "editor")
    job = await locked_job(db, jid)
    if job["state"] != "needs_input":
        problem(409, "invalid_state_transition", "This job is not awaiting answers")
    current_plan = await one(db, "SELECT * FROM plans WHERE id=:id", id=job["current_plan_id"])
    question = next((q for q in current_plan["questions"] if q["id"] == "reference-transfer"), None)
    if question and body.get("reference-transfer") not in question["options"]:
        problem(422, "invalid_answer", "Select an offered reference-transfer alternative")
    await query(
        db,
        "UPDATE plans SET answers=CAST(:answers AS jsonb) WHERE id=:id",
        answers=json.dumps(body),
        id=job["current_plan_id"],
    )
    job = await change_state(db, job, "planning", "user:" + str(user["id"]), "Answers submitted")
    await enqueue(db, job["workspace_id"], jid, "plan", {"revision": {"answers": body}})
    return job


@router.post("/jobs/{jid}/preview/refine", status_code=202)
async def refine_preview(jid: UUID, db: Db, user: User):
    await resource(db, user, "jobs", jid, "editor")
    job = await locked_job(db, jid)
    if job["state"] != "preview_ready":
        problem(409, "preview_required", "Evaluate a completed preview before refining the plan")
    plan = await one(db, "SELECT * FROM plans WHERE id=:id", id=job["current_plan_id"])
    policy = plan["understanding"].get("refinement", {"max_rounds": 1, "enabled": True})
    round_index = plan["understanding"].get("plan_refinement_round", 0)
    if not policy.get("enabled") or round_index >= min(2, policy.get("max_rounds", 1)):
        problem(409, "refinement_limit", "The plan refinement limit has been reached")
    evidence = await all_rows(
        db,
        """SELECT v.check_id,v.outcome,v.details FROM verification_results v
        JOIN images i ON i.id=v.image_id JOIN stage_runs s ON s.id=i.stage_run_id
        WHERE i.job_id=:jid AND i.is_preview AND s.plan_stage_id IN
        (SELECT id FROM plan_stages WHERE plan_id=:pid) AND v.check_id IN ('S01','V09','V04','V05')
        ORDER BY v.created_at DESC LIMIT 30""",
        jid=jid,
        pid=plan["id"],
    )
    if not evidence:
        problem(
            409, "evidence_required", "Re-evaluate preview images to obtain visual feedback first"
        )
    rejections = await all_rows(
        db,
        "SELECT reason FROM image_decisions WHERE job_id=:jid AND decision='rejected' "
        "AND actor='user' ORDER BY created_at DESC LIMIT 10",
        jid=jid,
    )
    evidence = [
        *evidence,
        *[
            {"check_id": "human_rejection", "details": {"review_note": r["reason"]}}
            for r in rejections
            if r["reason"]
        ],
    ]
    job = await change_state(
        db, job, "planning", "user:" + str(user["id"]), "Refining from preview evidence"
    )
    await enqueue(
        db,
        job["workspace_id"],
        jid,
        "plan",
        {
            "revision": {
                "preview_feedback": [dict(row) for row in evidence],
                "instruction": "Use measured preview failures to revise "
                "strategy and visual prompts. Do not claim improvement "
                "until a new preview is evaluated.",
            }
        },
    )
    return job


async def balance(db):
    return await one(
        db,
        """SELECT COALESCE((SELECT balance_after FROM credit_ledger
        ORDER BY id DESC LIMIT 1),0) AS available,
        COALESCE((SELECT sum(credits_held) FROM jobs WHERE deleted_at IS NULL),0) AS held""",
    )


async def reserve_compute_slot(db, workspace_id, job_id):
    await query(db, "SELECT pg_advisory_xact_lock(hashtext(:wid))", wid=str(workspace_id))
    active = await one(
        db,
        """SELECT count(*) AS n FROM jobs WHERE id<>:job
        AND state IN ('queued','running','preview_running','finalizing') AND deleted_at IS NULL""",
        job=job_id,
    )
    if active["n"] >= get_settings().max_concurrent_compute_jobs:
        raise HTTPException(
            429,
            {
                "code": "compute_concurrency_limit",
                "message": "This workspace has reached its concurrent compute limit",
            },
            headers={"Retry-After": "60"},
        )


async def approve_plan(db, user, job, body, preview=False):
    if not await one(
        db,
        "SELECT id FROM workspaces WHERE id=:id AND deleted_at IS NULL FOR SHARE",
        id=job["workspace_id"],
    ):
        problem(404, "not_found", "Workspace not found")
    plan = await plan_response(db, job["current_plan_id"])
    if job["state"] not in {"plan_ready", "preview_ready"}:
        problem(409, "invalid_state_transition", "This job cannot be approved")
    if plan["expires_at"] <= datetime.now(UTC):
        problem(409, "plan_expired", "The plan expired. Clone this job.")
    if any(q["blocking"] and q["id"] not in plan["answers"] for q in plan["questions"]):
        problem(409, "blocking_questions_open", "Answer the blocking questions first")
    prior_ack = await one(
        db,
        "SELECT id FROM plan_approvals WHERE plan_id=:id AND decision='approved' "
        "AND acknowledged_poor_feasibility LIMIT 1",
        id=plan["id"],
    )
    body.acknowledge_poor_feasibility = body.acknowledge_poor_feasibility or bool(prior_ack)
    if plan["feasibility"]["rating"] == "poor" and not body.acknowledge_poor_feasibility:
        problem(409, "poor_feasibility_unacknowledged", "Acknowledge poor feasibility first")
    if (
        plan["understanding"].get("orchestration", {}).get("route") == "deterministic"
        and not body.policy_reviewed
    ):
        problem(
            409,
            "request_policy_review_required",
            "Review the locally constructed request for permitted content before approval",
        )
    config = await one(db, "SELECT settings FROM workspaces WHERE id=:id", id=job["workspace_id"])
    member = await workspace(db, user, job["workspace_id"], "editor")
    high = Decimal(str(plan["estimates"]["credits"]["high"]))
    spent = job["credits_spent"]
    plan_spend = await one(
        db,
        """SELECT COALESCE(sum(sr.credits_spent),0) AS spent
        FROM stage_runs sr JOIN plan_stages ps ON ps.id=sr.plan_stage_id
        WHERE ps.plan_id=:plan""",
        plan=plan["id"],
    )
    remaining = max(Decimal(0), high - plan_spend["spent"])
    cap = (
        body.budget_cap_credits or job["budget_cap_credits"] or spent + remaining * Decimal("1.25")
    )
    hard_cap = plan["task_spec"].get("constraints", {}).get("max_budget_credits")
    if hard_cap is not None:
        if body.budget_cap_credits and cap > Decimal(str(hard_cap)):
            problem(
                422,
                "plan_budget_limit",
                "This cap exceeds the canonical request budget; revise the plan first",
            )
        cap = min(cap, Decimal(str(hard_cap)))
    threshold = config["settings"].get("approval_requires_admin_above")
    if (
        threshold is not None
        and cap > Decimal(str(threshold))
        and member["role"] not in {"admin", "owner"}
    ):
        problem(403, "forbidden", "This budget requires an administrator")
    registry = await generator_registry(db, job["workspace_id"])
    if (
        plan["task_spec"].get("multi_view", {}).get("enabled")
        and (
            plan["task_spec"].get("count_semantics") == "items"
            or plan["task_spec"].get("reference_role") == "identity"
        )
        and any(
            not registry.get(s["adapter_id"], {})
            .get("operation_contract", {})
            .get("multiview_identity_validated", False)
            for s in plan["stages"]
        )
    ):
        problem(
            409,
            "multiview_identity_unsupported",
            "Same-object multi-view generation needs a validated identity-preserving strategy",
        )
    if (
        not preview
        and (
            plan["task_spec"]["label_type"] != "classification"
            or any(
                s["params"].get("model", "stabilityai/stable-diffusion-xl-base-1.0")
                != "stabilityai/stable-diffusion-xl-base-1.0"
                and not registry.get(s["adapter_id"], {}).get("fallback_provider")
                for s in plan["stages"]
            )
            or any(
                s["adapter_id"]
                in {"diffusers_ip_adapter", "diffusers_controlnet", "procedural_composite"}
                for s in plan["stages"]
            )
        )
        and any(
            not registry.get(s["adapter_id"], {})
            .get("quality_releases", {})
            .get(plan["task_spec"]["label_type"])
            for s in plan["stages"]
        )
    ):
        problem(
            409,
            "experimental_quality_gate",
            "This experimental path supports previews only until independent live quality review",
        )
    if plan["understanding"].get("intelligence_version") == "2":
        if not preview and job["state"] != "preview_ready":
            problem(
                409, "preview_required", "Generate and review this plan's preview before a full run"
            )
        if not preview:
            reviewed = await one(
                db,
                """SELECT i.id FROM images i JOIN stage_runs sr ON sr.id=i.stage_run_id
                JOIN plan_stages ps ON ps.id=sr.plan_stage_id WHERE i.job_id=:job AND i.is_preview
                AND i.status='accepted' AND ps.plan_id=:plan AND ps.stage_index=(
                    SELECT max(stage_index) FROM plan_stages WHERE plan_id=:plan) LIMIT 1""",
                job=job["id"],
                plan=plan["id"],
            )
            if not reviewed:
                problem(
                    409,
                    "preview_review_required",
                    "Accept a preview image after checking its visual requirements",
                )
            from app.platform.review.acceptance import image_acceptance

            if (await image_acceptance(db, [reviewed["id"]]))[reviewed["id"]]:
                problem(
                    409, "preview_evidence_changed", "Recheck the preview's current hard evidence"
                )
        if not (await verifier_status(db))["ready"]:
            problem(
                409,
                "verifier_unavailable",
                "Wait for independent DINOv2/CLIP models before approval",
            )
        if capability_blockers(
            plan["stages"],
            registry,
            plan["understanding"].get("strategy", {}).get("reference_mode", "descriptive"),
        ):
            problem(
                409, "plan_capability_blocked", "Resolve missing generation capabilities or inputs"
            )
    for stage in plan["stages"]:
        if (
            stage["params"].get("approximate_reference_transfer")
            or stage["params"].get("reference_transfer") == "semantic"
        ) and not body.acknowledge_poor_feasibility:
            problem(
                409,
                "semantic_transfer_blocked",
                "Acknowledge approximate transfer and unsupported guarantees before approval",
            )
        adapter = registry.get(stage["adapter_id"])
        if not adapter or not adapter["enabled"]:
            problem(409, "adapter_unavailable", f"Configure {stage['adapter_id']} before approval")
        fallback = adapter.get("fallback_provider")
        reference_mode = plan["understanding"].get("strategy", {}).get("reference_mode")
        reference_ids = plan["task_spec"].get("references", [])
        params = stage["params"]
        source_free = (
            stage["adapter_id"] == "diffusers_t2i"
            and stage["type"] == "create"
            and (
                (not reference_ids and reference_mode == "none")
                or (
                    params.get("reference_transfer") == "semantic"
                    and reference_mode == "descriptive"
                )
            )
        )
        source_edit = (
            stage["adapter_id"] == "diffusers_img2img"
            and stage["type"] == "vary"
            and len(reference_ids) == 1
            and reference_mode == "image_conditioned"
            and not any(params.get(key) for key in ("mask_asset_id", "region", "reference_region"))
        )
        if fallback and (
            plan["task_spec"]["label_type"]
            not in adapter.get("operation_contract", {}).get(
                "output_label_types", ["classification"]
            )
            or len(plan["stages"]) != 1
            or stage["input_from"] != "references"
            or params.get("model", get_settings().gpu_model) != get_settings().gpu_model
            or not (source_free or source_edit)
        ):
            problem(
                409,
                "hosted_operation_unsupported",
                "Cloudflare requires ready annotations and a single-stage dataset from text "
                "or one source image with whole-image editing. "
                "Connect a compatible GPU worker for this run.",
            )
        if (
            fallback
            or params.get("reference_transfer") == "semantic"
            or params.get("hosted_preview_provider")
        ):
            await query(
                db,
                "UPDATE plan_stages SET params=(params-'hosted_preview_provider'"
                "-'hosted_preview_model')||CAST(:pin AS jsonb) "
                "WHERE plan_id=:plan AND stage_index=:idx",
                pin=json.dumps(
                    {
                        **(
                            {
                                "hosted_preview_provider": fallback,
                                "hosted_preview_model": adapter["execution_model"],
                            }
                            if fallback
                            else {}
                        ),
                        "semantic_reference_approved": params.get("reference_transfer")
                        == "semantic",
                    }
                ),
                plan=plan["id"],
                idx=stage["index"],
            )
        if not preview and adapter.get("quality_releases", {}).get(plan["task_spec"]["label_type"]):
            basis = adapter["validation_basis"]
            await query(
                db,
                "UPDATE plan_stages SET params=params||CAST(:pin AS jsonb) "
                "WHERE plan_id=:plan AND stage_index=:idx",
                pin=json.dumps(
                    {
                        "approved_model_revision": basis["generation_revision"]
                        if basis["generation_revision"] != "local-cv-v2"
                        else None,
                        "approved_auxiliary_revisions": basis.get("auxiliary", {}),
                        "approved_worker_implementation_sha256": basis.get(
                            "generation_implementation"
                        ),
                    }
                ),
                plan=plan["id"],
                idx=stage["index"],
            )
        if stage["adapter_id"] == "diffusers_inpaint" and not stage["params"].get("mask_asset_id"):
            if stage["index"] not in body.confirmed_regions or not stage["params"].get("region"):
                problem(
                    422, "edit_region_unconfirmed", "Review and confirm the proposed edit region"
                )
            await query(
                db,
                """UPDATE plan_stages SET params=params||CAST(:confirmed AS jsonb)
                WHERE plan_id=:pid AND stage_index=:idx""",
                pid=plan["id"],
                idx=stage["index"],
                confirmed=json.dumps(
                    {"region_confirmed": True, "region_confirmed_by": str(user["id"])}
                ),
            )
    if plan["task_spec"]["label_type"] != "classification" and (
        not get_settings().verifier_localization_enabled
        or any(
            plan["task_spec"]["label_type"]
            not in registry[stage["adapter_id"]]
            .get("operation_contract", {})
            .get("output_label_types", [])
            for stage in plan["stages"]
        )
    ):
        problem(409, "adapter_unavailable", "Enable and warm the required annotation models first")
    await query(db, "SELECT pg_advisory_xact_lock(hashtext(:wid))", wid=str(job["workspace_id"]))
    from app.platform.execution.orchestrator import settle_hold

    # Reapproval replaces the reservation; earlier spend remains charged.
    await reserve_compute_slot(db, job["workspace_id"], job["id"])
    await settle_hold(db, job)
    available = (await balance(db))["available"]
    hold = min(cap - spent, remaining * Decimal("1.25"))
    if preview:
        from app.platform.planning.planning_intelligence import candidate_cap

        preview_limit = sum(
            candidate_cap(
                min(get_settings().preview_count, s["target_outputs"]),
                s["params"].get("refinement", {}),
            )
            for s in plan["stages"]
        )
        hold = min(hold, Decimal(preview_limit))
    if hold < 1:
        problem(409, "budget_exhausted", "Increase the remaining approved budget before running")
    if available < hold:
        problem(402, "insufficient_credits", "The workspace has insufficient available credits")
    await query(
        db,
        """INSERT INTO credit_ledger(workspace_id,entry_type,amount,balance_after,job_id,
        description) VALUES (:wid,'hold',:amount,:balance,:jid,'Approved compute reservation')""",
        wid=job["workspace_id"],
        amount=-hold,
        balance=available - hold,
        jid=job["id"],
    )
    await query(
        db,
        """INSERT INTO plan_approvals(id,workspace_id,job_id,plan_id,kind,decision,
        decided_by,budget_cap_credits,acknowledged_poor_feasibility)
        VALUES (:id,:wid,:jid,:pid,CAST(:kind AS approval_kind),'approved',:user,:cap,:ack)""",
        id=uuid7(),
        wid=job["workspace_id"],
        jid=job["id"],
        pid=plan["id"],
        kind="preview" if preview else "plan",
        user=user["id"],
        cap=cap,
        ack=body.acknowledge_poor_feasibility,
    )
    await query(
        db,
        """UPDATE jobs SET approved_plan_id=:pid,budget_cap_credits=:cap,
        credits_held=:hold WHERE id=:id""",
        pid=plan["id"],
        cap=cap,
        hold=hold,
        id=job["id"],
    )
    if not preview:
        await query(db, "UPDATE plans SET status='approved' WHERE id=:id", id=plan["id"])
        await query(
            db,
            """UPDATE images SET status='superseded' WHERE job_id=:jid AND is_preview""",
            jid=job["id"],
        )
    job = await change_state(
        db,
        job,
        "preview_running" if preview else "queued",
        "user:" + str(user["id"]),
        ("Preview approved" if preview else "Plan approved")
        + ("; user reviewed request content policy" if body.policy_reviewed else ""),
    )
    await enqueue(db, job["workspace_id"], job["id"], "run", {"preview": preview})
    return job


@router.post("/jobs/{jid}/plans/{version}/approve", status_code=202)
async def approve(jid: UUID, version: int, body: Approval, db: Db, user: User):
    await resource(db, user, "jobs", jid, "editor")
    job = await locked_job(db, jid)
    plan = await one(db, "SELECT version FROM plans WHERE id=:id", id=job["current_plan_id"])
    if not plan or plan["version"] != version:
        problem(409, "stale_plan", "A newer plan exists")
    if job["approved_plan_id"] == job["current_plan_id"] and job["state"] in {
        "queued",
        "running",
        "completed",
        "finalizing",
        "awaiting_checkpoint",
        "paused_budget",
    }:
        return job
    return await approve_plan(db, user, job, body)


@router.post("/jobs/{jid}/preview", status_code=202)
async def preview(jid: UUID, db: Db, user: User, body: Approval | None = None):
    await resource(db, user, "jobs", jid, "editor")
    job = await locked_job(db, jid)
    if job["state"] != "plan_ready":
        problem(409, "invalid_state_transition", "Preview requires a ready plan")
    return await approve_plan(db, user, job, body or Approval(), True)


@router.post("/jobs/{jid}/preview/approve", status_code=202)
async def approve_preview(jid: UUID, body: Approval, db: Db, user: User):
    await resource(db, user, "jobs", jid, "editor")
    return await approve_plan(db, user, await locked_job(db, jid), body)


@router.get("/workspaces/{wid}/credits")
async def credits(wid: UUID, db: Db, user: User):
    await workspace(db, user, wid)
    return await balance(db)


@router.get("/workspaces/{wid}/credits/ledger")
async def ledger(wid: UUID, db: Db, user: User):
    await workspace(db, user, wid)
    return {
        "items": await all_rows(db, "SELECT * FROM credit_ledger ORDER BY id DESC LIMIT 200"),
        "next_cursor": None,
    }


@router.get("/workspaces/{wid}/adapters")
async def adapters(wid: UUID, db: Db, user: User):
    await workspace(db, user, wid)
    rows = await all_rows(
        db,
        """SELECT a.*,w.enabled AS configured_enabled,
        (a.enabled OR (a.id='diffusers_t2i' AND :remote)) AS enabled,
        COALESCE(w.enabled,a.enabled OR (a.id='diffusers_t2i' AND :remote)) AS workspace_enabled,
        COALESCE(w.config,'{}'::jsonb) AS config
        FROM adapters a LEFT JOIN workspace_adapter_configs w
        ON w.adapter_id=a.id AND w.workspace_id=:wid ORDER BY a.kind,a.id""",
        wid=wid,
        remote=await gpu_available(db),
    )
    generators = await generator_registry(db, wid)
    model_ready = (await verifier_status())["ready"]
    rows = [
        {
            **row,
            "enabled": model_ready,
            "workspace_enabled": model_ready and row["configured_enabled"] is not False,
        }
        if row["id"] in {"dinov2_small", "clip_b32"}
        else row
        for row in rows
    ]
    return {
        "items": [
            {
                **row,
                "enabled": generators[row["id"]]["available"],
                "workspace_enabled": generators[row["id"]]["enabled"],
                "capabilities": generators[row["id"]]["capabilities"],
                "operation_contract": generators[row["id"]]["operation_contract"],
                "quality_releases": generators[row["id"]]["quality_releases"],
                "validation_basis": generators[row["id"]]["validation_basis"],
            }
            if row["id"] in generators
            else row
            for row in rows
        ]
    }


@router.get("/workspaces/{wid}/members")
async def members(wid: UUID, db: Db, user: User):
    await workspace(db, user, wid)
    return {
        "items": await all_rows(
            db,
            """SELECT u.id,u.email,u.display_name,m.role
        FROM workspace_members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=:wid""",
            wid=wid,
        )
    }


@router.get("/me/notifications")
async def notifications(workspace_id: UUID, db: Db, user: User):
    await workspace(db, user, workspace_id)
    return {
        "items": await all_rows(
            db,
            """SELECT * FROM notifications WHERE user_id=:id
        ORDER BY created_at DESC LIMIT 100""",
            id=user["id"],
        )
    }


@router.post("/notifications/{nid}/read")
async def read_notification(nid: UUID, workspace_id: UUID, db: Db, user: User):
    await workspace(db, user, workspace_id)
    await query(
        db,
        "UPDATE notifications SET read_at=now() WHERE id=:id AND user_id=:user",
        id=nid,
        user=user["id"],
    )
    return {"message": "Notification read"}
