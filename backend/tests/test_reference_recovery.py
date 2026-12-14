"""Exact stored failure and ambiguity recovery, entirely mocked/offline."""

import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.platform.planning.compact import (
    CompactIntent,
    normalize_reference_semantics,
    try_compact,
)
from app.platform.planning.planner import PlannerError

PROMPT = (
    "Generate 5 separate photorealistic images of different cars (hatchbacks, sedans, and SUVs) "
    "with dents matching the provided reference image in shape, size, depth, and severity. "
    "Vary vehicle models, colors, camera angles, realistic everyday backgrounds, and natural "
    "lighting conditions. Ensure physically accurate body deformation, realistic paint "
    "reflections, and authentic smartphone photography. No additional damage, artificial "
    "effects, or collages."
)


def corrected():
    # Stored second response: semantic structure error and incorrectly changed feature traits.
    return dict(
        generation_subject="cars",
        visual_description="A photograph of a car with a dent, "
        "matching the provided reference image in shape, size, depth, and severity",
        classes=[{"name": n} for n in ("hatchback", "sedan", "SUV")],
        required_attributes=["photorealistic photograph"],
        preserve_attributes=[],
        change_attributes=[
            "model",
            "color",
            "dent shape",
            "dent size",
            "dent depth",
            "dent severity",
        ],
        reference_purpose="structure",
        reference_role="source",
        change_extent="substantial",
        forbidden=[],
        custom_axes=[
            {"name": "camera_angle", "values": ["front", "side"]},
            {"name": "environment", "values": ["home interior", "office interior"]},
            {"name": "lighting", "values": ["daylight", "warm artificial light"]},
        ],
        operation="create",
        content_policy="allowed",
        environments=["home interior", "office interior"],
        camera_angles=["front", "side"],
        lighting=["daylight", "warm artificial light"],
        target_count=5,
        pixel_conditioning_required=True,
    )


def test_live_explicit_feature_only_reference_is_not_source_editing():
    intent = CompactIntent(supported=True, policy_allowed=True, reference_role="source").model_copy(update={
        "generation_mode": "create", "reference_purpose": "source_edit",
        "reference_role": "source", "preserve_attributes": ["glossy blue ceramic appearance", "rounded handle shape"],
    })
    prompt = ("Generate 2 photographs of mugs. Use the uploaded reference only for its "
              "glossy blue ceramic appearance and rounded handle shape. Create different mugs "
              "in kitchen and office settings, not the exact same mug or source scene.")
    result = normalize_reference_semantics(intent, prompt, {})
    assert result.reference_purpose == "attribute"
    assert result.reference_role == "inspiration"
    assert result.generation_mode == "create"
    assert "rounded handle shape" in result.preserve_attributes


def test_output_segmentation_mask_does_not_require_reference_conditioning():
    intent = CompactIntent(supported=True, policy_allowed=True, reference_role="none",
                           generation_mode="create", pixel_conditioning_required=True)
    result = normalize_reference_semantics(intent,
        "Generate 1 photograph of an apple. Instance segmentation: binary mask for apple.",
        {"label_type": "mask"}, has_references=False)
    assert result.reference_role == "none"
    assert result.reference_purpose is None
    assert result.pixel_conditioning_required is False


def test_whole_source_relighting_and_explicit_edit_override_are_not_resemblance():
    from app.platform.planning.compact import preserve_explicit_requirements

    intent = CompactIntent(supported=True, policy_allowed=True, reference_role="source",
                           generation_mode="edit", reference_purpose="source_edit")
    assert preserve_explicit_requirements(intent, "Relighting the entire uploaded image.") is intent
    assert preserve_explicit_requirements(intent, "Warm sunset lighting.",
        {"operation": "edit", "reference_purpose": "source_edit"}) is intent


def config():
    return SimpleNamespace(
        planner_model="unused",
        planner_api_key="",
        planner_provider="groq",
        ollama_planning_enabled=True,
        ollama_model="qwen2.5:3b",
        ollama_base_url="http://local.invalid",
        external_inference_enabled=False,
    )


