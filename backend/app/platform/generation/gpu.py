"""Development pull workers: tenant isolation, signed requests and renewable leases."""

import asyncio
import base64
import hashlib
import hmac
import io
import json
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid5

import jwt
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, Request
from PIL import Image
from pydantic import Field, ValidationError, model_validator
from uuid6 import uuid7

from app.core.settings import get_settings
from app.platform.annotation.annotations import binary_mask
from app.platform.generation import cloudflare_images
from app.platform.identity.security import Db, User, token_hash, workspace
from app.platform.integrations.events import enqueue, locked_job
from app.platform.persistence import storage
from app.platform.persistence.database import all_rows, one, query, set_tenant
from app.platform.shared.contracts import Contract
from app.platform.shared.errors import problem
from app.platform.verification.quality import pipeline_signature

router = APIRouter()


def enabled():
    settings = get_settings()
    if not settings.gpu_enabled or settings.environment not in {"development", "test"}:
        problem(404, "not_found", "Development GPU workers are disabled")
    return settings


def signature(token, timestamp, nonce, method, path, body):
    message = "\n".join(
        (str(timestamp), str(nonce), method, path, hashlib.sha256(body).hexdigest())
    )
    return hmac.new(token.encode(), message.encode(), hashlib.sha256).hexdigest()


class WorkerInput(Contract):
    name: str = Field(min_length=1, max_length=100)
    models: list[str] = Field(min_length=1, max_length=10)
    ttl_hours: int = Field(default=12, ge=1, le=24)


@router.post("/workspaces/{wid}/gpu-workers", status_code=201)
async def provision(wid: UUID, body: WorkerInput, db: Db, user: User):
    settings = enabled()
    await workspace(db, user, wid, "admin")
    if set(body.models) - set(settings.gpu_allowed_models):
        problem(422, "validation_failed", "Worker models must be in FABLIS_GPU_ALLOWED_MODELS")
    identifier, now = uuid7(), datetime.now(UTC)
    expires = now + timedelta(hours=body.ttl_hours)
    token = jwt.encode(
        {
            "sub": str(identifier),
            "wid": str(wid),
            "aud": "gpu-worker",
            "iat": now,
            "exp": expires,
            "jti": secrets.token_hex(16),
        },
        settings.jwt_secret,
        algorithm="HS256",
    )
    enrollment = jwt.encode(
        {
            "sub": str(identifier),
            "wid": str(wid),
            "aud": "gpu-enrollment",
            "exp": now + timedelta(minutes=30),
            "jti": secrets.token_hex(16),
        },
        settings.jwt_secret,
        algorithm="HS256",
    )
    await query(
        db,
        """INSERT INTO gpu_workers(id,workspace_id,name,provider,models,
        token_hash,expires_at,enrollment_hash) VALUES (:id,:wid,:name,:provider,
        CAST(:models AS jsonb),:hash,:exp,:enrollment)""",
        id=identifier,
        wid=wid,
        name=body.name,
        provider=settings.gpu_provider,
        models=json.dumps(body.models),
        hash=token_hash(token),
        exp=expires,
        enrollment=token_hash(enrollment),
    )
    return {
        "id": identifier,
        "token": token,
        "enrollment_code": enrollment,
        "expires_at": expires,
        "provider": settings.gpu_provider,
    }


@router.get("/workspaces/{wid}/gpu-workers")
async def workers(wid: UUID, db: Db, user: User):
    await workspace(db, user, wid)
    settings = get_settings()
    return {
        "enabled": settings.gpu_enabled and settings.environment in {"development", "test"},
        "provider": settings.gpu_provider,
        "allowed_models": settings.gpu_allowed_models,
        "items": await all_rows(
            db,
            """SELECT id,name,provider,models,expires_at,
        last_seen_at,revoked_at FROM gpu_workers ORDER BY created_at DESC""",
        ),
    }


@router.delete("/workspaces/{wid}/gpu-workers/{worker_id}", status_code=204)
async def revoke(wid: UUID, worker_id: UUID, db: Db, user: User):
    await workspace(db, user, wid, "admin")
    await query(db, "UPDATE gpu_workers SET revoked_at=now() WHERE id=:id", id=worker_id)


async def worker_identity(request: Request, db: Db):
    enabled()
    token = request.headers.get("Authorization", "").removeprefix("Bearer ")
    try:
        claims = jwt.decode(
            token,
            get_settings().jwt_secret,
            algorithms=["HS256"],
            audience="gpu-worker",
            options={"require": ["sub", "wid", "exp"]},
        )
        wid, identifier = UUID(claims["wid"]), UUID(claims["sub"])
        timestamp = int(request.headers["X-Worker-Timestamp"])
        nonce = UUID(request.headers["X-Worker-Nonce"])
    except (jwt.PyJWTError, ValueError, KeyError):
        problem(401, "invalid_worker", "Invalid worker credentials or signature headers")
    if abs(time.time() - timestamp) > 60:
        problem(401, "expired_signature", "Worker clock differs by more than 60 seconds")
    expected = signature(
        token, timestamp, nonce, request.method, request.url.path, await request.body()
    )
    if not hmac.compare_digest(expected, request.headers.get("X-Worker-Signature", "")):
        problem(401, "invalid_signature", "Worker signature is invalid")
    await set_tenant(db, wid)
    worker = await one(
        db,
        """SELECT * FROM gpu_workers WHERE id=:id AND revoked_at IS NULL
        AND expires_at>now() AND token_hash=:hash""",
        id=identifier,
        hash=token_hash(token),
    )
    if not worker:
        problem(401, "invalid_worker", "Worker credentials expired or were revoked")
    await query(db, "DELETE FROM gpu_request_nonces WHERE created_at<now()-interval '2 minutes'")
    inserted = await one(
        db,
        """INSERT INTO gpu_request_nonces(workspace_id,worker_id,nonce)
        VALUES (:wid,:id,:nonce) ON CONFLICT DO NOTHING RETURNING nonce""",
        wid=wid,
        id=identifier,
        nonce=nonce,
    )
    if not inserted:
        problem(409, "replayed_request", "Worker request was already processed")
    await query(db, "UPDATE gpu_workers SET last_seen_at=now() WHERE id=:id", id=identifier)
    return worker


