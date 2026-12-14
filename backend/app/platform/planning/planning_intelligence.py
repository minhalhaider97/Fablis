"""Visual contracts, model profiles and deterministic generation compilation."""

import hashlib
import math
import re
from collections import Counter
from functools import lru_cache
from statistics import median
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

SDXL = "stabilityai/stable-diffusion-xl-base-1.0"
SDXL_PARAMETERS = {
    "prompt",
    "negative_prompt",
    "model",
    "width",
    "height",
    "num_inference_steps",
    "guidance_scale",
    "strength",
    "region",
    "mask_asset_id",
    "source_asset_id",
    "ip_adapter_scale",
    "controlnet_conditioning_scale",
    "canny_low",
    "canny_high",
    "seed",
}
OPERATIONS = {
    "diffusers_t2i": "text_to_image",
    "diffusers_img2img": "image_to_image",
    "diffusers_inpaint": "inpaint",
    "procedural_cv": "procedural",
    "procedural_composite": "composite",
    "diffusers_ip_adapter": "ip_adapter",
    "diffusers_controlnet": "controlnet_canny",
}
MODEL_PROFILES = {
    SDXL: {
        "family": "sdxl",
        "operations": [
            "text_to_image",
            "image_to_image",
            "inpaint",
            "ip_adapter",
            "controlnet_canny",
        ],
        "max_prompt_words": 55,
        "max_side": 1024,
        "steps": [10, 60],
        "guidance": [1, 15],
        "limitations": [
            "Text alone cannot guarantee small or localized attributes",
            "Image-to-image may change identity; it does not guarantee exact preservation",
            "Inpainting requires an explicit mask or confirmed region",
            "No native multi-view consistency guarantee",
        ],
        "default_seconds": 60,
        "default_accept_rate": None,
        "parameter_keys": sorted(SDXL_PARAMETERS),
    },
}


class MissingGenerationInput(ValueError):
    pass


REALVIS = "SG161222/RealVisXL_V5.0"
MODEL_PROFILES[REALVIS] = {
    **MODEL_PROFILES[SDXL],
    "operations": ["text_to_image", "image_to_image", "inpaint"],
    "limitations": [
        *MODEL_PROFILES[SDXL]["limitations"],
        "Experimental checkpoint; human quality release required",
        "Auxiliary adapter compatibility has not been released",
    ],
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Region(Strict):
    description: str
    box: list[float] = Field(min_length=4, max_length=4)
    confidence: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def bounds(self):
        x, y, w, h = self.box
        if not all(math.isfinite(v) for v in self.box):
            raise ValueError("Region coordinates must be finite")
        if min(x, y) < 0 or min(w, h) <= 0 or x + w > 1 or y + h > 1:
            raise ValueError("Region must be a normalized xywh box within the image")
        return self


class ReferenceObservation(Strict):
    asset_id: UUID
    description: str = Field(min_length=5, max_length=1200)
    visible_attributes: list[str] = Field(max_length=20)
    camera: str
    lighting: str
    background: str
    regions: list[Region] = Field(default_factory=list, max_length=10)
    uncertainty: list[str] = Field(default_factory=list, max_length=10)


class VisualRequirement(Strict):
    contrast_captions: list[str] = Field(default_factory=list, max_length=20)
    id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,60}$")
    description: str = Field(min_length=3, max_length=400)
    positive_prompt: str = Field(min_length=3, max_length=250)
    negative_prompt: str = Field(min_length=3, max_length=250)
    scope: Literal["global", "localized"] = "global"
    hard: bool = True
    reference_ids: list[UUID] = Field(default_factory=list)
    class_names: list[str] = Field(default_factory=list, max_length=100)


class Strategy(Strict):
    rationale: str = Field(min_length=10, max_length=2000)
    reference_mode: Literal["none", "descriptive", "image_conditioned", "preserve_identity"]
    preserve: list[str] = Field(default_factory=list, max_length=15)
    limitations: list[str] = Field(default_factory=list, max_length=15)


