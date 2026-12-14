import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.platform.execution import orchestrator as execution
from app.platform.planning.planning_intelligence import (
    RefinementPolicy,
    candidate_cap,
    capability_assessment,
    capability_blockers,
    clean_feedback,
    compile_generation,
    consistent_estimate,
    refinement_class,
)
from app.platform.verification.verification import (
    SemanticVerdict,
    localized_checks,
    semantic_outcome,
)


def requirement(subject="woven fabric", feature="visible diagonal weave", name="feature"):
    return {
        "id": name,
        "description": feature,
        "positive_prompt": f"{subject} with {feature}",
        "negative_prompt": f"{subject} without {feature}",
        "scope": "localized",
        "hard": True,
    }


def stage(adapter="diffusers_t2i", **params):
    return SimpleNamespace(adapter_id=adapter, params=params, target_outputs=3, requirement_ids=[])


@pytest.mark.parametrize(
    "subject,feature",
    [
        ("woven fabric", "visible diagonal weave"),
        ("glass bottle", "a broken rim"),
        ("leaf", "small brown spots"),
        ("metal joint", "an uneven seam"),
    ],
)
def test_compiler_prioritizes_general_visual_requirements(subject, feature):
    result = compile_generation(
        stage(prompt="studio photograph", guidance_scale=8, num_inference_steps=40),
        [requirement(subject, feature)],
        [],
    )
    assert result["prompt"].startswith(f"{subject} with {feature}")
    assert result["negative_prompt"] == ""
    assert result["guidance_scale"] == 8
    assert result["num_inference_steps"] == 40
    assert result["operation"] == "text_to_image"


def test_contrastive_evidence_is_not_a_diffusion_negative_and_controls_survive_compaction():
    row = requirement("glass bottle", "photorealistic photograph")
    result = compile_generation(
        stage(negative_prompt="watermark", prompt_budget_mode="requirements_only"), [row], []
    )
    assert "glass bottle" not in result["negative_prompt"]
    assert "watermark" in result["negative_prompt"] and "CGI" in result["negative_prompt"]
    assert row["negative_prompt"] == "glass bottle without photorealistic photograph"
    again = compile_generation(stage(**result), [row], [])
    assert again["negative_prompt"] == result["negative_prompt"]


@pytest.mark.parametrize(
    "params",
    [
        {"guidance_scale": -1},
        {"num_inference_steps": 0},
        {"width": 513},
        {"height": 2048},
        {"model": "unsupported-checkpoint"},
        {"controlnet_model": "not-implemented"},
    ],
)
def test_invalid_model_parameters_are_not_silently_overwritten(params):
    with pytest.raises(ValueError):
        compile_generation(stage(**params), [requirement()], [])


def test_descriptive_reference_traits_enter_prompt_without_claiming_pixel_conditioning():
    result = compile_generation(
        stage(), [requirement()], [{"visible_attributes": ["blue", "side view"]}]
    )
    assert "blue" in result["prompt"]
    assert result["operation"] == "text_to_image"
    assert "image_bytes" not in result


def test_editing_requires_valid_mask_or_region():
    with pytest.raises(ValueError, match="mask"):
        compile_generation(stage("diffusers_inpaint"), [requirement()], [])
    with pytest.raises(ValidationError, match="within"):
        compile_generation(
            stage("diffusers_inpaint", region=[0.8, 0.8, 0.5, 0.5]), [requirement()], []
        )
    result = compile_generation(
        stage("diffusers_inpaint", region=[0.1, 0.2, 0.3, 0.4], strength=0.6), [requirement()], []
    )
    assert result["operation"] == "inpaint" and result["strength"] == 0.6


def test_class_specific_requirements_do_not_require_every_class_in_one_image():
    rows = [
        {**requirement("fabric", "blue weave", "blue"), "class_names": ["blue"]},
        {**requirement("fabric", "red weave", "red"), "class_names": ["red"]},
    ]
    result = compile_generation(stage(target_class="blue"), rows, [])
    assert "blue weave" in result["prompt"] and "red weave" not in result["prompt"]
    assert set(result["generation_requirement_ids"]) == {"blue", "red"}


