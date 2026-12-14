"""Run this file in a Kaggle notebook process; GPU dependencies stay off the API host."""

import base64
import contextlib
import hashlib
import hmac
import io
import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import httpx

MODEL = "stabilityai/stable-diffusion-xl-base-1.0"


def failure_status(error):
    """Return actionable, bounded failure categories without transmitting exception text."""
    if type(error).__name__ == "OutOfMemoryError" or "out of memory" in str(error).lower():
        return {"status": "permanent_error", "error_code": "worker_out_of_memory"}
    if isinstance(error, httpx.HTTPStatusError):
        transient = error.response.status_code in {408, 429} or error.response.status_code >= 500
    else:
        transient = isinstance(error, (httpx.TransportError, RuntimeError))
    return {
        "status": "transient_error" if transient else "permanent_error",
        "error_code": "transport_error"
        if isinstance(error, httpx.HTTPError)
        else "runtime_error"
        if transient
        else "invalid_input",
    }


def implementation_signature():
    path = globals().get("__file__")
    if path:
        try:
            source = Path(path).read_text(encoding="utf-8")
            source = source.rsplit('\nif __name__ == "__main__":', 1)[0]
            return hashlib.sha256(source.encode()).hexdigest()
        except OSError:
            pass
    # Jupyter source cells have no __file__; the preparation script binds their exact bytes.
    value = os.environ.get("FABLIS_GPU_WORKER_IMPLEMENTATION_SHA256", "")
    return value if len(value) == 64 and all(c in "0123456789abcdef" for c in value) else None