class RefinementPolicy(Strict):
    enabled: bool = True
    max_rounds: int = Field(default=1, ge=0, le=2)
    max_extra_candidates: int = Field(default=2, ge=0, le=10)
    min_semantic_confidence: float = Field(default=0.75, ge=0.6, le=0.99)


def candidate_cap(target, policy):
    policy = RefinementPolicy.model_validate(policy or {})
    if not policy.enabled:
        return target
    return min(target * 3, target * (1 + policy.max_rounds), target + policy.max_extra_candidates)


def hosted_prompt_profile(params):
    """Conservative application budget for existing hosted models, not SDXL tokens."""
    from app.platform.generation.cloudflare_images import MODEL_CAPABILITIES, PROVIDER

    model = params.get("hosted_preview_model")
    if params.get("hosted_preview_provider") == PROVIDER and model in MODEL_CAPABILITIES:
        return {**MODEL_CAPABILITIES[model], "max_prompt_words": 256, "max_prompt_chars": 1400}
    return None


def clean_annotation_scene(description, label_type):
    """Keep output annotation instructions outside the rendered scene."""
    if label_type not in {"bbox", "mask"} or not description:
        return description
    cleaned = re.sub(
        r",?\s+with\s+(?:object detection\s+)?"
        r"(?:bounding[- ]box(?:es)?|binary masks?|instance segmentation)"
        r"(?:\s+(?:for|around|of)\b"
        r"(?:(?!\b(?:on|under|against|in|at|near|beside|inside|outside)\b)[^,.!?])*)?",
        " ", description, flags=re.I,
    ).strip()
    return re.sub(r"\s+([.!?])", r"\1", cleaned)


def generation_feedback(text):
    """Retain review evidence separately from an explicit replacement instruction."""
    return re.sub(
        r"^(?:Agent inspection|Review observation|Observed defect):.*?[.!?]\s*"
        r"(?=(?:Generate|Create|Render|Produce|Keep|Remove|Avoid|Use)\b)",
        "", str(text), count=1, flags=re.I | re.S,
    )


