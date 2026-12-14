import copy
import io
import json
import pickle
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from PIL import Image
from pydantic import ValidationError

from app.platform.planning import planner
from app.platform.shared.contracts import JobRequest, PlannerProposal


@pytest.fixture
def inputs(monkeypatch):
    monkeypatch.setattr(planner.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        planner,
        "get_settings",
        lambda: SimpleNamespace(
            planner_api_key="test-only",
            planner_provider="groq",
            planner_model="test-vision",
            planner_base_url="https://planner.invalid/v1",
        ),
    )
    buffer = io.BytesIO()
    Image.new("RGB", (16, 16), "blue").save(buffer, format="PNG")
    refs = [{"id": uuid4(), "filename": "reference.png", "bytes": buffer.getvalue()}]
    adapters = {
        "procedural_cv": {
            "id": "procedural_cv",
            "enabled": True,
            "capabilities": {"modes": ["vary"]},
            "cost_model": {"credits_per_unit": 1},
        }
    }
    proposal = {
        "summary": "Vary reference lighting",
        "task_spec": {
            "use_case": "classification",
            "classes": [{"name": "car"}],
            "label_type": "classification",
            "target_count": 4,
            "references": [str(refs[0]["id"])],
        },
        "stages": [
            {
                "index": 0,
                "type": "vary",
                "name": "Lighting",
                "adapter_id": "procedural_cv",
                "target_outputs": 4,
            }
        ],
        "factors": [],
        "assumptions": [{"text": "Reference car remains visible"}],
        "policy_allowed": True,
        "reference_analysis": [
            {
                "asset_id": str(refs[0]["id"]),
                "description": "Blue reference with a visible subject",
                "visible_attributes": ["blue"],
                "camera": "front",
                "lighting": "even",
                "background": "plain",
            }
        ],
        "visual_requirements": [
            {
                "id": "subject",
                "description": "A visible car",
                "positive_prompt": "A visible car",
                "negative_prompt": "An empty scene",
            }
        ],
        "strategy": {
            "rationale": "Vary appearance while keeping reference content",
            "reference_mode": "descriptive",
        },
    }
    return refs, adapters, proposal


def responses(monkeypatch, *results):
    requests = []
    pending = iter(results)

    def post(_client, _url, **kwargs):
        requests.append(copy.deepcopy(kwargs["json"]))
        result = next(pending)
        if isinstance(result, httpx.Response):
            return result
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps(result)}}],
                "usage": {"prompt_tokens": 12},
            },
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    return requests


def observation():
    return {
        "description": "Blue surface with a visible subject",
        "visible_attributes": ["blue"],
        "camera": "front",
        "lighting": "even",
        "background": "plain",
        "regions": [],
        "uncertainty": ["Subject unclear"],
    }


def test_malformed_assumption_is_rejected_then_corrected(monkeypatch, inputs):
    refs, adapters, valid = inputs
    invalid = copy.deepcopy(valid)
    invalid["assumptions"] = ["A string is not an assumption object"]
    calls = responses(monkeypatch, invalid, valid)
    proposal, audit = planner.propose("Create variations", refs, adapters)
    assert proposal.assumptions[0].text == "Reference car remains visible"
    assert [entry["status"] for entry in audit] == ["invalid_output", "ok"]
    assert "assumptions" in calls[1]["messages"][-1]["content"]


def test_explicit_override_must_be_honored(monkeypatch, inputs):
    refs, adapters, valid = inputs
    corrected = copy.deepcopy(valid)
    corrected["task_spec"]["target_count"] = 6
    corrected["stages"][0]["target_outputs"] = 6
    calls = responses(monkeypatch, valid, corrected)
    proposal, _ = planner.propose("Create variations", refs, adapters, {"target_count": 6})
    assert proposal.task_spec.target_count == 6
    assert "Explicit override target_count" in calls[1]["messages"][-1]["content"]


@pytest.mark.parametrize("header,expected", [("2.5", 3), ("invalid", 60), ("inf", 60)])
def test_provider_rate_limit_stops_without_spending_more_calls(
    monkeypatch, inputs, header, expected
):
    refs, adapters, _ = inputs
    calls = responses(monkeypatch, *[httpx.Response(429, headers={"Retry-After": header})] * 3)
    with pytest.raises(planner.PlannerError) as caught:
        planner.propose("Create variations", refs, adapters)
    assert caught.value.code == "rate_limited"
    assert caught.value.retry_after == expected
    assert len(calls) == 3
    assert pickle.loads(pickle.dumps(caught.value)).retry_after == expected


