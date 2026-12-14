"""Code-version evidence, without loading models or running generation."""

import hashlib
import io
import json
from pathlib import Path
from uuid import UUID

import pytest
from PIL import Image
from pydantic import ValidationError
from test_gpu import stack  # noqa: F401 -- reuse the isolated PostgreSQL/MinIO fixture

import gpu_worker
from app.platform.generation import gpu
from app.platform.persistence import storage
from app.platform.verification import quality
from scripts.kaggle_session import worker_source
from verifier import server


def basis():
    versions = quality.implementation_signatures()
    return {
        "generation_revision": "a" * 40,
        "generation_implementation": versions["worker"],
        "verification": {
            "dino_revision": "b" * 40,
            "clip_revision": "c" * 40,
            "implementation_sha256": versions["verifier"],
        },
    }


def test_notebook_source_and_deployed_services_agree_on_actual_code_hashes(monkeypatch, tmp_path):
    from scripts import kaggle_session

    # The notebook CLI runs in a repository; API images package sources separately.
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend/gpu_worker.py").write_text(
        Path(gpu_worker.__file__).read_text(), encoding="utf-8"
    )
    monkeypatch.setattr(kaggle_session, "ROOT", tmp_path)
    versions = quality.implementation_signatures()
    source, digest = worker_source()
    assert digest == hashlib.sha256(source.encode()).hexdigest()
    assert digest == versions["worker"] == gpu_worker.implementation_signature()
    assert server.implementation_signature() == versions["verifier"]
    assert '\nif __name__ == "__main__":' not in source
    compile(source, "fablis_notebook_fixture", "exec")


def test_notebook_without_file_uses_explicit_hash_and_unknown_is_not_current(monkeypatch):
    monkeypatch.delitem(gpu_worker.__dict__, "__file__")
    monkeypatch.delenv("FABLIS_GPU_WORKER_IMPLEMENTATION_SHA256", raising=False)
    assert gpu_worker.implementation_signature() is None
    monkeypatch.setenv("FABLIS_GPU_WORKER_IMPLEMENTATION_SHA256", "invalid")
    assert gpu_worker.implementation_signature() is None
    monkeypatch.setenv("FABLIS_GPU_WORKER_IMPLEMENTATION_SHA256", "a" * 64)
    assert gpu_worker.implementation_signature() == "a" * 64


def test_quality_release_requires_current_worker_and_verifier_code():
    current = basis()
    assert quality.quality_signature("diffusers_t2i", current, "classification")
    for value in (None, "0" * 64):
        assert (
            quality.quality_signature(
                "diffusers_t2i", {**current, "generation_implementation": value}, "classification"
            )
            is None
        )
        assert (
            quality.quality_signature(
                "diffusers_t2i",
                {
                    **current,
                    "verification": {**current["verification"], "implementation_sha256": value},
                },
                "classification",
            )
            is None
        )


def test_code_changes_invalidate_release_even_when_model_revisions_are_unchanged(monkeypatch):
    current = basis()
    old = quality.pipeline_signature()
    versions = quality.implementation_signatures()
    monkeypatch.setattr(
        quality, "implementation_signatures", lambda: {**versions, "worker": "0" * 64}
    )
    assert quality.pipeline_signature() != old
    assert quality.quality_signature("diffusers_t2i", current, "classification") is None


def test_local_generation_does_not_require_an_unrelated_gpu_worker_hash():
    current = {**basis(), "generation_revision": "local-cv-v2"}
    current.pop("generation_implementation")
    assert quality.quality_signature("procedural_cv", current, "classification")


def test_worker_manifest_remains_optional_for_legacy_generation_and_rejects_bad_hashes():
    assert gpu.ModelManifest().worker_implementation_sha256 is None
    assert (
        gpu.ModelManifest(worker_implementation_sha256="a" * 64).worker_implementation_sha256
        == "a" * 64
    )
    with pytest.raises(ValidationError):
        gpu.ModelManifest(worker_implementation_sha256="a" * 40)


def test_reviewed_task_is_leased_and_completed_only_by_approved_worker_implementation(request):
    _, (wid, _), sql, provision, signed, seed = request.getfixturevalue("stack")
    worker = provision(wid)
    ids = seed(wid)
    pin = "a" * 64
    sql(
        wid,
        "UPDATE gpu_tasks SET request=request||CAST(:pin AS jsonb) WHERE id=:id RETURNING id",
        pin=json.dumps({"required_worker_implementation_sha256": pin}),
        id=ids["task"],
    )
    claim = "/api/v1/internal/gpu/claim"
    assert signed(worker["token"], claim).json()["task"] is None
    assert (
        signed(worker["token"], claim, {"worker_implementation_sha256": "b" * 64}).json()["task"]
        is None
    )
    task = signed(worker["token"], claim, {"worker_implementation_sha256": pin}).json()["task"]
    assert task["id"] == str(ids["task"])
    complete = f"/api/v1/internal/gpu/tasks/{ids['task']}/complete"
    denied = signed(worker["token"], complete, {"lease_id": task["lease_id"]})
    assert denied.status_code == 409 and denied.json()["code"] == "worker_implementation_mismatch"
    stream = io.BytesIO()
    Image.new("RGB", (80, 80), "navy").save(stream, format="PNG")
    storage.put(
        gpu.output_key({"workspace_id": wid, "id": ids["task"]}, UUID(task["lease_id"])),
        stream.getvalue(),
    )
    result = signed(
        worker["token"],
        complete,
        {"lease_id": task["lease_id"], "worker_implementation_sha256": pin},
    )
    assert result.status_code == 200, result.text
    request = sql(wid, "SELECT request FROM gpu_tasks WHERE id=:id", id=ids["task"])["request"]
    assert request["worker_evidence"]["worker_implementation_sha256"] == pin
