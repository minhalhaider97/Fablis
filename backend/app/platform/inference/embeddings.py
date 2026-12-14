"""Versioned tenant-scoped NumPy shards using the existing embedding index."""

import hashlib
import io
import json
import re

import numpy as np
from botocore.exceptions import BotoCoreError, ClientError

from app.platform.persistence import storage
from app.platform.persistence.database import all_rows, query


def vector(value):
    result = np.asarray(value, dtype="float32")
    if result.shape != (384,) or not np.isfinite(result).all():
        raise ValueError("DINOv2 small requires 384 finite features")
    length = np.linalg.norm(result)
    if length < 1e-6:
        raise ValueError("Empty image embedding")
    return result / length


def load_rows(rows):
    cached = {}
    for row in rows:
        key = row["shard_key"]
        if key not in cached:
            cached[key] = np.load(io.BytesIO(storage.get(key)), allow_pickle=False)
        values = cached[key]
        if values.ndim != 2 or values.shape[1] != 384 or not 0 <= row["row_offset"] < len(values):
            raise ValueError("Corrupt image embedding shard")
        yield vector(values[row["row_offset"]])


async def record_embedding(db, job, image_id, values, models, parent_id=None):
    revision = models.get("dino_revision", "")
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        return {"outcome": "warn", "reason": "Immutable DINOv2 revision unavailable"}
    model_id = "dinov2_small@" + revision
    current = vector(values)
    previous = await all_rows(
        db,
        """SELECT e.* FROM image_embeddings e JOIN images i ON i.id=e.image_id
        WHERE e.job_id=:job AND e.model_id=:model AND e.scope='global' AND e.image_id<>:id
        ORDER BY e.created_at DESC,e.image_id LIMIT 1000""",
        job=job["id"],
        model=model_id,
        id=image_id,
    )
    similarities = [float(current @ other) for other in load_rows(previous)]
    await query(
        db,
        """INSERT INTO embedding_models(id,family,dim,text_aligned,license)
        VALUES (:id,'dinov2',384,false,'Apache-2.0') ON CONFLICT DO NOTHING""",
        id=model_id,
    )
    stream = io.BytesIO()
    np.save(stream, current[None, :], allow_pickle=False)
    raw = stream.getvalue()
    prefix = f"{job['workspace_id']}/jobs/{job['id']}/embeddings/{model_id}"
    key = f"{prefix}/{hashlib.sha256(raw).hexdigest()}.npy"
    storage.put(key, raw, "application/octet-stream")
    await query(
        db,
        """INSERT INTO image_embeddings(image_id,model_id,scope,job_id,
        workspace_id,shard_key,row_offset)
        VALUES (:id,:model,'global',:job,:wid,:key,0) ON CONFLICT DO NOTHING""",
        id=image_id,
        model=model_id,
        job=job["id"],
        wid=job["workspace_id"],
        key=key,
    )
    # Refresh earlier candidates with actual new-peer evidence. Keep historical
    # checks append-only; no re-embedding, inferred diversity pass or O(n²) scan.
    pairs = [
        {"image_id": str(row["image_id"]), "cosine": cosine}
        for row, cosine in zip(previous, similarities, strict=True)
        if row.get("image_id")
    ]
    if pairs:
        await query(
            db,
            """INSERT INTO verification_results
            (workspace_id,job_id,image_id,check_id,check_version,outcome,details)
            SELECT :wid,:job,p.image_id,'V03',3,'warn',jsonb_build_object(
                'model_id',CAST(:model AS text),'compared',1,
                'new_peer_image_id',CAST(:peer AS text),
                'nearest_cosine',p.cosine,'calibrated',false,
                'reason','Incremental new-peer comparison; not a calibrated diversity pass')
            FROM jsonb_to_recordset(CAST(:pairs AS jsonb))
                AS p(image_id uuid,cosine double precision)
            WHERE NOT EXISTS (SELECT 1 FROM verification_results v
                WHERE v.job_id=:job AND v.image_id=p.image_id AND v.check_id='V03'
                AND v.details->>'new_peer_image_id'=CAST(:peer AS text))""",
            wid=job["workspace_id"],
            job=job["id"],
            model=model_id,
            peer=str(image_id),
            pairs=json.dumps(pairs),
        )
    return {
        "outcome": "warn",
        "nearest_cosine": max(similarities) if similarities else None,
        "compared": len(previous),
        "comparison_limit": 1000,
        "model_id": model_id,
        "excluded_shared_parent": False,
        "calibrated": False,
        "reason": "First candidate: no comparison peer yet"
        if not previous
        else "Supporting within-job diversity evidence, not a calibrated duplicate decision",
    }


async def batch_diversity(db, job, image_ids):
    """Bounded completed-batch comparison over existing bytes/embeddings; no inference."""
    rows = await all_rows(
        db,
        """SELECT i.id,i.sha256,i.phash,e.* FROM images i
        LEFT JOIN image_embeddings e ON e.image_id=i.id AND e.scope='global'
        WHERE i.job_id=:job AND i.id=ANY(:ids) ORDER BY i.id LIMIT 256""",
        job=job["id"],
        ids=list(image_ids),
    )
    exact, near, cosines = 0, 0, []
    from app.platform.verification.verification_tools import hash_distance

    images = list({r["id"]: r for r in rows}.values())
    for index, first in enumerate(images):
        for other in images[:index]:
            if first["sha256"] == other["sha256"]:
                exact += 1
            if first.get("phash") is not None and other.get("phash") is not None:
                near += hash_distance(first["phash"], other["phash"]) <= 4
    models = {r["model_id"] for r in rows if r.get("model_id")}
    for model in models:
        try:
            values = list(load_rows([r for r in rows if r.get("model_id") == model]))
            for index, value in enumerate(values):
                cosines.extend(float(value @ other) for other in values[:index])
        except (ValueError, OSError, BotoCoreError, ClientError):
            continue
    return {
        "status": "supporting_evidence",
        "population": len(image_ids),
        "sampled": len(images),
        "limit": 256,
        "exact_duplicate_pairs": exact,
        "near_duplicate_pairs": near,
        "nearest_cosine": max(cosines) if cosines else None,
        "shared_parent_excluded": False,
        "calibrated": False,
        "requires_review": bool(near),
        "inference_performed": False,
    }


async def compact_embeddings(db, job):
    rows = await all_rows(
        db,
        """SELECT * FROM image_embeddings WHERE job_id=:id
        AND scope='global' ORDER BY model_id,created_at,image_id""",
        id=job["id"],
    )
    models = sorted({r["model_id"] for r in rows})
    for model in models:
        selected = [r for r in rows if r["model_id"] == model]
        for index in range(0, len(selected), 128):
            chunk = selected[index : index + 128]
            if len({r["shard_key"] for r in chunk}) == 1:
                continue
            stream = io.BytesIO()
            np.save(stream, np.stack(list(load_rows(chunk))), allow_pickle=False)
            raw = stream.getvalue()
            prefix = f"{job['workspace_id']}/jobs/{job['id']}/embeddings/{model}"
            key = f"{prefix}/{hashlib.sha256(raw).hexdigest()}.npy"
            storage.put(key, raw, "application/octet-stream")
            for offset, row in enumerate(chunk):
                await query(
                    db,
                    """UPDATE image_embeddings SET shard_key=:key,row_offset=:offset
                    WHERE image_id=:id AND model_id=:model AND scope='global'""",
                    key=key,
                    offset=offset,
                    id=row["image_id"],
                    model=model,
                )