Worker = Annotated[dict, Depends(worker_identity)]


class Enrollment(Contract):
    code: str = Field(min_length=1, max_length=2000)


@router.post("/internal/gpu/enroll")
async def enroll(body: Enrollment, db: Db):
    settings = enabled()
    try:
        claims = jwt.decode(
            body.code,
            settings.jwt_secret,
            algorithms=["HS256"],
            audience="gpu-enrollment",
            options={"require": ["sub", "wid", "exp", "jti"]},
        )
        wid, identifier = UUID(claims["wid"]), UUID(claims["sub"])
    except (jwt.PyJWTError, ValueError, KeyError):
        problem(401, "invalid_enrollment", "Notebook enrollment code is invalid or expired")
    await set_tenant(db, wid)
    worker = await one(
        db,
        """SELECT * FROM gpu_workers WHERE id=:id
        AND enrollment_hash=:hash AND revoked_at IS NULL AND expires_at>now() FOR UPDATE""",
        id=identifier,
        hash=token_hash(body.code),
    )
    if not worker:
        problem(401, "invalid_enrollment", "Notebook enrollment code was used or revoked")
    token = jwt.encode(
        {
            "sub": str(identifier),
            "wid": str(wid),
            "aud": "gpu-worker",
            "iat": datetime.now(UTC),
            "exp": worker["expires_at"],
            "jti": secrets.token_hex(16),
        },
        settings.jwt_secret,
        algorithm="HS256",
    )
    await query(
        db,
        "UPDATE gpu_workers SET token_hash=:hash,enrollment_hash=NULL WHERE id=:id",
        hash=token_hash(token),
        id=identifier,
    )
    return {"token": token}


async def available(db, model=None, operation="text_to_image"):
    settings = get_settings()
    if (
        not settings.gpu_enabled
        or settings.environment not in {"development", "test"}
        or not settings.gpu_allowed_models
        or (model is not None and model not in settings.gpu_allowed_models)
    ):
        return False
    return bool(
        await one(
            db,
            """SELECT id FROM gpu_workers WHERE revoked_at IS NULL
        AND provider=:provider AND expires_at>now() AND last_seen_at>now()-interval '2 minutes'
        AND models @> CAST(:models AS jsonb)
        AND capabilities->'operations' @> CAST(:operations AS jsonb) LIMIT 1""",
            provider=settings.gpu_provider,
            models=json.dumps([model or settings.gpu_allowed_models[0]]),
            operations=json.dumps([operation]),
        )
    )


class ModelManifest(Contract):
    model_revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{40}$")
    worker_implementation_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    auxiliary_revisions: dict[str, Annotated[str, Field(pattern=r"^[a-f0-9]{40}$")]] = Field(
        default_factory=dict, max_length=2
    )

    @model_validator(mode="after")
    def known_auxiliary_models(self):
        if set(self.auxiliary_revisions) - {
            "h94/IP-Adapter",
            "diffusers/controlnet-canny-sdxl-1.0",
        }:
            raise ValueError("Auxiliary model is not allowlisted")
        return self


