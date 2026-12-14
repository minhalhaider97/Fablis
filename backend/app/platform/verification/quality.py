"""Deterministic evaluation of independently reviewed artifacts; no inference."""

import hashlib
import json
import math
from pathlib import Path


def wilson(successes, total, z=1.96):
    if total < 0 or successes < 0 or successes > total:
        raise ValueError("Invalid sample counts")
    if not total:
        return None
    rate = successes / total
    denominator = 1 + z * z / total
    center = (rate + z * z / (2 * total)) / denominator
    half = z * math.sqrt(rate * (1 - rate) / total + z * z / (4 * total * total)) / denominator
    return [max(0, center - half), min(1, center + half)]


def box_iou(first, second):
    def bounds(box):
        if len(box) != 4 or any(type(v) not in (int, float) or not math.isfinite(v) for v in box):
            raise ValueError("Expected finite xywh boxes")
        x, y, w, h = box
        if min(x, y) < 0 or min(w, h) <= 0 or x + w > 1.0001 or y + h > 1.0001:
            raise ValueError("Box outside normalized image")
        return x, y, x + w, y + h, w * h

    a, b = bounds(first), bounds(second)
    intersection = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0, min(a[3], b[3]) - max(a[1], b[1])
    )
    return intersection / (a[4] + b[4] - intersection)


def reviewed_metrics(rows):
    if len({r["image_id"] for r in rows}) != len(rows):
        raise ValueError("Audit images must be unique")
    for row in rows:
        if any(type(row.get(key)) is not bool for key in ("human_met", "auto_accepted")):
            raise ValueError("Every sampled attempt requires explicit human and system verdicts")
        if not row.get("reviewer") or not row.get("artifact_sha256"):
            raise ValueError("Review must identify reviewer and actual artifact hash")
    true_positive = sum(r["human_met"] and r["auto_accepted"] for r in rows)
    false_positive = sum(not r["human_met"] and r["auto_accepted"] for r in rows)
    false_negative = sum(r["human_met"] and not r["auto_accepted"] for r in rows)
    accepted = true_positive + false_positive
    return {
        "sample_size": len(rows),
        "auto_accepted": accepted,
        "true_positive": true_positive,
        "false_accepts": false_positive,
        "false_rejects": false_negative,
        "precision": true_positive / accepted if accepted else None,
        "precision_95_interval": wilson(true_positive, accepted),
        "recall": true_positive / (true_positive + false_negative)
        if true_positive + false_negative
        else None,
        "acceptance_yield": accepted / len(rows) if rows else None,
        "notice": "Observed precision with sample uncertainty; not a population guarantee",
    }


def implementation_signatures():
    """Expected executable source, normalized identically on Windows, Linux and notebooks."""
    root = Path(__file__).resolve().parents[3]
    result = {"worker": None, "verifier": None}
    try:
        source = (root / "gpu_worker.py").read_text(encoding="utf-8")
        source = source.rsplit('\nif __name__ == "__main__":', 1)[0]
        result["worker"] = hashlib.sha256(source.encode()).hexdigest()
    except OSError:
        pass  # Older API images may lack the source; unknown code cannot grant a release.
    try:
        source = b"\0".join(
            name.encode() + b"\0" + (root / "verifier" / name).read_text(encoding="utf-8").encode()
            for name in ("server.py", "localization.py")
        )
        result["verifier"] = hashlib.sha256(source).hexdigest()
    except OSError:
        pass
    return result


def pipeline_signature():
    root = Path(__file__).resolve().parents[1]
    names = (
        "planning/planning_intelligence.py",
        "verification/verification.py",
        "annotation/annotations.py",
        "execution/orchestrator.py",
        "generation/gpu.py",
        "shared/contracts.py",
        "verification/quality.py",
        "verification/visual_verification.py",
    )
    return hashlib.sha256(
        b"".join((root / name).read_bytes() for name in names)
        + b"".join(path.read_bytes() for path in sorted((root / "inference").glob("*.py")))
        + (root / "planning" / "reference_understanding.py").read_bytes()
        + (root / "planning" / "candidate_manifest.py").read_bytes()
        + b"".join(path.read_bytes() for path in sorted((root / "generation").glob("*.py")))
        + json.dumps(implementation_signatures(), sort_keys=True).encode()
    ).hexdigest()


def quality_signature(adapter_id, basis, label_type):
    from app.core.settings import get_settings

    settings = get_settings()
    if getattr(settings, "vlm_enabled", False) and not settings.vlm_model_revision:
        return None  # An unpinned VLM cannot inherit a calibrated release.
    if not basis:
        return None
    required = [
        basis.get("generation_revision"),
        basis.get("verification", {}).get("dino_revision"),
        basis.get("verification", {}).get("clip_revision"),
    ]
    if any(not item for item in required):
        return None
    implementations = implementation_signatures()
    if (
        not implementations["verifier"]
        or basis.get("verification", {}).get("implementation_sha256") != implementations["verifier"]
    ):
        return None
    if basis.get("generation_revision") != "local-cv-v2" and (
        not implementations["worker"]
        or basis.get("generation_implementation") != implementations["worker"]
    ):
        return None
    if label_type != "classification" and not basis.get("localization", {}).get("detector"):
        return None
    if label_type == "mask" and not basis.get("localization", {}).get("segmenter"):
        return None
    auxiliary = {
        "diffusers_ip_adapter": "h94/IP-Adapter",
        "diffusers_controlnet": "diffusers/controlnet-canny-sdxl-1.0",
    }.get(adapter_id)
    if auxiliary and not basis.get("auxiliary", {}).get(auxiliary):
        return None
    return hashlib.sha256(
        json.dumps(
            [
                adapter_id,
                label_type,
                basis,
                pipeline_signature(),
                {
                    "vlm_enabled": getattr(settings, "vlm_enabled", False),
                    "vlm_model": getattr(settings, "vlm_model", None),
                    "vlm_revision": getattr(settings, "vlm_model_revision", None),
                },
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()


def mask_iou(first, second):
    import io

    import numpy as np
    from PIL import Image

    with Image.open(io.BytesIO(first)) as a, Image.open(io.BytesIO(second)) as b:
        if a.size != b.size:
            raise ValueError("Human and predicted masks must have identical dimensions")
        av, bv = np.asarray(a.convert("L")) > 0, np.asarray(b.convert("L")) > 0
    union = int((av | bv).sum())
    return float((av & bv).sum()) / union if union else None
