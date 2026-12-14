"""Registry availability never overrides administrator enable/disable decisions."""

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.platform.generation import registry
from app.platform.verification import verification


@pytest.mark.parametrize("adapter_id", ["diffusers_t2i", "diffusers_ip_adapter", "procedural_cv"])
@pytest.mark.parametrize(
    "globally_enabled,workspace_enabled", [(False, True), (True, False), (True, True)]
)
def test_online_runtime_preserves_global_and_workspace_disabled_flags(
    monkeypatch, adapter_id, globally_enabled, workspace_enabled
):
    from app.core import settings

    monkeypatch.setattr(
        settings,
        "get_settings",
        lambda: SimpleNamespace(
            verifier_localization_enabled=False, gpu_provider="kaggle", gpu_advanced_enabled=True
        ),
    )

    async def status(_db):
        return {"ready": True}

    async def available(*_args):
        return True

    async def rows(_db, statement, **_params):
        if "FROM adapters" in statement:
            return [
                {
                    "id": adapter_id,
                    "enabled": globally_enabled,
                    "workspace_enabled": workspace_enabled,
                    "capabilities": {},
                }
            ]
        return []

    monkeypatch.setattr(verification, "verifier_status", status)
    monkeypatch.setattr(registry, "available", available)
    monkeypatch.setattr(registry, "all_rows", rows)
    item = asyncio.run(registry.generator_registry(None, uuid4()))[adapter_id]
    assert item["available"] is True and item["healthy"] is True
    assert item["enabled"] is (globally_enabled and workspace_enabled)
    assert "workspace_enabled" not in item


def test_enabled_configuration_cannot_invent_an_unsupported_runtime(monkeypatch):
    from app.core import settings

    monkeypatch.setattr(
        settings,
        "get_settings",
        lambda: SimpleNamespace(
            verifier_localization_enabled=False, gpu_provider="kaggle", gpu_advanced_enabled=False
        ),
    )

    async def status(_db):
        return {"ready": True}

    async def rows(_db, statement, **_params):
        if "FROM adapters" in statement:
            return [
                {
                    "id": "unsupported_adapter",
                    "enabled": True,
                    "workspace_enabled": True,
                    "capabilities": {},
                }
            ]
        return []

    monkeypatch.setattr(verification, "verifier_status", status)
    monkeypatch.setattr(registry, "all_rows", rows)
    item = asyncio.run(registry.generator_registry(None, uuid4()))["unsupported_adapter"]
    assert item["enabled"] is False and item["available"] is False
