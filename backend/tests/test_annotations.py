import base64
import io

import pytest
from PIL import Image, ImageDraw

from app.platform.annotation.annotations import mask_polygon, mask_rle, validate_annotation
from app.platform.datasets.dataset_artifacts import lineage_groups
from app.platform.review.acceptance import acceptance_failures
from app.platform.verification.verification_tools import (
    escalation_policy,
    hash_distance,
    image_metrics,
)
from verifier.localization import bounded_annotations, nms


def test_dense_annotations_fail_closed_instead_of_losing_objects():
    rows = [
        {"class_name": f"class_{i}", "confidence": 0.9, "box": [0, 0, 1, 1]} for i in range(101)
    ]
    assert len(bounded_annotations(rows[:100])) == 100
    with pytest.raises(ValueError, match="More than 100"):
        bounded_annotations(rows)


def test_storage_audit_retains_recent_and_referenced_objects_and_other_tenants():
    from datetime import UTC, datetime, timedelta

    from tools.storage_audit import unreferenced

    now = datetime.now(UTC)
    rows = [
        {"Key": key, "Size": 5, "LastModified": now - timedelta(hours=age)}
        for key, age in [("a/keep", 100), ("a/new", 1), ("a/old", 100), ("b/old", 100)]
    ]
    assert [r["key"] for r in unreferenced(rows, {"a/keep"}, "a/", now)] == ["a/old"]


def test_box_plausibility_needs_actual_matching_reference_distribution():
    from app.platform.verification.verification import box_plausibility

    annotation = [{"class_name": "cup", "box": [0, 0, 0.5, 0.5]}]
    reference = {"name": "cup", "bbox_w": 0.2, "bbox_h": 0.4}
    result = box_plausibility(annotation, [reference] * 4)
    assert result[2]["objects"][0]["adequate"] is False
    result = box_plausibility(annotation, [reference] * 5)
    assert result[1] == "warn" and result[2]["calibrated"] is False
    assert result[2]["objects"][0]["reference_area_quantiles"] == pytest.approx([0.08] * 3)
    assert result[2]["objects"][0]["area"] == 0.25


def test_spatial_verifier_receives_actual_crops_and_skips_tiny_references(monkeypatch):
    import asyncio

    from app.platform.persistence import database, storage
    from app.platform.verification import verification

    reference = Image.new("RGB", (100, 100), "blue")
    candidate = Image.new("RGB", (100, 100), "red")

    def encode(image):
        stream = io.BytesIO()
        image.save(stream, format="PNG")
        return stream.getvalue()

    async def refs(*args, **kwargs):
        return [
            {
                "name": "cup",
                "storage_key": "ref",
                "label_id": "good",
                "bbox_x": 0.2,
                "bbox_y": 0.2,
                "bbox_w": 0.4,
                "bbox_h": 0.4,
            },
            {
                "name": "cup",
                "storage_key": "ref",
                "label_id": "tiny",
                "bbox_x": 0,
                "bbox_y": 0,
                "bbox_w": 0.01,
                "bbox_h": 0.01,
            },
        ]

    async def check(raw, reference_crops, requirements):
        with Image.open(io.BytesIO(raw)) as image:
            assert image.size == (50, 50) and image.getpixel((0, 0)) == (255, 0, 0)
        assert len(reference_crops) == 1
        with Image.open(io.BytesIO(reference_crops[0])) as image:
            assert image.size == (40, 40) and image.getpixel((0, 0)) == (0, 0, 255)
        assert "cup" in requirements[0]["positive_prompt"]
        return {"outcome": "warn", "details": {"clip": {"positive": [0.5], "negative": [0.1]}}}

    monkeypatch.setattr(database, "all_rows", refs)
    monkeypatch.setattr(storage, "get", lambda _: encode(reference))
    monkeypatch.setattr(verification, "independent_checks", check)
    result = asyncio.run(
        verification.spatial_checks(
            None,
            "job",
            encode(candidate),
            [{"name": "cup"}],
            [{"class_name": "cup", "box": [0.1, 0.1, 0.5, 0.5]}],
        )
    )
    crop = result[0][2]["crops"][0]
    assert crop["reference_label_ids"] == ["good"]
    assert crop["skipped_references"] == 1
    assert crop["margin"] == pytest.approx(0.4)


