import hashlib
import io
import json
import zipfile
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.settings import get_settings
from app.db import Asset, DatasetImage, ImageDecision, Job, Plan, Project, StateEvent, get_db, now
from app.services.pipeline import (
    discard_preview,
    generate,
    storage,
    transition,
    update_report,
)

router = APIRouter()
DB = Annotated[Session, Depends(get_db)]


def require(db, model, identifier):
    record = db.get(model, str(identifier))
    if record is None:
        raise HTTPException(404, "Resource not found")
    return record


def fields(record):
    return {column.name: getattr(record, column.name) for column in record.__table__.columns}


class ProjectInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)

    @field_validator("name")
    @classmethod
    def clean_name(cls, value):
        if not value.strip():
            raise ValueError("Enter a project name")
        return value.strip()


class JobInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=150)
    prompt: str = Field(min_length=5, max_length=4000)
    target_count: int = Field(ge=1, le=200)
    classes: list[str] = Field(min_length=1, max_length=20)
    reference_asset_ids: list[UUID] = Field(min_length=1, max_length=100)
    label_type: Literal["classification"] = "classification"
    quality_level: Literal["balanced"] = "balanced"

    @field_validator("classes")
    @classmethod
    def clean_classes(cls, values):
        cleaned = list(dict.fromkeys(value.strip() for value in values))
        if any(not value or len(value) > 80 for value in cleaned):
            raise ValueError("Each class needs a name of 1 to 80 characters")
        return cleaned


def validate_references(db, project_id, body):
    assets = db.scalars(
        select(Asset).where(
            Asset.id.in_([str(value) for value in body.reference_asset_ids]),
            Asset.project_id == project_id,
        )
    ).all()
    if len(assets) != len(set(body.reference_asset_ids)):
        raise HTTPException(422, "References must belong to this project")
    if set(a.class_name for a in assets) != set(body.classes):
        raise HTTPException(422, "Upload at least one labeled reference for every class")


def check_expiry(db, job):
    plan = db.scalar(select(Plan).where(Plan.job_id == job.id, Plan.version == job.version))
    if plan.created_at + timedelta(hours=get_settings().plan_ttl_hours) < now():
        transition(db, job, "expired", "Plan expired")
        db.commit()
        raise HTTPException(409, "Plan expired. Create a new request.")


@router.get("/projects")
def projects(db: DB):
    return {
        "items": [
            fields(p) for p in db.scalars(select(Project).order_by(Project.created_at.desc()))
        ]
    }


@router.post("/projects", status_code=201)
def create_project(body: ProjectInput, db: DB):
    project = Project(name=body.name)
    db.add(project)
    db.commit()
    return fields(project)


@router.get("/projects/{project_id}/assets")
def assets(project_id: UUID, db: DB):
    require(db, Project, project_id)
    return {
        "items": [
            fields(a) for a in db.scalars(select(Asset).where(Asset.project_id == str(project_id)))
        ]
    }


@router.post("/projects/{project_id}/assets", status_code=201)
async def upload_asset(
    project_id: UUID,
    db: DB,
    file: Annotated[UploadFile, File()],
    class_name: Annotated[str, Form(min_length=1, max_length=80)],
):
    require(db, Project, project_id)
    if not class_name.strip():
        raise HTTPException(422, "Enter the reference class")
    raw = await file.read(get_settings().max_upload_bytes + 1)
    if len(raw) > get_settings().max_upload_bytes:
        raise HTTPException(413, "Reference exceeds 25 MB")
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(422, "Use JPEG, PNG, or WebP")
            if max(image.size) > 8000:
                raise HTTPException(422, "Longest side must be at most 8,000 pixels")
            sanitized = ImageOps.exif_transpose(image).convert("RGB")
            asset = Asset(
                id=str(uuid4()),
                project_id=str(project_id),
                filename=(file.filename or "reference")[:200],
                class_name=class_name.strip(),
                width=sanitized.width,
                height=sanitized.height,
                sha256=hashlib.sha256(sanitized.tobytes()).hexdigest(),
            )
            sanitized.save(storage() / f"{asset.id}.png")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "Image cannot be safely decoded") from exc
    db.add(asset)
    db.commit()
    return fields(asset)


