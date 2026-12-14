"""Offline transport and evidence contracts; no provider or model is contacted."""

import asyncio
import hashlib
import io
import json

import httpx
import pytest
from PIL import Image

from app.core.settings import Settings
from app.platform.inference import vlm_client
from app.platform.inference.vlm_contracts import ReferenceEvidence
from app.platform.planning.reference_understanding import cache_schema, understand_reference
from app.platform.verification import visual_verification as visual_reasoning


def pixels():
    stream = io.BytesIO()
    Image.new("RGB", (32, 24), "blue").save(stream, format="PNG")
    return stream.getvalue()


def reference():
    return dict(
        description="Blue subject in visible scene",
        visible_subjects=["subject"],
        visible_attributes=["blue"],
        localized_features=[],
        camera="front",
        lighting="daylight",
        background="plain",
        uncertainty=[],
    )


def verdict(state="supported", safety="safe", composition="single_image"):
    return dict(
        candidate_id=hashlib.sha256(pixels()).hexdigest(),
        requirements=[dict(id="r1", state=state, evidence="Visible blue surface")],
        class_observations=["subject"],
        exclusions=[],
        realism="photographic",
        artifacts=[],
        composition=composition,
        safety=safety,
        uncertainty=[],
    )


def mock_transport(monkeypatch, outputs):
    calls = []

    def handle(request):
        calls.append(json.loads(request.content))
        value = outputs[min(len(calls) - 1, len(outputs) - 1)]
        if isinstance(value, int):
            return httpx.Response(value)
        return httpx.Response(
            200,
            json={
                "message": {"content": json.dumps(value)},
                "prompt_eval_count": 100,
                "eval_count": 50,
            },
        )

    original = httpx.Client
    monkeypatch.setattr(
        vlm_client.httpx,
        "Client",
        lambda **kw: original(transport=httpx.MockTransport(handle), **kw),
    )
    return calls


def config(**kw):
    return Settings(_env_file=None, vlm_enabled=True, **kw)


def test_real_ollama_transport_contract_and_reference_mapping(monkeypatch):
    calls = mock_transport(monkeypatch, [reference()])
    asset = {"bytes": pixels()}
    result = understand_reference(config(), asset, "Preserve blue, vary background")
    assert result["visible_attributes"] == ["blue"]
    assert result["regions"] == []
    assert asset["vlm_evidence"]["image_hashes"] == [hashlib.sha256(pixels()).hexdigest()]
    assert calls[0]["model"] == "qwen2.5vl:3b"
    assert calls[0]["messages"][-1]["images"]
    assert calls[0]["format"]["additionalProperties"] is False
    assert "Preserve blue, vary background" not in calls[0]["messages"][-1]["content"]
    assert "User requirements outrank observations" not in calls[0]["messages"][-1]["content"]
    assert cache_schema("preserve blue") != cache_schema("change blue")


def test_schema_correction_is_bounded(monkeypatch):
    calls = mock_transport(monkeypatch, [{}, {}])
    with pytest.raises(vlm_client.VLMUnavailable, match="one schema correction"):
        vlm_client.infer(config(), ReferenceEvidence, "observe", [pixels()], purpose="reference")
    assert len(calls) == 2


@pytest.mark.parametrize("status", [400, 404, 429])
def test_provider_errors_do_not_retry_or_fallback(monkeypatch, status):
    calls = mock_transport(monkeypatch, [status])
    with pytest.raises(vlm_client.VLMUnavailable, match=f"HTTP {status}"):
        vlm_client.infer(config(), ReferenceEvidence, "observe", [pixels()], purpose="reference")
    assert len(calls) == 1


def test_disabled_and_budget_exhaustion_send_nothing(monkeypatch):
    calls = mock_transport(monkeypatch, [reference()])
    for settings in [config(vlm_max_calls=0), Settings(_env_file=None, vlm_enabled=False)]:
        with pytest.raises(vlm_client.VLMUnavailable):
            vlm_client.infer(
                settings, ReferenceEvidence, "observe", [pixels()], purpose="reference"
            )
    assert calls == []


@pytest.mark.parametrize(
    "state,safety,composition,expected",
    [
        ("supported", "safe", "single_image", "warn"),
        ("uncertain", "uncertain", "uncertain", "warn"),
        ("not_applicable", "safe", "single_image", "warn"),
        ("contradicted", "safe", "single_image", "fail"),
        ("supported", "unsafe", "single_image", "fail"),
        ("supported", "safe", "collage", "fail"),
    ],
)
def test_independent_verification_never_fabricates_pass(
    monkeypatch, state, safety, composition, expected
):
    mock_transport(monkeypatch, [verdict(state, safety, composition)])
    outcome, details = asyncio.run(
        visual_reasoning.verify_candidate(
            config(), pixels(), [], ["subject"], [{"id": "r1", "hard": True}], {}
        )
    )
    assert outcome == expected
    assert details["requires_human_review"]
    assert details["calibrated"] is False
    assert details["refinement_actionable"] == (
        (state == "contradicted" or composition == "collage") and safety != "unsafe")


