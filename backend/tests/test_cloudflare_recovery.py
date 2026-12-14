"""Mock-only partial-run recovery, receipts and contrast evidence regressions."""

import asyncio
import hashlib
import io
import json
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from botocore.exceptions import ClientError
from PIL import Image

from app.platform.datasets import results
from app.platform.generation import cloudflare_images as cf
from app.platform.persistence import storage
from app.platform.planning.compact import CompactIntent, preserve_explicit_requirements
from app.platform.verification import verification


@pytest.mark.parametrize("decision", ["rejected", "review", "accepted"])
def test_failed_run_review_retains_acceptance_gate(monkeypatch, decision):
    image = {"id": uuid4(), "job_id": uuid4(), "workspace_id": uuid4(), "params": {}}
    writes = []

    async def resource(*args):
        return image

    async def locked(*args):
        return {"state": "failed"}

    async def query(*args, **kwargs):
        writes.append(kwargs)

    async def one(*args, **kwargs):
        return {"id": uuid4()}

    async def acceptance(*args):
        return {image["id"]: ["V14 requires current passing evidence"]}

    monkeypatch.setattr(results, "resource", resource)
    monkeypatch.setattr(results, "locked_job", locked)
    monkeypatch.setattr(results, "query", query)
    monkeypatch.setattr(results, "one", one)
    monkeypatch.setattr(results, "image_acceptance", acceptance)
    if decision == "accepted":
        with pytest.raises(Exception) as error:
            asyncio.run(
                results.decide(
                    image["id"], results.Decision(decision=decision), None, {"id": uuid4()}
                )
            )
        assert error.value.status_code == 409
        assert not writes
    else:
        answer = asyncio.run(
            results.decide(image["id"], results.Decision(decision=decision), None, {"id": uuid4()})
        )
        assert answer["status"] == decision
        assert writes


def test_failed_candidate_regeneration_plans_one_replacement_without_generation(monkeypatch):
    source_id, child_id, image_id, plan_id = [uuid4() for _ in range(4)]
    image = {
        "id": image_id,
        "job_id": source_id,
        "origin": "generated",
        "params": {"target_class": "sample"},
    }
    writes = []

    async def resource(*args):
        assert args[-1] == "editor"
        return image

    async def locked(*args):
        return {"id": source_id, "state": "failed", "current_plan_id": plan_id}

    async def one(db, sql, **kwargs):
        if "max(stage_index)" in sql:
            return {"n": 0}
        return {"id": plan_id, "task_spec": {"classes": [{"name": "sample"}]}}

    async def clone(*args):
        return {"id": child_id}

    async def query(*args, **kwargs):
        writes.append(kwargs)

    monkeypatch.setattr(results, "resource", resource)
    monkeypatch.setattr(results, "locked_job", locked)
    monkeypatch.setattr(results, "one", one)
    monkeypatch.setattr(results, "clone", clone)
    monkeypatch.setattr(results, "query", query)
    child = asyncio.run(results.regenerate(image_id, None, {"id": uuid4()}))
    assert child["id"] == child_id
    payload = json.loads(writes[0]["patch"])["overrides"]
    assert payload["target_count"] == 1
    assert payload["class_allocation"] == {"sample": 1}
    assert payload["stages"][0]["params"]["replacement_context"] == str(child_id)
    assert writes[0]["id"] == child_id and image["job_id"] == source_id


def test_receipt_reuses_generated_bytes_after_db_rollback(monkeypatch):
    blobs, calls = {}, []

    def get(key):
        if key not in blobs:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return blobs[key]

    monkeypatch.setattr(storage, "get", get)
    monkeypatch.setattr(storage, "put", lambda key, raw: blobs.update({key: raw}))

    async def generate(*args):
        calls.append(1)
        return b"verified-by-provider-wrapper", (1024, 1024), "one photograph", "model"

    monkeypatch.setattr(cf, "generate", generate)
    request = {"seed": 8, "prompt": "one photograph", "pipeline_signature": "old-verifier"}
    first = asyncio.run(cf.generate_once(None, request, None, "tenant/candidate.png"))
    assert asyncio.run(cf.generate_once(None, request, None, "tenant/candidate.png")) == first
    assert len(calls) == 1
    changed_code = {**request, "pipeline_signature": "new-verifier"}
    assert asyncio.run(cf.generate_once(None, changed_code, None, "tenant/candidate.png")) == first
    # Legacy receipts migrate only when the original provenance proves the full request hash.
    key = "tenant/candidate.png.receipt.json"
    legacy = json.loads(blobs[key])
    legacy.pop("fingerprint_version")
    legacy["fingerprint"] = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    blobs[key] = json.dumps(legacy).encode()
    with pytest.raises(ValueError, match="request changed"):
        asyncio.run(cf.generate_once(None, changed_code, None, "tenant/candidate.png"))
    assert asyncio.run(cf.generate_once(None, changed_code, None, "tenant/candidate.png",
        legacy_pipeline_signatures=["old-verifier"])) == first
    assert json.loads(blobs[key])["fingerprint_version"] == 2
    with pytest.raises(ValueError, match="request changed"):
        asyncio.run(cf.generate_once(None, {**request, "seed": 9}, None, "tenant/candidate.png"))
    assert len(calls) == 1