@router.get("/assets/{asset_id}/file")
def asset_file(asset_id: UUID, db: DB):
    require(db, Asset, asset_id)
    return FileResponse(storage() / f"{asset_id}.png", media_type="image/png")


@router.get("/jobs")
def jobs(db: DB):
    return {
        "items": [
            fields(j) for j in db.scalars(select(Job).order_by(Job.created_at.desc()).limit(200))
        ]
    }


@router.post("/projects/{project_id}/jobs", status_code=201)
def create_job(project_id: UUID, body: JobInput, db: DB):
    require(db, Project, project_id)
    validate_references(db, str(project_id), body)
    spec = body.model_dump(mode="json")
    job = Job(
        id=str(uuid4()),
        project_id=str(project_id),
        title=body.title.strip(),
        prompt=body.prompt.strip(),
        spec=spec,
    )
    db.add(job)
    db.flush()
    db.add(Plan(job_id=job.id, version=1, spec=spec))
    db.add(
        StateEvent(
            job_id=job.id,
            from_state=None,
            to_state="plan_ready",
            reason="Structured CPU variation plan created",
        )
    )
    db.commit()
    return fields(job)


@router.get("/jobs/{job_id}")
def job_detail(job_id: UUID, db: DB):
    job = require(db, Job, job_id)
    result = fields(job)
    result["plans"] = [
        fields(p)
        for p in db.scalars(select(Plan).where(Plan.job_id == job.id).order_by(Plan.version.desc()))
    ]
    result["events"] = [
        fields(e)
        for e in db.scalars(
            select(StateEvent).where(StateEvent.job_id == job.id).order_by(StateEvent.created_at)
        )
    ]
    images = db.scalars(
        select(DatasetImage).where(DatasetImage.job_id == job.id, DatasetImage.preview.is_(False))
    ).all()
    result["generated"] = len(images)
    return result


@router.post("/jobs/{job_id}/plan/revise")
def revise(job_id: UUID, body: JobInput, db: DB):
    job = db.scalar(select(Job).where(Job.id == str(job_id)).with_for_update())
    if not job:
        raise HTTPException(404, "Job not found")
    if job.state not in {"plan_ready", "preview_ready"}:
        raise HTTPException(409, "Only an unapproved plan can be revised")
    validate_references(db, job.project_id, body)
    transition(db, job, "planning", "Plan revision requested")
    job.version += 1
    job.spec = body.model_dump(mode="json")
    job.title, job.prompt = body.title.strip(), body.prompt.strip()
    db.add(Plan(job_id=job.id, version=job.version, spec=job.spec))
    discard_preview(db, job)
    transition(db, job, "plan_ready", "Revised plan ready")
    db.commit()
    return fields(job)


@router.post("/jobs/{job_id}/preview", status_code=202)
def preview(job_id: UUID, tasks: BackgroundTasks, db: DB):
    job = db.scalar(select(Job).where(Job.id == str(job_id)).with_for_update())
    if not job:
        raise HTTPException(404, "Job not found")
    if job.state != "plan_ready":
        raise HTTPException(409, "Preview requires a ready plan")
    check_expiry(db, job)
    transition(db, job, "preview_running", "Preview requested")
    db.commit()
    tasks.add_task(generate, job.id, True)
    return fields(job)


@router.post("/jobs/{job_id}/plans/{version}/approve", status_code=202)
def approve(job_id: UUID, version: int, tasks: BackgroundTasks, db: DB):
    job = db.scalar(select(Job).where(Job.id == str(job_id)).with_for_update())
    if not job:
        raise HTTPException(404, "Job not found")
    if version != job.version:
        raise HTTPException(409, "A newer plan version exists")
    if job.approved_version == version:
        return fields(job)
    if job.state not in {"plan_ready", "preview_ready"}:
        raise HTTPException(409, "This plan cannot be approved")
    check_expiry(db, job)
    job.approved_version = version
    transition(db, job, "queued", f"User approved plan version {version}")
    db.commit()
    tasks.add_task(generate, job.id)
    return fields(job)


