"""Independent CPU DINOv2/CLIP inference. No GPU, database or provider credentials."""

import asyncio
import base64
import hashlib
import io
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from PIL import Image
from pydantic import BaseModel, Field

state = {"ready": False, "error": None}
lock = asyncio.Lock()
embedding_lock = asyncio.Lock()


def implementation_signature():
    source = b"\0".join(
        name.encode() + b"\0" + Path(__file__).with_name(name).read_text(encoding="utf-8").encode()
        for name in ("server.py", "localization.py")
    )
    return hashlib.sha256(source).hexdigest()


def load_models():
    import torch
    from huggingface_hub import snapshot_download
    from transformers import AutoImageProcessor, AutoModel, CLIPModel, CLIPProcessor

    torch.set_num_threads(int(os.environ.get("VERIFIER_THREADS", "2")))
    dino_id, clip_id = "facebook/dinov2-small", "openai/clip-vit-base-patch32"
    state.update(
        torch=torch,
        dino_processor=AutoImageProcessor.from_pretrained(dino_id, use_fast=False),
        dino=AutoModel.from_pretrained(dino_id, use_safetensors=True).eval(),
        clip_processor=CLIPProcessor.from_pretrained(clip_id, use_fast=False),
        clip=CLIPModel.from_pretrained(clip_id, use_safetensors=True).eval(),
    )
    state["models"] = {
        "dinov2": dino_id,
        "clip": clip_id,
        "dino_revision": Path(snapshot_download(dino_id, local_files_only=True)).name,
        "clip_revision": Path(snapshot_download(clip_id, local_files_only=True)).name,
        "implementation_sha256": implementation_signature(),
    }
    state["ready"] = True


@asynccontextmanager
async def lifespan(_app):
    async def load():
        try:
            await asyncio.to_thread(load_models)
        except Exception as error:
            state["error"] = type(error).__name__
            logging.exception("Independent verifier model loading failed")

    task = asyncio.create_task(load())
    yield
    task.cancel()


app = FastAPI(title="FABLIS CPU verifier", lifespan=lifespan)


@app.get("/readyz")
async def ready():
    if not state["ready"]:
        raise HTTPException(503, detail={"status": "warming", "error": state["error"]})
    from localization import state as annotations

    enabled = os.environ.get("FABLIS_LOCALIZATION_ENABLED", "false").lower() == "true"
    return {
        "ready": True,
        "models": state["models"],
        "device": "cpu",
        "localization": {
            "enabled": enabled,
            "detector_ready": "detector" in annotations,
            "segmenter_ready": "segmenter" in annotations,
            "independent_detector_ready": "independent_detector" in annotations,
            "revisions": annotations.get("revisions", {}),
            "quality_validated": False,
        },
    }


class LocalizationInputs(BaseModel):
    image: str = Field(max_length=4_000_000)
    classes: list[str] = Field(min_length=1, max_length=20)
    label_type: Literal["bbox", "mask"]
    box_threshold: float = Field(default=0.35, ge=0.01, le=0.99)
    text_threshold: float = Field(default=0.25, ge=0.01, le=0.99)


@app.post("/localize")
async def localization(body: LocalizationInputs):
    if os.environ.get("FABLIS_LOCALIZATION_ENABLED", "false").lower() != "true":
        raise HTTPException(503, detail="Experimental localization is disabled")
    if any(not c.strip() or len(c) > 100 for c in body.classes):
        raise HTTPException(422, detail="Use bounded nonempty class names")
    from localization import localize

    async with lock:
        try:
            return await asyncio.to_thread(
                localize,
                decode(body.image),
                body.classes,
                body.label_type,
                body.box_threshold,
                body.text_threshold,
            )
        except (OSError, ValueError) as error:
            raise HTTPException(
                503, detail="Annotation model unavailable or invalid output"
            ) from error


@app.post("/localize/warmup/{label_type}", status_code=202)
async def warmup_localization(label_type: Literal["bbox", "mask"]):
    if os.environ.get("FABLIS_LOCALIZATION_ENABLED", "false").lower() != "true":
        raise HTTPException(503, detail="Experimental localization is disabled")
    from localization import warmup

    async def load():
        async with lock:
            try:
                await asyncio.to_thread(warmup, label_type)
            except Exception:
                logging.exception("Annotation model loading failed")

    task = asyncio.create_task(load())
    state.setdefault("loading_tasks", set()).add(task)
    task.add_done_callback(state["loading_tasks"].discard)
    return {"status": "loading", "label_type": label_type, "quality_validated": False}


class Evaluation(BaseModel):
    image: str = Field(max_length=4_000_000)
    references: list[str] = Field(default_factory=list, max_length=16)
    positive: list[str] = Field(default_factory=list, max_length=20)
    negative: list[str] = Field(default_factory=list, max_length=20)


class TextInputs(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=40)


class EmbeddingInputs(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=40)


