"""Stored planning failure reproduced without LLM, verifier or GPU inference."""

import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.platform.planning.compact import try_compact
from app.platform.planning.planner import PlannerError
from app.platform.planning.planning_intelligence import (
    candidate_parameters,
    capability_blockers,
    compile_generation,
)
from app.platform.shared.contracts import Variations

PROMPT = (
    "Generate 5 photorealistic front-view images of different real-world car models "
    "with bonnet dents "
    "similar to the reference image. Preserve only the dent's shape, depth, "
    "and realistic metal "
    "deformation, not the original car. Vary car models, colors, and outdoor environments. "
    "Use natural daylight, realistic reflections, and authentic vehicle proportions. "
    "Avoid CGI, scratches, distorted geometry, and duplicate images. "
    'Create a classification dataset with the class "dent".'
)


def extraction():
    return {
        "operation": "create",
        "content_policy": "allowed",
        "classes": [{"name": "dent"}],
        "generation_subject": "car",
        "target_attribute": "bonnet dent",
        "visual_description": "Photorealistic front-view photograph of a real car "
        "with a bonnet dent, realistic inward metal deformation, natural daylight, "
        "realistic reflections, authentic vehicle proportions, outdoors",
        "preserve_attributes": ["dent shape and depth"],
        "change_attributes": [],
        "required_attributes": [],
        "forbidden": [],
        "target_count": 5,
        "reference_purpose": "attribute",
        "reference_role": "inspiration",
        "pixel_conditioning_required": True,
        "change_extent": "substantial",
        "environments": ["outdoor parking lot", "outdoor plaza"],
        "camera_angles": ["front"],
        "lighting": ["natural daylight"],
        "custom_axes": [
            {"name": "car_models", "values": ["sedan", "hatchback", "convertible", "SUV", "coupe"]},
            {"name": "colors", "values": ["silver", "black", "red", "blue", "white"]},
            {"name": "environments", "values": ["outdoor parking lot", "outdoor plaza"]},
            {"name": "severity", "values": []},
        ],
    }


def registry():
    return {
        "diffusers_ip_adapter": {
            "enabled": False,
            "capabilities": {"modes": ["create"]},
            "runtime_blockers": ["No compatible online worker or operation support"],
        }
    }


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


def test_demonstrated_request_keeps_subject_traits_strategy_and_candidate_axes(monkeypatch):
    calls = []

    def post(self, url, **kwargs):
        assert url == "http://local.invalid/api/chat"
        calls.append(kwargs["json"])
        return httpx.Response(200, json={"message": {"content": json.dumps(extraction())}})

    monkeypatch.setattr(httpx.Client, "post", post)
    with httpx.Client() as client:
        online = {k: {**v, "enabled": True, "runtime_blockers": []} for k,v in registry().items()}
        proposal, _ = try_compact(client, config(), PROMPT, [{"id": uuid4()}], online, {})
    assert len(calls) == 1
    task = proposal.task_spec
    assert task.target_count == 5 and task.classes[0].name == "dent"
    assert task.generation_subject == "car" and task.target_attribute == "bonnet dent"
    assert task.reference_purpose == "attribute" and proposal.reference_analysis == []
    stage = proposal.stages[0]
    assert stage.adapter_id == "diffusers_ip_adapter" and stage.params["operation"] == "ip_adapter"
    assert capability_blockers(proposal.stages, registry(), proposal.strategy.reference_mode)
    assert all(
        term in stage.params["prompt"]
        for term in [
            "car",
            "bonnet dent",
            "front-view",
            "metal deformation",
            "natural daylight",
            "reflections",
            "proportions",
        ]
    )
    assert all(
        term in stage.params["negative_prompt"]
        for term in ["CGI", "scratches", "distorted geometry", "duplicate images"]
    )
    assert stage.params["source_prompt"]
    axes = {v.name: v.values for v in task.variations.custom}
    assert "environments" not in axes and "severity" not in axes
    assert axes["car models"] == ["sedan", "hatchback", "convertible", "SUV", "coupe"]
    assert axes["color"] == ["silver", "black", "red", "blue", "white"]
    requirements = [r.model_dump(mode="json") for r in proposal.visual_requirements]
    assert any(r["contrast_captions"] for r in requirements)
    params = candidate_parameters(
        {**stage.params, "variation_axes": axes, "visual_requirements": requirements}, 2
    )
    result = compile_generation(
        {"adapter_id": stage.adapter_id, "params": params}, params["visual_requirements"], []
    )
    assert "hatchback" in result["prompt"] and "bonnet dent" in result["prompt"]
    assert any("bonnet dent" in r["positive_prompt"] for r in params["visual_requirements"])
    assert not params["variation_evidence"]["observed"]


def test_stored_count_conflict_is_actionable_before_any_inference(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Count conflict must not call inference")

    monkeypatch.setattr(httpx.Client, "post", forbidden)
    with httpx.Client() as client, pytest.raises(PlannerError, match="Count conflict"):
        try_compact(client, config(), PROMPT, [{"id": uuid4()}], registry(), {"target_count": 10})


def test_incomplete_stored_response_gets_bounded_correction_not_superficial_plan(monkeypatch):
    bad = extraction()
    for field in (
        "generation_subject",
        "target_attribute",
        "visual_description",
        "reference_purpose",
    ):
        bad.pop(field)
    bad.update(required_attributes=["photorealistic photograph"], reference_role="source")
    calls = []

    def post(self, url, **kwargs):
        calls.append(kwargs["json"])
        return httpx.Response(200, json={"message": {"content": json.dumps(bad)}})

    monkeypatch.setattr(httpx.Client, "post", post)
    with httpx.Client() as client, pytest.raises(PlannerError, match="generation_subject"):
        try_compact(client, config(), PROMPT, [{"id": uuid4()}], registry(), {})
    assert len(calls) == 2


def test_axis_normalization_is_idempotent_and_domain_independent():
    axes = Variations(
        lighting=["daylight"],
        custom=[
            {"name": "environments", "values": ["studio"]},
            {"name": "environment", "values": ["studio", "laboratory"]},
            {"name": "surface_texture", "values": ["woven", "smooth"]},
            {"name": "lighting", "values": ["daylight"]},
            {"name": "empty", "values": []},
        ],
    )
    assert axes.model_dump() == Variations.model_validate(axes.model_dump()).model_dump()
    assert len(axes.custom) == 2 and axes.custom[0].values == ["studio", "laboratory"]
    assert axes.custom[1].name == "surface texture"