@router.post("/jobs/{job_id}/cancel")
def cancel(job_id: UUID, db: DB):
    job = db.scalar(select(Job).where(Job.id == str(job_id)).with_for_update())
    if not job:
        raise HTTPException(404, "Job not found")
    if job.state not in {"plan_ready", "preview_ready", "running", "failed"}:
        raise HTTPException(409, "Job cannot be cancelled in this state")
    if job.state == "failed":
        raise HTTPException(409, "Retry the failed run")
    transition(db, job, "cancelled", "Cancelled by user")
    db.commit()
    return fields(job)


@router.post("/jobs/{job_id}/retry", status_code=202)
def retry(job_id: UUID, tasks: BackgroundTasks, db: DB):
    job = db.scalar(select(Job).where(Job.id == str(job_id)).with_for_update())
    if not job or job.state != "failed":
        raise HTTPException(409, "Retry requires a failed job")
    if job.approved_version != job.version:
        raise HTTPException(409, "The preview failed. Create a new request before full generation.")
    target = "queued"
    transition(db, job, target, "Retry requested")
    db.commit()
    tasks.add_task(generate, job.id)
    return fields(job)


@router.get("/jobs/{job_id}/images")
def images(job_id: UUID, db: DB, preview: bool = False):
    require(db, Job, job_id)
    return {
        "items": [
            fields(i)
            for i in db.scalars(
                select(DatasetImage)
                .where(DatasetImage.job_id == str(job_id), DatasetImage.preview == preview)
                .order_by(DatasetImage.id)
            )
        ]
    }


@router.get("/images/{image_id}/file")
def image_file(image_id: UUID, db: DB):
    require(db, DatasetImage, image_id)
    return FileResponse(storage() / f"{image_id}.png", media_type="image/png")


class Decision(BaseModel):
    status: Literal["accepted", "rejected", "review"]


@router.patch("/images/{image_id}/decision")
def decide(image_id: UUID, body: Decision, db: DB):
    image = require(db, DatasetImage, image_id)
    job = db.scalar(select(Job).where(Job.id == image.job_id).with_for_update())
    if job.state != "completed":
        raise HTTPException(409, "Wait for generation to complete before reviewing")
    db.add(ImageDecision(image_id=image.id, previous_status=image.status, status=body.status))
    image.status = body.status
    db.flush()
    update_report(db, job)
    db.commit()
    return fields(image)


@router.get("/jobs/{job_id}/export")
def export(job_id: UUID, db: DB):
    job = require(db, Job, job_id)
    if job.state != "completed":
        raise HTTPException(409, "Complete the run before exporting")
    accepted = db.scalars(
        select(DatasetImage)
        .where(
            DatasetImage.job_id == job.id,
            DatasetImage.preview.is_(False),
            DatasetImage.status == "accepted",
        )
        .order_by(DatasetImage.asset_id, DatasetImage.id)
    ).all()
    if not accepted:
        raise HTTPException(409, "Accept at least one image before exporting")
    # Keep every variation of the same reference in one split to avoid leakage.
    assets = sorted({image.asset_id for image in accepted})
    splits = {
        asset: (
            "train" if index / len(assets) < 0.8 else "val" if index / len(assets) < 0.9 else "test"
        )
        for index, asset in enumerate(assets)
    }
    data = io.BytesIO()
    manifest = []
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for image in accepted:
            # Class names are display text. Use stable numeric folders for safe archive paths.
            class_index = job.spec["classes"].index(image.class_name)
            path = f"{splits[image.asset_id]}/{class_index}/{image.id}.png"
            content = (storage() / f"{image.id}.png").read_bytes()
            archive.writestr(path, content)
            manifest.append(
                {
                    "image_id": image.id,
                    "path": path,
                    "class_name": image.class_name,
                    "sha256": hashlib.sha256(content).hexdigest(),
                    **image.provenance,
                }
            )
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "job_id": job.id,
                    "schema_version": "1.0",
                    "classes": job.spec["classes"],
                    "images": manifest,
                    "report": job.report,
                    "split_note": (
                        "Reference-grouped 80/10/10. Small reference sets may have empty splits."
                    ),
                },
                indent=2,
            ),
        )
    data.seek(0)
    return StreamingResponse(
        data,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="fablis-{job.id}.zip"'},
    )
