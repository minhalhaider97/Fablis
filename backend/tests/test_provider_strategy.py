"""Provider-aware routing regressions; no inference or GPU execution."""

import asyncio
import base64
import io
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from PIL import Image

from app.platform.generation import cloudflare_images, registry
from app.platform.generation.router import StrategyUnavailable, resolve_generation_strategy
from app.platform.planning.compact import (
    CompactIntent,
    build_proposal,
    validate_reference_semantics,
)
from app.platform.shared.contracts import TaskSpec
from app.platform.verification import verification

CF = "cloudflare_workers_ai"
KLEIN = "@cf/black-forest-labs/flux-2-klein-4b"


def capability(provider=CF, operation="text_to_image", enabled=True):
    return {
        "enabled": enabled,
        "available": enabled,
        "execution_provider": provider,
        "execution_model": KLEIN,
        "capabilities": {"modes": ["create" if operation == "text_to_image" else "vary"]},
        **({"fallback_provider": CF} if provider == CF else {}),
    }


def task(purpose="attribute", **updates):
    return TaskSpec(
        use_case="Generate photographs",
        classes=[{"name": "sample"}],
        target_count=5,
        label_type="classification",
        reference_purpose=purpose,
        reference_role="source"
        if purpose in {"source_edit", "source_variation"}
        else "inspiration",
        references=[] if purpose is None else [uuid4()],
        **updates,
    )


def hosted():
    return {
        "diffusers_t2i": capability(),
        "diffusers_img2img": capability(operation="image_to_image"),
        "diffusers_controlnet": {
            "enabled": False,
            "available": False,
            "capabilities": {"modes": ["create"]},
            "runtime_blockers": [
                "Adapter disabled by global configuration",
                "No compatible online worker",
                "Advanced generation disabled",
            ],
        },
        "diffusers_ip_adapter": {"enabled": False, "capabilities": {"modes": ["create"]}},
    }


@pytest.mark.parametrize("purpose", ["attribute", "appearance", "structure", "identity"])
def test_ordinary_creation_falls_back_without_mutating_strict_intent(purpose):
    spec = task(purpose)
    assert resolve_generation_strategy(spec, hosted()) == ("diffusers_t2i", "create", CF)
    assert spec.reference_purpose == purpose


def test_camera_angle_without_reference_does_not_select_controlnet():
    spec = task(None)
    spec.reference_role = "none"
    spec.required_attributes = ["front camera angle"]
    assert resolve_generation_strategy(spec, hosted()) == ("diffusers_t2i", "create", CF)


def test_deterministic_graph_uses_same_provider_resolver_and_pin():
    from app.platform.planning.planning_graph import run_graph

    result = run_graph(
        "Create 1 classification images of containers",
        [],
        hosted(),
        {},
        lambda *_: pytest.fail("No live inference"),
    )
    stage = result["proposed"]["stages"][0]
    assert stage["adapter_id"] == "diffusers_t2i"
    assert stage["params"]["hosted_preview_provider"] == CF
    assert stage["params"]["hosted_preview_model"] == KLEIN