def mask_bytes(hole=False):
    image = Image.new("L", (8, 8))
    ImageDraw.Draw(image).rectangle((2, 2, 5, 5), fill=255)
    if hole:
        ImageDraw.Draw(image).rectangle((3, 3, 4, 4), fill=0)
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def test_mask_annotation_requires_actual_original_size_binary_pixels():
    raw = mask_bytes()
    row = {
        "class_name": "cup",
        "confidence": 0.8,
        "box": [0.25, 0.25, 0.5, 0.5],
        "mask_png": base64.b64encode(raw).decode(),
    }
    result = validate_annotation(row, ["cup"], (8, 8), "mask")
    assert result["mask_area_ratio"] == 0.25 and result["mask_bytes"] == raw
    with pytest.raises(ValueError, match="dimensions"):
        validate_annotation(row, ["cup"], (10, 10), "mask")
    with pytest.raises(ValueError, match="class"):
        validate_annotation(row, ["plate"], (8, 8), "mask")


@pytest.mark.parametrize("box", [[0, 0, -1, 1], [0, 0, 2, 1], [float("nan"), 0, 1, 1]])
def test_invalid_model_geometry_fails_closed(box):
    with pytest.raises(ValueError):
        validate_annotation(
            {"class_name": "cup", "confidence": 0.8, "box": box}, ["cup"], (8, 8), "bbox"
        )


def test_coco_rle_preserves_area_and_yolo_refuses_holes():
    rle = mask_rle(mask_bytes())
    assert rle["size"] == [8, 8] and sum(rle["counts"]) == 64
    assert sum(rle["counts"][1::2]) == 16
    polygon = mask_polygon(mask_bytes())
    assert len(polygon) == 4
    with pytest.raises(ValueError, match="COCO RLE"):
        mask_polygon(mask_bytes(hole=True))


def test_quality_audit_reports_uncertainty_and_rejects_duplicate_reviews():
    from app.platform.verification.quality import box_iou, reviewed_metrics, wilson

    assert box_iou([0.1, 0.1, 0.2, 0.2], [0.1, 0.1, 0.2, 0.2]) == pytest.approx(1)
    assert box_iou([0, 0, 0.1, 0.1], [0.5, 0.5, 0.1, 0.1]) == 0
    assert wilson(0, 0) is None
    rows = [
        {
            "image_id": str(i),
            "reviewer": "independent human",
            "artifact_sha256": "a" * 64,
            "human_met": i != 0,
            "auto_accepted": True,
        }
        for i in range(30)
    ]
    result = reviewed_metrics(rows)
    assert result["false_accepts"] == 1 and result["precision"] == 29 / 30
    assert result["precision_95_interval"][0] < result["precision"]
    with pytest.raises(ValueError, match="unique"):
        reviewed_metrics([rows[0], rows[0]])


def test_exact_allocation_targets_and_embedding_shard_validation():
    import numpy as np

    from app.platform.datasets.dataset_artifacts import class_targets
    from app.platform.inference.embeddings import vector

    task = {
        "classes": [{"name": "a"}, {"name": "b"}],
        "target_count": 7,
        "class_allocation": {"a": 5, "b": 2},
        "count_semantics": "items",
        "multi_view": {"enabled": True, "views": ["front", "back"]},
    }
    assert class_targets(task) == {"a": 10, "b": 4}
    assert np.linalg.norm(vector([1] * 384)) == pytest.approx(1)
    for invalid in ([0] * 384, [float("nan")] * 384, [1] * 10):
        with pytest.raises(ValueError):
            vector(invalid)


def test_composite_uses_binary_source_pixels_and_preserves_uncovered_background():
    from app.platform.execution.orchestrator import composite, procedural

    def png(image):
        stream = io.BytesIO()
        image.save(stream, format="PNG")
        return stream.getvalue()

    source = Image.new("RGB", (8, 8), "red")
    background = Image.new("RGB", (8, 8), "blue")
    raw, size = composite(png(source), mask_bytes(), png(background), [0.25, 0.25, 0.5, 0.5])
    assert size == (8, 8)
    with Image.open(io.BytesIO(raw)) as result:
        assert result.getpixel((0, 0)) == (0, 0, 255)
        assert result.getpixel((3, 3)) == (255, 0, 0)
    with pytest.raises(ValueError, match="semantic edits"):
        procedural(png(source), {}, 1, "edit")


def test_independent_detector_agreement_uses_distinct_box_evidence():
    from app.platform.annotation.annotations import detector_agreement

    row = {"class_name": "cup", "confidence": 0.8, "box": [0.1, 0.1, 0.3, 0.3]}
    unavailable = detector_agreement([row], [{}])
    assert unavailable["available"] is False
    result = detector_agreement(
        [row], [{"independent_detector": {"available": True, "annotations": [row]}}]
    )
    assert result["matched_iou"] == pytest.approx([1]) and result["calibrated"] is False


