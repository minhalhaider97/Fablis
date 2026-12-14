"""Workers AI fallback for reviewed classification datasets."""

import asyncio
import base64
import hashlib
import io
import json
import re

import httpx
from botocore.exceptions import ClientError
from PIL import Image

PROVIDER = "cloudflare_workers_ai"
MODEL_CAPABILITIES = {
    "@cf/black-forest-labs/flux-1-schnell": {
        "operations": ["text_to_image"],
        "reference_inputs": [],
    },
    "@cf/black-forest-labs/flux-2-klein-4b": {
        "operations": ["text_to_image", "image_to_image"],
        "reference_inputs": ["single_whole_source_image"],
    },
}


class CloudflareRequestError(ValueError):
    def __init__(self, message, details):
        super().__init__(message)
        self.details = details


class CloudflareInputError(CloudflareRequestError):
    def __init__(self, message):
        super().__init__(
            message,
            {
                "provider": PROVIDER,
                "permanent": True,
                "inference_started": False,
            },
        )


def provider_error(response, model, request, settings):
    """Keep bounded provider validation evidence, never auth headers or input pixels."""
    errors = []
    try:
        payload = response.json()
        for row in payload.get("errors", [])[:4]:
            if isinstance(row, dict):
                message = str(row.get("message", ""))
                for secret in (settings.cloudflare_api_token, settings.cloudflare_account_id):
                    if secret:
                        message = message.replace(secret, "[redacted]")
                message = re.sub(r"https?://\S+|Bearer\s+\S+", "[redacted]", message)
                message = re.sub(r"[A-Za-z0-9+/=]{80,}", "[redacted]", message)
                errors.append({"code": str(row.get("code", ""))[:30], "message": message[:240]})
    except (ValueError, TypeError, AttributeError):
        pass
    return {
        "provider": PROVIDER,
        "http_status": response.status_code,
        "model": model,
        "errors": errors,
        "permanent": response.status_code in {400, 401, 403, 404, 413, 422},
        "candidate_index": request.get("candidate_index"),
        "seed": request.get("seed"),
        "width": request.get("width"),
        "height": request.get("height"),
        "endpoint": "/accounts/[redacted]/ai/run/" + model,
        "candidate_request": {
            key: request.get(key)
            for key in (
                "prompt",
                "negative_prompt",
                "operation",
                "seed",
                "width",
                "height",
                "candidate_index",
                "source_sha256",
                "original_source_sha256",
            )
        },
    }


def configured(settings):
    return (
        getattr(settings, "cloudflare_workers_ai_free_enabled", False)
        and re.fullmatch(r"[0-9a-fA-F]{32}", settings.cloudflare_account_id) is not None
        and bool(settings.cloudflare_api_token.strip())
    )


def prepare_source(raw):
    with Image.open(io.BytesIO(raw)) as image:
        image = image.convert("RGB")
        image.thumbnail((511, 511), Image.Resampling.LANCZOS)
        output = io.BytesIO()
        image.save(output, format="PNG")
    return output.getvalue()


