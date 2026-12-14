"""Approval and capability regressions; no live providers or inference."""

import asyncio
from uuid import uuid4

import pytest

from app.core import settings
from app.core.settings import Settings
from app.platform.generation.router import StrategyUnavailable, resolve_generation_strategy
from app.platform.planning.compact import CompactIntent, build_proposal, resume_reference_transfer

MODEL = "@cf/black-forest-labs/flux-2-klein-4b"


def registry():
    return {
        "diffusers_t2i": {
            "enabled": True,
            "available": True,
            "execution_provider": "cloudflare_workers_ai",
            "execution_model": MODEL,
            "capabilities": {"modes": ["create"]},
        },
        "diffusers_ip_adapter": {"enabled": False, "runtime_blockers": ["No online GPU"]},
    }


def intent():
    return CompactIntent(
        supported=True,
        policy_allowed=True,
        generation_subject="ceramic vase",
        visual_description="One photograph of a vase with a rough surface feature",
        target_attribute="surface texture",
        classes=[{"name": "textured"}],
        target_count=5,
        reference_role="inspiration",
        reference_purpose="attribute",
        pixel_conditioning_required=True,
        preserve_attributes=["feature shape"],
        required_attributes=["visible rough surface"],
    )


def reference(clear=True):
    return {
        "id": uuid4(),
        "vlm_evidence": {
            "observation": {
                "transfer_features": [
                    {
                        "attribute": "texture",
                        "appearance": "rough",
                        "shape": "irregular",
                        "location": "outer surface",
                        "severity": "subtle",
                        "constraints": [],
                        "uncertainty": [] if clear else ["too small"],
                    }
                ]
            }
        },
    }


def observation(ref):
    return {
        "asset_id": str(ref["id"]),
        "description": "Rough ceramic surface",
        "visible_attributes": ["rough"],
        "camera": "front",
        "lighting": "daylight",
        "background": "plain",
        "uncertainty": [],
        "regions": [],
    }


def test_direct_route_failure_uses_disclosed_approximation_in_normal_approval():
    ref = reference()
    plan = build_proposal(intent(), "Generate 5 images", [ref], [], registry(), {})
    assert plan.task_spec.reference_transfer == "direct"
    assert plan.task_spec.reference_purpose == "attribute"
    assert not plan.questions
    assert not plan.stages[0].params["semantic_reference_approved"]
    assert plan.stages[0].params["reference_transfer"] == "semantic"
    assert not plan.stages[0].params.get("compilation_blocker")
    assert plan.stages[0].adapter_id == "diffusers_t2i"
    assert "not guaranteed" in " ".join(plan.strategy.limitations)


def test_approved_semantic_transfer_preserves_intent_and_compiles_feature(monkeypatch):
    monkeypatch.setattr(
        settings, "get_settings", lambda: Settings(_env_file=None, vlm_enabled=True)
    )
    ref = reference()
    plan = build_proposal(
        intent(),
        "Generate 5 images",
        [ref],
        [observation(ref)],
        registry(),
        {"reference_transfer": "semantic"},
    )
    assert plan.task_spec.references == [ref["id"]]
    assert plan.task_spec.preserve_attributes == ["feature shape"]
    assert plan.task_spec.reference_purpose == "attribute"
    assert plan.strategy.reference_mode == "descriptive"
    assert "approximate" in " ".join(plan.strategy.limitations)
    assert plan.stages[0].adapter_id == "diffusers_t2i"
    assert not plan.stages[0].params["semantic_reference_approved"]
    assert "rough" in plan.stages[0].params["prompt"]
    assert "irregular" in plan.stages[0].params["prompt"]
    assert not plan.questions


@pytest.mark.parametrize("enabled,clear", [(False, True), (True, False)])
def test_missing_vision_or_uncertain_feature_uses_prompt_without_clarification(
    monkeypatch, enabled, clear
):
    monkeypatch.setattr(
        settings, "get_settings", lambda: Settings(_env_file=None, vlm_enabled=enabled)
    )
    ref = reference(clear)
    plan = build_proposal(
        intent(),
        "Generate 5 images",
        [ref],
        [observation(ref)],
        registry(),
        {"reference_transfer": "semantic"},
    )
    assert not plan.questions
    assert not plan.stages[0].params.get("compilation_blocker")
    assert not plan.stages[0].params["semantic_reference_approved"]


