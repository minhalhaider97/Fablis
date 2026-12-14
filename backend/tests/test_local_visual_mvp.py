"""Local verification must never silently call a paid vision provider."""

import asyncio

import pytest

from app.core.settings import get_settings
from app.platform.execution import orchestrator as execution
from app.platform.review.acceptance import acceptance_failures


def test_local_clip_candidate_is_provisional_and_missing_safety_stays_unavailable(monkeypatch):
    monkeypatch.setattr(get_settings(), "external_inference_enabled", False)

    async def forbidden(*args, **kwargs):
        pytest.fail("No external semantic/label call is allowed")

    async def cpu(*args, **kwargs):
        return {
            "outcome": "skip",
            "details": {
                "dinov2": {"applicable": False},
                "clip": {"positive": [0.31], "negative": [0.12]},
            },
        }

    monkeypatch.setattr(execution, "semantics", forbidden)
    monkeypatch.setattr(execution, "label_image", forbidden)
    monkeypatch.setattr(execution, "independent_checks", cpu)
    label, domain, status, evidence = asyncio.run(
        execution.evaluate_output(
            b"fixture",
            [],
            ["chair"],
            [
                {
                    "id": "subject",
                    "class_names": ["chair"],
                    "positive_prompt": "chair",
                    "negative_prompt": "empty room",
                }
            ],
        )
    )
    assert label["class_name"] == "chair" and label["confidence"] == 0.31
    assert label["provisional_class"] and label["safe"] is None
    assert status == "warn" and evidence["requires_human_review"]
    assert not evidence["independent_ready"] and label["requirements"] == []
    assert acceptance_failures({"V01": "pass", "V12": "pass", "S01": status, "V14": "error"}, True)


def test_missing_cpu_evidence_never_assigns_requested_class(monkeypatch):
    monkeypatch.setattr(get_settings(), "external_inference_enabled", False)

    async def unavailable(*args, **kwargs):
        return {"outcome": "error", "details": {"reason": "fixture unavailable"}}

    monkeypatch.setattr(execution, "independent_checks", unavailable)
    label, _, status, _ = asyncio.run(execution.evaluate_output(b"fixture", [], ["chair"], []))
    assert label["class_name"] is None and status == "error" and label["safe"] is None


def test_disabled_external_provider_is_blocked_before_network(monkeypatch):
    from app.platform.planning.inference_budget import verification_post
    from app.platform.planning.planner import PlannerError, post_provider

    monkeypatch.setattr(get_settings(), "external_inference_enabled", False)

    class ForbiddenClient:
        def post(self, *args, **kwargs):
            pytest.fail("External network must not be called")

    with pytest.raises(PlannerError, match="disabled"):
        post_provider(ForbiddenClient(), "https://external.invalid")
    with pytest.raises(ValueError, match="disabled"):
        asyncio.run(verification_post(ForbiddenClient(), "https://external.invalid"))
