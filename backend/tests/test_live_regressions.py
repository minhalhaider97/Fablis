import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from app.platform.planning.planning_intelligence import candidate_parameters, clean_annotation_scene


def test_exemplar_color_and_setting_do_not_contradict_assigned_candidate():
    original = {
        "prompt": "One blue mug on a kitchen table",
        "source_prompt": "One blue mug on a kitchen table",
        "variation_axes": {
            "color": ["blue", "yellow"],
            "setting": ["kitchen table", "wooden desk"],
        },
        "visual_requirements": [
            {
                "id": "scene",
                "description": "A blue mug on a kitchen table",
                "positive_prompt": "A blue mug on a kitchen table",
                "hard": True,
            }
        ],
    }
    result = candidate_parameters(original, 1)
    assert "yellow" in result["source_prompt"] and "wooden desk" in result["source_prompt"]
    assert "blue" not in result["visual_requirements"][0]["positive_prompt"]
    assert original["visual_requirements"][0]["positive_prompt"] == "A blue mug on a kitchen table"


def test_early_candidates_spread_axes_and_complete_cycle_has_no_duplicate_combinations():
    params = {"variation_axes": {"color": ["blue", "yellow"], "setting": ["table", "desk"]}}
    values = [candidate_parameters(params, i)["variation_assignment"] for i in range(4)]
    assert values[0]["color"] != values[1]["color"]
    assert values[0]["setting"] != values[1]["setting"]
    assert len({tuple(v.items()) for v in values}) == 4


def test_annotation_cleanup_preserves_following_physical_constraints():
    scene = ("A photograph of an object, with object detection bounding box for the object visible "
             "under natural daylight, photographed from the front.")
    cleaned = clean_annotation_scene(scene, "bbox")
    assert "bounding box" not in cleaned
    assert "under natural daylight" in cleaned and "from the front" in cleaned


def test_hosted_refinement_uses_hosted_budget_without_relaxing_sdxl():
    from app.platform.planning.planning_intelligence import compile_generation

    texts = ["A blue object with " + "smooth " * 18,
             "Natural daylight with " + "gentle " * 18,
             "Close framing with " + "sharp " * 18]
    requirements = [{"id": str(i), "description": text, "positive_prompt": text,
                     "negative_prompt": "An empty scene"} for i, text in enumerate(texts)]
    native = {"adapter_id": "diffusers_t2i", "params": {"prompt": "One object"}}
    with pytest.raises(ValueError, match="prompt budget"):
        compile_generation(native, requirements, [])
    hosted = {**native, "params": {**native["params"],
        "hosted_preview_provider": "cloudflare_workers_ai",
        "hosted_preview_model": "@cf/black-forest-labs/flux-1-schnell"}}
    result = compile_generation(hosted, requirements, [])
    assert len(result["prompt"].split()) > 55
    assert result["requirement_ids"] == ["0", "1", "2"]


def test_rejection_diagnostic_is_evidence_not_a_positive_visual_instruction():
    from app.platform.planning.planning_intelligence import generation_feedback

    note = ("Agent inspection: an unwanted white annotation rectangle is burned into the "
            "photograph. Generate a clean photograph without drawn boxes or annotation overlays.")
    corrected = generation_feedback(note)
    assert corrected.startswith("Generate a clean photograph")
    assert "white annotation rectangle" not in corrected
    assert "without drawn boxes" in corrected
    assert generation_feedback("Use a white rectangular frame around the subject.") == (
        "Use a white rectangular frame around the subject.")
    result = candidate_parameters({"human_feedback": note, "visual_requirements": []}, 0)
    feedback = result["visual_requirements"][0]
    assert feedback["description"] == note
    assert feedback["positive_prompt"] == corrected


def test_attribute_transfer_does_not_append_unselected_source_geometry():
    from app.platform.planning.planning_intelligence import compile_generation

    stage = {"adapter_id": "diffusers_t2i", "params": {
        "prompt": "One narrow-necked vase with glossy blue glaze",
        "reference_transfer": "semantic", "reference_purpose": "attribute"}}
    requirements = [{"id": "glaze", "description": "Glossy blue glaze",
                     "positive_prompt": "Glossy blue glaze",
                     "negative_prompt": "A visibly different finish"}]
    result = compile_generation(stage, requirements,
        [{"visible_attributes": ["blue color", "smooth surface", "handle on the right side"]}])
    assert "glossy blue glaze" in result["prompt"].lower()
    assert "handle" not in result["prompt"]
    assert result["requirement_ids"] == ["glaze"]


def test_stale_recovery_returns_the_new_error_on_its_first_response(monkeypatch):
    from redis import asyncio as redis_async

    from app.platform import api

    row = {"id": uuid4(), "state": "planning", "error": None,
           "current_plan_id": None, "approved_plan_id": None}

    async def one(db, sql, **params):
        return row if "state_changed_at" in sql else {"generated": 0}

    async def query(*args, **kwargs):
        pass

    async def transition(db, job, target, **kwargs):
        return {**job, "state": target}  # Original snapshot still has error=None.

    class Redis:
        @classmethod
        def from_url(cls, *args, **kwargs): return cls()
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, key): return None

    monkeypatch.setattr(api, "one", one)
    monkeypatch.setattr(api, "query", query)
    monkeypatch.setattr(api, "change_state", transition)
    monkeypatch.setattr(redis_async, "Redis", Redis)
    result = asyncio.run(api.job_summary(None, row))
    assert result["state"] == "failed"
    assert result["error"]["code"] == "stale_planning_task"
    assert result["planning_progress"] is None


@pytest.mark.parametrize("lease", [None, "fresh", "expired", "old_attempt"])
def test_execution_recovery_requires_an_expired_existing_heartbeat(monkeypatch, lease):
    from redis import asyncio as redis_async

    from app.platform import api
    from app.platform.execution import orchestrator

    row = {"id": uuid4(), "state": "preview_running", "error": None, "credits_held": 5,
           "current_plan_id": None, "approved_plan_id": None,
           "state_changed_at": datetime.now(UTC) - timedelta(
               seconds=0 if lease == "old_attempt" else 180)}
    settled = []

    async def one(db, sql, **params):
        return row if "state_changed_at" in sql else {"generated": 1}

    async def query(*args, **kwargs): pass

    async def transition(db, job, target, **kwargs): return {**job, "state": target}

    async def settle(db, job): settled.append(job["id"])

    class Redis:
        @classmethod
        def from_url(cls, *args, **kwargs): return cls()
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def get(self, key):
            if lease is None:
                return None
            age = 180 if lease in {"expired", "old_attempt"} else 0
            return str(datetime.now(UTC).timestamp() - age)

    monkeypatch.setattr(api, "one", one)
    monkeypatch.setattr(api, "query", query)
    monkeypatch.setattr(api, "change_state", transition)
    monkeypatch.setattr(orchestrator, "settle_hold", settle)
    monkeypatch.setattr(redis_async, "Redis", Redis)
    result = asyncio.run(api.job_summary(None, row))
    if lease == "expired":
        assert result["state"] == "failed"
        assert result["error"]["code"] == "stale_execution_task"
        assert result["credits_held"] == 0 and settled == [row["id"]]
    else:
        assert result["state"] == "preview_running" and not settled