def test_stage_requirements_can_differ_between_base_creation_and_local_repair():
    first = stage()
    first.requirement_ids = ["object"]
    rows = [
        requirement("bottle", "transparent glass", "object"),
        requirement("bottle", "a broken rim", "detail"),
    ]
    result = compile_generation(first, rows, [])
    assert "transparent glass" in result["prompt"]
    assert "broken rim" not in result["prompt"]


def test_hard_requirements_are_not_silently_truncated():
    rows = [requirement(feature=" ".join(["a"] * 60))]
    with pytest.raises(ValueError, match="budget"):
        compile_generation(stage(), rows, [])


def test_runtime_reconnect_revalidates_without_replanning_or_mutating_stage():
    stages = [{"adapter_id": "diffusers_t2i", "params": {}}]
    assert capability_blockers(stages, {"diffusers_t2i": {"enabled": False}}, "none")
    assert capability_blockers(stages, {"diffusers_t2i": {"enabled": True}}, "none") == []
    stages[0]["params"]["compilation_blocker"] = "Mask needs confirmation"
    assert capability_blockers(stages, {"diffusers_t2i": {"enabled": True}}, "none") == [
        "Mask needs confirmation"
    ]


def test_runtime_reconnect_cannot_fulfill_false_conditioning_promise():
    stages = [{"adapter_id": "diffusers_t2i", "params": {}}]
    assert capability_blockers(
        stages, {"diffusers_t2i": {"enabled": True}}, "image_conditioned"
    ) == ["The plan promises image conditioning without an image-conditioned stage"]


def test_capability_score_cannot_be_inflated_by_llm_factors():
    proposal = SimpleNamespace(
        stages=[stage()],
        strategy=SimpleNamespace(reference_mode="descriptive", limitations=[]),
        visual_requirements=[SimpleNamespace(scope="localized")],
    )
    result = capability_assessment(proposal, {"diffusers_t2i": {"enabled": True}}, True)
    assert result["rating"] == "partial" and result["score"] <= 0.65
    assert result["calibrated"] is False


def test_promised_conditioning_without_actual_image_operation_blocks_plan():
    proposal = SimpleNamespace(
        stages=[stage()],
        strategy=SimpleNamespace(reference_mode="image_conditioned", limitations=[]),
        visual_requirements=[],
    )
    result = capability_assessment(proposal, {"diffusers_t2i": {"enabled": True}}, True)
    assert result["rating"] == "poor"
    assert result["blockers"]


def test_estimate_matches_candidate_credit_caps_and_never_exceeds_accepted_target():
    result = consistent_estimate(
        [stage()], {}, {"max_rounds": 1, "max_extra_candidates": 2}, {"diffusers_t2i": [38, 40, 43]}
    )
    assert result["generated_images"] == {"low": 3, "high": 5}
    assert result["credits"] == {"low": 3, "high": 5}
    assert result["accepted_images"] == {"low": 0, "high": 3}
    assert result["duration_minutes"]["low"] > 1
    assert result["basis"] == "history"


def test_candidate_seed_is_plan_bound_reproducible_and_independent_of_assignments():
    from app.platform.planning.planning_intelligence import candidate_parameters, candidate_seed

    seed = candidate_seed("plan-a", 0, 2)
    assert 0 <= seed < 2**32
    assert seed == candidate_seed("plan-a", 0, 2)
    assert (
        len(
            {
                seed,
                candidate_seed("plan-b", 0, 2),
                candidate_seed("plan-a", 1, 2),
                candidate_seed("plan-a", 0, 3),
            }
        )
        == 4
    )
    assert candidate_parameters({}, 2)["candidate_index"] == 2


def test_required_preview_cost_is_separate_and_included_once_in_total():
    result = consistent_estimate(
        [stage()], {}, {"max_rounds": 1, "max_extra_candidates": 2}, preview_count=2
    )
    assert result["preview_credits"] == {"low": 2, "high": 4}
    assert result["full_run_credits"] == {"low": 3, "high": 5}
    assert result["credits"] == {"low": 5, "high": 9}
    assert result["accepted_images"]["high"] == 3


@pytest.mark.parametrize("target", [1, 3, 20, 50000])
def test_refinement_is_bounded_by_rounds_extra_candidates_and_three_times_target(target):
    policy = RefinementPolicy(max_rounds=2, max_extra_candidates=5)
    cap = candidate_cap(target, policy.model_dump())
    assert cap <= target * 3 and cap <= target + 5 and cap <= target * 3
    assert candidate_cap(target, {"enabled": False}) == target


