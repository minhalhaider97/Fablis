import json
from collections import Counter
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from app.platform.planning import planner
from app.platform.planning.inference_budget import InferenceBudget
from app.platform.planning.planning_graph import (
    extract_intent,
    patch_existing_plan,
    rank_strategies,
    run_graph,
)
from app.platform.planning.planning_intelligence import (
    assigned_class,
    candidate_parameters,
    compile_generation,
)
from app.platform.shared.contracts import TaskSpec


def registry():
    return {
        "diffusers_t2i": {
            "id": "diffusers_t2i",
            "enabled": True,
            "capabilities": {"modes": ["create"]},
            "cost_model": {"credits_per_unit": 1},
            "operation_contract": {
                "input_required": False,
                "output_label_types": ["classification"],
            },
        }
    }


@pytest.mark.parametrize(
    "subject",
    [
        "ceramic cups",
        "woven fabric",
        "glass bottles",
        "wooden chairs",
        "metal brackets",
        "fruit baskets",
        "storage boxes",
        "flower pots",
        "table lamps",
        "gym racks",
        "books",
        "office desks",
    ],
)
@pytest.mark.parametrize("count", [1, 2, 3, 7, 10])
def test_exact_classification_requests_run_graph_with_zero_provider_calls(subject, count):
    def forbidden():
        pytest.fail("Deterministic route must not call a provider")

    result = run_graph(
        f"Create {count} classification images of {subject}", [], registry(), {}, forbidden
    )
    assert result["route"] == "deterministic"
    assert result["proposed"]["task_spec"]["target_count"] == count
    assert result["proposed"]["task_spec"]["classes"][0]["name"] == subject
    assert "compile_prompts" in result["trace"]
    assert "resolve_complex_intent" not in result["trace"]


@pytest.mark.parametrize(
    "description",
    [
        "cups without handles",
        "same cup",
        "bottles with chips",
        "red or blue cups",
        "boxes and pallets",
        "exact chair",
        "remove paint",
    ],
)
def test_ambiguous_negated_or_preservation_requests_abstain(description):
    assert extract_intent(f"Create 3 classification images of {description}", {}, []) is None


def test_structured_conflicts_fail_instead_of_silently_changing_counts():
    with pytest.raises(ValueError, match="Conflicting explicit"):
        extract_intent("Create 3 classification images of cups", {"target_count": 5}, [])


def test_explicit_allocation_is_preserved_into_deterministic_plan():
    spec = {
        "use_case": "Cup and plate classification",
        "operation": "create",
        "classes": [{"name": "cup"}, {"name": "plate"}],
        "label_type": "classification",
        "target_count": 10,
        "class_allocation": {"cup": 7, "plate": 3},
    }
    result = run_graph(json.dumps(spec), [], registry(), {}, lambda: pytest.fail("LLM"))
    assert result["proposed"]["task_spec"]["class_allocation"] == spec["class_allocation"]
    assert (
        Counter(assigned_class(["cup", "plate"], i, spec["class_allocation"]) for i in range(10))
        == spec["class_allocation"]
    )


def test_edit_direction_needs_target_and_is_not_inferred():
    with pytest.raises(ValueError, match="Edit direction"):
        TaskSpec.model_validate(
            {
                "use_case": "Edit",
                "operation": "create",
                "edit_direction": "remove",
                "classes": [{"name": "object"}],
                "target_count": 1,
                "label_type": "classification",
            }
        )


def test_embedding_rank_is_advisory_and_hard_filters_labels():
    spec = TaskSpec(
        use_case="Generate boxes",
        operation="create",
        classes=[{"name": "box"}],
        target_count=2,
        label_type="bbox",
    )
    assert (
        rank_strategies("boxes", spec, registry(), lambda _t: pytest.fail("Filtered first")) == []
    )


def test_size_rejection_releases_token_allowance_without_inventing_usage_or_cost():
    budget = InferenceBudget(2, 500)
    body = {"messages": [{"content": "fixture"}], "max_completion_tokens": 400}
    rejected = budget.reserve(body)
    budget.finish(rejected, httpx.Response(413, json={"error": "request too large"}))
    assert budget.tokens == 0 and budget.calls == 1
    assert rejected["budget_tokens"] == 0 and "actual_tokens" not in rejected
    assert rejected["cost"] is None and rejected["reserved_tokens"] > 400
    budget.reserve(body)
    with pytest.raises(ValueError, match="budget"):
        budget.reserve(body)


def test_budget_reserves_before_call_and_preserves_unknown_cost():
    budget = InferenceBudget(1, 1000)
    record = budget.reserve({"messages": [{"content": "test"}], "max_completion_tokens": 100})
    budget.finish(record, httpx.Response(200, json={"usage": {"total_tokens": 20}}))
    assert budget.tokens == 20 and record["cost"] is None
    with pytest.raises(ValueError, match="budget"):
        budget.reserve({"messages": []})


def test_local_inference_is_not_reported_as_an_external_call():
    budget = InferenceBudget(2, 1000)
    local = budget.reserve({"messages": [], "max_completion_tokens": 10})
    local["provider"] = "ollama"
    assert budget.calls == 1 and budget.external_calls == 0
    budget.records.append({"status": "cache_hit"})
    assert budget.external_calls == 0
    remote = budget.reserve({"messages": [], "max_completion_tokens": 10})
    remote["provider"] = "groq"
    assert budget.calls == 2 and budget.external_calls == 1


def test_size_rejection_retains_any_explicit_provider_usage_without_double_release():
    budget = InferenceBudget(2, 500)
    record = budget.reserve({"messages": [], "max_completion_tokens": 400})
    budget.finish(record, httpx.Response(413, json={"usage": {"total_tokens": 12}}))
    assert budget.tokens == 12 and record["actual_tokens"] == 12
    assert record["budget_tokens"] == 12 and record["cost"] is None


