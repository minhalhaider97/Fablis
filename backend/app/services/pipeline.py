import hashlib
import io
import random
from collections import Counter
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

from PIL import Image, ImageChops, ImageEnhance, ImageStat
from sqlalchemy import delete, select

from app.core.settings import get_settings
from app.db import Asset, DatasetImage, Job, StateEvent, now, sessions
from app.domain.jobs import JobState, ensure_transition


def storage() -> Path:
    path = Path(get_settings().storage_path)
    path.mkdir(parents=True, exist_ok=True)
    return path


def transition(db, job: Job, target: str, reason: str) -> None:
    ensure_transition(JobState(job.state), JobState(target))
    db.add(StateEvent(job_id=job.id, from_state=job.state, to_state=target, reason=reason))
    job.state = target


def update_report(db, job: Job) -> None:
    images = db.scalars(
        select(DatasetImage).where(DatasetImage.job_id == job.id, DatasetImage.preview.is_(False))
    ).all()
    accepted = [image for image in images if image.status == "accepted"]
    counts = Counter(image.class_name for image in accepted)
    job.report = {
        "generated": len(images),
        "accepted": len(accepted),
        "rejected": sum(i.status == "rejected" for i in images),
        "review": sum(i.status == "review" for i in images),
        "target": job.spec["target_count"],
        "classes": dict(counts),
        "gaps": [name for name in job.spec["classes"] if counts[name] == 0],
        "completed_at": now().isoformat(),
        "notice": "CPU appearance variations of your references. Scores measure pixel fidelity "
        "and integrity. They do not measure downstream model accuracy.",
    }


def generate(job_id: str, preview: bool = False) -> None:
    with sessions()() as db:
        job = db.get(Job, job_id)
        if not job or job.state not in {"queued", "preview_running"}:
            return
        if not preview:
            transition(db, job, "running", "CPU generation started")
        job.error = None
        db.commit()
        try:
            assets = db.scalars(
                select(Asset)
                .where(Asset.id.in_(job.spec["reference_asset_ids"]))
                .order_by(Asset.id)
            ).all()
            count = min(5, job.spec["target_count"]) if preview else job.spec["target_count"]
            previous = db.scalars(
                select(DatasetImage).where(
                    DatasetImage.job_id == job.id, DatasetImage.preview == preview
                )
            ).all()
            existing_hashes: set[str] = set()
            for image in previous:
                with Image.open(storage() / f"{image.id}.png") as saved:
                    existing_hashes.add(hashlib.sha256(saved.convert("RGB").tobytes()).hexdigest())
            for index in range(count):
                db.refresh(job)
                if job.state == "cancelled":
                    return
                image_id = str(uuid5(NAMESPACE_URL, f"{job.id}:{job.version}:{preview}:{index}"))
                if db.get(DatasetImage, image_id):
                    continue
                asset = assets[index % len(assets)]
                rng = random.Random(f"{job.id}:{job.version}:{preview}:{index}")
                brightness = rng.uniform(0.7, 1.3)
                contrast = rng.uniform(0.8, 1.2)
                saturation = rng.uniform(0.75, 1.25)
                with Image.open(storage() / f"{asset.id}.png") as source:
                    source = source.convert("RGB")
                    output = ImageEnhance.Brightness(source).enhance(brightness)
                    output = ImageEnhance.Contrast(output).enhance(contrast)
                    output = ImageEnhance.Color(output).enhance(saturation)
                    # JPEG roundtrip produces a meaningful compression variation too.
                    buffer = io.BytesIO()
                    output.save(buffer, format="JPEG", quality=rng.randint(80, 96))
                    buffer.seek(0)
                    with Image.open(buffer) as decoded:
                        output = decoded.convert("RGB")
                    digest = hashlib.sha256(output.tobytes()).hexdigest()
                    deviation = sum(ImageStat.Stat(output).stddev) / 3
                    difference = ImageStat.Stat(ImageChops.difference(source, output)).mean
                    score = 1.0 - sum(difference) / (3 * 255)
                    unique = digest not in existing_hashes
                    existing_hashes.add(digest)
                    valid = deviation > 2 and unique
                    status = "accepted" if valid and score >= 0.7 else "review"
                    if not valid:
                        status = "rejected"
                    output.save(storage() / f"{image_id}.png")
                db.add(
                    DatasetImage(
                        id=image_id,
                        job_id=job.id,
                        asset_id=asset.id,
                        class_name=asset.class_name,
                        preview=preview,
                        status=status,
                        score=round(score, 4),
                        checks={
                            "format_integrity": True,
                            "exact_duplicate": not unique,
                            "non_blank": deviation > 2,
                            "pixel_fidelity": round(score, 4),
                            "label_source": "Inherited user-provided reference class",
                        },
                        provenance={
                            "is_synthetic": True,
                            "adapter": "procedural_cv",
                            "version": "1",
                            "parent_asset_id": asset.id,
                            "seed": index,
                            "plan_version": job.version,
                            "params": {
                                "brightness": brightness,
                                "contrast": contrast,
                                "saturation": saturation,
                            },
                        },
                    )
                )
                db.commit()
            db.refresh(job)
            if job.state == "cancelled":
                return
            if preview:
                transition(db, job, "preview_ready", "Preview complete")
            else:
                transition(db, job, "finalizing", "Building report")
                update_report(db, job)
                transition(db, job, "completed", "Dataset ready for review and export")
            db.commit()
        except Exception:
            db.rollback()
            job = db.get(Job, job_id)
            if job and job.state in {"running", "preview_running", "finalizing"}:
                transition(db, job, "failed", "Generation failed")
                job.error = "Generation failed. Retry to resume completed work."
                db.commit()
            raise


def discard_preview(db, job: Job) -> None:
    db.execute(
        delete(DatasetImage).where(DatasetImage.job_id == job.id, DatasetImage.preview.is_(True))
    )
