"""Offline contracts for the confirmed MVP correctness defects; no model inference."""

import asyncio
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import numpy as np
import pytest
from PIL import Image

from app.platform.datasets.dataset_artifacts import select_final_candidates, selection_summary
from app.platform.generation.gpu import prepare_source_geometry
from app.platform.inference import embeddings
from app.platform.planning.compact import build_proposal, parse_intent, resolve_reference_intent
from app.platform.planning.planning_intelligence import (
    candidate_parameters,
    candidate_seed,
    compile_generation,
)
from app.platform.verification.verification import contrastive_requirements


def test_seed_namespace_retry_replacement_and_legacy_compatibility():
    old = int.from_bytes(hashlib.sha256(b"fablis-seed-v1:plan:0:2").digest()[:4], "big")
    assert candidate_seed("plan", 0, 2) == old
    preview = candidate_seed("plan", 0, 2, "preview")
    full = candidate_seed("plan", 0, 2, "full")
    assert full == candidate_seed("plan", 0, 2, "full")
    assert (
        len(
            {
                preview,
                full,
                candidate_seed("plan", 0, 3, "full"),
                candidate_seed("plan", 0, 2, "full:replacement"),
            }
        )
        == 4
    )
    assert candidate_seed("a", 0, 2, "full", 42) == candidate_seed("b", 0, 2, "full", 42)


def test_arbitrary_axes_preserved_through_assignment_and_compilation():
    data = {
        "operation": "create",
        "content_policy": "allowed",
        "reference_role": "none",
        "classes": [{"name": "container"}],
        "target_count": 4,
        "required_attributes": ["translucent walls", "close framing"],
        "custom_axes": [
            {"name": "material", "values": ["glass", "plastic"]},
            {"name": "shape", "values": ["round", "square"]},
        ],
    }
    intent = parse_intent({"choices": [{"message": {"content": json.dumps(data)}}]})
    proposal = build_proposal(
        intent,
        "Generate containers",
        [],
        [],
        {"diffusers_t2i": {"capabilities": {"modes": ["create"]}}},
        {},
    )
    assert {a.name for a in proposal.task_spec.variations.custom} == {"material", "shape"}
    params = {
        **proposal.stages[0].params,
        "variation_axes": {a.name: a.values for a in proposal.task_spec.variations.custom},
    }
    assignments = []
    for index in range(4):
        assigned = candidate_parameters(params, index)
        compiled = compile_generation(
            {"adapter_id": "diffusers_t2i", "params": assigned}, assigned["visual_requirements"], []
        )
        assert all(
            value in compiled["prompt"] for value in assigned["variation_assignment"].values()
        )
        assert not assigned["variation_evidence"]["observed"]
        assignments.append(tuple(assigned["variation_assignment"].values()))
    assert len(set(assignments)) == 4
    assert candidate_parameters(params, 4)["variation_evidence"]["combinations_exhausted"]


def test_reference_purpose_resolves_before_observation_requirements():
    data = {
        "supported": True,
        "policy_allowed": True,
        "classes": [{"name": "container"}],
        "reference_role": "none",
        "reference_purpose": "attribute",
    }
    intent = parse_intent({"choices": [{"message": {"content": json.dumps(data)}}]})
    resolved = resolve_reference_intent(intent, {})
    assert resolved.reference_role == "inspiration" and resolved.pixel_conditioning_required


@pytest.mark.parametrize("extent,expected", [("minor", 0.25), ("moderate", 0.35)])
def test_local_edit_strength_is_conservative_and_bounded(extent, expected):
    from app.platform.planning.compact import CompactIntent

    intent = CompactIntent(
        supported=True,
        policy_allowed=True,
        classes=[{"name": "container"}],
        reference_role="source",
        reference_purpose="source_edit",
        change_extent=extent,
    )
    proposal = build_proposal(
        intent,
        "Change surface",
        [{"id": uuid4()}],
        [],
        {"diffusers_inpaint": {"capabilities": {"modes": ["edit"]}}},
        {"edit_region": [0.1, 0.1, 0.2, 0.2]},
    )
    assert proposal.stages[0].params["strength"] == expected


def test_realvis_selection_is_explicit_and_auxiliary_operations_are_restricted(monkeypatch):
    from app.core import settings

    monkeypatch.setattr(
        settings, "get_settings", lambda: SimpleNamespace(gpu_model="SG161222/RealVisXL_V5.0")
    )
    req = [
        {
            "id": "subject",
            "description": "container",
            "positive_prompt": "container",
            "negative_prompt": "empty background",
        }
    ]
    result = compile_generation({"adapter_id": "diffusers_t2i", "params": {}}, req, [])
    assert result["model"] == "SG161222/RealVisXL_V5.0"
    with pytest.raises(ValueError, match="does not support"):
        compile_generation({"adapter_id": "diffusers_ip_adapter", "params": {}}, req, [])


