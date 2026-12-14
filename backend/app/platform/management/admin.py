import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import socket
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.parse import urlparse
from uuid import UUID

import httpx
from fastapi import APIRouter, BackgroundTasks, Response
from pydantic import BaseModel, EmailStr, Field
from uuid6 import uuid7

from app.core.settings import get_settings
from app.platform.generation.registry import generator_registry
from app.platform.identity.security import Db, User, token_hash, workspace
from app.platform.integrations.events import enqueue
from app.platform.persistence import storage
from app.platform.persistence.database import all_rows, one, query, set_tenant
from app.platform.review.acceptance import image_acceptance
from app.platform.shared.contracts import Contract
from app.platform.shared.errors import problem
from app.platform.verification.quality import (
    box_iou,
    mask_iou,
    pipeline_signature,
    quality_signature,
    reviewed_metrics,
)
from app.platform.verification.verification import verifier_status

router = APIRouter()


class HumanAuditRow(Contract):
    image_id: UUID
    artifact_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    human_met: bool = Field(strict=True)


class QualityReviewInput(Contract):
    adapter_id: str = Field(max_length=100)
    label_type: Literal["classification", "bbox", "mask"]
    rubric: str = Field(min_length=30, max_length=4000)
    reviews: list[HumanAuditRow] = Field(min_length=30, max_length=2000)
    approved_min_success_rate: float = Field(gt=0, le=1)
    approved_min_iou: float | None = Field(default=None, gt=0, le=1)
    independent_review: Literal[True]
    thresholds_approved: Literal[True]
    license_reviewed: Literal[True]