def test_single_class_can_abstain_and_missed_attribute_cannot_pass():
    verdict = SemanticVerdict(
        class_name=None,
        confidence=0.99,
        safe=True,
        requirements=[
            {"id": "feature", "met": False, "confidence": 0.99, "observed": "The surface is smooth"}
        ],
    )
    assert semantic_outcome(verdict.model_dump(), [requirement()]) == "fail"


def test_disagreeing_independent_model_requires_review(monkeypatch):
    async def semantic(*_args):
        return {
            "class_name": "fabric",
            "confidence": 0.95,
            "safe": True,
            "requirements": [
                {"id": "feature", "met": True, "confidence": 0.95, "observed": "Visible feature"}
            ],
        }

    async def independent(*_args):
        return {"outcome": "warn", "details": {"clip": {"positive": [0.15], "negative": [0.3]}}}

    monkeypatch.setattr(execution, "semantics", semantic)
    monkeypatch.setattr(execution, "independent_checks", independent)
    _, _, outcome, details = asyncio.run(
        execution.evaluate_output(b"image", [], ["fabric"], [requirement()])
    )
    assert outcome == "warn"
    assert details["clip_margins"][0] < 0


@pytest.mark.parametrize("domain_outcome", ["error", "fail"])
def test_unavailable_or_failing_independent_verifier_cannot_support_target(
    monkeypatch, domain_outcome
):
    async def semantic(*_args):
        return {
            "class_name": "fabric",
            "confidence": 0.99,
            "safe": True,
            "requirements": [{"id": "feature", "met": True, "confidence": 0.99}],
        }

    async def independent(*_args):
        return {
            "outcome": domain_outcome,
            "details": {"clip": {"positive": [0.4], "negative": [0.1]}},
        }

    monkeypatch.setattr(execution, "semantics", semantic)
    monkeypatch.setattr(execution, "independent_checks", independent)
    _, _, outcome, details = asyncio.run(
        execution.evaluate_output(b"fixture", [], ["fabric"], [requirement()])
    )
    assert outcome == "warn"
    assert details["independent_ready"] is (domain_outcome != "error")


def test_semantic_outage_cannot_justify_spending_on_refinement(monkeypatch):
    async def semantic(*_args):
        raise ValueError("Invalid provider response")

    async def independent(*_args):
        return {"outcome": "warn", "details": {}}

    monkeypatch.setattr(execution, "semantics", semantic)
    monkeypatch.setattr(execution, "independent_checks", independent)
    _, _, outcome, details = asyncio.run(
        execution.evaluate_output(b"fixture", [], ["fabric"], [requirement()])
    )
    assert outcome == "error"
    assert details["independent_ready"] is False


def test_feedback_tracks_failed_requirements_without_a_domain_specific_rule():
    feedback = clean_feedback(
        [{"requirements": [{"id": "weave", "met": False, "observed": "Plain smooth texture"}]}]
    )
    assert feedback == {"failed_requirement_ids": ["weave"], "avoid": ["Plain smooth texture"]}


def test_localized_verifier_catches_unchanged_region_and_outside_mask_damage():
    import io

    from PIL import Image, ImageDraw

    def png(image):
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    source = Image.new("RGB", (32, 32), "gray")
    mask = Image.new("L", source.size)
    ImageDraw.Draw(mask).rectangle((10, 10, 20, 20), fill=255)
    unchanged = localized_checks(png(source), png(source), png(mask))
    assert unchanged[0][1] == "pass" and unchanged[1][1] == "fail"
    edited = source.copy()
    ImageDraw.Draw(edited).rectangle((10, 10, 20, 20), fill="navy")
    valid = localized_checks(png(edited), png(source), png(mask))
    assert valid[0][1] == "pass" and valid[1][1] == "pass"
    edited.putpixel((0, 0), (255, 255, 255))
    assert localized_checks(png(edited), png(source), png(mask))[0][1] == "fail"


def test_refinement_targets_the_missing_class_instead_of_repeating_successful_ones():
    rows = [
        {"target_class": "blue", "outcome": "pass"},
        {"target_class": "red", "outcome": "fail"},
        {"target_class": "green", "outcome": "pass"},
    ]
    assert refinement_class(["blue", "red", "green"], 3, rows) == "red"