def test_public_planner_graph_works_with_provider_disabled(monkeypatch):
    monkeypatch.setattr(
        planner,
        "get_settings",
        lambda: SimpleNamespace(
            planner_graph_mode="enabled",
            planner_api_key="",
            planner_max_calls=0,
            planner_max_tokens=0,
            verifier_url="",
        ),
    )
    proposal, audit = planner.propose("Create 2 classification images of books", [], registry())
    assert proposal.orchestration["external_calls"] == 0
    assert proposal.task_spec.target_count == 2 and audit == []


def test_class_specific_verification_captions_do_not_become_generation_negatives():
    requirements = [
        {
            "id": name,
            "description": name,
            "positive_prompt": "visible " + name,
            "negative_prompt": "missing " + name,
            "class_names": [name],
        }
        for name in ("cup", "plate")
    ]
    stage = {"adapter_id": "diffusers_t2i", "params": {"target_class": "cup"}}
    first = compile_generation(stage, requirements, [])
    second = compile_generation(
        {**stage, "params": {**first, "target_class": "plate"}}, requirements, []
    )
    assert first["negative_prompt"] == second["negative_prompt"] == ""
    assert "visible plate" in second["prompt"] and "visible cup" not in second["prompt"]


def test_variations_are_deterministic_and_become_verifiable_requirements():
    params = {
        "visual_requirements": [{"id": "object"}],
        "generation_requirement_ids": ["object"],
        "views": ["front", "rear"],
        "variation_axes": {"lighting": ["bright", "dim"]},
    }
    a, b = candidate_parameters(params, 0), candidate_parameters(params, 1)
    assert a == candidate_parameters(params, 0)
    assert a["view_name"] == "front" and b["view_name"] == "rear"
    assert a["variation_assignment"] != b["variation_assignment"]
    assert "requested-view" in a["generation_requirement_ids"]
    assert a["item_index"] == b["item_index"]


@pytest.mark.parametrize("direction", ["add", "remove"])
@pytest.mark.parametrize("target", ["sticker", "surface scratch", "paint mark"])
def test_explicit_edit_direction_and_region_are_preserved_without_llm(direction, target):
    asset = uuid4()
    spec = {
        "use_case": f"{direction} {target}",
        "operation": "edit",
        "edit_direction": direction,
        "edit_target": target,
        "reference_role": "source",
        "references": [str(asset)],
        "edit_region": [0.1, 0.2, 0.3, 0.4],
        "classes": [{"name": "container"}],
        "target_count": 2,
        "label_type": "classification",
    }
    adapters = {
        "diffusers_inpaint": {
            "enabled": True,
            "capabilities": {"modes": ["edit"]},
            "cost_model": {"credits_per_unit": 1},
            "operation_contract": {
                "input_required": True,
                "output_label_types": ["classification"],
            },
        }
    }
    result = run_graph(
        json.dumps(spec),
        [{"id": asset}],
        adapters,
        {},
        lambda *_a: pytest.fail("Complete structured edits need no LLM"),
    )
    plan = result["proposed"]
    assert plan["stages"][0]["params"]["region"] == spec["edit_region"]
    expected = f"visible {target}" if direction == "add" else f"without {target}"
    assert expected in plan["stages"][0]["params"]["prompt"]
    assert any(r["positive_prompt"] == expected for r in plan["visual_requirements"])
    assert plan["reference_analysis"] == []  # No invented visual inference.


def test_structured_count_revision_reuses_requirements_and_old_plan_is_immutable():
    import copy

    built = run_graph("Create 3 classification images of cups", [], registry(), {}, lambda: None)[
        "proposed"
    ]
    previous = {
        "task_spec": built["task_spec"],
        "understanding": {
            "summary": built["summary"],
            **{
                k: built[k]
                for k in ("reference_analysis", "visual_requirements", "strategy", "refinement")
            },
        },
        "stages": built["stages"],
        "questions": [],
        "assumptions": [],
        "risks": [],
    }
    old = copy.deepcopy(previous)
    updated = patch_existing_plan(previous, {"target_count": 7}, registry())
    assert previous == old
    assert updated.task_spec.target_count == updated.stages[-1].target_outputs == 7
    assert (
        updated.visual_requirements[0].positive_prompt
        == built["visual_requirements"][0]["positive_prompt"]
    )
    assert updated.orchestration["external_calls"] == 0


def test_dollar_cap_without_prices_fails_before_a_provider_call():
    from decimal import Decimal

    budget = InferenceBudget(2, 10000, max_cost=Decimal(".01"))
    with pytest.raises(ValueError, match="requires configured"):
        budget.reserve({"messages": [{"content": "test"}]})
    assert budget.calls == 0


def test_negative_class_criteria_and_incomplete_spatial_negatives():
    from pydantic import ValidationError

    from app.platform.shared.contracts import TaskSpec

    raw = {
        "use_case": "Empty work area",
        "operation": "create",
        "label_type": "classification",
        "target_count": 1,
        "classes": [
            {
                "name": "empty",
                "description": "An empty clean table",
                "presence": "absent",
                "absent_targets": ["cup"],
            }
        ],
    }
    proposal = run_graph(
        json.dumps(raw), [], registry(), {}, lambda: pytest.fail("No paid interpretation")
    )["proposed"]
    criterion = next(r for r in proposal["visual_requirements"] if r["id"] == "negative-class-0")
    assert criterion["positive_prompt"] == "Scene without cup" and criterion["hard"]
    with pytest.raises(ValidationError, match="Spatial negative"):
        TaskSpec.model_validate({**raw, "label_type": "bbox"})