def test_reference_inspection_honors_rate_limit(monkeypatch, inputs):
    refs, adapters, _ = inputs
    refs = [dict(refs[0], id=uuid4()) for _ in range(4)]
    responses(monkeypatch, *[httpx.Response(429, headers={"Retry-After": "8"})] * 3)
    with pytest.raises(planner.PlannerError, match="rate limit") as caught:
        planner.propose("Create variations", refs, adapters)
    assert caught.value.retry_after == 8


def test_invalid_output_has_bounded_retries(monkeypatch, inputs):
    refs, adapters, valid = inputs
    invalid = copy.deepcopy(valid)
    invalid["task_spec"]["references"] = [str(uuid4())]
    calls = responses(monkeypatch, invalid, invalid, invalid)
    with pytest.raises(planner.PlannerError) as caught:
        planner.propose("Create variations", refs, adapters)
    assert caught.value.code == "planner_invalid_output"
    assert len(calls) == 3


def test_oversized_request_uses_real_visual_observations_then_replans(monkeypatch, inputs):
    refs, adapters, valid = inputs
    calls = responses(
        monkeypatch,
        httpx.Response(413),
        observation(),
        valid,
    )
    result, _ = planner.propose("Create variations", refs, adapters)
    assert result.summary == valid["summary"]
    assert len(calls) == 3
    assert calls[0]["max_completion_tokens"] == 3000
    assert calls[1]["messages"][0]["content"][1]["type"] == "image_url"
    assert not any(item["type"] == "image_url" for item in calls[2]["messages"][1]["content"])
    observed_text = calls[2]["messages"][1]["content"][-1]["text"]
    assert str(refs[0]["id"]) in observed_text and "Blue surface" in observed_text


def test_repeated_oversize_is_actionable_and_never_retries_identical_requests(monkeypatch, inputs):
    refs, adapters, _ = inputs
    calls = responses(monkeypatch, httpx.Response(413), observation(), httpx.Response(413))
    with pytest.raises(planner.PlannerError, match="token limit") as caught:
        planner.propose("Create variations", refs, adapters)
    assert caught.value.code == "planner_request_too_large"
    assert len(calls) == 3


def test_reference_fallback_honors_provider_rate_limit(monkeypatch, inputs):
    refs, adapters, _ = inputs
    calls = responses(
        monkeypatch, httpx.Response(413), *[httpx.Response(429, headers={"Retry-After": "9"})] * 3
    )
    with pytest.raises(planner.PlannerError) as caught:
        planner.propose("Create variations", refs, adapters)
    assert caught.value.code == "rate_limited" and caught.value.retry_after == 9
    assert len(calls) == 4


def test_validation_correction_does_not_append_rejected_plan(monkeypatch, inputs):
    refs, adapters, valid = inputs
    invalid = copy.deepcopy(valid)
    invalid.pop("strategy")
    invalid["summary"] = "Rejected response content " * 100
    calls = responses(monkeypatch, invalid, valid)
    planner.propose("Create variations", refs, adapters)
    assert all(m["role"] != "assistant" for m in calls[1]["messages"])
    assert "strategy" in calls[1]["messages"][-1]["content"]
    assert len(json.dumps(calls[1])) < len(json.dumps(calls[0])) + 1500


def test_rate_limit_retries_current_correction_without_restarting_plan(monkeypatch, inputs):
    refs, adapters, valid = inputs
    invalid = copy.deepcopy(valid)
    invalid.pop("strategy")
    waits = []
    monkeypatch.setattr(planner.time, "sleep", waits.append)
    calls = responses(
        monkeypatch, invalid, httpx.Response(429, headers={"Retry-After": "2"}), valid
    )
    result, _ = planner.propose("Create variations", refs, adapters)
    assert result.strategy
    assert calls[1] == calls[2]
    assert waits == [3]


def test_daily_quota_is_actionable_without_pointless_retries(monkeypatch, inputs):
    refs, adapters, _ = inputs
    calls = responses(
        monkeypatch,
        httpx.Response(
            429,
            json={"error": {"message": "Rate limit on tokens per day (TPD). Try again in 3h2m."}},
        ),
    )
    with pytest.raises(planner.PlannerError, match="daily quota") as caught:
        planner.propose("Create variations", refs, adapters)
    assert caught.value.code == "planner_quota_exhausted"
    assert caught.value.retry_after == 10920
    assert len(calls) == 1


