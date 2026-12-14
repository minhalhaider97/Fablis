"""Final stabilization regressions; no inference or provider credits."""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.platform.planning.planner import PlannerError
from app.platform.planning.planning_graph import refine_from_evidence


def previous():
    return {
        "id": uuid4(),
        "understanding": {"visual_requirements": [{"id": "shape"}, {"id": "lighting"}]},
        "stages": [{"params": {}}],
    }


def test_refinement_uses_stored_evidence_without_losing_other_requirements(monkeypatch):
    from app.platform.planning import planning_graph

    captured = []

    def patch(old, changes, adapters):
        captured.append(changes)
        return SimpleNamespace(orchestration={})

    monkeypatch.setattr(planning_graph, "patch_existing_plan", patch)
    old = previous()
    original = deepcopy(old)
    result, audit = refine_from_evidence(
        old,
        [
            {
                "details": {
                    "visual_evidence": {"requirements": [{"id": "shape", "state": "contradicted"}]}
                }
            }
        ],
        {},
    )
    assert captured[0]["stages"][0]["params"]["generation_requirement_ids"] == ["shape", "lighting"]
    assert old == original and audit == []
    assert result.orchestration["refined_requirement_ids"] == ["shape"]


def test_refinement_unavailable_scores_are_not_actionable():
    with pytest.raises(PlannerError, match="No actionable contradiction"):
        refine_from_evidence(previous(), [{"details": {"independent_ready": False}}], {})


def test_structured_human_review_allows_optional_note():
    from app.platform.datasets.results import Decision

    result = Decision(decision="accepted", reviewed_requirements=["shape"], content_safe=True)
    assert result.review_note is None


def test_planning_task_has_bounded_deadline():
    from app.platform.execution.workers import plan

    assert plan.soft_time_limit == 540 and plan.time_limit == 600


def test_failed_refinement_can_return_to_existing_preview():
    from app.domain.jobs import JobState, ensure_transition

    ensure_transition(JobState.PLANNING, JobState.PREVIEW_READY)


def test_verification_uses_actual_selected_reference_crop(monkeypatch):
    import asyncio
    import hashlib
    import io

    from PIL import Image

    from app.core.settings import Settings
    from app.platform.inference.vlm_contracts import VerificationEvidence
    from app.platform.verification import visual_verification

    stream = io.BytesIO()
    Image.new("RGB", (100, 100), "blue").save(stream, "PNG")
    raw = stream.getvalue()

    async def infer(*args, **kwargs):
        images = args[3]
        with Image.open(io.BytesIO(images[1])) as image:
            assert image.size == (50, 50)
        return VerificationEvidence(
            candidate_id=hashlib.sha256(raw).hexdigest(),
            requirements=[],
            class_observations=[],
            exclusions=[],
            realism="visible scene",
            artifacts=[],
            composition="single_image",
            safety="uncertain",
            uncertainty=[],
        ), {"calibrated": False}

    monkeypatch.setattr(visual_verification, "infer_async", infer)
    outcome, evidence = asyncio.run(
        visual_verification.verify_candidate(
            Settings(_env_file=None),
            raw,
            [raw],
            ["sample"],
            [],
            {"reference_region": [0, 0, 0.5, 0.5]},
        )
    )
    assert outcome == "warn" and evidence["requires_human_review"]