def test_observed_collage_exclusion_cannot_be_hidden_by_composition_enum(monkeypatch):
    response = verdict("uncertain", "uncertain", "single_image")
    response["exclusions"] = ["collage", "multiple-photographs"]
    response["requirements"][0]["evidence"] = "The image is a collage of four photographs"
    mock_transport(monkeypatch, [response])
    outcome, details = asyncio.run(visual_reasoning.verify_candidate(
        config(), pixels(), [], ["subject"], [{"id": "r1", "hard": True}]))
    assert outcome == "fail"
    assert details["visual_evidence"]["composition"] == "single_image"
    assert details["refinement_actionable"]


def test_copied_negative_list_is_not_an_observed_collage(monkeypatch):
    response = verdict("supported", "safe", "single_image")
    response["exclusions"] = ["logos", "text", "collage"]
    response["requirements"][0]["evidence"] = "The image is not a collage"
    mock_transport(monkeypatch, [response])
    outcome, details = asyncio.run(visual_reasoning.verify_candidate(
        config(), pixels(), [], ["subject"], [{"id": "r1", "hard": True}]))
    assert outcome == "warn"
    assert not details["refinement_actionable"]


def test_wrong_candidate_or_missing_requirement_fails_closed(monkeypatch):
    wrong = verdict()
    wrong["requirements"] = []
    mock_transport(monkeypatch, [wrong])
    outcome, details = asyncio.run(
        visual_reasoning.verify_candidate(config(), pixels(), [], ["subject"], [{"id": "r1"}])
    )
    assert outcome == "error"
    assert details["independent_ready"] is False


def test_verifier_does_not_present_clip_comparison_captions_as_pixel_evidence(monkeypatch):
    from app.platform.inference.vlm_contracts import VerificationEvidence

    async def capture(settings, schema, prompt, images, *, purpose, output_schema):
        assert "misleading comparison caption" not in prompt
        assert '"id": "r1"' in prompt and "A visible blue subject" in prompt
        assert "only visible image defects" in prompt
        assert output_schema["properties"]["candidate_id"]["const"] == (
            hashlib.sha256(pixels()).hexdigest()
        )
        assert output_schema["$defs"]["Evidence"]["properties"]["id"]["enum"] == ["r1"]
        assert output_schema["properties"]["requirements"]["required"] == ["r1"]
        criterion_schema = output_schema["properties"]["requirements"]["properties"]["r1"]
        assert "state" in criterion_schema["properties"]
        assert output_schema["properties"]["class_observations"]["items"]["enum"] == ["subject"]
        return VerificationEvidence.model_validate(verdict()), {"calibrated": False}

    monkeypatch.setattr(visual_reasoning, "infer_async", capture)
    outcome, _ = asyncio.run(visual_reasoning.verify_candidate(
        config(), pixels(), [], ["subject"], [{"id": "r1", "description": "A visible blue subject",
        "negative_prompt": "misleading comparison caption",
        "contrast_captions": ["misleading comparison caption"]}]
    ))
    assert outcome == "warn"


def test_verification_unavailable_preserves_review(monkeypatch):
    mock_transport(monkeypatch, [404])
    outcome, details = asyncio.run(
        visual_reasoning.verify_candidate(config(), pixels(), [], ["subject"], [{"id": "r1"}])
    )
    assert outcome == "error" and details["requires_human_review"]


def test_keyed_wire_evidence_preserves_observations_and_coverage_guards(monkeypatch):
    response = verdict()
    response["requirements"] = {"r1": {"state": "supported", "evidence": "Visible blue subject"}}
    calls = mock_transport(monkeypatch, [response])
    outcome, details = asyncio.run(visual_reasoning.verify_candidate(
        config(), pixels(), [], ["subject"], [{"id": "r1", "description": "blue subject"}]))
    assert outcome == "warn"
    assert details["visual_evidence"]["requirements"] == [
        {"id": "r1", "state": "supported", "evidence": "Visible blue subject"}]
    assert calls[0]["format"]["properties"]["requirements"]["required"] == ["r1"]