@router.post("/workspaces/{wid}/quality-reviews", status_code=201)
async def record_quality_review(wid: UUID, body: QualityReviewInput, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    registry = await generator_registry(db, wid)
    adapter = registry.get(body.adapter_id, {})
    basis = adapter.get("validation_basis", {})
    signature = quality_signature(body.adapter_id, basis, body.label_type)
    if not signature or body.label_type not in adapter.get("operation_contract", {}).get(
        "output_label_types", []
    ):
        problem(
            409,
            "quality_runtime_unknown",
            "Warm versioned generation and verification models before recording a release",
        )
    ids = [r.image_id for r in body.reviews]
    if len(set(ids)) != len(ids):
        problem(422, "audit_duplicate", "Each attempt can occur only once")
    images = await all_rows(
        db,
        """SELECT i.*,sr.finished_at,ps.adapter_id AS stage_adapter,
        p.task_spec->>'label_type' AS sample_label_type,p.id AS sample_plan_id,
        EXISTS(SELECT 1 FROM image_decisions d WHERE d.image_id=i.id
            AND d.actor='system' AND d.decision='accepted') AS auto_accepted FROM images i
        JOIN stage_runs sr ON sr.id=i.stage_run_id JOIN plan_stages ps ON ps.id=sr.plan_stage_id
        JOIN plans p ON p.id=ps.plan_id
        WHERE i.id=ANY(:ids) AND i.origin='generated'""",
        ids=ids,
    )
    if len(images) != len(ids) or any(
        not i["finished_at"]
        or i["stage_adapter"] != body.adapter_id
        or i["sample_label_type"] != body.label_type
        for i in images
    ):
        problem(
            422, "audit_cohort_invalid", "Use finished attempts from this workspace and operation"
        )
    cohort = await all_rows(
        db,
        "SELECT id FROM images WHERE origin='generated' AND stage_run_id=ANY(:runs)",
        runs=list({i["stage_run_id"] for i in images}),
    )
    if {i["id"] for i in cohort} != set(ids):
        problem(
            422,
            "audit_selection_bias",
            "Include all generated attempts in each selected run, including rejects",
        )
    tasks = await one(
        db,
        """SELECT count(*) FILTER(WHERE status IN ('queued','leased')) AS active,
        count(*) FILTER(WHERE status='failed') AS failed FROM gpu_tasks
        WHERE stage_run_id=ANY(:runs)""",
        runs=list({i["stage_run_id"] for i in images}),
    )
    if tasks["active"]:
        problem(409, "audit_cohort_active", "Wait for all candidate leases and retries to finish")
    failures = await image_acceptance(db, ids)
    labels = await all_rows(
        db, "SELECT * FROM labels WHERE image_id=ANY(:ids) ORDER BY version,id", ids=ids
    )
    by_id = {i["id"]: i for i in images}
    verifier_evidence = await all_rows(
        db,
        """SELECT DISTINCT ON(image_id) image_id,
        details->'models' AS models FROM verification_results WHERE image_id=ANY(:ids)
        AND check_id='V09' ORDER BY image_id,created_at DESC,id DESC""",
        ids=ids,
    )
    verifier_models = {row["image_id"]: row["models"] or {} for row in verifier_evidence}
    rows, overlaps = [], []
    for review in body.reviews:
        image = by_id[review.image_id]
        if any(
            verifier_models.get(review.image_id, {}).get(k) != basis["verification"].get(k)
            for k in ("dino_revision", "clip_revision", "implementation_sha256")
        ):
            problem(
                409,
                "audit_verifier_version_mismatch",
                "Samples must use the current actual CPU verifier implementation and models",
            )
        if image["params"].get("pipeline_signature") != pipeline_signature():
            problem(
                409,
                "audit_pipeline_changed",
                "Samples must use the current compiler/verifier implementation",
            )
        if (
            bytes(image["sha256"]).hex() != review.artifact_sha256
            or hashlib.sha256(storage.get(image["storage_key"])).hexdigest()
            != review.artifact_sha256
        ):
            problem(
                422, "audit_hash_mismatch", "A reviewed artifact does not match its recorded bytes"
            )
        if basis["generation_revision"] != "local-cv-v2":
            worker = image["params"].get("worker_evidence", {})
            if (
                worker.get("worker_implementation_sha256") != basis.get("generation_implementation")
                or worker.get("model_revision") != basis["generation_revision"]
                or not all(
                    worker.get("auxiliary_revisions", {}).get(k) == v
                    for k, v in basis.get("auxiliary", {}).items()
                )
            ):
                problem(
                    409,
                    "audit_version_mismatch",
                    "Samples must match the current immutable model revisions",
                )
        if review.human_met and failures[review.image_id]:
            problem(
                409,
                "audit_hard_checks",
                "Passing human judgments cannot waive missing or failed hard evidence",
            )
        if body.label_type != "classification":
            truth = [
                entry
                for entry in labels
                if entry["image_id"] == review.image_id and entry["is_current"]
            ]
            predicted = [
                entry
                for entry in labels
                if entry["image_id"] == review.image_id and entry["source"] == "detector"
            ]
            if not truth or any(entry["source"] != "human" for entry in truth):
                problem(
                    409,
                    "human_geometry_required",
                    "Version and confirm spatial labels before a quality release",
                )
            remaining = [entry for entry in predicted if entry["type"] == body.label_type]
            for label in [entry for entry in truth if entry["type"] == body.label_type]:
                candidates = []
                for other in remaining:
                    if other["class_id"] != label["class_id"]:
                        continue
                    overlap = (
                        mask_iou(storage.get(label["mask_key"]), storage.get(other["mask_key"]))
                        if body.label_type == "mask"
                        else box_iou(
                            [label[k] for k in ("bbox_x", "bbox_y", "bbox_w", "bbox_h")],
                            [other[k] for k in ("bbox_x", "bbox_y", "bbox_w", "bbox_h")],
                        )
                    )
                    candidates.append((overlap or 0, other))
                best = max(candidates, key=lambda pair: pair[0], default=(0, None))
                overlaps.append(best[0])
                if best[1] is not None:
                    remaining.remove(best[1])
            overlaps.extend([0] * len(remaining))
        rows.append(
            {
                "image_id": str(review.image_id),
                "artifact_sha256": review.artifact_sha256,
                "reviewer": str(user["id"]),
                "human_met": review.human_met,
                "auto_accepted": bool(image["auto_accepted"]),
            }
        )
    rate = sum(r["human_met"] for r in rows) / (len(rows) + tasks["failed"])
    if rate < body.approved_min_success_rate:
        problem(
            409,
            "quality_target_not_met",
            "Human requirement satisfaction is below the approved threshold",
        )
    if body.label_type != "classification" and (
        not body.approved_min_iou
        or len(overlaps) < 30
        or sum(overlaps) / len(overlaps) < body.approved_min_iou
    ):
        problem(
            409,
            "localization_target_not_met",
            "At least 30 actual spatial comparisons must meet the approved mean IoU",
        )
    report = {
        "rubric": body.rubric,
        "reviews": rows,
        "metrics": reviewed_metrics(rows),
        "human_success_rate": rate,
        "generation_failures": tasks["failed"],
        "candidate_attempts": len(rows) + tasks["failed"],
        "spatial_iou": overlaps,
        "basis": basis,
        "plan_ids": sorted({str(i["sample_plan_id"]) for i in images}),
        "thresholds": body.model_dump(mode="json", exclude={"reviews", "rubric"}),
        "scope": "Manual review only; no auto-acceptance or domain guarantee",
    }
    result = await one(
        db,
        """INSERT INTO quality_reviews(id,workspace_id,adapter_id,label_type,
        signature,report,reviewed_by,expires_at) VALUES (:id,:wid,:adapter,
        CAST(:label AS label_type),
        :signature,CAST(:report AS jsonb),:user,now()+interval '7 days') RETURNING id,expires_at""",
        id=uuid7(),
        wid=wid,
        adapter=body.adapter_id,
        label=body.label_type,
        signature=signature,
        report=json.dumps(report),
        user=user["id"],
    )
    return {**dict(result), "manual_full_runs_allowed": True, "auto_acceptance_validated": False}


@router.get("/workspaces/{wid}/workflows")
async def reviewed_workflows(wid: UUID, db: Db, user: User):
    """Reuse existing plans/reviews as tenant workflow memory; never auto-route by similarity."""
    await workspace(db, user, wid, "editor")
    registry = await generator_registry(db, wid)
    reviews = await all_rows(
        db,
        """SELECT * FROM quality_reviews
        WHERE revoked_at IS NULL AND expires_at>now() ORDER BY created_at DESC LIMIT 100""",
    )
    items = []
    seen = set()
    for review in reviews:
        adapter = registry.get(review["adapter_id"], {})
        signature = quality_signature(
            review["adapter_id"], adapter.get("validation_basis", {}), review["label_type"]
        )
        if signature != review["signature"]:
            continue
        for identifier in review["report"].get("plan_ids", []):
            if len(items) >= 100:
                break
            if identifier in seen:
                continue
            plan = await one(
                db,
                "SELECT id,job_id,task_spec,understanding FROM plans WHERE id=:id",
                id=UUID(identifier),
            )
            if plan:
                items.append(
                    {
                        "plan_id": plan["id"],
                        "job_id": plan["job_id"],
                        "task_spec": plan["task_spec"],
                        "review_id": review["id"],
                        "expires_at": review["expires_at"],
                        "reuse": "Clone job, then preview and approve",
                        "auto_route_validated": False,
                    }
                )
                seen.add(identifier)
    return {"items": items, "notice": "Reviewed recipes do not establish unseen-domain quality"}


@router.delete("/workspaces/{wid}/quality-reviews/{rid}", status_code=204)
async def revoke_quality_review(wid: UUID, rid: UUID, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    await query(db, "UPDATE quality_reviews SET revoked_at=now() WHERE id=:id", id=rid)


@router.get("/workspaces/{wid}/operations")
async def operations(wid: UUID, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    return {
        "jobs": await all_rows(
            db, "SELECT state,count(*) AS count FROM jobs WHERE deleted_at IS NULL GROUP BY state"
        ),
        "outbox": await one(
            db,
            """SELECT count(*) FILTER(WHERE published_at IS NULL) AS pending,
            min(created_at) FILTER(WHERE published_at IS NULL) AS oldest_pending
            FROM task_outbox""",
        ),
        "inference": await all_rows(
            db,
            """SELECT purpose,evidence->>'status' AS status,count(*) AS count
            FROM inference_records GROUP BY purpose,evidence->>'status'""",
        ),
        "gpu_workers": await all_rows(
            db,
            """SELECT id,name,last_seen_at,expires_at,revoked_at,capabilities
            FROM gpu_workers ORDER BY last_seen_at DESC NULLS LAST""",
        ),
        "verification": await verifier_status(db),
        "notice": "Tenant-scoped measurements; no throughput or quality guarantee inferred",
    }


class AnnotationWarmup(BaseModel):
    label_type: str
    acknowledge_experimental: bool = False


@router.post("/workspaces/{wid}/annotations/warmup", status_code=202)
async def warmup_annotations(wid: UUID, body: AnnotationWarmup, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    settings = get_settings()
    if not settings.verifier_localization_enabled or not body.acknowledge_experimental:
        problem(
            409,
            "annotation_setup_required",
            "Enable localization and acknowledge experimental models",
        )
    if body.label_type not in {"bbox", "mask"}:
        problem(422, "validation_failed", "Choose bbox or mask")
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.post(
                settings.verifier_url + "/localize/warmup/" + body.label_type
            )
            response.raise_for_status()
            return response.json()
    except httpx.HTTPError:
        problem(
            503,
            "annotation_models_unavailable",
            "CPU annotation service is not enabled or reachable",
        )


@router.get("/workspaces/{wid}/metrics/prometheus")
async def prometheus_metrics(wid: UUID, db: Db, user: User):
    """Authenticated tenant snapshot; no fabricated process-global counters or costs."""
    await workspace(db, user, wid, "admin")
    lines = ["# FABLIS tenant snapshot; quality and external prices may be unknown"]

    def emit(name, value, **labels):
        suffix = (
            "{" + ",".join(f"{k}={json.dumps(str(v))}" for k, v in labels.items()) + "}"
            if labels
            else ""
        )
        lines.append(f"fablis_{name}{suffix} {value}")

    for row in await all_rows(
        db, "SELECT state,count(*) AS n FROM jobs WHERE deleted_at IS NULL GROUP BY state"
    ):
        emit("jobs_by_state", row["n"], state=row["state"])
    for row in await all_rows(
        db,
        """SELECT check_id,count(*) AS n,
        count(*) FILTER(WHERE outcome IN ('fail','error')) AS failed,
        sum(duration_ms)/1000.0 AS seconds,count(duration_ms) AS timed
        FROM verification_results WHERE created_at>now()-interval '7 days' GROUP BY check_id""",
    ):
        emit("verifier_results_7d", row["n"], check_id=row["check_id"])
        emit("verifier_failures_7d", row["failed"], check_id=row["check_id"])
        if row["timed"]:
            emit("verifier_duration_seconds_7d_sum", row["seconds"], check_id=row["check_id"])
            emit("verifier_duration_seconds_7d_count", row["timed"], check_id=row["check_id"])
    ledger = await one(
        db, "SELECT COALESCE(-sum(amount),0) AS spent FROM credit_ledger WHERE entry_type='debit'"
    )
    emit("credits_debited_total", ledger["spent"])
    pending = await one(db, "SELECT count(*) AS n FROM task_outbox WHERE published_at IS NULL")
    emit("outbox_pending", pending["n"])
    reviews = await one(db, "SELECT count(*) AS n FROM review_items WHERE status='open'")
    emit("review_open_items", reviews["n"])
    return Response(
        "\n".join(lines) + "\n",
        media_type="text/plain; version=0.0.4",
        headers={"Cache-Control": "no-store"},
    )


class WorkspaceSettings(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    settings: dict | None = None


@router.patch("/workspaces/{wid}")
async def update_workspace(wid: UUID, body: WorkspaceSettings, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    if body.name is not None:
        await query(db, "UPDATE workspaces SET name=:name WHERE id=:id", name=body.name, id=wid)
    if body.settings is not None:
        allowed = {"default_quality_level", "review_enabled", "approval_requires_admin_above"}
        if set(body.settings) - allowed:
            problem(422, "validation_failed", "Unsupported workspace setting")
        if "review_enabled" in body.settings and type(body.settings["review_enabled"]) is not bool:
            problem(422, "validation_failed", "review_enabled must be a boolean")
        if "default_quality_level" in body.settings and body.settings[
            "default_quality_level"
        ] not in {"fast", "balanced", "strict"}:
            problem(422, "validation_failed", "Unknown default quality level")
        await query(
            db,
            "UPDATE workspaces SET settings=settings||CAST(:settings AS jsonb) WHERE id=:id",
            settings=json.dumps(body.settings),
            id=wid,
        )
    return await one(db, "SELECT * FROM workspaces WHERE id=:id", id=wid)


@router.delete("/workspaces/{wid}", status_code=204)
async def delete_workspace(wid: UUID, db: Db, user: User):
    if user.get("api_key_workspace_id"):
        problem(403, "forbidden", "Workspace deletion requires a browser session")
    await workspace(db, user, wid, "owner")
    await query(db, "SELECT id FROM workspaces WHERE id=:id FOR UPDATE", id=wid)
    active = await one(
        db,
        """SELECT id FROM jobs WHERE deleted_at IS NULL
        AND (state IN ('planning','queued','running','preview_running','finalizing')
            OR credits_held>0) LIMIT 1""",
    )
    if active:
        problem(409, "workspace_busy", "Stop active jobs and release compute holds first")
    await query(db, "UPDATE api_keys SET revoked_at=now() WHERE revoked_at IS NULL")
    await query(db, "UPDATE gpu_workers SET revoked_at=now() WHERE revoked_at IS NULL")
    await query(db, "UPDATE webhook_endpoints SET enabled=false WHERE enabled")
    await query(db, "UPDATE workspaces SET deleted_at=now() WHERE id=:id", id=wid)


@router.post("/me/notifications/read-all")
async def read_all_notifications(workspace_id: UUID, db: Db, user: User):
    await workspace(db, user, workspace_id)
    result = await query(
        db,
        """UPDATE notifications SET read_at=now()
        WHERE user_id=:user AND read_at IS NULL""",
        user=user["id"],
    )
    return {"message": "Notifications read", "updated": result.rowcount}


class KeyInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    scopes: list[str]


@router.get("/workspaces/{wid}/api-keys")
async def api_keys(wid: UUID, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    return {
        "items": await all_rows(
            db,
            """SELECT id,name,key_prefix,scopes,last_used_at,
        expires_at,created_at FROM api_keys WHERE revoked_at IS NULL ORDER BY created_at DESC""",
        )
    }


@router.post("/workspaces/{wid}/api-keys", status_code=201)
async def create_key(wid: UUID, body: KeyInput, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    if not body.scopes or set(body.scopes) - {"jobs:read", "jobs:write", "exports:read"}:
        problem(422, "validation_failed", "Choose jobs:read, jobs:write, or exports:read")
    prefix = "dl_live_" + secrets.token_hex(4)
    secret = prefix + "_" + secrets.token_urlsafe(32)
    row = await one(
        db,
        """INSERT INTO api_keys(id,workspace_id,name,key_prefix,key_hash,scopes,created_by)
        VALUES (:id,:wid,:name,:prefix,:hash,:scopes,:user) RETURNING id,name,key_prefix,scopes""",
        id=uuid7(),
        wid=wid,
        name=body.name,
        prefix=prefix,
        hash=token_hash(secret),
        scopes=body.scopes,
        user=user["id"],
    )
    return {**row, "secret": secret}


@router.delete("/workspaces/{wid}/api-keys/{kid}")
async def revoke_key(wid: UUID, kid: UUID, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    await query(db, "UPDATE api_keys SET revoked_at=now() WHERE id=:id", id=kid)
    return {"message": "API key revoked"}


class RoleInput(BaseModel):
    role: str


class InvitationInput(BaseModel):
    email: EmailStr
    role: str = "viewer"


class InvitationAcceptance(BaseModel):
    workspace_id: UUID
    token: str = Field(min_length=32, max_length=200)


@router.get("/workspaces/{wid}/invitations")
async def invitations(wid: UUID, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    return {
        "items": await all_rows(
            db,
            """SELECT id,email,role,expires_at,accepted_at
        FROM workspace_invitations WHERE expires_at>now() AND accepted_at IS NULL
        ORDER BY created_at""",
        )
    }


@router.post("/workspaces/{wid}/invitations", status_code=201)
async def invite(wid: UUID, body: InvitationInput, db: Db, user: User, tasks: BackgroundTasks):
    from app.platform.identity.auth import send_local_email

    await workspace(db, user, wid, "admin")
    if body.role not in {"viewer", "editor", "admin"}:
        problem(
            422, "invalid_role", "Invite an admin, editor or viewer; ownership uses member settings"
        )
    token = secrets.token_urlsafe(32)
    await query(db, "SELECT id FROM workspaces WHERE id=:id FOR UPDATE", id=wid)
    await query(
        db,
        """UPDATE workspace_invitations SET expires_at=now()
        WHERE email=:email AND accepted_at IS NULL""",
        email=str(body.email),
    )
    row = await one(
        db,
        """INSERT INTO workspace_invitations(id,workspace_id,email,role,token_hash,
        invited_by,expires_at) VALUES (:id,:wid,:email,CAST(:role AS workspace_role),
        :hash,:user,:expires)
        RETURNING id,email,role,expires_at""",
        id=uuid7(),
        wid=wid,
        email=str(body.email),
        role=body.role,
        hash=token_hash(token),
        user=user["id"],
        expires=datetime.now(UTC) + timedelta(days=7),
    )
    link = (
        os.environ.get("APP_ORIGIN", "http://localhost:3000")
        + f"/invite?workspace={wid}&token={token}"
    )
    tasks.add_task(send_local_email, str(body.email), "Join a FABLIS workspace", link)
    return row


@router.delete("/workspaces/{wid}/invitations/{iid}", status_code=204)
async def revoke_invite(wid: UUID, iid: UUID, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    await query(db, "UPDATE workspace_invitations SET expires_at=now() WHERE id=:id", id=iid)


@router.post("/invitations/accept")
async def accept_invitation(body: InvitationAcceptance, db: Db, user: User):
    identity = await one(
        db, "SELECT email,email_verified_at FROM users WHERE id=:id", id=user["id"]
    )
    if not identity or not identity["email_verified_at"]:
        problem(403, "email_verification_required", "Verify the invited email before joining")
    await set_tenant(db, body.workspace_id)
    invitation = await one(
        db,
        """SELECT * FROM workspace_invitations WHERE workspace_id=:wid
        AND token_hash=:hash AND email=:email AND expires_at>now()
        AND accepted_at IS NULL FOR UPDATE""",
        wid=body.workspace_id,
        hash=token_hash(body.token),
        email=identity["email"],
    )
    if not invitation:
        problem(
            404, "invitation_invalid", "Invitation is expired, revoked or belongs to another email"
        )
    await query(
        db,
        """INSERT INTO workspace_members(workspace_id,user_id,role,invited_by)
        VALUES (:wid,:user,CAST(:role AS workspace_role),:inviter)
        ON CONFLICT(workspace_id,user_id) DO NOTHING""",
        wid=body.workspace_id,
        user=user["id"],
        role=invitation["role"],
        inviter=invitation["invited_by"],
    )
    await query(
        db, "UPDATE workspace_invitations SET accepted_at=now() WHERE id=:id", id=invitation["id"]
    )
    return {"workspace_id": body.workspace_id, "status": "joined"}


@router.patch("/workspaces/{wid}/members/{uid}")
async def change_role(wid: UUID, uid: UUID, body: RoleInput, db: Db, user: User):
    member = await workspace(db, user, wid, "admin")
    if body.role not in {"owner", "admin", "editor", "viewer"}:
        problem(422, "validation_failed", "Unknown workspace role")
    await query(db, "SELECT id FROM workspaces WHERE id=:id FOR UPDATE", id=wid)
    target = await one(db, "SELECT role FROM workspace_members WHERE user_id=:id", id=uid)
    if not target:
        problem(404, "not_found", "Member not found")
    if (body.role == "owner" or target["role"] == "owner") and member["role"] != "owner":
        problem(403, "forbidden", "Only owners can change ownership")
    if target["role"] == "owner" and body.role != "owner":
        owners = (
            await query(db, "SELECT count(*) FROM workspace_members WHERE role='owner'")
        ).scalar()
        if owners <= 1:
            problem(409, "last_owner", "Add another owner before changing the last owner")
    await query(
        db,
        "UPDATE workspace_members SET role=CAST(:role AS workspace_role) WHERE user_id=:id",
        role=body.role,
        id=uid,
    )
    return {"message": "Member role updated"}


@router.delete("/workspaces/{wid}/members/{uid}", status_code=204)
async def remove_member(wid: UUID, uid: UUID, db: Db, user: User):
    member = await workspace(db, user, wid, "admin")
    await query(db, "SELECT id FROM workspaces WHERE id=:id FOR UPDATE", id=wid)
    target = await one(db, "SELECT role FROM workspace_members WHERE user_id=:id", id=uid)
    if not target:
        problem(404, "not_found", "Member not found")
    if target["role"] == "owner":
        if member["role"] != "owner":
            problem(403, "forbidden", "Only owners can remove another owner")
        owners = await one(db, "SELECT count(*) AS n FROM workspace_members WHERE role='owner'")
        if owners["n"] <= 1:
            problem(409, "last_owner", "Add another owner before removing the last owner")
    await query(
        db,
        "UPDATE api_keys SET revoked_at=now() WHERE created_by=:user AND revoked_at IS NULL",
        user=uid,
    )
    await query(db, "DELETE FROM workspace_members WHERE user_id=:id", id=uid)


class AdapterInput(BaseModel):
    enabled: bool
    config: dict = Field(default_factory=dict)


@router.patch("/workspaces/{wid}/adapters/{aid}")
async def configure_adapter(wid: UUID, aid: str, body: AdapterInput, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    adapter = await one(db, "SELECT * FROM adapters WHERE id=:id", id=aid)
    if not adapter:
        problem(404, "not_found", "Adapter not found")
    registry = await generator_registry(db, wid)
    ready = adapter["enabled"] or (aid in registry and registry[aid]["available"])
    if aid in {"dinov2_small", "clip_b32"}:
        ready = (await verifier_status())["ready"]
    if body.enabled and not ready:
        problem(409, "adapter_unavailable", "Connect the model worker before enabling this adapter")
    forbidden = {"api_key", "token", "secret", "password"}
    if any(any(word in key.lower() for word in forbidden) for key in body.config):
        problem(422, "validation_failed", "Adapter secrets must use server-side secret references")
    await query(
        db,
        """INSERT INTO workspace_adapter_configs(workspace_id,adapter_id,enabled,config)
        VALUES (:wid,:aid,:enabled,CAST(:config AS jsonb)) ON CONFLICT(workspace_id,adapter_id)
        DO UPDATE SET enabled=excluded.enabled,config=excluded.config,updated_at=now()""",
        wid=wid,
        aid=aid,
        enabled=body.enabled,
        config=json.dumps(body.config),
    )
    return {"message": "Adapter settings updated"}


def webhook_secret(identifier):
    return hmac.new(
        get_settings().jwt_secret.encode(), str(identifier).encode(), hashlib.sha256
    ).hexdigest()


def validate_webhook_url(url):
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        problem(422, "validation_failed", "Use an HTTPS webhook URL without embedded credentials")
    try:
        addresses = socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM)
        if any(not ipaddress.ip_address(record[4][0]).is_global for record in addresses):
            problem(422, "validation_failed", "Webhook destinations must use public IP addresses")
    except socket.gaierror:
        problem(422, "validation_failed", "Webhook hostname cannot be resolved")


WEBHOOK_EVENTS = {
    "job.plan_ready",
    "job.needs_input",
    "job.preview_ready",
    "job.awaiting_checkpoint",
    "job.paused_budget",
    "job.completed",
    "job.failed",
    "export.ready",
}


class WebhookInput(BaseModel):
    url: str
    events: list[str] = Field(min_length=1)


@router.get("/workspaces/{wid}/webhooks")
async def webhooks(wid: UUID, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    return {
        "items": await all_rows(
            db,
            """SELECT id,url,events,enabled,created_at
        FROM webhook_endpoints ORDER BY created_at DESC""",
        )
    }


@router.post("/workspaces/{wid}/webhooks", status_code=201)
async def create_webhook(wid: UUID, body: WebhookInput, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    validate_webhook_url(body.url)
    if set(body.events) - WEBHOOK_EVENTS:
        problem(422, "validation_failed", "Unsupported webhook event")
    eid = uuid7()
    row = await one(
        db,
        """INSERT INTO webhook_endpoints(id,workspace_id,url,events,secret_ref,created_by)
        VALUES (:id,:wid,:url,:events,:ref,:user) RETURNING id,url,events,enabled""",
        id=eid,
        wid=wid,
        url=body.url,
        events=body.events,
        ref="derived:hmac:" + str(eid),
        user=user["id"],
    )
    return {**row, "secret": webhook_secret(eid)}


class WebhookPatch(BaseModel):
    url: str | None = None
    events: list[str] | None = Field(default=None, min_length=1)
    enabled: bool | None = None


async def managed_webhook(db, user, wid, eid):
    await workspace(db, user, wid, "admin")
    row = await one(db, "SELECT * FROM webhook_endpoints WHERE id=:id", id=eid)
    if not row:
        problem(404, "not_found", "Webhook not found")
    return row


@router.patch("/workspaces/{wid}/webhooks/{eid}")
async def update_webhook(wid: UUID, eid: UUID, body: WebhookPatch, db: Db, user: User):
    current = await managed_webhook(db, user, wid, eid)
    changes = body.model_dump(exclude_none=True)
    if not changes:
        problem(422, "validation_failed", "Specify a webhook setting to update")
    if body.url is not None or body.enabled:
        validate_webhook_url(body.url or current["url"])
    if body.events is not None and set(body.events) - WEBHOOK_EVENTS:
        problem(422, "validation_failed", "Unsupported webhook event")
    return await one(
        db,
        """UPDATE webhook_endpoints SET url=COALESCE(:url,url),
        events=COALESCE(:events,events),enabled=COALESCE(:enabled,enabled)
        WHERE id=:id RETURNING id,url,events,enabled,created_at""",
        id=eid,
        url=body.url,
        events=body.events,
        enabled=body.enabled,
    )


@router.get("/workspaces/{wid}/webhooks/{eid}/deliveries")
async def webhook_deliveries(wid: UUID, eid: UUID, db: Db, user: User):
    await managed_webhook(db, user, wid, eid)
    return {
        "items": await all_rows(
            db,
            """SELECT id,event_id,event_type,status,attempts,
        next_attempt_at,last_status_code,last_error,created_at FROM webhook_deliveries
        WHERE endpoint_id=:id ORDER BY created_at DESC,id DESC LIMIT 100""",
            id=eid,
        )
    }


@router.post("/workspaces/{wid}/webhooks/{eid}/test", status_code=202)
async def test_webhook(wid: UUID, eid: UUID, db: Db, user: User):
    endpoint = await managed_webhook(db, user, wid, eid)
    if not endpoint["enabled"]:
        problem(409, "webhook_disabled", "Enable this webhook before requesting a test")
    validate_webhook_url(endpoint["url"])
    identifier, event_id = uuid7(), uuid7()
    await query(
        db,
        """INSERT INTO webhook_deliveries(id,workspace_id,endpoint_id,
        event_id,event_type,payload) VALUES (:id,:wid,:endpoint,:event,'webhook.test',
        CAST(:payload AS jsonb))""",
        id=identifier,
        wid=wid,
        endpoint=eid,
        event=event_id,
        payload=json.dumps({"event": "webhook.test", "workspace_id": str(wid), "test": True}),
    )
    await enqueue(db, wid, None, "webhook", {"delivery_id": str(identifier)})
    return {"id": identifier, "status": "pending"}


@router.delete("/workspaces/{wid}/webhooks/{eid}")
async def delete_webhook(wid: UUID, eid: UUID, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    await query(db, "UPDATE webhook_endpoints SET enabled=false WHERE id=:id", id=eid)
    return {"message": "Webhook disabled"}