@router.post("/internal/gpu/claim")
async def claim(db: Db, worker: Worker, body: dict | None = None):
    settings = enabled()
    body = body or {}
    try:
        manifest = ModelManifest.model_validate(
            {key: body[key] for key in ModelManifest.model_fields if key in body}
        )
    except ValidationError:
        problem(422, "invalid_capabilities", "Use immutable allowlisted model revisions")
    operations = body.get("operations", ["text_to_image"])
    if (
        not isinstance(operations, list)
        or not operations
        or len(operations) > 5
        or not all(isinstance(operation, str) for operation in operations)
        or set(operations)
        - {"text_to_image", "image_to_image", "inpaint", "ip_adapter", "controlnet_canny"}
        or body.get("protocol_version", 1) not in {1, 2}
    ):
        problem(422, "invalid_capabilities", "Unsupported worker operation manifest")
    if body.get("protocol_version", 1) == 1 and operations != ["text_to_image"]:
        problem(422, "invalid_capabilities", "Conditioning requires worker protocol 2")
    loaded = body.get("loaded_operations", [])
    if (
        not isinstance(loaded, list)
        or any(not isinstance(x, str) for x in loaded)
        or set(loaded) - set(operations)
    ):
        problem(
            422,
            "invalid_capabilities",
            "Loaded operations must be a subset of supported operations",
        )
    await query(
        db,
        "UPDATE gpu_workers SET capabilities=CAST(:caps AS jsonb) WHERE id=:id",
        id=worker["id"],
        caps=json.dumps(
            {
                "protocol_version": body.get("protocol_version", 1),
                "loaded_operations": loaded,
                "loading_status_reported": "loaded_operations" in body,
                "operations": operations,
                **manifest.model_dump(),
            }
        ),
    )
    # Exhausted expired leases fail explicitly and wake the orchestrator. SKIP LOCKED
    # allows multiple workers without assigning the same candidate twice.
    expired = await all_rows(
        db,
        """SELECT t.* FROM gpu_tasks t JOIN jobs j ON j.id=t.job_id
        WHERE t.provider=:provider AND t.status='leased' AND t.lease_expires_at<now()
        AND t.attempts>=:attempts AND j.state IN ('running','preview_running')
        FOR UPDATE OF t SKIP LOCKED""",
        provider=worker["provider"],
        attempts=settings.gpu_max_attempts,
    )
    for task in expired:
        await query(
            db,
            "UPDATE gpu_tasks SET status='failed',error='Lease attempts exhausted' WHERE id=:id",
            id=task["id"],
        )
        await enqueue(
            db, task["workspace_id"], task["job_id"], "run", {"preview": task["request"]["preview"]}
        )
    task = await one(
        db,
        """SELECT t.* FROM gpu_tasks t JOIN jobs j ON j.id=t.job_id
        JOIN stage_runs s ON s.id=t.stage_run_id
        WHERE t.provider=:provider AND t.model=ANY(CAST(:models AS text[]))
        AND COALESCE(t.request->>'operation','text_to_image')=ANY(CAST(:operations AS text[]))
        AND (t.request->>'required_model_revision' IS NULL
            OR t.request->>'required_model_revision'=:revision)
        AND (t.request->>'required_worker_implementation_sha256' IS NULL
            OR t.request->>'required_worker_implementation_sha256'=:implementation)
        AND CAST(:auxiliary AS jsonb) @>
            COALESCE(t.request->'required_auxiliary_revisions','{}'::jsonb)
        AND (t.status='queued' OR (t.status='leased' AND t.lease_expires_at<now()))
        AND t.attempts<:attempts AND j.state IN ('running','preview_running')
        AND s.plan_stage_id IN (SELECT id FROM plan_stages WHERE plan_id=j.approved_plan_id)
        ORDER BY t.created_at LIMIT 1 FOR UPDATE OF t SKIP LOCKED""",
        provider=worker["provider"],
        models=list(set(worker["models"]) & set(settings.gpu_allowed_models)),
        operations=operations,
        attempts=settings.gpu_max_attempts,
        revision=manifest.model_revision,
        implementation=manifest.worker_implementation_sha256,
        auxiliary=json.dumps(manifest.auxiliary_revisions),
    )
    if not task:
        return {"task": None}
    lease = uuid7()
    await query(
        db,
        """UPDATE gpu_tasks SET status='leased',worker_id=:worker,lease_id=:lease,
        attempts=attempts+1,lease_expires_at=now()+make_interval(secs=>:seconds)
        WHERE id=:id""",
        worker=worker["id"],
        lease=lease,
        seconds=settings.gpu_lease_seconds,
        id=task["id"],
    )
    key = output_key(task, lease)
    payload = dict(task["request"])
    for name in ("image", "mask"):
        storage_key = payload.pop(name + "_key", None)
        if storage_key:
            payload[name + "_base64"] = base64.b64encode(
                await asyncio.to_thread(storage.get, storage_key)
            ).decode()
    return {
        "task": {
            "id": task["id"],
            "lease_id": lease,
            "model": task["model"],
            "request": payload,
            "lease_seconds": settings.gpu_lease_seconds,
            "upload_url": storage.url(key, "put_object", "image/png"),
            "upload_proof": upload_proof(worker, task["id"], lease),
        }
    }


def output_key(task, lease):
    return f"{task['workspace_id']}/gpu/{task['id']}/{lease}.png"


def upload_proof(worker, task_id, lease_id):
    return hmac.new(
        bytes(worker["token_hash"]), f"{task_id}:{lease_id}".encode(), hashlib.sha256
    ).hexdigest()


class UploadAuthorization(Contract):
    workspace_id: UUID
    task_id: UUID
    lease_id: UUID
    proof: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/internal/gpu/uploads/authorize")
async def authorize_upload(body: UploadAuthorization, db: Db):
    enabled()
    await set_tenant(db, body.workspace_id)
    task = await one(
        db,
        """SELECT t.id,t.lease_id,w.token_hash FROM gpu_tasks t
        JOIN gpu_workers w ON w.id=t.worker_id JOIN jobs j ON j.id=t.job_id
        WHERE t.id=:id AND t.lease_id=:lease AND t.status='leased'
        AND t.lease_expires_at>now() AND w.revoked_at IS NULL AND w.expires_at>now()
        AND j.state IN ('running','preview_running') AND j.deleted_at IS NULL""",
        id=body.task_id,
        lease=body.lease_id,
    )
    if not task or not hmac.compare_digest(
        upload_proof(task, body.task_id, body.lease_id), body.proof
    ):
        problem(403, "invalid_upload", "Upload is not authorized by an active worker lease")
    return {"authorized": True}


class Lease(Contract):
    lease_id: UUID


class GenerationParameters(Contract):
    checkpoint: str = Field(max_length=200)
    scheduler: str = Field(max_length=128)
    seed: int = Field(ge=0, lt=2**32, strict=True)
    steps: int = Field(ge=10, le=60, strict=True)
    guidance: float = Field(ge=1, le=15)
    width: int = Field(ge=512, le=1024, strict=True)
    height: int = Field(ge=512, le=1024, strict=True)
    strength: float | None = Field(default=None, ge=0.05, le=0.95)


class Completion(Lease, ModelManifest):
    generation_parameters: GenerationParameters | None = None
    status: Literal["completed", "transient_error", "permanent_error"] = "completed"
    error_code: (
        Literal["worker_out_of_memory", "transport_error", "runtime_error", "invalid_input"] | None
    ) = None
    worker_version: str | None = Field(default=None, max_length=60)