def test_bootstrap_preserves_disables_and_is_idempotent(monkeypatch):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "bootstrap", Path(__file__).parents[1] / "scripts/configure_dev_adapters.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Context:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def begin(self):
            return self

    enabled = False
    writes = []

    async def one(*args, **kwargs):
        return {"enabled": enabled}

    async def query(*args, **kwargs):
        nonlocal enabled
        enabled = True
        writes.append(kwargs)

    monkeypatch.setattr(module, "factory", lambda: Context)
    monkeypatch.setattr(module, "one", one)
    monkeypatch.setattr(module, "query", query)
    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace(environment="development"))
    asyncio.run(module.configure(["diffusers_t2i"], True, False))
    assert not writes
    asyncio.run(module.configure(["diffusers_t2i"], False, True))
    assert not writes
    asyncio.run(module.configure(["diffusers_t2i"], True, True))
    asyncio.run(module.configure(["diffusers_t2i"], True, True))
    assert len(writes) == 1


def test_source_resize_has_no_border_and_mask_coordinates_remain_valid():
    source = Image.new("RGB", (1600, 800), "red")
    cropped, _, metadata = prepare_source_geometry(source, (1024, 1024))
    assert cropped.getpixel((0, 0)) == (255, 0, 0)
    assert metadata["crop_box"] == [400, 0, 1200, 800]
    mask = Image.new("L", source.size, 0)
    mask.paste(255, (800, 0, 1600, 800))
    resized, changed, metadata = prepare_source_geometry(source, (1024, 1024), mask)
    assert resized.size == changed.size == (1024, 512)
    assert changed.getpixel((511, 100)) == 0 and changed.getpixel((512, 100)) == 255
    assert metadata["crop_box"] is None
    with pytest.raises(ValueError, match="dimensions differ"):
        prepare_source_geometry(source, (1024, 1024), Image.new("L", (16, 16)))
    with pytest.raises(ValueError, match="no edit region was discarded"):
        prepare_source_geometry(
            Image.new("RGB", (999, 777)), (1024, 1024), Image.new("L", (999, 777))
        )


def test_final_selection_caps_classes_deduplicates_and_retains_spatial_labels():
    def row(i, name, digest, status="accepted"):
        return {"id": i, "class_id": name, "class_name": name, "sha256": digest, "status": status}

    rows = [
        row(1, "a", b"one"),
        row(1, "a", b"one"),
        row(2, "a", b"one"),
        row(3, "a", b"two"),
        row(4, "b", b"three", "review"),
        row(5, "b", b"four"),
    ]
    task = {"classes": [{"name": "a"}, {"name": "b"}], "target_count": 2}
    selected = select_final_candidates(rows, task)
    assert [r["id"] for r in selected] == [1, 1, 5]
    assert selection_summary(selected, task)["shortfall"] == 0
    short = selection_summary(selected[:2], task)
    assert short["selected"] == 1 and short["class_deficits"] == {"a": 0, "b": 1}


def test_concrete_clip_contrasts_and_unknown_abstention():
    rows = contrastive_requirements(
        [
            {
                "positive_prompt": "photorealistic photograph",
                "negative_prompt": "absence of realism",
            },
            {"positive_prompt": "front camera angle", "negative_prompt": "opposite of front angle"},
            {
                "positive_prompt": "a fine surface texture",
                "negative_prompt": "without fine texture",
            },
        ]
    )
    assert "3D render" in rows[0]["negative_prompt"]
    assert "side or rear" in rows[1]["negative_prompt"]
    assert not rows[2]["contrast_available"]


def test_common_parent_embeddings_are_compared(monkeypatch):
    captured = []

    async def all_rows(db, sql, **kwargs):
        captured.append(sql)
        return [{"shard_key": "existing", "row_offset": 0}]

    async def query(*args, **kwargs):
        pass

    monkeypatch.setattr(embeddings, "all_rows", all_rows)
    monkeypatch.setattr(embeddings, "query", query)
    monkeypatch.setattr(embeddings, "load_rows", lambda rows: [np.ones(384) / np.sqrt(384)])
    monkeypatch.setattr(embeddings.storage, "put", lambda *args: None)
    evidence = asyncio.run(
        embeddings.record_embedding(
            None,
            {"id": uuid4(), "workspace_id": uuid4()},
            uuid4(),
            np.ones(384),
            {"dino_revision": "a" * 40},
            uuid4(),
        )
    )
    assert evidence["compared"] == 1 and not evidence["excluded_shared_parent"]
    assert "parent_image_id" not in captured[0] and "item_id" not in captured[0]


@pytest.mark.parametrize("outcome,expected", [("error", "error"), ("fail", "warn")])
def test_reference_role_never_hides_unavailable_mandatory_dino(monkeypatch, outcome, expected):
    import io

    import httpx

    from app.platform.verification import verification

    async def post(self, url, **kwargs):
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "clip": {
                    "positive": [0.2] * len(kwargs["json"]["positive"]),
                    "negative": [0.1] * len(kwargs["json"]["negative"]),
                },
                "dinov2": {"outcome": outcome},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(
        verification, "get_settings", lambda: SimpleNamespace(verifier_url="http://verifier")
    )
    stream = io.BytesIO()
    Image.new("RGB", (16, 16)).save(stream, format="PNG")
    result = asyncio.run(
        verification.independent_checks(
            stream.getvalue(),
            [stream.getvalue()],
            [
                {
                    "positive_prompt": "photorealistic photograph",
                    "negative_prompt": "absence of realism",
                }
            ],
            {"purpose": "attribute"},
        )
    )
    assert result["outcome"] == expected