def compile_generation(stage, requirements, observations, feedback=None):
    """Prioritize observable requirements; validate parameters instead of overwriting them."""
    params = dict(stage.params if hasattr(stage, "params") else stage["params"])
    adapter = stage.adapter_id if hasattr(stage, "adapter_id") else stage["adapter_id"]
    if adapter in {"procedural_cv", "procedural_composite"}:
        return params
    metadata = {
        "reference_transfer",
        "approximate_reference_transfer",
        "semantic_reference_approved",
        "compilation_blocker",
        "operation",
        "target_class",
        "candidate_index",
        "classes",
        "class_allocation",
        "compiler_version",
        "source_prompt",
        "source_negative_prompt",
        "single_image",
        "variation_axes",
        "views",
        "view_name",
        "item_index",
        "variation_assignment",
        "prompt_budget_mode",
        "requirement_ids",
        "generation_requirement_ids",
        "visual_requirements",
        "reference_analysis",
        "refinement",
        "region_confirmed",
        "region_confirmed_by",
        "approved_model_revision",
        "hosted_preview_provider",
        "hosted_preview_model",
        "approved_worker_implementation_sha256",
        "approved_auxiliary_revisions",
        "human_feedback",
        "replacement_context",
        "seed_namespace",
        "reference_purpose",
        "reference_region",
        "change_extent",
        "negative_class_targets",
        "variation_evidence",
    }
    unknown = set(params) - SDXL_PARAMETERS - metadata
    if unknown:
        raise ValueError("Unsupported SDXL parameters: " + ", ".join(sorted(unknown)))
    from app.core.settings import get_settings

    model = params.get("model", get_settings().gpu_model)
    if model not in MODEL_PROFILES:
        raise ValueError("No generation compiler/profile is registered for this model")
    operation = OPERATIONS.get(adapter)
    if params.get("reference_region"):
        Region(
            description="User-selected reference region",
            box=params["reference_region"],
            confidence=1,
        )
        if operation == "inpaint":
            raise ValueError(
                "Reference crops cannot change edit/mask coordinates; "
                "use an explicitly cropped source and matching mask"
            )
    if operation not in MODEL_PROFILES[model]["operations"]:
        raise ValueError("Model does not support the requested operation")
    hosted_profile = hosted_prompt_profile(params)
    if hosted_profile and operation not in hosted_profile["operations"]:
        raise ValueError("Selected Cloudflare model does not support the requested operation")
    typed = [VisualRequirement.model_validate(r) for r in requirements]
    selected = (
        stage.requirement_ids
        if hasattr(stage, "requirement_ids")
        else stage.get("requirement_ids", [])
    )
    selected = selected or params.get("generation_requirement_ids", [])
    if selected:
        typed = [r for r in typed if r.id in selected]
    if params.get("target_class"):
        typed = [r for r in typed if not r.class_names or params["target_class"] in r.class_names]
    required = [
        (r.description if r.id.startswith("axis-") and ": " in r.description else r.positive_prompt)
        .strip()
        .rstrip(".")
        for r in typed
        if r.hard
    ]
    # Keep every verification criterion, but avoid repeating literal subphrases in
    # the limited diffusion prompt when a longer hard clause already contains it.
    required = [
        text
        for text in required
        if not any(
            len(other) > len(text)
            and re.search(r"(?<!\w)" + re.escape(text) + r"(?!\w)", other, re.I)
            for other in required
        )
    ]
    controls = {v.strip().casefold() for v in str(params.get("negative_prompt", "")).split(",")}
    required = [
        text
        for text in required
        if not (text.casefold().startswith("without ") and text[8:].strip().casefold() in controls)
    ]
    if params.get("human_feedback"):
        required.append(generation_feedback(params["human_feedback"]))
    if not required:
        raise ValueError("Generation requires at least one explicit visual requirement")
    # Each hard requirement is preserved; never silently truncate one off the end.
    visual = str(params.get("source_prompt", params.get("prompt", ""))).strip()
    clauses = list(dict.fromkeys(required))
    compact = params.get("prompt_budget_mode") == "requirements_only"
    if not compact and visual and visual.casefold() not in {v.casefold() for v in clauses}:
        clauses.append(visual)
    reference_traits = [
        attribute for item in observations for attribute in item.get("visible_attributes", [])
    ]
    # Attribute-only semantic transfer already compiles its selected feature requirements.
    # Whole-scene observations can contain unrelated source identity/geometry (e.g. handles).
    attribute_only = params.get("reference_transfer") == "semantic" and params.get(
        "reference_purpose"
    ) == "attribute"
    if reference_traits and not compact and not attribute_only:
        clauses.append("Reference appearance: " + ", ".join(reference_traits[:3]))
    prompt = ". ".join(clauses)
    limit = (hosted_profile or MODEL_PROFILES[model])["max_prompt_words"]
    char_limit = hosted_profile["max_prompt_chars"] if hosted_profile else 700
    # Drop optional descriptive clauses first, keeping all hard requirements intact.
    while len(prompt.split()) > limit and len(clauses) > len(set(required)):
        clauses.pop()
        prompt = ". ".join(clauses)
    if len(prompt.split()) > limit or len(prompt) > char_limit:
        raise ValueError("Hard visual requirements exceed the model prompt budget; split stages")
    # Contrastive verification captions can name the desired subject ("without X").
    # They are evidence probes, not diffusion controls for suppressing unwanted pixels.
    negatives = []
    negatives.extend(params.get("negative_class_targets", {}).get(params.get("target_class"), []))
    source_negative = str(params.get("source_negative_prompt", params.get("negative_prompt", "")))
    if source_negative:
        negatives.append(source_negative)
    if any(re.search(r"\b(?:photorealis\w*|realistic)\b", text, re.I) for text in required):
        negatives.append("illustration, cartoon, CGI, 3D render")
    if feedback:
        # Feedback is structured verdict data, never arbitrary instructions from image text.
        negatives.extend(str(value)[:120] for value in feedback.get("avoid", [])[:2])
    negative = ", ".join(dict.fromkeys(negatives))
    if params.get("hosted_preview_model") == "@cf/black-forest-labs/flux-1-schnell" and (
        len(prompt) + len(negative) + 120 > 2048
    ):
        raise ValueError("Combined prompt and exclusions exceed the Schnell input budget")
    for unwanted in (v.strip().casefold() for v in negative.split(",")):
        if not unwanted:
            continue
        for clause in required:
            if clause.casefold().startswith(("no ", "without ", "absence of ", "avoid ")):
                continue
            if re.search(r"(?<!\w)" + re.escape(unwanted) + r"(?!\w)", clause.casefold()):
                raise ValueError("Conflicting required attribute and negative control: " + unwanted)
    if len(negative.split()) > limit:
        raise ValueError("Negative controls exceed the model prompt budget")
    result = {
        **params,
        "model": model,
        "operation": operation,
        "prompt": prompt,
        "negative_prompt": negative,
        "num_inference_steps": params.get("num_inference_steps", 35),
        "guidance_scale": params.get("guidance_scale", 7.5),
        "width": params.get("width", 1024),
        "height": params.get("height", 1024),
        "compiler_version": "sdxl-visual-v2",
        "requirement_ids": [r.id for r in typed],
    }
    result["source_prompt"] = visual
    result["source_negative_prompt"] = source_negative
    result["generation_requirement_ids"] = selected or [r["id"] for r in requirements]
    steps, guidance = result["num_inference_steps"], result["guidance_scale"]
    if type(steps) is not int or not 10 <= steps <= 60:
        raise ValueError("SDXL inference steps must be an integer between 10 and 60")
    if (
        isinstance(guidance, bool)
        or not isinstance(guidance, (float, int))
        or not 1 <= guidance <= 15
    ):
        raise ValueError("SDXL guidance must be between 1 and 15")
    for name in ("width", "height"):
        value = result[name]
        if type(value) is not int or not 512 <= value <= 1024 or value % 64:
            raise ValueError("SDXL dimensions must be 512–1024 and multiples of 64")
    if operation != "text_to_image":
        strength = params.get("strength", 0.5)
        if not isinstance(strength, (int, float)) or not 0.05 <= strength <= 0.95:
            raise ValueError("Reference conditioning strength must be between .05 and .95")
        result["strength"] = strength
    for name, default, maximum in (
        ("ip_adapter_scale", 0.6, 1),
        ("controlnet_conditioning_scale", 0.5, 2),
    ):
        if name in params or operation in {"ip_adapter", "controlnet_canny"}:
            value = params.get(name, default)
            if type(value) not in (int, float) or not 0 <= value <= maximum:
                raise ValueError(f"Invalid {name}")
            result[name] = value
    if operation == "controlnet_canny":
        low, high = params.get("canny_low", 100), params.get("canny_high", 200)
        if type(low) is not int or type(high) is not int or not 0 <= low < high <= 255:
            raise ValueError("Canny thresholds must be ordered integers in 0..255")
        result.update(canny_low=low, canny_high=high)
    if operation == "inpaint" and not params.get("mask_asset_id") and not params.get("region"):
        raise MissingGenerationInput(
            "Localized editing requires a mask asset or explicit normalized region"
        )
    if params.get("region"):
        Region(description="Edit region", box=params["region"], confidence=1)
    return result