async def leased_task(db, worker, task_id, lease, allow_completed=False):
    task = await one(db, "SELECT * FROM gpu_tasks WHERE id=:id FOR UPDATE", id=task_id)
    if (
        not task
        or task["worker_id"] != worker["id"]
        or task["lease_id"] != lease
        or task["status"] not in ({"leased", "completed"} if allow_completed else {"leased"})
    ):
        problem(409, "stale_lease", "Worker no longer owns this task")
    if task["status"] != "completed" and task["lease_expires_at"] <= datetime.now(UTC):
        problem(409, "stale_lease", "Worker lease expired")
    if task["status"] == "completed":
        return task
    # Lock the job before result publication, so cancellation cannot race completion.
    job = await locked_job(db, task["job_id"])
    if job["state"] not in {"running", "preview_running"}:
        problem(409, "job_inactive", "Job no longer accepts worker results")
    if not await one(
        db,
        """SELECT s.id FROM stage_runs s JOIN plan_stages p
        ON p.id=s.plan_stage_id WHERE s.id=:run AND p.plan_id=:plan""",
        run=task["stage_run_id"],
        plan=job["approved_plan_id"],
    ):
        problem(409, "stale_lease", "Task belongs to an older plan")
    return task


@router.post("/internal/gpu/tasks/{task_id}/heartbeat")
async def heartbeat(task_id: UUID, body: Lease, db: Db, worker: Worker):
    await leased_task(db, worker, task_id, body.lease_id)
    await query(
        db,
        """UPDATE gpu_tasks SET lease_expires_at=now()+make_interval(secs=>:seconds)
        WHERE id=:id""",
        id=task_id,
        seconds=enabled().gpu_lease_seconds,
    )
    return {"lease_seconds": enabled().gpu_lease_seconds}


def validate_output(key):
    settings = get_settings()
    # Bound downloads before decoding untrusted worker output.
    s3 = storage.client()
    obj = s3.get_object(Bucket=settings.s3_bucket, Key=key)
    stream = obj["Body"]
    try:
        if obj["ContentLength"] > settings.max_upload_bytes:
            raise ValueError("GPU output exceeds upload limit")
        raw = stream.read(settings.max_upload_bytes + 1)
    finally:
        stream.close()
    if len(raw) > settings.max_upload_bytes:
        raise ValueError("GPU output exceeds upload limit")
    with Image.open(io.BytesIO(raw)) as image:
        if image.format != "PNG" or max(image.size) > settings.max_image_pixels_longest_side:
            raise ValueError("GPU output must be a PNG within configured dimensions")
        image.verify()
    return raw