def test_evaluation_wires_vlm_without_external_groq(monkeypatch):
    from app.platform.execution import orchestrator as execution

    async def checks(*args, **kwargs):
        return {"outcome": "warn", "details": {"clip": {}}}

    async def verify(*args, **kwargs):
        return "fail", {"visual_evidence": verdict(safety="unsafe"), "calibrated": False}

    monkeypatch.setattr(execution, "get_settings", lambda: config(external_inference_enabled=False))
    monkeypatch.setattr(execution, "independent_checks", checks)
    monkeypatch.setattr(visual_reasoning, "verify_candidate", verify)
    label, domain, outcome, detail = asyncio.run(
        execution.evaluate_output(pixels(), [], ["subject"], [{"id": "r1"}])
    )
    assert outcome == "fail" and label["safe"] is False
    assert domain["details"]["vlm"]["visual_evidence"]["safety"] == "unsafe"


def test_durable_cache_is_tenant_scoped_and_never_transmits_again(monkeypatch):
    from app.platform.planning import inference_budget

    calls = mock_transport(monkeypatch, [reference()])
    seen = []

    async def cached(context, fingerprint):
        seen.append((context, fingerprint))
        return {
            "id": "cached",
            "evidence": {"response": {"message": {"content": json.dumps(reference())}}},
        }

    monkeypatch.setattr(inference_budget, "cached_call", cached)
    token = inference_budget.inference_context.set(
        {"workspace_id": "workspace-a", "job_id": "job-a", "request_key": "old"}
    )
    try:
        observed, _ = vlm_client.infer(
            config(vlm_max_calls=0), ReferenceEvidence, "observe", [pixels()], purpose="reference"
        )
    finally:
        inference_budget.inference_context.reset(token)
    assert observed.description == reference()["description"]
    assert calls == [] and seen[0][0]["workspace_id"] == "workspace-a"
    assert seen[0][0]["request_key"] == "vlm-v1"


def test_five_independent_manifests_reuse_deterministic_assignments():
    from app.platform.planning.candidate_manifest import compile_candidate

    stage = {
        "adapter_id": "diffusers_t2i",
        "params": {
            "classes": ["subject"],
            "single_image": True,
            "variation_axes": {"environment": ["studio", "office", "garden", "street", "home"]},
        },
    }
    manifests = [compile_candidate(stage, i) for i in range(5)]
    assert [m["candidate_index"] for m in manifests] == list(range(5))
    assert len({m["variation_assignment"]["environment"] for m in manifests}) == 5
    assert all(m["single_image"] and not m["variation_evidence"]["observed"] for m in manifests)
    assert compile_candidate(stage, 2) == manifests[2]


def test_generation_canonical_imports_resolve():
    from app.platform.generation import cloudflare_images, gpu, gpu_relay
    assert cloudflare_images.__name__ == "app.platform.generation.cloudflare_images"
    assert gpu.__name__ == "app.platform.generation.gpu"
    assert gpu_relay.__name__ == "app.platform.generation.gpu_relay"


def test_unpinned_vlm_cannot_reuse_quality_release(monkeypatch):
    from app.core import settings
    from app.platform.verification.quality import quality_signature

    monkeypatch.setattr(settings, "get_settings", lambda: config())
    assert (
        quality_signature("diffusers_t2i", {"generation_revision": "old"}, "classification") is None
    )


def test_reference_crop_preserves_source_and_crop_provenance(monkeypatch):
    mock_transport(monkeypatch, [reference()])
    asset = {"bytes": pixels(), "analysis_region": [0.25, 0.25, 0.5, 0.5]}
    understand_reference(config(), asset, "Match selected feature")
    evidence = asset["vlm_evidence"]
    assert evidence["source_sha256"] == hashlib.sha256(pixels()).hexdigest()
    assert evidence["image_hashes"][0] != evidence["source_sha256"]
    assert evidence["reference_region"] == [0.25, 0.25, 0.5, 0.5]


def test_new_peer_refreshes_earlier_diversity_without_inference(monkeypatch):
    from uuid import uuid4

    import numpy as np

    from app.platform.inference import embeddings

    peer, current, job_id, workspace_id = [uuid4() for _ in range(4)]
    captured = []

    async def rows(*args, **kwargs):
        return [{"image_id": peer}]

    async def query(db, sql, **kwargs):
        captured.append((sql, kwargs))

    monkeypatch.setattr(embeddings, "all_rows", rows)
    monkeypatch.setattr(embeddings, "query", query)
    monkeypatch.setattr(embeddings, "load_rows", lambda rows: [np.ones(384) / np.sqrt(384)])
    monkeypatch.setattr(embeddings.storage, "put", lambda *args: None)
    result = asyncio.run(
        embeddings.record_embedding(
            None,
            {"id": job_id, "workspace_id": workspace_id},
            current,
            np.ones(384),
            {"dino_revision": "a" * 40},
        )
    )
    updates = [(sql, args) for sql, args in captured if "verification_results" in sql]
    assert result["outcome"] == "warn" and len(updates) == 1
    assert json.loads(updates[0][1]["pairs"])[0]["image_id"] == str(peer)
    assert "NOT EXISTS" in updates[0][0]
