"""Raw artifact cache contracts only; no generation or provider inference."""

import asyncio
import hashlib
import io
import json
from uuid import uuid4, uuid5

import pytest
from PIL import Image, ImageDraw
from test_gpu import stack as stack

from app.platform.generation import gpu
from app.platform.persistence import storage
from app.platform.persistence.database import factory, one, set_tenant

MODEL_SHA = "a" * 40
WORKER_SHA = "b" * 64


def request():
    return {
        "operation": "inpaint",
        "prompt": "a red ceramic cup",
        "negative_prompt": "broken cup",
        "seed": 5,
        "width": 80,
        "height": 80,
        "pipeline_signature": "c" * 64,
        "source_sha256": "d" * 64,
        "mask_sha256": "e" * 64,
        "compiler_version": "v2",
        "required_model_revision": MODEL_SHA,
        "required_worker_implementation_sha256": WORKER_SHA,
        "required_auxiliary_revisions": {},
        "generation_policy": {"quality_level": "balanced"},
    }


def key(body=None, workspace="tenant", manifest=None):
    return gpu.generation_cache_key(
        workspace, "sdxl", "diffusers_inpaint", "edit", body or request(), manifest
    )


def test_cache_requires_immutable_actual_model_worker_and_conditioning_hashes():
    assert key()
    for missing in (
        "required_model_revision",
        "required_worker_implementation_sha256",
        "source_sha256",
        "mask_sha256",
        "pipeline_signature",
    ):
        body = request()
        body.pop(missing)
        assert key(body) is None
    assert key(manifest={}) is None
    assert key({**request(), "required_model_revision": "main"}) is None
    assert key({**request(), "seed": True}) is None
    assert key({**request(), "guidance_scale": float("nan")}) is None
    assert key({**request(), "operation": "ip_adapter", "required_auxiliary_revisions": {}}) is None


def test_cache_identity_ignores_transport_but_includes_tenant_seed_versions_policy_and_pixels():
    original = key()
    assert (
        key(
            {
                **request(),
                "preview": False,
                "source_image_id": "other",
                "image_key": "new-input",
                "mask_key": "new-mask",
                "candidate_index": 8,
            }
        )
        == original
    )
    manifest = {
        "model_revision": MODEL_SHA,
        "worker_implementation_sha256": WORKER_SHA,
        "auxiliary_revisions": {},
    }
    body = {k: v for k, v in request().items() if not k.startswith("required_")}
    assert key(body, manifest=manifest) == original
    assert key(workspace="other-tenant") != original
    for name, value in {
        "seed": 6,
        "prompt": "different",
        "source_sha256": "f" * 64,
        "mask_sha256": "f" * 64,
        "pipeline_signature": "f" * 64,
        "compiler_version": "v3",
        "required_worker_implementation_sha256": "f" * 64,
        "required_model_revision": "f" * 40,
        "generation_policy": {"quality_level": "strict"},
    }.items():
        assert key({**request(), name: value}) != original


def test_cached_bytes_require_exact_size_hash_dimensions_and_tenant_prefix(monkeypatch):
    stream = io.BytesIO()
    Image.new("RGB", (80, 80), "red").save(stream, format="PNG")
    raw = stream.getvalue()
    monkeypatch.setattr(gpu, "validate_output", lambda _: raw)
    ref = {
        "storage_key": "tenant/gpu/completed/fixture.png",
        "byte_size": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "dimensions": [80, 80],
        "worker_evidence": {},
    }
    assert asyncio.run(gpu.cached_output("tenant", ref))[0] == raw
    for name, value in {
        "storage_key": "other/gpu/completed/fixture.png",
        "byte_size": 1,
        "sha256": "0" * 64,
        "dimensions": [100, 100],
        "worker_evidence": None,
    }.items():
        assert asyncio.run(gpu.cached_output("tenant", {**ref, name: value})) is None


