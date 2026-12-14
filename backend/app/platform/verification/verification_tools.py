"""Cheap deterministic image evidence; these measurements are not calibrated accuracy."""

import io

from PIL import Image, ImageFilter, ImageStat


def image_metrics(raw):
    with Image.open(io.BytesIO(raw)) as source:
        image = source.convert("RGB")
        nonblank = sum(ImageStat.Stat(image).stddev) > 6
        gray = image.convert("L")
        values = list(gray.resize((9, 8)).get_flattened_data())
        digest = 0
        for y in range(8):
            for x in range(8):
                digest = (digest << 1) | (values[y * 9 + x] > values[y * 9 + x + 1])
        signed = digest if digest < 1 << 63 else digest - (1 << 64)
        return {
            "decoded": True,
            "non_blank": nonblank,
            "width": image.width,
            "height": image.height,
            "dhash": signed,
            "hash_algorithm": "dhash-64",
            "entropy": gray.entropy(),
            "brightness": ImageStat.Stat(gray).mean[0] / 255,
            "edge_stddev": ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).stddev[0],
            "calibrated": False,
        }


def hash_distance(a, b):
    return ((a ^ b) & ((1 << 64) - 1)).bit_count()


def escalation_policy(
    requirements,
    *,
    hard_failed=False,
    calibrated_classifier=False,
    independent_safety=False,
    caption_margins=None,
):
    if hard_failed:
        return {"call_vlm": False, "decision": "reject", "reason": "Hard image gate failed"}
    reliable = (
        calibrated_classifier
        and independent_safety
        and not any(r.get("scope") == "localized" for r in requirements)
    )
    agreement = bool(caption_margins) and all(m > 0 for m in caption_margins)
    return {
        "call_vlm": not (reliable and agreement),
        "decision": "verify",
        "reason": "Specialist and safety calibration required before cheap-only acceptance",
    }