class PullWorker:
    def __init__(self, api_url, token, generate):
        parsed = urlparse(api_url)
        if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1"}:
            raise ValueError("Remote workers require an HTTPS API URL")
        self.api_url = api_url.rstrip("/")
        self.prefix = parsed.path.rstrip("/")
        self.token, self.generate = token, generate
        self.implementation_sha256 = implementation_signature()
        self.client = httpx.Client(timeout=60, follow_redirects=False)

    def post(self, path, body=None):
        data = json.dumps(body or {}, separators=(",", ":")).encode()
        timestamp, nonce = str(int(time.time())), str(uuid4())
        message = "\n".join(
            (timestamp, nonce, "POST", self.prefix + path, hashlib.sha256(data).hexdigest())
        )
        signature = hmac.new(self.token.encode(), message.encode(), hashlib.sha256).hexdigest()
        response = self.client.post(
            self.api_url + path,
            content=data,
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "application/json",
                "X-Worker-Timestamp": timestamp,
                "X-Worker-Nonce": nonce,
                "X-Worker-Signature": signature,
            },
        )
        response.raise_for_status()
        return response.json()

    def once(self):
        operations = getattr(self.generate, "operations", ["text_to_image"])
        task = self.post(
            "/internal/gpu/claim",
            {
                "protocol_version": 2,
                "operations": operations,
                "loaded_operations": getattr(self.generate, "loaded_operations", []),
                "model_revision": getattr(self.generate, "model_revision", None),
                "auxiliary_revisions": getattr(self.generate, "auxiliary_revisions", {}),
                "worker_implementation_sha256": self.implementation_sha256,
            },
        )["task"]
        if task is None:
            return False
        path = "/internal/gpu/tasks/" + task["id"]
        lease = {"lease_id": task["lease_id"]}
        stop, lost = threading.Event(), threading.Event()

        def renew():
            while not stop.wait(max(5, task["lease_seconds"] // 3)):
                try:
                    self.post(path + "/heartbeat", lease)
                except Exception:
                    lost.set()
                    return

        heartbeat = threading.Thread(target=renew, daemon=True)
        heartbeat.start()
        try:
            request = dict(task["request"])
            for name in ("image", "mask"):
                value = request.pop(name + "_base64", None)
                if value:
                    request[name + "_bytes"] = base64.b64decode(value, validate=True)
            raw = self.generate(task["model"], request)
            if lost.is_set():
                return True  # Expired work must never overwrite the new owner's output.
            self.client.put(
                task["upload_url"], content=raw, headers={"Content-Type": "image/png"}, timeout=120
            ).raise_for_status()
            for attempt in range(3):
                try:
                    self.post(
                        path + "/complete",
                        {
                            **lease,
                            "model_revision": getattr(self.generate, "model_revision", None),
                            "auxiliary_revisions": getattr(
                                self.generate, "auxiliary_revisions", {}
                            ),
                            "worker_version": "sdxl-worker-v4",
                            "generation_parameters": getattr(
                                self.generate, "last_parameters", None
                            ),
                            "worker_implementation_sha256": self.implementation_sha256,
                        },
                    )
                    break
                except httpx.TransportError:
                    if attempt == 2:
                        raise
                    time.sleep(1)
        except Exception as error:
            if not lost.is_set():
                # Lease expiry recovers an unreachable notebook.
                with contextlib.suppress(httpx.HTTPError):
                    self.post(
                        path + "/complete",
                        {**lease, **failure_status(error)},
                    )
            print("GPU task failed:", type(error).__name__, flush=True)
        finally:
            stop.set()
            heartbeat.join(timeout=65)
        return True

    def close(self):
        self.client.close()


def sdxl_generator(model=MODEL, *, comparison_mode=False):
    import torch
    from diffusers import (
        AutoPipelineForImage2Image,
        AutoPipelineForInpainting,
        AutoPipelineForText2Image,
    )
    from huggingface_hub import model_info
    from PIL import Image

    if model not in {MODEL, "SG161222/RealVisXL_V5.0"}:
        raise ValueError("This worker implements only the allowlisted SDXL base model")
    if not torch.cuda.is_available():
        raise RuntimeError("Enable a GPU accelerator before starting the notebook worker")
    revision = model_info(model).sha
    pipeline = AutoPipelineForText2Image.from_pretrained(
        model,
        revision=revision,
        torch_dtype=torch.float16,
        variant="fp16",
        use_safetensors=True,
    )
    pipeline.enable_model_cpu_offload()
    pipeline.vae.enable_slicing()
    if comparison_mode:
        from diffusers import DPMSolverMultistepScheduler

        pipeline.scheduler = DPMSolverMultistepScheduler.from_config(
            pipeline.scheduler.config, algorithm_type="dpmsolver++", use_karras_sigmas=True
        )
    pipelines = {"text_to_image": pipeline}
    operations = ["text_to_image", "image_to_image", "inpaint"]
    if model != MODEL and any(
        os.environ.get(k, "false").lower() == "true"
        for k in ("FABLIS_ENABLE_IP_ADAPTER", "FABLIS_ENABLE_CONTROLNET")
    ):
        raise ValueError("Advanced adapter compatibility is not released for this checkpoint")
    if os.environ.get("FABLIS_ENABLE_IP_ADAPTER", "false").lower() == "true":
        operations.append("ip_adapter")
    if os.environ.get("FABLIS_ENABLE_CONTROLNET", "false").lower() == "true":
        operations.append("controlnet_canny")
    auxiliary = {}
    for operation, repository in (
        ("ip_adapter", "h94/IP-Adapter"),
        ("controlnet_canny", "diffusers/controlnet-canny-sdxl-1.0"),
    ):
        if operation in operations:
            auxiliary[repository] = model_info(repository).sha

    def generate(requested_model, request):
        if requested_model != model:
            raise ValueError("Worker model does not match the task")
        operation = request.get("operation", "text_to_image")
        if operation not in operations:
            raise ValueError("Unknown generation operation")
        if operation not in pipelines:
            if operation == "ip_adapter":
                from transformers import CLIPVisionModelWithProjection

                encoder = CLIPVisionModelWithProjection.from_pretrained(
                    "h94/IP-Adapter",
                    subfolder="models/image_encoder",
                    torch_dtype=torch.float16,
                    revision=auxiliary["h94/IP-Adapter"],
                )
                selected = AutoPipelineForText2Image.from_pretrained(
                    model,
                    revision=revision,
                    torch_dtype=torch.float16,
                    variant="fp16",
                    use_safetensors=True,
                    image_encoder=encoder,
                )
                selected.load_ip_adapter(
                    "h94/IP-Adapter",
                    subfolder="sdxl_models",
                    weight_name="ip-adapter-plus_sdxl_vit-h.safetensors",
                    revision=auxiliary["h94/IP-Adapter"],
                )
                pipelines[operation] = selected
            elif operation == "controlnet_canny":
                from diffusers import ControlNetModel, StableDiffusionXLControlNetPipeline

                control = ControlNetModel.from_pretrained(
                    "diffusers/controlnet-canny-sdxl-1.0",
                    revision=auxiliary["diffusers/controlnet-canny-sdxl-1.0"],
                    torch_dtype=torch.float16,
                    variant="fp16",
                    use_safetensors=True,
                )
                pipelines[operation] = StableDiffusionXLControlNetPipeline.from_pretrained(
                    model,
                    revision=revision,
                    controlnet=control,
                    torch_dtype=torch.float16,
                    variant="fp16",
                    use_safetensors=True,
                )
            else:
                factory = (
                    AutoPipelineForImage2Image
                    if operation == "image_to_image"
                    else AutoPipelineForInpainting
                )
                pipelines[operation] = factory.from_pipe(pipeline)
            pipelines[operation].enable_model_cpu_offload()
        selected = pipelines[operation]
        for tokenizer in (selected.tokenizer, selected.tokenizer_2):
            for caption in (request["prompt"], request["negative_prompt"]):
                if len(tokenizer(caption, truncation=False).input_ids) > tokenizer.model_max_length:
                    raise ValueError("Compiled prompt exceeds SDXL's text-encoder token limit")
        kwargs = {}
        if operation != "text_to_image":
            if not request.get("image_bytes"):
                raise ValueError("Image conditioning requires actual input pixels")
            source = Image.open(io.BytesIO(request["image_bytes"])).convert("RGB")
            if operation == "ip_adapter":
                selected.set_ip_adapter_scale(request.get("ip_adapter_scale", 0.6))
                kwargs["ip_adapter_image"] = source
            elif operation == "controlnet_canny":
                import cv2
                import numpy as np

                edges = cv2.Canny(
                    np.asarray(source),
                    request.get("canny_low", 100),
                    request.get("canny_high", 200),
                )
                kwargs["image"] = Image.fromarray(edges).convert("RGB")
                kwargs["controlnet_conditioning_scale"] = request.get(
                    "controlnet_conditioning_scale", 0.5
                )
            else:
                kwargs.update(image=source, strength=request["strength"])
        if operation == "inpaint":
            if not request.get("mask_bytes"):
                raise ValueError("Inpainting requires an explicit mask")
            kwargs["mask_image"] = Image.open(io.BytesIO(request["mask_bytes"])).convert("L")
        image = selected(
            prompt=request["prompt"],
            negative_prompt=request["negative_prompt"],
            width=request["width"],
            height=request["height"],
            num_inference_steps=request["num_inference_steps"],
            guidance_scale=request["guidance_scale"],
            generator=torch.Generator(device="cpu").manual_seed(request["seed"]),
            **kwargs,
        ).images[0]
        generate.last_parameters = {
            "checkpoint": model,
            "scheduler": type(selected.scheduler).__name__,
            "seed": request["seed"],
            "steps": request["num_inference_steps"],
            "guidance": request["guidance_scale"],
            "width": request["width"],
            "height": request["height"],
            "strength": request.get("strength"),
        }
        generate.loaded_operations = list(pipelines)
        if operation == "inpaint":
            # Preserve outside-mask pixels exactly, independent of VAE reconstruction drift.
            image = Image.composite(image, kwargs["image"], kwargs["mask_image"])
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()

    generate.operations = operations
    generate.loaded_operations = ["text_to_image"]
    generate.model_revision = revision
    generate.auxiliary_revisions = auxiliary
    return generate


def main():
    api_url = os.environ["FABLIS_GPU_API_URL"]
    token = os.environ.get("FABLIS_GPU_WORKER_TOKEN")
    if not token:
        # A private notebook may contain a single-use 30-minute enrollment code.
        # The real session token is returned once and kept only in notebook memory.
        response = httpx.post(
            api_url.rstrip("/") + "/internal/gpu/enroll",
            json={"code": os.environ.pop("FABLIS_GPU_ENROLLMENT_CODE")},
            timeout=60,
        )
        response.raise_for_status()
        token = response.json()["token"]
        # Keep the exchanged token in notebook process memory across load failures.
        os.environ["FABLIS_GPU_WORKER_TOKEN"] = token
    worker = PullWorker(api_url, token, sdxl_generator(os.environ.get("FABLIS_GPU_MODEL", MODEL)))
    print("SDXL loaded; polling FABLIS for development tasks", flush=True)
    try:
        while True:
            try:
                if not worker.once():
                    time.sleep(3)
            except httpx.HTTPStatusError as error:
                if error.response.status_code in {401, 403, 404}:
                    print("Worker credentials expired, revoked, or endpoint disabled", flush=True)
                    break
                print("Worker request rejected; retrying", flush=True)
                time.sleep(5)
            except httpx.TransportError:
                print("API unavailable; retrying", flush=True)
                time.sleep(5)
    finally:
        worker.close()


if __name__ == "__main__":
    main()