def test_ambiguous_receipt_blocks_duplicate_inference(monkeypatch):
    blobs = {}

    def get(key):
        if key not in blobs:
            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return blobs[key]

    monkeypatch.setattr(storage, "get", get)
    monkeypatch.setattr(storage, "put", lambda key, raw: blobs.update({key: raw}))
    calls = []

    async def generate(*args):
        calls.append(1)
        raise ValueError("Network outcome uncertain")

    monkeypatch.setattr(cf, "generate", generate)
    with pytest.raises(ValueError):
        asyncio.run(cf.generate_once(None, {"seed": 8}, None, "candidate"))
    with pytest.raises(cf.CloudflareRequestError, match="reconciliation"):
        asyncio.run(cf.generate_once(None, {"seed": 8}, None, "candidate"))
    assert len(calls) == 1


def test_provider_validation_errors_are_bounded_and_sanitized():
    config = SimpleNamespace(cloudflare_api_token="secret-token", cloudflare_account_id="account")
    response = httpx.Response(
        400,
        json={
            "errors": [
                {
                    "code": 1000,
                    "message": "Invalid width; secret-token account https://private.invalid",
                }
            ]
        },
    )
    details = cf.provider_error(
        response, "klein", {"seed": 5, "width": 1024, "prompt": "one image"}, config
    )
    assert details["permanent"] and details["candidate_request"]["seed"] == 5
    assert "Invalid width" in details["errors"][0]["message"]
    assert "secret-token" not in json.dumps(details) and "private.invalid" not in json.dumps(
        details
    )


def test_http_400_is_actionable_and_not_retried(monkeypatch):
    calls = []

    async def post(*args, **kwargs):
        calls.append(1)
        return httpx.Response(
            400, json={"errors": [{"code": 1000, "message": "Invalid width field"}]}
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    config = SimpleNamespace(
        cloudflare_workers_ai_free_enabled=True,
        cloudflare_account_id="a" * 32,
        cloudflare_api_token="token",
        cloudflare_model_id_schnell="",
        cloudflare_model_id_klein="klein",
    )
    with pytest.raises(cf.CloudflareRequestError, match="Invalid width field") as error:
        asyncio.run(
            cf.generate(
                config,
                {
                    "seed": 1,
                    "width": 1024,
                    "height": 1024,
                    "prompt": "one photograph",
                    "negative_prompt": "",
                },
            )
        )
    assert len(calls) == 1 and error.value.details["permanent"]


def test_permanent_provider_failure_cannot_be_retried_unchanged(monkeypatch):
    async def resource(*args):
        return {"state": "failed", "error": {"provider_details": {"permanent": True}}}

    monkeypatch.setattr(results, "resource", resource)
    monkeypatch.setattr(results, "locked_job", resource)
    with pytest.raises(Exception) as error:
        asyncio.run(results.retry(uuid4(), None, {"id": uuid4()}))
    assert error.value.status_code == 409


def test_collection_and_attribute_misrouting_are_rejected_without_llm():
    intent = CompactIntent(
        supported=True,
        policy_allowed=True,
        reference_role="source",
        visual_description="A collection of photographs",
        reference_purpose="source_edit",
    )
    with pytest.raises(ValueError, match="ONE photograph"):
        preserve_explicit_requirements(
            intent, "Generate 5 separate photographs similar to the reference"
        )
    intent.visual_description = "A single photograph"
    with pytest.raises(ValueError, match="source_edit"):
        preserve_explicit_requirements(
            intent, "Generate 5 images with texture matching the reference"
        )


def test_clip_alternatives_are_individual_and_uncalibrated(monkeypatch):
    seen = []

    async def post(self, url, **kwargs):
        seen.append(kwargs["json"])
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "clip": {"positive": [0.15, 0.15], "negative": [0.18, 0.12]},
                "dinov2": {"outcome": "warn"},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(
        verification, "get_settings", lambda: SimpleNamespace(verifier_url="http://verifier")
    )
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16)).save(buffer, format="PNG")
    result = asyncio.run(
        verification.independent_checks(
            buffer.getvalue(),
            [],
            [
                {
                    "positive_prompt": "A photograph of the subject in front view",
                    "negative_prompt": "opposite of front view",
                    "contrast_captions": [
                        "A photograph of the subject in side view",
                        "A photograph of the subject in rear view",
                    ],
                }
            ],
        )
    )
    assert len(seen[0]["negative"]) == 2 and all(";" not in c for c in seen[0]["negative"])
    row = result["details"]["clip"]["requirements"][0]
    assert row["state"] == "uncertain" and row["contrast_direction"] == "alternative"
    assert len(row["alternative_scores"]) == 2 and not row["calibrated"]


def test_retry_reserves_only_remaining_approved_candidates(monkeypatch):
    job = {
        "id": uuid4(),
        "workspace_id": uuid4(),
        "state": "failed",
        "error": {},
        "current_plan_id": "same",
        "approved_plan_id": "same",
        "credits_spent": Decimal(3),
        "credits_held": Decimal(0),
        "budget_cap_credits": Decimal(5),
    }
    writes = []

    async def resource(*args):
        return job

    async def one(db, sql, **kwargs):
        return {"kind": "preview"} if "plan_approvals" in sql else {"n": 2}

    async def query(db, sql, **kwargs):
        writes.append((sql, kwargs))

    async def noop(*args, **kwargs):
        pass

    async def balance(*args):
        return {"available": Decimal(100)}

    async def change(*args):
        return job

    for name, fn in {
        "resource": resource,
        "locked_job": resource,
        "one": one,
        "query": query,
        "reserve_compute_slot": noop,
        "settle_hold": noop,
        "enqueue": noop,
        "balance": balance,
        "change_state": change,
    }.items():
        monkeypatch.setattr(results, name, fn)
    asyncio.run(results.retry(job["id"], None, {"id": uuid4()}))
    hold = next(params for sql, params in writes if "INSERT INTO credit_ledger" in sql)
    assert hold["amount"] == -2
    assert not any("UPDATE images" in sql for sql, _ in writes)