def test_report_coverage_requires_current_independent_evidence_not_planned_tags():
    from app.platform.datasets.dataset_artifacts import ReportEvidence

    evidence = ReportEvidence()
    image = {
        "status": "accepted",
        "params": {
            "target_class": "cup",
            "variation_assignment": {"lighting": "bright"},
            "view_name": "front",
        },
    }
    check = {
        "check_id": "S01",
        "outcome": "pass",
        "details": {
            "verdict": {"class_name": "cup", "requirements": []},
            "requirements": [{"id": "light", "description": "lighting: bright"}],
        },
    }
    evidence.consume(image, [check])
    assert not evidence.variation["cup"] and not evidence.views["cup"]
    check["details"]["verdict"]["requirements"] = [
        {"id": "light", "met": True, "confidence": 0.9},
        {"id": "requested-view", "met": True, "confidence": 0.9},
    ]
    evidence.consume(image, [check])
    assert evidence.variation["cup"]["lighting"]["bright"] == 1
    assert evidence.views["cup"]["front"] == 1
    check["outcome"] = "warn"
    evidence.consume(image, [check])
    assert evidence.views["cup"]["front"] == 1


def test_report_counts_actual_human_review_without_inventing_confidence():
    from app.platform.datasets.dataset_artifacts import ReportEvidence

    evidence = ReportEvidence()
    image = {"status": "accepted", "params": {
        "target_class": "cup", "variation_assignment": {"lighting": "bright"},
        "visual_requirements": [{"id": "light", "description": "lighting: bright"}],
    }}
    check = {"check_id": "S01", "outcome": "pass", "details": {
        "source": "explicit_user_visual_review", "automatic_inference": False,
        "reviewed_requirements": ["unknown"],
    }}
    evidence.consume(image, [check])
    assert not evidence.variation["cup"]
    check["details"]["reviewed_requirements"] = ["light"]
    evidence.consume(image, [check])
    assert evidence.variation["cup"]["lighting"]["bright"] == 1
    image["status"] = "review"
    evidence.consume(image, [check])
    assert evidence.variation["cup"]["lighting"]["bright"] == 1
    assert "confidence" not in check["details"]
    image["status"] = "accepted"
    image["actual_classes"] = ["corrected mug"]
    evidence.consume(image, [check])
    assert evidence.variation["corrected mug"]["lighting"]["bright"] == 1
    assert evidence.variation["cup"]["lighting"]["bright"] == 1


def test_nms_keeps_different_classes_and_actual_highest_confidence_box():
    rows = [
        {"class_name": c, "confidence": confidence, "box": [0, 0, 1, 1]}
        for c, confidence in [("cup", 0.8), ("cup", 0.5), ("plate", 0.9)]
    ]
    assert [(r["class_name"], r["confidence"]) for r in nms(rows)] == [("plate", 0.9), ("cup", 0.8)]


def test_acceptance_and_export_cannot_bypass_safety_or_hard_failures():
    passing = {c: "pass" for c in ("V01", "V02", "V12", "V14", "S01")}
    assert acceptance_failures(passing, True) == []
    assert acceptance_failures({**passing, "V14": "error"}, True)
    assert acceptance_failures({**passing, "S01": "fail"}, True)
    assert acceptance_failures({**passing, "V04": "fail"}, True)
    assert acceptance_failures(passing, False)
    assert acceptance_failures({**passing, "V09": "skip"}, True) == []


def test_lineage_components_prevent_shared_source_and_item_split_leakage():
    rows = [
        {"id": "reference", "origin": "reference", "sha256": b"source"},
        {"id": "same-source", "origin": "reference", "sha256": b"source"},
        {"id": "stage1", "parent_image_id": "reference"},
        {"id": "stage2", "parent_image_id": "stage1", "item_id": "object"},
        {"id": "other-view", "parent_image_id": "same-source", "item_id": "object"},
        {"id": "independent"},
    ]
    groups = lineage_groups(rows)
    assert groups["stage1"] == groups["stage2"] == groups["other-view"]
    assert groups["independent"] != groups["stage1"]


def test_hard_gate_prevents_paid_escalation_and_raw_metrics_do_not_claim_calibration():
    raw = mask_bytes()
    evidence = image_metrics(raw)
    assert evidence["calibrated"] is False and evidence["non_blank"]
    assert hash_distance(-1, -1) == 0
    assert escalation_policy([], hard_failed=True)["call_vlm"] is False
    assert escalation_policy([], caption_margins=[0.5])["call_vlm"] is True