def test_worker_does_not_restart_entire_plan_after_provider_retries(monkeypatch):
    from app.platform.execution import workers

    failed = []

    async def create(*_args):
        raise planner.PlannerError("rate_limited", "Provider retries exhausted", 8)

    async def fail(*args):
        failed.append(args)

    monkeypatch.setattr(workers, "create_plan", create)
    monkeypatch.setattr(workers, "fail_planning", fail)
    workers.plan.run("workspace", "job")
    assert failed == [("workspace", "job", "rate_limited", "Provider retries exhausted")]


def test_optional_sdxl_text_is_fitted_locally_without_another_llm_call(monkeypatch, inputs):
    from app.platform.planning.planning_intelligence import compile_generation

    _, _, valid = inputs
    stage = SimpleNamespace(
        adapter_id="diffusers_t2i",
        requirement_ids=[],
        params={"prompt": "Optional studio photograph styling"},
    )
    requirements = valid["visual_requirements"]
    stage.params = compile_generation(stage, requirements, [])
    seen = []

    def post(_client, url, **kwargs):
        assert url == "http://verifier/token-count"
        seen.append(kwargs["json"]["texts"])
        return httpx.Response(
            200,
            json={"counts": [90, 20] if len(seen) == 1 else [25, 20], "limit": 77},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.Client, "post", post)
    with httpx.Client() as client:
        planner.fit_stage_prompts(client, "http://verifier", stage, requirements, [])
    assert len(seen) == 2
    assert stage.params["prompt"] == "A visible car"
    assert stage.params["prompt_budget_mode"] == "requirements_only"
    assert (
        compile_generation(
            stage, requirements, [{"visible_attributes": ["optional long descriptive styling"]}]
        )["prompt"]
        == "A visible car"
    )


def test_hard_sdxl_requirements_are_never_truncated_to_fit(monkeypatch, inputs):
    from app.platform.planning.planning_intelligence import compile_generation

    _, _, valid = inputs
    stage = SimpleNamespace(adapter_id="diffusers_t2i", requirement_ids=[], params={})
    requirements = valid["visual_requirements"]
    stage.params = compile_generation(stage, requirements, [])
    monkeypatch.setattr(
        httpx.Client,
        "post",
        lambda *_a, **_k: httpx.Response(
            200,
            json={"counts": [100, 20], "limit": 77},
            request=httpx.Request("POST", "http://verifier/token-count"),
        ),
    )
    with httpx.Client() as client, pytest.raises(ValueError, match="Hard visual requirements"):
        planner.fit_stage_prompts(client, "http://verifier", stage, requirements, [])


def test_single_request_over_tpm_limit_is_not_waited_on(monkeypatch, inputs):
    refs, adapters, _ = inputs
    oversized = httpx.Response(
        429,
        json={
            "error": {
                "message": "Rate limit reached. Limit 8000, Used 0, Requested 9000. "
                "Try again in 60s."
            }
        },
    )
    calls = responses(monkeypatch, oversized, oversized)
    with pytest.raises(planner.PlannerError, match="token allowance"):
        planner.propose("Create variations", refs, adapters)
    assert len(calls) == 2  # original request, then one reference-only inspection


def test_compact_schema_keeps_required_fields_and_constraints():
    schema = {
        "title": "Object",
        "type": "object",
        "required": ["name"],
        "properties": {"name": {"title": "Name", "default": "x", "minLength": 1}},
    }
    compact = planner.compact_schema(schema)
    assert compact["required"] == ["name"]
    assert compact["properties"]["name"] == {"minLength": 1}
    assert planner.compact_schema({"properties": {"title": {"type": "string"}}}) == {
        "properties": {"title": {"type": "string"}}
    }


def test_invalid_reference_observations_stop_without_fabricating_evidence(monkeypatch, inputs):
    refs, adapters, _ = inputs
    responses(monkeypatch, httpx.Response(413), ["Invalid observations"], ["Invalid observations"])
    with pytest.raises(planner.PlannerError, match="complete reference observations"):
        planner.propose("Create variations", refs, adapters)


def test_reference_free_create_uses_existing_planner_and_no_vision_payload(monkeypatch, inputs):
    _, _, valid = inputs
    proposal = copy.deepcopy(valid)
    proposal["task_spec"]["references"] = []
    proposal["reference_analysis"] = []
    proposal["strategy"]["reference_mode"] = "none"
    proposal["stages"][0].update(type="create", adapter_id="diffusers_t2i")
    adapters = {
        "diffusers_t2i": {
            "id": "diffusers_t2i",
            "enabled": True,
            "capabilities": {"modes": ["create"]},
        }
    }
    calls = responses(monkeypatch, proposal)
    result, _ = planner.propose("Create four images", [], adapters)
    assert result.strategy.reference_mode == "none"
    assert result.task_spec.references == [] and result.reference_analysis == []
    assert all(item["type"] == "text" for item in calls[0]["messages"][1]["content"])
    assert JobRequest(prompt="Create four images").reference_asset_ids == []