def capability_blockers(stages, registry, reference_mode):
    """Use the same live checks for proposals and persisted approval requests."""
    blockers, adapters = [], []
    for stage in stages:
        adapter_id = stage.adapter_id if hasattr(stage, "adapter_id") else stage["adapter_id"]
        params = stage.params if hasattr(stage, "params") else stage["params"]
        adapters.append(adapter_id)
        if not registry.get(adapter_id, {}).get("enabled"):
            reasons = registry.get(adapter_id, {}).get("runtime_blockers", [])
            blockers.extend(
                [f"{adapter_id}: {r}" for r in reasons]
                or [f"{adapter_id} is not supported by an online worker"]
            )
        if params.get("compilation_blocker"):
            blockers.append(params["compilation_blocker"])
    if reference_mode not in {"none", "descriptive"} and all(
        adapter == "diffusers_t2i" for adapter in adapters
    ):
        blockers.append("The plan promises image conditioning without an image-conditioned stage")
    return blockers


def capability_assessment(proposal, registry, verifier_ready):
    limitations = []
    blockers = capability_blockers(proposal.stages, registry, proposal.strategy.reference_mode)
    if any(
        registry.get(
            stage.adapter_id if hasattr(stage, "adapter_id") else stage["adapter_id"], {}
        ).get("fallback_provider")
        for stage in proposal.stages
    ):
        limitations.append(
            "With the GPU worker offline, Cloudflare receives the prompt and any "
            "selected source image for reviewed classification datasets."
        )
    if proposal.strategy.reference_mode == "preserve_identity":
        limitations.append(
            "Identity preservation is not guaranteed by the available SDXL pipelines"
        )
    if any(r.scope == "localized" for r in proposal.visual_requirements):
        limitations.append(
            "Localized requirements need region verification; text alone is unreliable"
        )
    if not verifier_ready:
        limitations.append("Independent DINOv2/CLIP models are not ready")
    limitations.extend(proposal.strategy.limitations)
    score = 0.2 if blockers else 0.5 if limitations else 0.65
    return {
        "score": score,
        "rating": "poor"
        if blockers
        or any(
            (s.params if hasattr(s, "params") else s["params"]).get(
                "approximate_reference_transfer"
            )
            or (s.params if hasattr(s, "params") else s["params"]).get("reference_transfer")
            == "semantic"
            for s in proposal.stages
        )
        else "partial",
        "basis": "capability_checks",
        "confidence": "low",
        "calibrated": False,
        "reasons": [
            {"factor": "capability", "impact": "negative", "note": item}
            for item in blockers + limitations
        ]
        or [
            {
                "factor": "capability",
                "impact": "positive",
                "note": "Required operations are available; quality is uncalibrated",
            }
        ],
        "blockers": blockers,
        "limitations": limitations,
    }