def complete_fixture(stack, monkeypatch):
    client, (wid, other), sql, provision, signed, seed = stack
    monkeypatch.setattr(gpu, "pipeline_signature", lambda: "c" * 64)
    ids = seed(wid)
    worker = provision(wid)
    sql(
        wid,
        """UPDATE gpu_tasks SET request=request||CAST(:params AS jsonb)
        WHERE id=:id RETURNING id""",
        id=ids["task"],
        params=json.dumps({"width": 80, "height": 80}),
    )
    task = signed(
        worker["token"],
        "/api/v1/internal/gpu/claim",
        {"model_revision": MODEL_SHA, "worker_implementation_sha256": WORKER_SHA},
    ).json()["task"]
    assert task
    current = sql(wid, "SELECT * FROM gpu_tasks WHERE id=:id", id=ids["task"])
    stream = io.BytesIO()
    image = Image.new("RGB", (80, 80), "navy")
    ImageDraw.Draw(image).rectangle((20, 20, 60, 60), fill="yellow")
    image.save(stream, format="PNG")
    raw = stream.getvalue()
    storage.put(gpu.output_key(current, current["lease_id"]), raw)
    result = signed(
        worker["token"],
        f"/api/v1/internal/gpu/tasks/{ids['task']}/complete",
        {
            "lease_id": task["lease_id"],
            "model_revision": MODEL_SHA,
            "worker_implementation_sha256": WORKER_SHA,
            "worker_version": "fixture-only",
        },
    )
    assert result.status_code == 200, result.text
    return client, wid, other, sql, ids, raw


def invoke_generation(wid, sql, ids, *, pinned=True, preview=False, image_id=None):
    iid = image_id or uuid4()
    params = {"width": 80, "height": 80}
    if pinned:
        params.update(
            approved_model_revision=MODEL_SHA, approved_worker_implementation_sha256=WORKER_SHA
        )
    sql(
        wid,
        "UPDATE plan_stages SET params=CAST(:params AS jsonb) WHERE id=:id RETURNING id",
        params=json.dumps(params),
        id=ids["stage"],
    )

    async def run():
        async with factory()() as db, db.begin():
            await set_tenant(db, wid)
            job = await one(db, "SELECT * FROM jobs WHERE id=:id", id=ids["job"])
            stage = await one(db, "SELECT * FROM plan_stages WHERE id=:id", id=ids["stage"])
            return await gpu.generation(db, job, stage, {"id": ids["run"]}, iid, 0, preview)

    return asyncio.run(run()), uuid5(iid, "gpu-generation-v1")


def test_completed_fixture_cache_reuses_preview_bytes_without_queueing_or_tenant_leak(
    stack, monkeypatch
):
    _, wid, other, sql, ids, raw = complete_fixture(stack, monkeypatch)
    assert sql(wid, "SELECT count(*) AS n FROM artifact_cache")["n"] == 1
    assert sql(other, "SELECT count(*) AS n FROM artifact_cache")["n"] == 0
    result, tid = invoke_generation(wid, sql, ids)
    assert result == (raw, (80, 80))
    task = sql(wid, "SELECT * FROM gpu_tasks WHERE id=:id", id=tid)
    assert task["status"] == "completed" and task["request"]["cache_hit"] is True
    assert task["attempts"] == 0 and task["worker_id"] is None
    assert task["request"]["preview"] is False
    assert task["request"]["worker_evidence"]["quality_validated"] is False
    assert sql(wid, "SELECT hit_count FROM artifact_cache")["hit_count"] == 1
    assert (
        sql(wid, "SELECT count(*) AS n FROM verification_results WHERE job_id=:id", id=ids["job"])[
            "n"
        ]
        == 0
    )
    # Unpinned aliases cannot reuse even an exact known cached computation.
    result, tid = invoke_generation(wid, sql, ids, pinned=False)
    assert (
        result is None
        and sql(wid, "SELECT status FROM gpu_tasks WHERE id=:id", id=tid)["status"] == "queued"
    )


