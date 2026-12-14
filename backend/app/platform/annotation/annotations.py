"""Validate real localizer output before persisting spatial labels."""

import base64
import hashlib
import io
import math

import httpx
from PIL import Image, ImageChops

from app.core.settings import get_settings


def binary_mask(raw, size=None, allow_rgb=False):
    with Image.open(io.BytesIO(raw)) as source:
        if source.format != "PNG" or (size and source.size != size):
            raise ValueError("Mask must be PNG at the original image dimensions")
        if source.mode not in {"1", "L"}:
            if not allow_rgb or source.mode not in {"RGB", "RGBA"}:
                raise ValueError("Use a grayscale binary PNG mask")
            r, g, b = source.convert("RGB").split()
            if ImageChops.difference(r, g).getbbox() or ImageChops.difference(r, b).getbbox():
                raise ValueError("Mask pixels must be grayscale")
        mask = source.convert("L")
        if sum(mask.histogram()[1:255]) or not mask.getbbox():
            raise ValueError("Mask must contain nonempty binary pixels")
        return mask


def validate_annotation(row, classes, size, label_type):
    if row.get("class_name") not in classes:
        raise ValueError("Annotation class is not in the job")
    box = row.get("box", [])
    if len(box) != 4 or not all(type(v) in (float, int) and math.isfinite(v) for v in box):
        raise ValueError("Annotation box must contain four finite normalized coordinates")
    x, y, w, h = box
    if min(x, y) < 0 or min(w, h) <= 0 or x + w > 1.0001 or y + h > 1.0001:
        raise ValueError("Annotation box is outside the image")
    confidence = row.get("confidence")
    if (
        type(confidence) not in (int, float)
        or not math.isfinite(confidence)
        or not 0 <= confidence <= 1
    ):
        raise ValueError("Invalid annotation confidence")
    result = {"class_name": row["class_name"], "box": box, "confidence": confidence}
    if label_type == "mask":
        raw = base64.b64decode(row.get("mask_png", ""), validate=True)
        with binary_mask(raw, size) as mask:
            bounds = mask.getbbox()
            mx, my, mx2, my2 = bounds
            # A mask can refine a detector box but cannot escape it substantially.
            if (
                mx < x * size[0] - 2
                or my < y * size[1] - 2
                or mx2 > (x + w) * size[0] + 2
                or my2 > (y + h) * size[1] + 2
            ):
                raise ValueError("Mask geometry is inconsistent with the detection box")
            result["box"] = [mx / size[0], my / size[1], (mx2 - mx) / size[0], (my2 - my) / size[1]]
            result["mask_area_ratio"] = sum(v > 0 for v in mask.get_flattened_data()) / (
                size[0] * size[1]
            )
            result["mask_bytes"] = raw
            result["mask_sha256"] = hashlib.sha256(raw).hexdigest()
    return result


async def annotate(raw, classes, label_type):
    settings = get_settings()
    if not settings.verifier_localization_enabled:
        return {"outcome": "error", "annotations": [], "reason": "Localization is disabled"}
    with Image.open(io.BytesIO(raw)) as image:
        size = image.size
    try:
        async with httpx.AsyncClient(timeout=240) as client:
            rows, evidence = [], []
            for index in range(0, len(classes), 20):
                response = await client.post(
                    settings.verifier_url + "/localize",
                    json={
                        "image": base64.b64encode(raw).decode(),
                        "classes": classes[index : index + 20],
                        "label_type": label_type,
                    },
                )
                response.raise_for_status()
                payload = response.json()
                if (payload.get("width"), payload.get("height")) != size:
                    raise ValueError("Localizer returned incorrect image dimensions")
                rows += [
                    validate_annotation(row, classes, size, label_type)
                    for row in payload["annotations"]
                ]
                independent = payload.get("independent_detector", {})
                if independent.get("available"):
                    independent["annotations"] = [
                        validate_annotation(row, classes, size, "bbox")
                        for row in independent["annotations"]
                    ]
                evidence.append({k: v for k, v in payload.items() if k != "annotations"})
                if len(rows) > 100:
                    raise ValueError("Annotation batch exceeds 100 objects; review scene density")
        return {
            "outcome": "warn",
            "annotations": rows,
            "evidence": evidence,
            "agreement": detector_agreement(rows, evidence),
            "reason": "Uncalibrated localization requires independent/human review",
        }
    except (httpx.HTTPError, ValueError, KeyError, OSError) as error:
        return {"outcome": "error", "annotations": [], "reason": type(error).__name__}


def detector_agreement(rows, evidence):
    from app.platform.verification.quality import box_iou

    if not evidence or not all(
        e.get("independent_detector", {}).get("available") for e in evidence
    ):
        return {"available": False, "reason": "Second detector unavailable; human review required"}
    secondary = [row for entry in evidence for row in entry["independent_detector"]["annotations"]]
    unmatched = set(range(len(secondary)))
    overlaps = []
    for row in rows:
        candidates = [
            (box_iou(row["box"], secondary[index]["box"]), index)
            for index in unmatched
            if row["class_name"] == secondary[index]["class_name"]
        ]
        best, index = max(candidates, default=(0, None))
        overlaps.append(best)
        if index is not None:
            unmatched.remove(index)
    return {
        "available": True,
        "primary_count": len(rows),
        "independent_count": len(secondary),
        "matched_iou": overlaps,
        "unmatched_independent": len(unmatched),
        "calibrated": False,
        "reason": "Two distinct model predictions; uncalibrated agreement is supporting evidence",
    }


def mask_rle(raw):
    """COCO uncompressed RLE, column-major, calculated from actual binary pixels."""
    with Image.open(io.BytesIO(raw)) as image:
        image = image.convert("L")
        values = list(image.get_flattened_data())
        counts, run, current = [], 0, 0
        for x in range(image.width):
            for y in range(image.height):
                value = int(values[y * image.width + x] > 0)
                if value == current:
                    run += 1
                else:
                    counts.append(run)
                    run, current = 1, value
        counts.append(run)
        return {"size": [image.height, image.width], "counts": counts}


def mask_polygon(raw):
    import cv2
    import numpy as np

    with Image.open(io.BytesIO(raw)) as image:
        values = np.asarray(image.convert("L"))
        binary = (values > 0).astype("uint8")
        contours, hierarchy = cv2.findContours(binary, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        if len(contours) != 1 or hierarchy is None or hierarchy[0][0][2] != -1:
            raise ValueError("Use COCO RLE for empty, disconnected or holed masks")
        points = contours[0].reshape(-1, 2)
        if len(points) < 3 or len(points) > 100000:
            raise ValueError("Mask cannot be represented as a bounded YOLO polygon")
        restored = np.zeros_like(binary)
        cv2.fillPoly(restored, [points], 1)
        if not np.array_equal(restored, binary):
            raise ValueError("YOLO polygon round-trip loses mask pixels; use COCO")
        return [[float(x) / image.width, float(y) / image.height] for x, y in points]