def mocked_responses(monkeypatch, outputs):
    calls = []

    def post(self, url, **kwargs):
        assert url == "http://local.invalid/api/chat"
        calls.append(kwargs["json"])
        assert len(calls) <= len(outputs), "No additional LLM retries permitted"
        return httpx.Response(
            200, json={"message": {"content": json.dumps(outputs[len(calls) - 1])}}
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    return calls


def original():
    first = corrected()
    first.update(
        generation_subject="cars (hatchbacks, sedans, SUVs)",
        visual_description="A collection of five photorealistic images "
        "of different car models with dents",
        reference_purpose="source_edit",
        preserve_attributes=["shape", "size", "depth", "severity of dents"],
        change_attributes=["model", "color", "camera angle", "background", "lighting"],
    )
    return first


def test_exact_original_and_correction_recover_attribute_semantics(monkeypatch):
    calls = mocked_responses(monkeypatch, [original(), corrected()])
    adapters = {"diffusers_ip_adapter": {"enabled": True, "capabilities": {"modes": ["create"]}}}
    with httpx.Client() as client:
        proposal, _ = try_compact(
            client,
            config(),
            PROMPT,
            [{"id": uuid4()}],
            adapters,
            {"target_count": 5, "quality_level": "balanced"},
        )
    assert len(calls) == 2
    task = proposal.task_spec
    assert task.reference_purpose == "attribute" and task.reference_role == "inspiration"
    assert task.target_count == 5 and task.operation == "create"
    assert proposal.stages[0].adapter_id == "diffusers_ip_adapter"
    assert {"dent shape", "dent size", "dent depth", "dent severity"} <= set(
        task.preserve_attributes
    )
    assert "model" in task.required_attributes and "color" in task.required_attributes
    assert {"additional damage", "artificial effects", "collages"} <= set(
        task.constraints.forbidden
    )
    assert proposal.reference_analysis == []
    assert any(
        "shape, size, depth, and severity" in r.positive_prompt
        for r in proposal.visual_requirements
    )
    assert task.variations.custom[0].values == ["home interior", "office interior"]


def test_same_recovery_reaches_cloudflare_capability_gate_not_validation_failure(monkeypatch):
    calls = mocked_responses(monkeypatch, [original(), corrected()])
    adapters = {
        "diffusers_ip_adapter": {
            "enabled": False,
            "runtime_blockers": ["No compatible GPU worker"],
        },
        "diffusers_t2i": {
            "enabled": True,
            "fallback_provider": "cloudflare_workers_ai",
            "capabilities": {"modes": ["create"]},
        },
    }
    with httpx.Client() as client:
        proposal, _ = try_compact(
            client, config(), PROMPT, [{"id": uuid4()}], adapters, {"target_count": 5}
        )
    assert len(calls) == 2
    assert not proposal.questions
    assert proposal.stages[0].adapter_id == "diffusers_t2i"
    assert proposal.task_spec.reference_purpose == "attribute"
    assert not proposal.stages[0].params.get("compilation_blocker")


@pytest.mark.parametrize("purpose", ["structure", "source_edit"])
def test_genuinely_ambiguous_reference_asks_user_without_retry(monkeypatch, purpose):
    data = corrected()
    data["reference_purpose"] = purpose
    calls = mocked_responses(monkeypatch, [data])
    with httpx.Client() as client, pytest.raises(PlannerError) as error:
        try_compact(
            client,
            config(),
            "Generate 5 images using this reference. Vary camera angles.",
            [{"id": uuid4()}],
            {},
            {},
        )
    assert error.value.code == "reference_purpose_clarification"
    assert "reference" in str(error.value) and "?" in str(error.value)
    assert len(calls) == 1


def test_ambiguous_reference_never_overrides_policy_screen(monkeypatch):
    data = corrected()
    data["content_policy"] = "prohibited"
    calls = mocked_responses(monkeypatch, [data])
    with httpx.Client() as client, pytest.raises(PlannerError) as error:
        try_compact(
            client, config(), "Generate 5 images using this reference.", [{"id": uuid4()}], {}, {}
        )
    assert error.value.code == "policy_violation" and len(calls) == 1


def test_preserve_and_vary_same_feature_requires_user_clarification():
    from app.platform.planning.compact import ReferenceClarification

    intent = CompactIntent(
        supported=True,
        policy_allowed=True,
        reference_role="structure",
        reference_purpose="structure",
    )
    with pytest.raises(ReferenceClarification, match="both preserved and changed"):
        normalize_reference_semantics(
            intent,
            "Generate images with weave matching the reference image in density. Vary density.",
            {},
        )


@pytest.mark.parametrize(
    "purpose,prompt",
    [
        ("structure", "Preserve reference layout and pose"),
        ("identity", "Keep exact object identity with texture matching the reference"),
        ("source_edit", "Edit this source image with texture matching the reference"),
    ],
)
def test_explicit_reference_distinctions_are_not_rewritten(purpose, prompt):
    intent = CompactIntent(
        supported=True, policy_allowed=True, reference_role="source", reference_purpose=purpose
    )
    assert normalize_reference_semantics(intent, prompt, {}).reference_purpose == purpose


def test_normalization_is_domain_independent_idempotent_and_preserves_overrides():
    prompt = (
        "Generate 5 images with weave matching the reference image in density and pattern. "
        "Vary object colors."
    )
    intent = CompactIntent(
        supported=True,
        policy_allowed=True,
        reference_role="structure",
        reference_purpose="structure",
        change_attributes=["weave density", "color"],
        required_attributes=["close framing"],
    )
    recovered = normalize_reference_semantics(intent, prompt, {})
    assert recovered.reference_purpose == "attribute"
    assert recovered.change_attributes == ["color"] and recovered.required_attributes == [
        "close framing"
    ]
    assert (
        normalize_reference_semantics(recovered, prompt, {}).model_dump() == recovered.model_dump()
    )
    assert (
        normalize_reference_semantics(
            intent, prompt, {"reference_purpose": "structure"}
        ).reference_purpose
        == "structure"
    )