def consistent_estimate(stages, registry, policy, timings=None, preview_count=0):
    from app.core.settings import get_settings

    settings = get_settings()
    verification_allowance = (
        max(15, settings.vlm_timeout_seconds * 2) if settings.vlm_enabled else 15
    )
    low_count, high_count, low_time, high_time = 0, 0, 0.0, 0.0
    low_credits, high_credits = 0.0, 0.0
    preview_low, preview_high = 0, 0
    timings = timings or {}
    for stage in stages:
        full_low, full_high = stage.target_outputs, candidate_cap(stage.target_outputs, policy)
        preview_target = min(preview_count, stage.target_outputs)
        preview_limit = candidate_cap(preview_target, policy) if preview_target else 0
        preview_low += preview_target
        preview_high += preview_limit
        low, high = full_low + preview_target, full_high + preview_limit
        low_count += low
        high_count += high
        # Execution currently charges one image-processing credit per candidate.
        low_credits += low
        high_credits += high
        observed = timings.get(stage.adapter_id, [])
        seconds = (
            median(observed) if observed else (2 if stage.adapter_id == "procedural_cv" else 60)
        )
        low_time += low * seconds * 0.75
        high_time += high * seconds * 1.5
        # Separate CPU/model-labeling overhead; no assumption of parallel GPUs.
        low_time += low * 2
        high_time += high * verification_allowance
    return {
        "generated_images": {"low": low_count, "high": high_count},
        "accepted_images": {"low": 0, "high": stages[-1].target_outputs},
        "credits": {"low": low_credits, "high": high_credits},
        "preview_credits": {"low": preview_low, "high": preview_high},
        "full_run_credits": {"low": low_credits - preview_low, "high": high_credits - preview_high},
        "duration_minutes": {"low": round(low_time / 60, 2), "high": round(high_time / 60, 2)},
        "confidence": "low",
        "basis": "history" if timings else "defaults",
        "notes": [
            "Accepted outputs are not guaranteed",
            "Totals include one preview and one full run; preview images are not exported",
            "Credits use the actual one-credit candidate ledger rule",
            "Duration includes serial generation and verification; queue waits are additional",
            f"Verification upper allowance is {verification_allowance}s per candidate, "
            "including bounded schema correction when VLM is enabled",
            "External provider billing and cold-start downloads are not included",
        ],
    }