@pytest.mark.parametrize("failure", ["corrupt", "missing", "expired"])
def test_invalid_cache_never_bypasses_a_real_gpu_task(stack, monkeypatch, failure):
    _, wid, _, sql, ids, _ = complete_fixture(stack, monkeypatch)
    cached = sql(wid, "SELECT * FROM artifact_cache")
    if failure == "corrupt":
        ref = {**cached["output_ref"], "sha256": "0" * 64}
        sql(
            wid,
            "UPDATE artifact_cache SET output_ref=CAST(:ref AS jsonb) RETURNING cache_key",
            ref=json.dumps(ref),
        )
    elif failure == "missing":
        ref = {**cached["output_ref"], "storage_key": f"{wid}/gpu/completed/missing.png"}
        sql(
            wid,
            "UPDATE artifact_cache SET output_ref=CAST(:ref AS jsonb) RETURNING cache_key",
            ref=json.dumps(ref),
        )
    else:
        sql(
            wid,
            "UPDATE artifact_cache SET created_at=now()-interval '25 hours' RETURNING cache_key",
        )
    result, tid = invoke_generation(wid, sql, ids)
    assert result is None
    task = sql(wid, "SELECT * FROM gpu_tasks WHERE id=:id", id=tid)
    assert task["status"] == "queued" and not task["request"].get("cache_hit")


def test_execution_reverifies_cached_bytes_once_without_spending_or_duplicate_images(
    stack, monkeypatch
):
    from app.platform.execution import orchestrator as execution

    _, wid, _, sql, ids, _ = complete_fixture(stack, monkeypatch)
    run_id = uuid4()
    sql(
        wid,
        """INSERT INTO stage_runs(id,workspace_id,job_id,plan_stage_id,
        stage_index,run_kind,status,target_outputs) VALUES (:id,:wid,:job,:stage,
        0,'full','running',1) RETURNING id""",
        id=run_id,
        wid=wid,
        job=ids["job"],
        stage=ids["stage"],
    )
    sql(wid, "UPDATE jobs SET state='queued' WHERE id=:id RETURNING id", id=ids["job"])
    sql(
        wid,
        """INSERT INTO credit_ledger(workspace_id,entry_type,amount,balance_after)
        VALUES (:wid,'grant',100,100) RETURNING id""",
        wid=wid,
    )
    sql(
        wid,
        """INSERT INTO credit_ledger(workspace_id,entry_type,amount,balance_after,job_id)
        VALUES (:wid,'hold',-10,90,:job) RETURNING id""",
        wid=wid,
        job=ids["job"],
    )
    image_id = uuid5(run_id, "0")
    result, task_id = invoke_generation(wid, sql, {**ids, "run": run_id}, image_id=image_id)
    assert (
        result
        and sql(wid, "SELECT request FROM gpu_tasks WHERE id=:id", id=task_id)["request"][
            "cache_hit"
        ]
    )
    evaluations = []

    async def evaluate(*args, **kwargs):
        evaluations.append(True)
        return (
            {"class_name": None, "confidence": 0, "safe": None},
            {"outcome": "error", "details": {"reason": "Offline cache contract; no inference"}},
            "error",
            {"coverage": 0, "independent_ready": False},
        )

    monkeypatch.setattr(execution, "evaluate_output", evaluate)
    asyncio.run(execution.execute(str(wid), str(ids["job"])))
    row = sql(wid, "SELECT * FROM jobs WHERE id=:id", id=ids["job"])
    assert row["credits_spent"] == 0 and row["credits_held"] == 10
    counts = sql(
        wid, "SELECT generated_count,credits_spent FROM stage_runs WHERE id=:id", id=run_id
    )
    assert counts["generated_count"] == 1 and counts["credits_spent"] == 0
    assert sql(wid, "SELECT count(*) AS n FROM images WHERE stage_run_id=:id", id=run_id)["n"] == 1
    assert sql(wid, "SELECT count(*) AS n FROM credit_ledger WHERE entry_type='debit'")["n"] == 0
    assert len(evaluations) == 1
    # A worker resume cannot duplicate processing, records or charges.
    asyncio.run(execution.execute(str(wid), str(ids["job"])))
    assert sql(wid, "SELECT count(*) AS n FROM images WHERE stage_run_id=:id", id=run_id)["n"] == 1
    assert len(evaluations) == 1