def test_approved_klein_text_model_is_not_switched_to_schnell(monkeypatch):
    config = SimpleNamespace(
        cloudflare_workers_ai_free_enabled=True,
        cloudflare_account_id="a" * 32,
        cloudflare_api_token="unused",
        cloudflare_model_id_schnell="@cf/black-forest-labs/flux-1-schnell",
        cloudflare_model_id_klein=KLEIN,
    )
    buffer = io.BytesIO()
    Image.new("RGB", (1024, 1024)).save(buffer, format="PNG")
    seen = []

    async def post(self, url, **kwargs):
        seen.append(url)
        assert "files" in kwargs and "json" not in kwargs
        return httpx.Response(
            200,
            json={
                "success": True,
                "result": {"image": base64.b64encode(buffer.getvalue()).decode()},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    result = asyncio.run(
        cloudflare_images.generate(
            config,
            {
                "prompt": "One photograph",
                "negative_prompt": "",
                "seed": 2,
                "width": 1024,
                "height": 1024,
                "hosted_model": KLEIN,
            },
        )
    )
    assert result[3] == KLEIN and seen[0].endswith(KLEIN)


def test_hosted_whole_source_edit_is_resolved_and_pinned():
    intent = CompactIntent(
        supported=True,
        policy_allowed=True,
        classes=[{"name": "sample"}],
        reference_role="source",
        reference_purpose="source_edit",
        generation_mode="edit",
    )
    proposal = build_proposal(
        intent, "Edit the entire source illumination", [{"id": uuid4()}], [], hosted(), {}
    )
    assert proposal.stages[0].adapter_id == "diffusers_img2img"
    assert proposal.stages[0].params["hosted_preview_provider"] == CF
    assert proposal.stages[0].params["hosted_preview_model"] == KLEIN
    assert proposal.task_spec.reference_purpose == "source_edit"


def test_hosted_model_cannot_claim_unsupported_edit_capability():
    capabilities = hosted()
    capabilities["diffusers_img2img"]["execution_model"] = "@cf/black-forest-labs/flux-1-schnell"
    with pytest.raises(StrategyUnavailable, match="model does not implement source editing"):
        resolve_generation_strategy(task("source_edit", operation="edit"), capabilities)


def test_masked_edit_cannot_use_available_whole_source_edit():
    with pytest.raises(StrategyUnavailable):
        resolve_generation_strategy(
            task("source_edit", operation="edit", edit_region=[0.1, 0.1, 0.3, 0.3]), hosted()
        )


def test_model_profile_operation_and_online_permission_are_required():
    capabilities = hosted()
    capabilities["diffusers_ip_adapter"] = capability(provider="kaggle")
    capabilities["diffusers_ip_adapter"]["capabilities"]["model_profile"] = {
        "operations": ["text_to_image"]
    }
    assert resolve_generation_strategy(task(), capabilities)[0] == "diffusers_t2i"
    capabilities["diffusers_ip_adapter"]["capabilities"]["model_profile"]["operations"].append(
        "ip_adapter"
    )
    assert resolve_generation_strategy(task(), capabilities)[0] == "diffusers_ip_adapter"


def test_stored_wrong_structure_intent_requires_clarification():
    # Actual failure pattern, with no domain-specific routing heuristic.
    intent = CompactIntent(
        supported=True,
        policy_allowed=True,
        reference_role="structure",
        reference_purpose="structure",
    )
    with pytest.raises(ValueError, match="do not infer ControlNet"):
        validate_reference_semantics(
            intent,
            "Generate different objects with feature appearance matching a reference "
            "in shape, size and depth. Vary camera angles.",
            {},
        )
    validate_reference_semantics(intent, "Preserve the reference layout and pose", {})
    validate_reference_semantics(intent, "Use this reference", {"reference_purpose": "structure"})


def test_explicit_cloudflare_choice_does_not_select_online_gpu_operations(monkeypatch):
    from app.core import settings

    config = SimpleNamespace(
        gpu_provider="kaggle",
        gpu_advanced_enabled=False,
        verifier_localization_enabled=False,
        generation_provider=CF,
        cloudflare_workers_ai_free_enabled=True,
        cloudflare_account_id="a" * 32,
        cloudflare_api_token="unused",
        cloudflare_model_id_schnell="",
        cloudflare_model_id_klein=KLEIN,
    )

    async def status(*args):
        return {"ready": False}

    async def online(*args):
        return True

    async def rows(db, sql, **kwargs):
        if "FROM adapters" in sql:
            return [
                {
                    "id": name,
                    "enabled": True,
                    "workspace_enabled": True,
                    "capabilities": {"modes": ["create"]},
                }
                for name in ("diffusers_t2i", "diffusers_controlnet")
            ]
        return []

    monkeypatch.setattr(settings, "get_settings", lambda: config)
    monkeypatch.setattr(verification, "verifier_status", status)
    monkeypatch.setattr(registry, "available", online)
    monkeypatch.setattr(registry, "all_rows", rows)
    result = asyncio.run(registry.generator_registry(None, uuid4()))
    assert result["diffusers_t2i"]["execution_provider"] == CF
    assert result["diffusers_t2i"]["execution_model"] == KLEIN
    assert not result["diffusers_controlnet"]["enabled"]
    assert any(
        "Selected Cloudflare" in r for r in result["diffusers_controlnet"]["runtime_blockers"]
    )