def generation_cache_key(workspace_id, model, adapter_id, stage_type, request, manifest=None):
    """Cache only an exact versioned computation, never an unpinned model alias."""
    manifest = (
        manifest
        if manifest is not None
        else {
            "model_revision": request.get("required_model_revision"),
            "worker_implementation_sha256": request.get("required_worker_implementation_sha256"),
            "auxiliary_revisions": request.get("required_auxiliary_revisions", {}),
        }
    )
    if not isinstance(manifest, dict) or not isinstance(
        manifest.get("auxiliary_revisions", {}), dict
    ):
        return None
    if request.get("operation") not in {
        "text_to_image",
        "image_to_image",
        "inpaint",
        "ip_adapter",
        "controlnet_canny",
    }:
        return None
    if type(request.get("seed")) is not int or not 0 <= request["seed"] < 2**32:
        return None
    revision, implementation = (
        manifest.get("model_revision"),
        manifest.get("worker_implementation_sha256"),
    )
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{40}", revision):
        return None
    if not isinstance(implementation, str) or not re.fullmatch(r"[a-f0-9]{64}", implementation):
        return None
    auxiliary = {}
    model_name = {
        "ip_adapter": "h94/IP-Adapter",
        "controlnet_canny": "diffusers/controlnet-canny-sdxl-1.0",
    }.get(request.get("operation"))
    if model_name:
        value = manifest.get("auxiliary_revisions", {}).get(model_name)
        if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{40}", value):
            return None
        auxiliary[model_name] = value
    required_hashes = ["pipeline_signature"]
    if request.get("operation") != "text_to_image":
        required_hashes.append("source_sha256")
    if request.get("operation") == "inpaint":
        required_hashes.append("mask_sha256")
    if any(
        not isinstance(request.get(k), str) or not re.fullmatch(r"[a-f0-9]{64}", request[k])
        for k in required_hashes
    ):
        return None
    excluded = {
        "preview",
        "candidate_index",
        "item_index",
        "source_image_id",
        "source_asset_id",
        "image_key",
        "mask_key",
        "image_base64",
        "mask_base64",
        "worker_evidence",
        "cached_artifact",
        "required_model_revision",
        "required_worker_implementation_sha256",
        "required_auxiliary_revisions",
    }
    canonical = {
        k: v for k, v in request.items() if k not in excluded and not k.startswith("cache_")
    }
    try:
        payload = json.dumps(
            {
                "schema": "generation-cache-v1",
                "workspace_id": str(workspace_id),
                "model": model,
                "adapter_id": adapter_id,
                "stage_type": stage_type,
                "model_revision": revision,
                "worker_implementation_sha256": implementation,
                "auxiliary_revisions": auxiliary,
                "request": canonical,
            },
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (ValueError, TypeError):
        return None
    return hashlib.sha256(payload.encode()).hexdigest()


async def cached_output(workspace_id, reference):
    """Validate bounded immutable bytes again on each reuse; metadata is not evidence."""
    try:
        if not isinstance(reference["worker_evidence"], dict):
            return None
        key = reference["storage_key"]
        if not isinstance(key, str) or not key.startswith(f"{workspace_id}/gpu/completed/"):
            return None
        raw = await asyncio.to_thread(validate_output, key)
        if len(raw) != reference["byte_size"] or not hmac.compare_digest(
            hashlib.sha256(raw).hexdigest(), reference["sha256"]
        ):
            return None
        with Image.open(io.BytesIO(raw)) as image:
            if list(image.size) != reference["dimensions"]:
                return None
            return raw, image.size
    except (KeyError, TypeError, ValueError, OSError, BotoCoreError, ClientError):
        return None


async def remember_generation(db, task, raw, key, manifest):
    stage = await one(
        db,
        """SELECT p.adapter_id,p.type FROM plan_stages p
        JOIN stage_runs s ON s.plan_stage_id=p.id WHERE s.id=:id""",
        id=task["stage_run_id"],
    )
    if not stage:
        return
    cache_key = generation_cache_key(
        task["workspace_id"],
        task["model"],
        stage["adapter_id"],
        stage["type"],
        task["request"],
        manifest,
    )
    if not cache_key:
        return
    with Image.open(io.BytesIO(raw)) as image:
        dimensions = list(image.size)
    if dimensions != [task["request"].get("width"), task["request"].get("height")]:
        return
    reference = {
        "storage_key": key,
        "sha256": hashlib.sha256(raw).hexdigest(),
        "byte_size": len(raw),
        "dimensions": dimensions,
        "source_task_id": str(task["id"]),
        "worker_evidence": {
            **manifest,
            "basis": "cached_worker_reported",
            "quality_validated": False,
        },
    }
    await query(
        db,
        "SELECT pg_advisory_xact_lock(hashtext(:key))",
        key="generation-cache:" + str(task["workspace_id"]),
    )
    await query(
        db,
        """INSERT INTO artifact_cache(cache_key,workspace_id,stage_type,adapter_id,
        adapter_version,output_ref,size_bytes) VALUES (:key,:wid,CAST(:type AS stage_type),
        :adapter,'generation-cache-v1',CAST(:reference AS jsonb),:size)
        ON CONFLICT(cache_key) DO UPDATE SET output_ref=EXCLUDED.output_ref,
            size_bytes=EXCLUDED.size_bytes,created_at=now()
        WHERE artifact_cache.workspace_id=:wid""",
        key=cache_key,
        wid=task["workspace_id"],
        type=stage["type"],
        adapter=stage["adapter_id"],
        reference=json.dumps(reference),
        size=len(raw),
    )
    # Bound only disposable generation-cache metadata; retain all image/worker artifacts.
    await query(
        db,
        """DELETE FROM artifact_cache WHERE workspace_id=:wid
        AND adapter_version='generation-cache-v1' AND (created_at<now()-interval '24 hours'
        OR cache_key IN (SELECT cache_key FROM artifact_cache WHERE workspace_id=:wid
          AND adapter_version='generation-cache-v1'
          ORDER BY COALESCE(last_hit_at,created_at) DESC,cache_key OFFSET 256))""",
        wid=task["workspace_id"],
    )


@router.post("/internal/gpu/tasks/{task_id}/complete")
async def complete(task_id: UUID, body: Completion, db: Db, worker: Worker):
    task = await leased_task(db, worker, task_id, body.lease_id, allow_completed=True)
    if body.generation_parameters:
        evidence = body.generation_parameters
        expected = task["request"]
        if (
            evidence.checkpoint != task["model"]
            or evidence.seed != expected["seed"]
            or [evidence.width, evidence.height] != [expected["width"], expected["height"]]
            or evidence.steps != expected.get("num_inference_steps", 30)
            or evidence.guidance != expected.get("guidance_scale", 7.0)
            or evidence.strength != expected.get("strength")
        ):
            problem(
                422,
                "generation_evidence_mismatch",
                "Worker parameters differ from the leased request",
            )
    if task["status"] == "completed":
        return {"status": "completed"}
    status, key = "completed", None
    if body.status == "completed":
        if (
            task["request"].get("required_worker_implementation_sha256")
            and body.worker_implementation_sha256
            != task["request"]["required_worker_implementation_sha256"]
        ):
            problem(
                409,
                "worker_implementation_mismatch",
                "Worker code differs from the reviewed implementation",
            )
        if (
            task["request"].get("required_model_revision")
            and body.model_revision != task["request"]["required_model_revision"]
        ):
            problem(
                409,
                "model_revision_mismatch",
                "Worker output does not match the approved model revision",
            )
        if not all(
            body.auxiliary_revisions.get(k) == v
            for k, v in task["request"].get("required_auxiliary_revisions", {}).items()
        ):
            problem(409, "model_revision_mismatch", "Worker auxiliary models differ from approval")
        key = output_key(task, body.lease_id)
        try:
            raw = await asyncio.to_thread(validate_output, key)
            # Freeze validated bytes in a key that is never issued to remote workers
            # for upload. Reusing the presigned staging URL cannot alter a result.
            key = f"{task['workspace_id']}/gpu/completed/{task_id}.png"
            await asyncio.to_thread(storage.put, key, raw)
        except Exception:
            problem(422, "invalid_gpu_output", "Upload a valid PNG before completing the task")
    else:
        status = (
            "queued"
            if body.status == "transient_error" and task["attempts"] < enabled().gpu_max_attempts
            else "failed"
        )
    await query(
        db,
        """UPDATE gpu_tasks SET status=:status,output_key=:key,error=:error,
        completed_at=CASE WHEN :status='completed' THEN now() ELSE NULL END WHERE id=:id""",
        id=task_id,
        status=status,
        key=key,
        error=None if status == "completed" else body.error_code or body.status,
    )
    if status == "completed":
        await query(
            db,
            "UPDATE gpu_tasks SET request=request||CAST(:metadata AS jsonb) WHERE id=:id",
            id=task_id,
            metadata=json.dumps(
                {
                    "worker_evidence": {
                        "model_revision": body.model_revision,
                        "auxiliary_revisions": body.auxiliary_revisions,
                        "worker_version": body.worker_version,
                        "generation_parameters": body.generation_parameters.model_dump(mode="json")
                        if body.generation_parameters
                        else None,
                        "worker_implementation_sha256": body.worker_implementation_sha256,
                        "basis": "worker_reported",
                        "quality_validated": False,
                    }
                }
            ),
        )
        await remember_generation(
            db,
            task,
            raw,
            key,
            body.model_dump(
                include={
                    "model_revision",
                    "worker_implementation_sha256",
                    "auxiliary_revisions",
                    "worker_version",
                    "generation_parameters",
                }
            ),
        )
    if status != "queued":
        await enqueue(
            db, task["workspace_id"], task["job_id"], "run", {"preview": task["request"]["preview"]}
        )
    return {"status": status}


def prepare_source_geometry(source, target, mask=None):
    from PIL import Image, ImageOps

    original = source.size
    if mask is not None:
        if mask.size != source.size:
            raise ValueError("Source and mask dimensions differ")
        sizes = [
            (w, h)
            for w in range(512, target[0] + 1, 64)
            for h in range(512, target[1] + 1, 64)
            if w * source.height == h * source.width
        ]
        if not sizes:
            raise ValueError(
                "Edit aspect ratio requires an explicitly cropped source and matching mask; "
                "no edit region was discarded"
            )
        size = max(sizes, key=lambda p: p[0] * p[1])
        return (
            source.resize(size, Image.Resampling.LANCZOS),
            mask.resize(size, Image.Resampling.NEAREST),
            {
                "mode": "aspect_preserving_resize",
                "original_size": list(original),
                "output_size": list(size),
                "crop_box": None,
            },
        )
    scale = max(target[0] / source.width, target[1] / source.height)
    w, h = target[0] / scale, target[1] / scale
    x, y = (source.width - w) / 2, (source.height - h) / 2
    return (
        ImageOps.fit(source, target, method=Image.Resampling.LANCZOS),
        None,
        {
            "mode": "aspect_fill_crop",
            "original_size": list(original),
            "output_size": list(target),
            "crop_box": [x, y, x + w, y + h],
        },
    )


async def generation(db, job, stage, run, image_id, seed, preview, parent=None, feedback=None):
    """Return completed bytes, or persist one remote candidate and yield the CPU worker."""
    hosted = stage["params"].get("hosted_preview_provider") == cloudflare_images.PROVIDER
    settings = get_settings()
    if stage["params"].get("reference_transfer") == "semantic":
        if not stage["params"].get("semantic_reference_approved") or stage["params"].get(
            "compilation_blocker"
        ):
            raise ValueError("Approximate reference transfer requires normal plan approval")
        parent = None
    from app.platform.planning.planning_intelligence import OPERATIONS

    if stage["adapter_id"] not in OPERATIONS or stage["adapter_id"] == "procedural_cv":
        raise ValueError("This remote adapter is not implemented by the connected worker")
    model = stage["params"].get(
        "model", getattr(settings, "gpu_model", "stabilityai/stable-diffusion-xl-base-1.0")
    )
    identifier = uuid5(image_id, "gpu-generation-v1")
    task = await one(db, "SELECT * FROM gpu_tasks WHERE id=:id", id=identifier)
    if task:
        if task["status"] == "failed":
            if task["error"] == "worker_out_of_memory":
                raise ValueError(
                    "GPU memory exhausted. Stop other notebook models "
                    "or approve a smaller resolution."
                )
            raise ValueError("Remote GPU generation failed: " + task["error"])
        if task["status"] != "completed":
            return None
        if task["request"].get("cache_hit"):
            reference = task["request"].get("cached_artifact", {})
            actual_key = generation_cache_key(
                job["workspace_id"],
                model,
                stage["adapter_id"],
                stage["type"],
                task["request"],
                reference.get("worker_evidence", {}),
            )
            matches = actual_key is not None and actual_key == task["request"].get("cache_key")
            result = (
                await cached_output(job["workspace_id"], task["request"].get("cached_artifact", {}))
                if matches
                else None
            )
            if result:
                return result
            await query(
                db,
                "DELETE FROM artifact_cache WHERE cache_key=:key AND workspace_id=:wid",
                key=task["request"].get("cache_key"),
                wid=job["workspace_id"],
            )
            request = {
                k: v
                for k, v in task["request"].items()
                if not k.startswith("cache_") and k not in {"cached_artifact", "worker_evidence"}
            }
            await query(
                db,
                """UPDATE gpu_tasks SET status='queued',output_key=NULL,
                completed_at=NULL,request=CAST(:request AS jsonb) WHERE id=:id""",
                request=json.dumps(request),
                id=identifier,
            )
            return None
        raw = await asyncio.to_thread(storage.get, task["output_key"])
        with Image.open(io.BytesIO(raw)) as image:
            return raw, image.size
    if (
        not hosted
        and stage["adapter_id"] == "diffusers_t2i"
        and (
            settings.generation_provider != "gpu"
            and cloudflare_images.configured(settings)
            and not await available(db, model, "text_to_image")
        )
    ):
        hosted = True
        stage = {
            **stage,
            "params": {
                **stage["params"],
                "hosted_preview_provider": cloudflare_images.PROVIDER,
                "hosted_preview_model": settings.cloudflare_model_id_schnell
                or settings.cloudflare_model_id_klein,
            },
        }
    if not hosted:
        enabled()
        if model not in settings.gpu_allowed_models:
            raise ValueError("Generation model is outside the configured allowlist")
    from app.platform.planning.candidate_manifest import compile_candidate
    from app.platform.planning.planning_intelligence import candidate_seed

    params = compile_candidate(stage, seed, feedback)
    request = {
        "pipeline_signature": pipeline_signature(),
        "source_image_id": str(parent["id"]) if parent and parent.get("id") else None,
        "source_asset_id": str(parent["asset_id"]) if parent and parent.get("asset_id") else None,
        "prompt": str(params.get("prompt", job["prompt"]))[:4000],
        "single_image": params.get("single_image", True),
        "hosted_model": params.get("hosted_preview_model"),
        "negative_prompt": str(params.get("negative_prompt", ""))[:2000],
        "seed": candidate_seed(
            stage["plan_id"],
            stage["stage_index"],
            seed,
            namespace=("preview" if preview else "full")
            + (
                ":" + str(params["replacement_context"])
                if params.get("replacement_context")
                else ""
            ),
            base_seed=params.get("seed"),
        )
        if stage.get("plan_id")
        else seed,
        "candidate_index": seed,
        "reference_transfer": params.get("reference_transfer", "direct"),
        "seed_namespace": "preview" if preview else "full",
        "replacement_context": params.get("replacement_context"),
        "preview": preview,
        "width": params.get("width", 1024),
        "height": params.get("height", 1024),
        "num_inference_steps": params.get("num_inference_steps", 30),
        "guidance_scale": params.get("guidance_scale", 7.0),
        "operation": OPERATIONS[stage["adapter_id"]],
        "compiler_version": params.get("compiler_version", "legacy"),
        "feedback": feedback,
        "target_class": params.get("target_class"),
        "view_name": params.get("view_name"),
        "item_index": params.get("item_index"),
        "variation_assignment": params.get("variation_assignment", {}),
        "variation_evidence": params.get("variation_evidence", {}),
        "visual_requirements": params.get("visual_requirements", []),
        "template_version": params.get("compiler_version", "legacy")
        + ":"
        + OPERATIONS[stage["adapter_id"]],
        "generation_policy": {
            "quality_level": job.get("quality_level"),
            "refinement": params.get("refinement", {}),
        },
    }
    request["required_model_revision"] = params.get("approved_model_revision")
    request["required_worker_implementation_sha256"] = params.get(
        "approved_worker_implementation_sha256"
    )
    request["required_auxiliary_revisions"] = params.get("approved_auxiliary_revisions", {})
    if hosted:
        source_free = request["operation"] == "text_to_image" and parent is None
        source_edit = (
            request["operation"] == "image_to_image"
            and parent is not None
            and not any(params.get(key) for key in ("mask_asset_id", "region", "reference_region"))
        )
        if not (source_free or source_edit):
            raise ValueError("Cloudflare requires text or supported whole-image editing inputs.")
        source = None
        if source_edit:
            original = await asyncio.to_thread(storage.get, parent["storage_key"])
            source = await asyncio.to_thread(cloudflare_images.prepare_source, original)
            request["source_sha256"] = hashlib.sha256(source).hexdigest()
            request["original_source_sha256"] = hashlib.sha256(original).hexdigest()
            request["strength"] = None
        key = f"{job['workspace_id']}/gpu/outputs/{identifier}-cloudflare.png"
        historical = await all_rows(
            db, "SELECT DISTINCT params->>'pipeline_signature' AS signature FROM images "
            "WHERE stage_run_id=:run AND origin='generated'", run=run["id"],
        )
        raw, size, prompt, hosted_model = await cloudflare_images.generate_once(
            settings, request, source, key,
            legacy_pipeline_signatures=[row["signature"] for row in historical],
        )
        request.update(
            prompt=prompt,
            model=hosted_model,
            generation_provider=cloudflare_images.PROVIDER,
            negative_prompt_mode="text_instruction",
            num_inference_steps=4,
            guidance_scale=None,
            provider_seed_applied=hosted_model != "@cf/black-forest-labs/flux-1-schnell",
            provider_seed=request["seed"]
            if hosted_model != "@cf/black-forest-labs/flux-1-schnell"
            else None,
        )
        await query(
            db,
            """INSERT INTO gpu_tasks(id,workspace_id,job_id,stage_run_id,provider,
            model,request,status,output_key,completed_at) VALUES (:id,:wid,:jid,:run,
            :provider,:model,CAST(:request AS jsonb),'completed',:output,now())""",
            id=identifier,
            wid=job["workspace_id"],
            jid=job["id"],
            run=run["id"],
            provider=cloudflare_images.PROVIDER,
            model=hosted_model,
            request=json.dumps(request),
            output=key,
        )
        return raw, size
    for name in ("ip_adapter_scale", "controlnet_conditioning_scale", "canny_low", "canny_high"):
        if name in params:
            request[name] = params[name]
    if request["operation"] != "text_to_image":
        from PIL import ImageDraw

        if not parent:
            raise ValueError("Reference-conditioned generation needs an input image")
        with Image.open(
            io.BytesIO(await asyncio.to_thread(storage.get, parent["storage_key"]))
        ) as img:
            source = img.convert("RGB")
        original_source_size = source.size
        region = params.get("reference_region")
        if region:
            if request["operation"] == "inpaint":
                raise ValueError("Apply any source crop explicitly to both source and edit mask")
            x, y, w, h = region
            if min(x, y) < 0 or min(w, h) <= 0 or x + w > 1 or y + h > 1:
                raise ValueError("Reference region is outside the source image")
            source = source.crop(
                (
                    round(x * source.width),
                    round(y * source.height),
                    round((x + w) * source.width),
                    round((y + h) * source.height),
                )
            )
            if min(source.size) < 8:
                raise ValueError("Reference crop too small for reliable conditioning")
        request["reference_context"] = {
            "purpose": params.get("reference_purpose"),
            "user_selected_region": region,
            "original_size": list(original_source_size),
            "preservation_is_guaranteed": False,
        }
        if request["operation"] == "inpaint":
            if params.get("mask_asset_id"):
                mask_asset = await one(
                    db,
                    """SELECT storage_key FROM assets WHERE id=:id
                    AND project_id=:project AND status='ready' AND deleted_at IS NULL""",
                    id=UUID(params["mask_asset_id"]),
                    project=job["project_id"],
                )
                if not mask_asset:
                    raise ValueError("Use a ready mask asset from this project")
                mask = binary_mask(
                    storage.get(mask_asset["storage_key"]), source.size, allow_rgb=True
                )
            else:
                if not params.get("region_confirmed"):
                    raise ValueError("Confirm the localized edit region before execution")
                x, y, w, h = params["region"]
                mask = Image.new("L", source.size)
                ImageDraw.Draw(mask).rectangle(
                    (
                        int(x * source.width),
                        int(y * source.height),
                        int((x + w) * source.width),
                        int((y + h) * source.height),
                    ),
                    fill=255,
                )
            source, mask, request["input_transform"] = prepare_source_geometry(
                source, (request["width"], request["height"]), mask
            )
            request["width"], request["height"] = source.size
            buffer = io.BytesIO()
            mask.save(buffer, format="PNG")
            request["mask_key"] = f"{job['workspace_id']}/gpu/inputs/{image_id}-mask.png"
            storage.put(request["mask_key"], buffer.getvalue())
            request["mask_sha256"] = hashlib.sha256(buffer.getvalue()).hexdigest()
        if request["operation"] != "inpaint":
            if request["operation"] == "ip_adapter":
                request["input_transform"] = {
                    "mode": "encoder_input",
                    "original_size": list(source.size),
                    "output_size": list(source.size),
                    "crop_box": None,
                }
            else:
                source, _, request["input_transform"] = prepare_source_geometry(
                    source, (request["width"], request["height"])
                )
        buffer = io.BytesIO()
        source.save(buffer, format="PNG")
        request["image_key"] = f"{job['workspace_id']}/gpu/inputs/{image_id}-source.png"
        storage.put(request["image_key"], buffer.getvalue())
        request["source_sha256"] = hashlib.sha256(buffer.getvalue()).hexdigest()
        if request["operation"] in {"image_to_image", "inpaint"}:
            request["strength"] = params.get(
                "strength", 0.35 if request["operation"] == "inpaint" else 0.5
            )
    cache_key = generation_cache_key(
        job["workspace_id"], model, stage["adapter_id"], stage["type"], request
    )
    if cache_key:
        cached = await one(
            db,
            """SELECT output_ref FROM artifact_cache WHERE cache_key=:key
            AND workspace_id=:wid AND adapter_version='generation-cache-v1'
            AND created_at>now()-interval '24 hours' FOR UPDATE""",
            key=cache_key,
            wid=job["workspace_id"],
        )
        if cached:
            matches = (
                generation_cache_key(
                    job["workspace_id"],
                    model,
                    stage["adapter_id"],
                    stage["type"],
                    request,
                    cached["output_ref"].get("worker_evidence", {}),
                )
                == cache_key
            )
            result = (
                await cached_output(job["workspace_id"], cached["output_ref"]) if matches else None
            )
            if result:
                request.update(
                    cache_hit=True,
                    cache_key=cache_key,
                    cached_artifact=cached["output_ref"],
                    worker_evidence=cached["output_ref"]["worker_evidence"],
                )
                await query(
                    db,
                    """INSERT INTO gpu_tasks(id,workspace_id,job_id,stage_run_id,provider,
                    model,request,status,output_key,completed_at) VALUES (:id,:wid,:jid,:run,
                    :provider,:model,CAST(:request AS jsonb),'completed',:output,now())
                    ON CONFLICT DO NOTHING""",
                    id=identifier,
                    wid=job["workspace_id"],
                    jid=job["id"],
                    run=run["id"],
                    provider=settings.gpu_provider,
                    model=model,
                    request=json.dumps(request),
                    output=cached["output_ref"]["storage_key"],
                )
                await query(
                    db,
                    """UPDATE artifact_cache SET hit_count=hit_count+1,last_hit_at=now()
                    WHERE cache_key=:key AND workspace_id=:wid""",
                    key=cache_key,
                    wid=job["workspace_id"],
                )
                return result
            await query(
                db,
                "DELETE FROM artifact_cache WHERE cache_key=:key AND workspace_id=:wid",
                key=cache_key,
                wid=job["workspace_id"],
            )
    await query(
        db,
        """INSERT INTO gpu_tasks(id,workspace_id,job_id,stage_run_id,provider,model,
        request) VALUES (:id,:wid,:jid,:run,:provider,:model,CAST(:request AS jsonb))
        ON CONFLICT DO NOTHING""",
        id=identifier,
        wid=job["workspace_id"],
        jid=job["id"],
        run=run["id"],
        provider=settings.gpu_provider,
        model=model,
        request=json.dumps(request),
    )
    return None