async def generate(settings, request, source=None):
    if not configured(settings):
        raise CloudflareInputError(
            "Configure the Cloudflare Workers Free credentials before running."
        )
    if type(request.get("seed")) is not int or not 0 <= request["seed"] < 2**32:
        raise CloudflareInputError("Cloudflare seed must be a uint32 integer")
    if request.get("operation", "text_to_image") not in {"text_to_image", "image_to_image"}:
        raise CloudflareInputError(
            "Cloudflare fallback does not implement masked or structural conditioning"
        )
    size = request["width"], request["height"]
    if any(type(side) is not int or not 256 <= side <= 1920 for side in size):
        raise CloudflareInputError(
            "Cloudflare preview dimensions must be between 256 and 1920 pixels."
        )
    prompt = request["prompt"]
    if request.get("single_image", True) and re.search(
        r"\b(?:a collection of|a grid of|a montage of)\b", prompt, re.I
    ):
        raise CloudflareInputError(
            "Candidate prompt describes a collection. "
            "Revise the plan to describe one photograph per candidate."
        )
    if source is not None:
        prompt = "Edit the supplied image as follows. " + prompt
    if request["negative_prompt"]:
        prompt += "\nExclude these visual elements: " + request["negative_prompt"]
    if request.get("single_image"):
        prompt = "One photograph in a single frame, no collage or contact sheet. " + prompt
    schnell = source is None and size == (1024, 1024) and settings.cloudflare_model_id_schnell
    model = schnell or settings.cloudflare_model_id_klein
    if request.get("hosted_model"):
        model = request["hosted_model"]
        if model not in {settings.cloudflare_model_id_schnell, settings.cloudflare_model_id_klein}:
            raise CloudflareInputError(
                "Approved Cloudflare model is no longer configured; revise the plan"
            )
        schnell = model == "@cf/black-forest-labs/flux-1-schnell"
        if schnell and (source is not None or size != (1024, 1024)):
            raise CloudflareInputError(
                "Approved Schnell model supports this fallback only for 1024-square "
                "text generation; revise the plan"
            )
    url = f"https://api.cloudflare.com/client/v4/accounts/{settings.cloudflare_account_id}/ai/run/{model}"
    fields = {"prompt": prompt, "seed": request["seed"]}
    if not prompt.strip() or (schnell and len(prompt) > 2048):
        raise CloudflareInputError(
            "Cloudflare prompt is empty or exceeds the selected model's input limit"
        )
    if source is not None:
        with Image.open(io.BytesIO(source)) as image:
            if max(image.size) >= 512:
                raise CloudflareInputError(
                    "Cloudflare Klein reference must be smaller than 512 pixels per side"
                )
    if schnell:
        body = {"json": {"prompt": prompt, "steps": 4}}
    else:
        fields.update(width=size[0], height=size[1])
        body = {"files": {key: (None, str(value)) for key, value in fields.items()}}
        if source is not None:
            body["files"]["input_image_0"] = ("source.png", source, "image/png")
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                url,
                headers={"Authorization": f"Bearer {settings.cloudflare_api_token}"},
                **body,
            )
    except httpx.RequestError as error:
        raise ValueError(
            "Cloudflare generation request failed. Review usage before retrying."
        ) from error
    if response.status_code in {402, 429}:
        raise CloudflareRequestError(
            "Cloudflare quota or rate limit reached. Check Workers AI usage.",
            provider_error(response, model, request, settings),
        )
    if response.status_code in {401, 403}:
        raise CloudflareRequestError(
            "Cloudflare denied access. Check the Workers AI token and Free plan.",
            provider_error(response, model, request, settings),
        )
    if not response.is_success:
        details = provider_error(response, model, request, settings)
        reason = "; ".join(row["message"] for row in details["errors"] if row["message"])
        raise CloudflareRequestError(
            f"Cloudflare generation failed (HTTP {response.status_code}). "
            + (reason or "Provider returned no usable validation details; check request schema."),
            details,
        )

    try:
        payload = response.json()
        if not payload.get("success"):
            raise ValueError("Workers AI reported an unsuccessful request")
        raw = base64.b64decode(payload["result"]["image"], validate=True)
        with Image.open(io.BytesIO(raw)) as image:
            if image.size != size:
                raise ValueError("Unexpected output dimensions")
            buffer = io.BytesIO()
            image.convert("RGB").save(buffer, format="PNG")
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as error:
        raise ValueError(
            "Cloudflare returned an invalid image or unexpected dimensions."
        ) from error
    return buffer.getvalue(), size, prompt, model


async def generate_once(settings, request, source, output_key, *, legacy_pipeline_signatures=()):
    """Durable receipt survives the caller's DB rollback; never repeat an ambiguous request."""
    from app.platform.persistence import storage

    receipt_key = output_key + ".receipt.json"
    # A verification-code deployment is provenance, not a changed generation request.
    identity = {key: value for key, value in request.items() if key != "pipeline_signature"}
    fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    try:
        receipt = json.loads(await asyncio.to_thread(storage.get, receipt_key))
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") not in {"NoSuchKey", "404", "NotFound"}:
            raise
        receipt = None
    if receipt:
        if receipt.get("fingerprint_version") == 2:
            matches = receipt["fingerprint"] == fingerprint
        else:
            historical = [request, *[
                {**request, "pipeline_signature": signature}
                for signature in legacy_pipeline_signatures if signature
            ]]
            matches = any(receipt["fingerprint"] == hashlib.sha256(
                json.dumps(candidate, sort_keys=True).encode()
            ).hexdigest() for candidate in historical)
        if not matches:
            raise ValueError("Persisted Cloudflare candidate request changed; revise the plan")
        if receipt["status"] == "completed":
            raw = await asyncio.to_thread(storage.get, output_key)
            if hashlib.sha256(raw).hexdigest() != receipt["sha256"]:
                raise ValueError("Stored Cloudflare output checksum mismatch")
            if receipt.get("fingerprint_version") != 2:
                receipt.update(fingerprint=fingerprint, fingerprint_version=2)
                await asyncio.to_thread(storage.put, receipt_key, json.dumps(receipt).encode())
            return raw, tuple(receipt["size"]), receipt["prompt"], receipt["model"]
        if receipt["status"] != "failed" or receipt.get("details", {}).get("permanent"):
            raise CloudflareRequestError(
                "Previous Cloudflare attempt requires usage/artifact reconciliation "
                "before retrying.",
                {"provider": PROVIDER, "requires_usage_review": True, **receipt.get("details", {})},
            )
    receipt = {"status": "pending", "fingerprint": fingerprint, "fingerprint_version": 2}

    async def save():
        await asyncio.to_thread(storage.put, receipt_key, json.dumps(receipt).encode())

    await save()
    try:
        raw, size, prompt, model = await generate(settings, request, source)
    except CloudflareRequestError as error:
        receipt.update(status="failed", details=error.details)
        await save()
        raise
    # Timeout/invalid successful response keeps 'pending': billing may have occurred.
    await asyncio.to_thread(storage.put, output_key, raw)
    receipt.update(
        status="completed",
        sha256=hashlib.sha256(raw).hexdigest(),
        size=size,
        prompt=prompt,
        model=model,
    )
    await save()
    return raw, size, prompt, model
