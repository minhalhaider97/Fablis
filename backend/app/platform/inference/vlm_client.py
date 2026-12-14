"""Ollama vision transport, bounded durable accounting and content-addressed caching."""

import asyncio
import hashlib
import io
import json
import time
from functools import lru_cache
from threading import BoundedSemaphore

import httpx
from PIL import Image, ImageOps

from app.platform.inference.vlm_providers import post_ollama
from app.platform.planning.inference_budget import (
    InferenceBudget,
    inference_context,
    invalidate_response,
)

PROMPT_VERSION = "vlm-pixels-v2-reference-transfer"


class VLMUnavailable(ValueError):
    """No visual evidence was established; callers must block or request review."""


@lru_cache(maxsize=4)
def concurrency_gate(limit):
    return BoundedSemaphore(limit)


def prepare_image(raw):
    with Image.open(io.BytesIO(raw)) as image:
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((768, 768), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        image.save(output, format="JPEG", quality=85)
        return output.getvalue()


def infer(settings, schema, prompt, images, *, purpose, output_schema=None):
    if not settings.vlm_enabled:
        raise VLMUnavailable("Vision inference is disabled; explicit visual review is required")
    if settings.vlm_provider != "ollama" or settings.vlm_model != "qwen2.5vl:3b":
        raise VLMUnavailable("Configured model is not an approved vision backend")
    if not images or len(images) > settings.vlm_max_references + 1:
        raise VLMUnavailable("Vision image-count budget exceeded")
    prepared = [prepare_image(raw) for raw in images]
    hashes = [hashlib.sha256(raw).hexdigest() for raw in images]
    # Persist hashes and semantic context, never base64 pixels or credentials.
    budget_body = {
        "model": settings.vlm_model,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    *[
                        {"type": "image_url", "image_url": {"url": "sha256:" + digest}}
                        for digest in hashes
                    ],
                ],
            }
        ],
        "response_format": output_schema or schema.model_json_schema(),
        "image_hashes": hashes,
        "prepared_hashes": [hashlib.sha256(raw).hexdigest() for raw in prepared],
        "prompt_version": PROMPT_VERSION,
        "provider": settings.vlm_provider,
        "model_revision": settings.vlm_model_revision,
        "endpoint": settings.vlm_base_url,
        "purpose": purpose,
        "max_completion_tokens": 1600,
    }
    context = inference_context.get()
    token = None
    if context:
        # One shared job-wide VLM allowance across planning and verification.
        token = inference_context.set({**context, "request_key": "vlm-v1", "purpose": purpose})
    budget = InferenceBudget(settings.vlm_max_calls, settings.vlm_max_tokens)
    started = time.perf_counter()
    try:
        for attempt in range(2):
            body = {**budget_body, "schema_correction": attempt}
            record = budget.reserve(body)
            record["provider"] = "ollama"
            cached = record.get("cache_response")
            if cached is not None:
                payload = cached
            else:
                try:
                    with concurrency_gate(settings.vlm_max_concurrency):
                        response = post_ollama(
                            settings, output_schema or schema, prompt, prepared, attempt
                        )
                    if response.status_code != 200:
                        budget.finish(record, response)
                        raise VLMUnavailable(
                            f"Ollama vision HTTP {response.status_code}; check model and server"
                        )
                    payload = response.json()
                    if not isinstance(payload, dict) or not isinstance(
                        payload.get("message"), dict
                    ):
                        raise ValueError("Invalid Ollama response envelope")
                    payload["usage"] = {
                        "prompt_tokens": payload.get("prompt_eval_count"),
                        "completion_tokens": payload.get("eval_count"),
                    }
                    if all(type(v) is int for v in payload["usage"].values()):
                        payload["usage"]["total_tokens"] = sum(payload["usage"].values())
                    budget.finish(record, httpx.Response(200, json=payload))
                except (httpx.TransportError, ValueError) as error:
                    if "started" in record:
                        budget.finish(record)
                    if isinstance(error, VLMUnavailable):
                        raise
                    raise VLMUnavailable(
                        "Vision provider unavailable or returned invalid transport data"
                    ) from error
            try:
                if payload.get("done_reason") == "length":
                    raise ValueError("Vision response exceeded its output budget")
                evidence = schema.model_validate(json.loads(payload["message"]["content"]))
                return evidence, {
                    "provider": "ollama",
                    "model": settings.vlm_model,
                    "revision": settings.vlm_model_revision or "unpinned",
                    "prompt_version": PROMPT_VERSION,
                    "schema": schema.__name__,
                    "image_hashes": hashes,
                    "latency_ms": round((time.perf_counter() - started) * 1000),
                    "calibrated": False,
                }
            except (ValueError, KeyError, TypeError) as error:
                asyncio.run(
                    invalidate_response(
                        httpx.Response(200, extensions={"fablis_inference_record": record})
                    )
                )
                if attempt:
                    raise VLMUnavailable(
                        "Vision output invalid after one schema correction"
                    ) from error
        raise VLMUnavailable("Vision output unavailable")
    except ValueError as error:
        if isinstance(error, VLMUnavailable):
            raise
        raise VLMUnavailable("Vision inference budget unavailable or exhausted") from error
    finally:
        if token is not None:
            inference_context.reset(token)


async def infer_async(*args, **kwargs):
    return await asyncio.to_thread(infer, *args, **kwargs)