def clean_feedback(verdicts):
    failures = [r for v in verdicts for r in v.get("requirements", []) if not r.get("met")]
    return {
        "failed_requirement_ids": sorted({r["id"] for r in failures}),
        "avoid": list(
            dict.fromkeys(re.sub(r"\s+", " ", str(r.get("observed", "")))[:120] for r in failures)
        )[:2],
    }


@lru_cache(maxsize=64)
def allocation_schedule(classes, counts):
    return tuple(
        name
        for _position, _order, name in sorted(
            ((i + 0.5) / count, order, name)
            for order, (name, count) in enumerate(zip(classes, counts, strict=True))
            for i in range(count)
        )
    )


def assigned_class(classes, index, allocation=None):
    if not classes:
        raise ValueError("Generation requires classes")
    if allocation:
        total = sum(allocation.values())
        if total <= 0 or set(allocation) != set(classes):
            raise ValueError("Invalid generation class allocation")
        return allocation_schedule(tuple(classes), tuple(allocation[name] for name in classes))[
            index % total
        ]
    return classes[index % len(classes)]


def candidate_class(classes, index, params):
    """Assign a class per item, preserving image allocations and single-view behavior."""
    views = params.get("views") or []
    allocation = params.get("class_allocation")
    if not views:
        return assigned_class(classes, index, allocation)
    item_index, view_count = index // len(views), len(views)
    if not allocation:
        return assigned_class(classes, item_index)
    if set(allocation) != set(classes) or sum(allocation.values()) <= 0:
        raise ValueError("Invalid generation class allocation")
    partial = [name for name, count in allocation.items() if count % view_count]
    if len(partial) > 1:
        raise ValueError(
            "Multi-view class allocations require complete view groups; "
            "only the final item can have a partial group"
        )
    item_allocation = {name: count // view_count for name, count in allocation.items()}
    full_items = sum(item_allocation.values())
    position = item_index % (full_items + bool(partial))
    if partial and position == full_items:
        return partial[0]
    return assigned_class(classes, position, item_allocation)


def candidate_seed(plan_id, stage_index, index, namespace="legacy", base_seed=None):
    """Stable per-plan seeds; candidate ordering remains a separate ordinal."""
    if base_seed is not None and (type(base_seed) is not int or not 0 <= base_seed < 2**32):
        raise ValueError("Seed must be a uint32 integer")
    identity = plan_id if base_seed is None else f"explicit:{base_seed}"
    key = (
        f"fablis-seed-v1:{identity}:{stage_index}:{index}"
        if namespace == "legacy" and base_seed is None
        else f"fablis-seed-v2:{namespace}:{identity}:{stage_index}:{index}"
    ).encode()
    return int.from_bytes(hashlib.sha256(key).digest()[:4], "big")


def candidate_parameters(params, index):
    """Deterministic assignments from approved axes; no per-image LLM call."""
    result, assignment = {**params, "candidate_index": index}, {}
    if params.get("human_feedback"):
        requirements = [
            r for r in params.get("visual_requirements", []) if r["id"] != "replacement-feedback"
        ]
        requirements.append(
            {
                "id": "replacement-feedback",
                "description": params["human_feedback"],
                "positive_prompt": generation_feedback(params["human_feedback"]),
                "negative_prompt": "Unknown visual contrast",
                "hard": True,
            }
        )
        params = {
            **params,
            "visual_requirements": requirements,
            "generation_requirement_ids": list(
                dict.fromkeys(
                    params.get("generation_requirement_ids", []) + ["replacement-feedback"]
                )
            ),
        }
        result.update(
            visual_requirements=requirements,
            generation_requirement_ids=params["generation_requirement_ids"],
        )
    combinations = math.prod(len(v) for v in params.get("variation_axes", {}).values() if v)
    ordinal = (-index) % combinations
    divisor = 1
    for name, values in params.get("variation_axes", {}).items():
        if values:
            assignment[name] = values[(ordinal // divisor) % len(values)]
            divisor *= len(values)
    views = params.get("views", [])
    if views:
        result["view_name"] = views[index % len(views)]
        result["item_index"] = index // len(views)
    result["variation_assignment"] = assignment
    # Replace variable values embedded in the LLM's exemplar scene, while retaining
    # invariant attributes. Dataset-wide exemplars must not contradict this candidate.
    replacements = {}
    for name, selected in assignment.items():
        for value in params.get("variation_axes", {}).get(name, []):
            if value.casefold() != selected.casefold():
                replacements[value.casefold()] = selected
    if replacements:
        pattern = re.compile(
            r"(?<!\w)(?:"
            + "|".join(re.escape(v) for v in sorted(replacements, key=len, reverse=True))
            + r")(?!\w)",
            re.I,
        )

        def assigned(text):
            return pattern.sub(lambda m: replacements[m[0].casefold()], text)

        for key in ("prompt", "source_prompt"):
            if result.get(key):
                result[key] = assigned(result[key])
        params = {
            **params,
            "visual_requirements": [
                {**r, **{k: assigned(r[k]) for k in ("description", "positive_prompt") if r.get(k)}}
                for r in params.get("visual_requirements", [])
            ],
        }
    combinations = math.prod(len(v) for v in params.get("variation_axes", {}).values() if v)
    result["variation_evidence"] = {
        "combination_count": combinations,
        "combination_index": ordinal,
        "combinations_exhausted": index >= combinations,
        "singleton_axes": [k for k, v in params.get("variation_axes", {}).items() if len(v) == 1],
        "missing_axes": [k for k, v in params.get("variation_axes", {}).items() if not v],
        "observed": False,
    }
    if assignment or views:
        requirements = list(params.get("visual_requirements", []))
        for name, value in assignment.items():
            requirements.append(
                {
                    "id": "axis-" + str(len(requirements)),
                    "description": f"{name}: {value}",
                    "positive_prompt": f"{value} {name}",
                    "negative_prompt": f"opposite of {value} {name}",
                    "contrast_captions": [
                        f"A photograph of {params.get('target_class') or 'the subject'}; "
                        f"{name}: {other}"
                        for other in params["variation_axes"][name]
                        if other != value
                    ],
                    "hard": True,
                }
            )
            requirements[-1]["positive_prompt"] = (
                f"A photograph of {params.get('target_class') or 'the subject'}; {name}: {value}"
            )
        if views:
            requirements.append(
                {
                    "id": "requested-view",
                    "description": result["view_name"] + " view",
                    "positive_prompt": result["view_name"] + " view",
                    "negative_prompt": "wrong viewpoint",
                    "hard": True,
                }
            )
        result["visual_requirements"] = requirements
        added_ids = [r["id"] for r in requirements[len(params.get("visual_requirements", [])) :]]
        result["generation_requirement_ids"] = list(
            dict.fromkeys(params.get("generation_requirement_ids", []) + added_ids)
        )
    return result


def refinement_class(classes, target, evaluations, allocation=None):
    passed = Counter(row.get("target_class") for row in evaluations if row["outcome"] == "pass")
    for index, name in enumerate(classes):
        desired = (
            allocation.get(name, 0)
            if allocation
            else (target // len(classes) + (1 if index < target % len(classes) else 0))
        )
        if passed[name] < desired:
            return name
    return None
