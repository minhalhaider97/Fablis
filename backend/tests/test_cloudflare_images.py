import asyncio
import base64
import io
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from PIL import Image

from app.platform.generation import cloudflare_images, gpu

KLEIN = "@cf/black-forest-labs/flux-2-klein-4b"
SCHNELL = "@cf/black-forest-labs/flux-1-schnell"


def call_provider(monkeypatch, status=200, encoded_image=None, size=256, source=None):
    settings = SimpleNamespace(
        cloudflare_workers_ai_free_enabled=True,
        cloudflare_account_id="a" * 32,
        cloudflare_api_token="test-token",
        cloudflare_model_id_schnell=SCHNELL,
        cloudflare_model_id_klein=KLEIN,
    )
    request = {
        "prompt": "A ceramic mug",
        "negative_prompt": "logos",
        "width": size,
        "height": size,
        "seed": 42,
    }
    seen = []

    def respond(outgoing):
        seen.append(outgoing)
        assert outgoing.headers["authorization"] == "Bearer test-token"
        assert b"Exclude these visual elements: logos" in outgoing.content
        if source is not None:
            assert outgoing.url.path.endswith(KLEIN)
            assert b'name="input_image_0"; filename="source.png"' in outgoing.content
            assert b"Edit the supplied image as follows." in outgoing.content
            assert source in outgoing.content
        elif size == 1024:
            assert outgoing.url.path.endswith(SCHNELL)
            assert json.loads(outgoing.content) == {
                "prompt": "A ceramic mug\nExclude these visual elements: logos",
                "steps": 4,
            }
        else:
            assert outgoing.url.path.endswith(KLEIN)
            assert b'name="seed"\r\n\r\n42' in outgoing.content
            assert b'name="image"' not in outgoing.content
        return httpx.Response(status, json={"success": True, "result": {"image": encoded_image}})

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(cloudflare_images.httpx, "AsyncClient", lambda **_: client)
    return settings, request, seen


@pytest.mark.parametrize(("side", "expected_model"), [(256, KLEIN), (1024, SCHNELL)])
def test_cloudflare_returns_png(monkeypatch, side, expected_model):
    buffer = io.BytesIO()
    Image.new("RGB", (side, side), "blue").save(buffer, format="JPEG")
    encoded = base64.b64encode(buffer.getvalue()).decode()
    settings, request, seen = call_provider(monkeypatch, encoded_image=encoded, size=side)
    raw, size, prompt, model = asyncio.run(cloudflare_images.generate(settings, request))
    assert (size, prompt) == ((side, side), "A ceramic mug\nExclude these visual elements: logos")
    assert model == expected_model
    with Image.open(io.BytesIO(raw)) as image:
        assert image.format == "PNG"
    assert len(seen) == 1


def test_cloudflare_edit_uses_klein_even_for_square_output(monkeypatch):
    buffer = io.BytesIO()
    Image.new("RGB", (1024, 1024), "blue").save(buffer, format="PNG")
    raw = buffer.getvalue()
    source = cloudflare_images.prepare_source(raw)
    with Image.open(io.BytesIO(source)) as image:
        assert image.size == (511, 511)
    encoded = base64.b64encode(raw).decode()
    settings, request, seen = call_provider(
        monkeypatch, encoded_image=encoded, size=1024, source=source
    )
    _, _, _, model = asyncio.run(cloudflare_images.generate(settings, request, source))
    assert model == KLEIN
    assert len(seen) == 1


def test_cloudflare_does_not_retry_quota_errors(monkeypatch):
    settings, request, seen = call_provider(monkeypatch, status=429)
    with pytest.raises(ValueError, match="quota or rate limit"):
        asyncio.run(cloudflare_images.generate(settings, request))
    assert len(seen) == 1


def test_pinned_cloudflare_preview_and_full_run_record_actual_provider(monkeypatch):
    async def no_task(*_args, **_kwargs):
        return None

    async def generate(_settings, request, source):
        assert request["operation"] == "text_to_image"
        assert source is None
        return b"png", (1024, 1024), request["prompt"], SCHNELL

    async def query(_db, sql, **params):
        assert "INSERT INTO gpu_tasks" in sql
        assert params["provider"] == cloudflare_images.PROVIDER
        assert params["model"] == SCHNELL
        assert json.loads(params["request"])["generation_provider"] == cloudflare_images.PROVIDER

    monkeypatch.setattr(gpu, "get_settings", lambda: SimpleNamespace(gpu_allowed_models=["sdxl"]))
    monkeypatch.setattr(gpu, "one", no_task)
    async def no_history(*args, **kwargs):
        return []
    monkeypatch.setattr(gpu, "all_rows", no_history)
    monkeypatch.setattr(gpu, "query", query)
    monkeypatch.setattr(gpu.storage, "put", lambda _key, _raw: None)
    monkeypatch.setattr(cloudflare_images, "generate", generate)

    async def generate_once(settings, request, source, key, **kwargs):
        return await generate(settings, request, source)

    monkeypatch.setattr(cloudflare_images, "generate_once", generate_once)
    job = {"id": uuid4(), "workspace_id": uuid4(), "prompt": "A ceramic mug"}
    stage = {
        "adapter_id": "diffusers_t2i",
        "params": {"hosted_preview_provider": cloudflare_images.PROVIDER},
    }
    run = {"id": uuid4()}
    assert asyncio.run(gpu.generation(None, job, stage, run, uuid4(), 0, True)) == (
        b"png",
        (1024, 1024),
    )
    assert asyncio.run(gpu.generation(None, job, stage, run, uuid4(), 0, False)) == (
        b"png",
        (1024, 1024),
    )
