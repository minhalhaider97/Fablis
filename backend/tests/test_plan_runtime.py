"""Plan reads refresh runtime capability without rewriting approved plan evidence."""

import asyncio
from uuid import uuid4

import pytest

from app.platform import api


@pytest.mark.parametrize(
    "error",
    [
        None,
        {"code": "adapter_error", "message": "Unavailable"},
        {
            "code": "partial_provider_failure",
            "message": "One candidate was flagged",
            "provider_details": {
                "http_status": 400,
                "permanent": True,
                "errors": [{"code": "3030", "message": "Output flagged"}],
            },
        },
    ],
)
def test_job_response_accepts_nested_provider_error_evidence(error):
    from app.platform.views import JobView

    payload = dict(
        id=uuid4(),
        workspace_id=uuid4(),
        project_id=uuid4(),
        title="Preview",
        state="preview_ready",
        stage_cursor=0,
        credits_spent=4,
        error=error,
    )
    result = JobView.model_validate(payload)
    assert result.error == error
    assert '"state":"preview_ready"' in result.model_dump_json()


@pytest.mark.parametrize("as_dict", [True, False])
@pytest.mark.parametrize(
    "params,rating",
    [
        ({}, "partial"),
        ({"approximate_reference_transfer": True}, "poor"),
        ({"reference_transfer": "semantic"}, "poor"),
    ],
)
def test_capability_rating_supports_persisted_and_typed_stages(as_dict, params, rating):
    from copy import deepcopy
    from types import SimpleNamespace

    from app.platform.planning.planning_intelligence import capability_assessment

    stage = {"adapter_id": "diffusers_t2i", "params": params}
    original = deepcopy(stage)
    proposal = SimpleNamespace(
        stages=[stage if as_dict else SimpleNamespace(**stage)],
        strategy=SimpleNamespace(reference_mode="descriptive", limitations=[]),
        visual_requirements=[],
    )
    result = capability_assessment(proposal, {"diffusers_t2i": {"enabled": True}}, True)
    assert result["rating"] == rating
    assert result["blockers"] == []
    assert stage == original


@pytest.mark.parametrize("online", [True, False])
def test_plan_read_refreshes_capability_without_mutating_stored_plan(monkeypatch, online):
    plan = {
        "id": uuid4(),
        "workspace_id": uuid4(),
        "understanding": {
            "intelligence_version": "2",
            "visual_requirements": [],
            "strategy": {"reference_mode": "image_conditioned", "limitations": []},
        },
        "feasibility": {"rating": "poor", "blockers": ["Old offline snapshot"]},
    }

    async def one(*args, **kwargs):
        return plan

    async def stages(*args, **kwargs):
        return [
            {
                "index": 0,
                "adapter_id": "diffusers_img2img",
                "params": {},
                "input_from": "references",
            }
        ]

    async def registry(*args):
        return {"diffusers_img2img": {"enabled": online}}

    async def ready(*args):
        return {"ready": True}

    monkeypatch.setattr(api, "one", one)
    monkeypatch.setattr(api, "all_rows", stages)
    monkeypatch.setattr(api, "generator_registry", registry)
    monkeypatch.setattr(api, "verifier_status", ready)
    result = asyncio.run(api.plan_response(None, plan["id"]))
    assert result["feasibility"]["rating"] == ("partial" if online else "poor")
    assert bool(result["feasibility"]["blockers"]) is not online
    assert plan["feasibility"]["blockers"] == ["Old offline snapshot"]
    assert result["understanding"] == plan["understanding"]