def test_reference_free_plan_cannot_invent_observations(inputs):
    _, _, valid = inputs
    proposal = copy.deepcopy(valid)
    proposal["task_spec"]["references"] = []
    proposal["strategy"]["reference_mode"] = "none"
    proposal["stages"][0].update(type="create", adapter_id="diffusers_t2i")
    with pytest.raises(ValidationError, match="cannot claim reference observations"):
        PlannerProposal.model_validate(proposal)


@pytest.mark.parametrize(
    "adapter,mode",
    [("procedural_cv", "vary"), ("diffusers_img2img", "vary"), ("diffusers_inpaint", "edit")],
)
def test_source_dependent_plans_still_require_actual_inputs(inputs, adapter, mode):
    _, _, valid = inputs
    proposal = copy.deepcopy(valid)
    proposal["task_spec"]["references"] = []
    proposal["reference_analysis"] = []
    proposal["strategy"]["reference_mode"] = "none"
    proposal["stages"][0].update(type=mode, adapter_id=adapter)
    with pytest.raises(ValidationError, match="Source-dependent"):
        PlannerProposal.model_validate(proposal)


def test_reference_response_schema_is_strict_and_bounded():
    form = planner.reference_response_format("qwen/qwen3.8-27b")["json_schema"]
    schema = form["schema"]
    assert form["strict"] is True
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    assert "asset_id" not in schema["properties"]
    assert schema["properties"]["description"]["maxLength"] == 500


def test_truncated_reference_response_gets_one_bounded_retry(monkeypatch, inputs):
    refs, _, _ = inputs
    truncated = httpx.Response(
        200,
        json={
            "choices": [
                {"finish_reason": "length", "message": {"content": '{"description":"Incomplete'}}
            ]
        },
    )
    calls = responses(monkeypatch, truncated, observation())
    with httpx.Client() as client:
        result = planner.inspect_reference(
            client, planner.get_settings(), refs[0], "Vary appearance"
        )
    assert result["description"] == observation()["description"]
    assert len(calls) == 2
    assert calls[1]["max_completion_tokens"] == 1600
    assert len(calls[1]["messages"]) == 2


@pytest.mark.parametrize("input_from", [0, 1, -1, "0", "unknown"])
def test_first_stage_cannot_reference_itself_or_later_stages(inputs, input_from):
    _, _, valid = inputs
    valid["stages"][0]["input_from"] = input_from
    with pytest.raises(ValidationError, match="earlier stage"):
        PlannerProposal.model_validate(valid)


@pytest.mark.parametrize(
    "overrides",
    [
        {"target_count": 0},
        {"label_type": "polygon"},
        {"quality_level": None},
        {"references": []},
        {"unknown": "value"},
    ],
)
def test_invalid_overrides_rejected_before_job_is_queued(inputs, overrides):
    refs, _, _ = inputs
    with pytest.raises(ValidationError):
        JobRequest(
            prompt="Create variations", reference_asset_ids=[refs[0]["id"]], overrides=overrides
        )


def test_feasibility_is_deterministic_and_deduplicates_factors():
    from app.platform.shared.contracts import Factor

    factors = [Factor(factor="realism", impact="negative", note="Hard task")]
    assert planner.feasibility(factors)["score"] == 0.3
    assert planner.feasibility(factors * 2)["score"] == 0.3


def test_revision_patch_is_enforced_after_replanning(monkeypatch, inputs):
    refs, adapters, valid = inputs
    patched = copy.deepcopy(valid)
    patched["stages"][0]["checkpoint_after"] = True
    responses(monkeypatch, valid, patched)
    proposal, audit = planner.propose(
        "Create variations",
        refs,
        adapters,
        revision={"patch": {"stages": [{"index": 0, "checkpoint_after": True}]}},
    )
    assert proposal.stages[0].checkpoint_after
    assert len(audit) == 2


def test_final_stage_accounts_for_item_views(inputs):
    _, _, valid = inputs
    valid["task_spec"].update(
        count_semantics="items", multi_view={"enabled": True, "views": ["front", "rear"]}
    )
    with pytest.raises(ValidationError, match="total image count"):
        PlannerProposal.model_validate(valid)
    valid["stages"][0]["target_outputs"] = 8
    assert PlannerProposal.model_validate(valid).stages[-1].target_outputs == 8