def test_admin_disable_cannot_be_bypassed_by_semantic_approval():
    ref = reference()
    blocked = registry()
    blocked["diffusers_t2i"]["permission"] = {"global": False}
    plan = build_proposal(intent(), "Generate 5 images", [ref], [], blocked, {})
    assert not plan.questions
    assert plan.stages[0].params["compilation_blocker"]


@pytest.mark.parametrize("purpose", ["structure", "identity", "source_edit"])
def test_semantic_transfer_never_replaces_structural_or_source_requirements(purpose):
    ref = reference()
    plan = build_proposal(intent(), "Generate 5 images", [ref], [], registry(), {})
    spec = plan.task_spec.model_copy(
        update={"reference_purpose": purpose, "reference_transfer": "semantic"}
    )
    if purpose == "source_edit":
        with pytest.raises(StrategyUnavailable):
            resolve_generation_strategy(spec, registry())
    else:
        assert resolve_generation_strategy(spec, registry())[0] == "diffusers_t2i"
        assert spec.reference_purpose == purpose


def test_waiting_for_vision_can_resume_without_text_llm(monkeypatch):
    monkeypatch.setattr(
        settings, "get_settings", lambda: Settings(_env_file=None, vlm_enabled=False)
    )
    ref = reference()
    old = build_proposal(intent(), "Generate 5 images", [ref], [], registry(), {})
    plan, audit = resume_reference_transfer(
        {"task_spec": old.task_spec.model_dump(mode="json")}, [ref], registry()
    )
    assert audit == [] and not plan.questions
    assert plan.task_spec.reference_transfer == "semantic"


def test_schnell_is_not_an_image_editing_model():
    ref = reference()
    plan = build_proposal(intent(), "Generate 5 images", [ref], [], registry(), {})
    spec = plan.task_spec.model_copy(update={"reference_purpose": "source_variation"})
    adapters = registry()
    adapters["diffusers_img2img"] = {
        **adapters["diffusers_t2i"],
        "execution_model": "@cf/black-forest-labs/flux-1-schnell",
        "capabilities": {"modes": ["vary"]},
    }
    assert resolve_generation_strategy(spec, adapters)[0] == "diffusers_t2i"


@pytest.mark.parametrize(
    "choice,expected",
    [
        ("Keep direct conditioning (blocked)", "planning"),
        ("Approve approximate semantic reference transfer", "planning"),
    ],
)
def test_existing_question_answer_is_the_explicit_consent_gate(monkeypatch, choice, expected):
    from app.platform import api

    job = {
        "id": uuid4(),
        "workspace_id": uuid4(),
        "current_plan_id": uuid4(),
        "state": "needs_input",
    }
    queued = []

    async def nothing(*args, **kwargs):
        return None

    async def locked(*args):
        return job

    async def one(*args, **kwargs):
        return {
            "questions": [
                {
                    "id": "reference-transfer",
                    "options": [
                        "Keep direct conditioning (blocked)",
                        "Approve approximate semantic reference transfer",
                    ],
                }
            ]
        }

    async def change(*args):
        return {**job, "state": "planning"}

    async def enqueue(*args):
        queued.append(args)

    monkeypatch.setattr(api, "resource", nothing)
    monkeypatch.setattr(api, "locked_job", locked)
    monkeypatch.setattr(api, "one", one)
    monkeypatch.setattr(api, "query", nothing)
    monkeypatch.setattr(api, "change_state", change)
    monkeypatch.setattr(api, "enqueue", enqueue)
    result = asyncio.run(
        api.answers(job["id"], {"reference-transfer": choice}, None, {"id": uuid4()})
    )
    assert result["state"] == expected
    assert bool(queued) == (expected == "planning")


def test_unapproved_semantic_candidate_cannot_reach_provider(monkeypatch):
    from app.platform.generation import gpu

    monkeypatch.setattr(gpu, "get_settings", lambda: Settings(_env_file=None, vlm_enabled=False))
    stage = {
        "params": {
            "hosted_preview_provider": "cloudflare_workers_ai",
            "reference_transfer": "semantic",
        }
    }
    with pytest.raises(ValueError, match="requires normal plan approval"):
        asyncio.run(gpu.generation(None, {}, stage, {}, uuid4(), 0, True))