def embed_texts(texts):
    import torch
    from transformers import AutoModel, AutoTokenizer

    if "text_encoder" not in state:
        model = "BAAI/bge-small-en-v1.5"
        state["text_tokenizer"] = AutoTokenizer.from_pretrained(model)
        state["text_encoder"] = AutoModel.from_pretrained(model, use_safetensors=True).eval()
        state["text_encoder_id"] = model
    tokenizer, encoder = state["text_tokenizer"], state["text_encoder"]
    tokens = tokenizer(texts, padding=True, truncation=True, max_length=512, return_tensors="pt")
    with torch.inference_mode():
        vectors = encoder(**tokens).last_hidden_state[:, 0]
        vectors = torch.nn.functional.normalize(vectors, p=2, dim=1)
    return {
        "vectors": vectors.tolist(),
        "dimension": vectors.shape[1],
        "model": state["text_encoder_id"],
        "revision": getattr(encoder.config, "_commit_hash", None),
        "device": "cpu",
        "license": "MIT",
        "calibrated_for_routing": False,
    }


@app.post("/embed")
async def embeddings(body: EmbeddingInputs):
    if any(not text.strip() or len(text) > 12000 for text in body.texts):
        raise HTTPException(422, detail="Embedding texts must contain 1-12000 characters")
    async with embedding_lock:
        try:
            return await asyncio.to_thread(embed_texts, body.texts)
        except (ValueError, OSError) as error:
            raise HTTPException(503, detail="Local text encoder unavailable") from error


@app.post("/token-count")
async def token_count(body: TextInputs):
    if not state["ready"]:
        raise HTTPException(503, detail="Tokenizer is not ready")
    tokenizer = state["clip_processor"].tokenizer
    counts = [len(tokenizer(text, truncation=False).input_ids) for text in body.texts]
    return {"counts": counts, "limit": tokenizer.model_max_length}


def decode(value):
    if len(value) > 4_000_000:
        raise ValueError("Image payload exceeds verifier limit")
    raw = base64.b64decode(value, validate=True)
    with Image.open(io.BytesIO(raw)) as image:
        if max(image.size) > 2048:
            raise ValueError("Verifier inputs must be downscaled to 2048 pixels")
        return image.convert("RGB")


def evaluate(body):
    import numpy as np

    torch = state["torch"]
    images = [decode(body.image), *[decode(value) for value in body.references]]
    similarities, baseline = [], []
    with torch.inference_mode():
        inputs = state["dino_processor"](images=images, return_tensors="pt")
        embeddings = state["dino"](**inputs).last_hidden_state[:, 0, :]
        embeddings = torch.nn.functional.normalize(embeddings, dim=-1)
        if body.references:
            similarities = (embeddings[0:1] @ embeddings[1:].T)[0].tolist()
            refs = embeddings[1:]
            if len(refs) > 1:
                pairwise = refs @ refs.T
                pairwise.fill_diagonal_(-1)
                baseline = pairwise.max(dim=1).values.tolist()
        captions = body.positive + body.negative
        clip_scores = []
        if captions:
            tokenizer = state["clip_processor"].tokenizer
            if any(
                len(tokenizer(c, truncation=False).input_ids) > tokenizer.model_max_length
                for c in captions
            ):
                raise ValueError("Verification caption exceeds the CLIP token budget")
            inputs = state["clip_processor"](
                text=captions,
                images=images[0],
                return_tensors="pt",
                padding=True,
                truncation=True,
                max_length=77,
            )
            output = state["clip"](**inputs)
            # Raw normalized similarity, not a calibrated class probability.
            image_features = torch.nn.functional.normalize(output.image_embeds, dim=-1)
            text_features = torch.nn.functional.normalize(output.text_embeds, dim=-1)
            clip_scores = (image_features @ text_features.T)[0].tolist()
    nearest = float(max(similarities)) if similarities else None
    # Small reference sets cannot establish a reliable domain distribution.
    threshold = max(0.0, float(np.quantile(baseline, 0.1)) - 0.1) if len(baseline) >= 5 else None
    return {
        "models": state["models"],
        "image_embedding": embeddings[0].tolist(),
        "reference_count": len(body.references),
        "dinov2": {
            "nearest_cosine": nearest,
            "similarities": similarities,
            "threshold": threshold,
            "calibrated": False,
            "applicable": bool(body.references),
            "reason": None
            if body.references
            else "No references supplied; comparison not applicable",
            "outcome": "skip"
            if not body.references
            else "warn"
            if threshold is None
            else "fail"
            if nearest < threshold
            else "pass",
        },
        "clip": {
            "positive": clip_scores[: len(body.positive)],
            "negative": clip_scores[len(body.positive) :],
            "calibrated": False,
        },
    }


@app.post("/evaluate")
async def evaluation(body: Evaluation):
    if not state["ready"]:
        raise HTTPException(503, detail="Verifier models are not ready")
    async with lock:
        try:
            return await asyncio.to_thread(evaluate, body)
        except (ValueError, OSError) as error:
            raise HTTPException(422, detail="Invalid image payload") from error
