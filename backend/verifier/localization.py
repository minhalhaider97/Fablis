"""Opt-in CPU annotation adapters. Weights load lazily; no invented detections/masks."""

import base64
import io
import os

from PIL import Image

MODELS = {
    "detector": "IDEA-Research/grounding-dino-tiny",
    "segmenter": "facebook/sam-vit-base",
    "independent_detector": "google/owlv2-base-patch16-ensemble",
}
state = {}


def iou(a, b):
    x = max(0, min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]))
    y = max(0, min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]))
    intersection = x * y
    return intersection / max(1e-12, a[2] * a[3] + b[2] * b[3] - intersection)


def nms(rows, threshold=0.5):
    kept = []
    for row in sorted(rows, key=lambda r: r["confidence"], reverse=True):
        if not any(
            row["class_name"] == other["class_name"] and iou(row["box"], other["box"]) > threshold
            for other in kept
        ):
            kept.append(row)
    return kept


def bounded_annotations(rows):
    rows = nms(rows)
    if len(rows) > 100:
        raise ValueError("More than 100 objects detected; review image density before annotation")
    return rows


def warmup(label_type="bbox"):
    from huggingface_hub import model_info
    from transformers import (
        AutoModelForZeroShotObjectDetection,
        AutoProcessor,
        Owlv2ForObjectDetection,
        Owlv2Processor,
        SamModel,
        SamProcessor,
    )

    if "detector" not in state:
        revision = model_info(MODELS["detector"]).sha
        state.setdefault("revisions", {})["detector"] = revision
        state["processor"] = AutoProcessor.from_pretrained(MODELS["detector"], revision=revision)
        state["detector"] = AutoModelForZeroShotObjectDetection.from_pretrained(
            MODELS["detector"], use_safetensors=True, revision=revision
        ).eval()
    if label_type == "mask" and "segmenter" not in state:
        revision = model_info(MODELS["segmenter"]).sha
        state.setdefault("revisions", {})["segmenter"] = revision
        state["sam_processor"] = SamProcessor.from_pretrained(
            MODELS["segmenter"], revision=revision
        )
        state["segmenter"] = SamModel.from_pretrained(
            MODELS["segmenter"], use_safetensors=True, revision=revision
        ).eval()
    if (
        os.environ.get("FABLIS_INDEPENDENT_DETECTOR", "false").lower() == "true"
        and "independent_detector" not in state
    ):
        revision = model_info(MODELS["independent_detector"]).sha
        state.setdefault("revisions", {})["independent_detector"] = revision
        state["owl_processor"] = Owlv2Processor.from_pretrained(
            MODELS["independent_detector"], revision=revision
        )
        state["independent_detector"] = Owlv2ForObjectDetection.from_pretrained(
            MODELS["independent_detector"], use_safetensors=True, revision=revision
        ).eval()


def independent_boxes(image, classes, threshold):
    import torch

    if "independent_detector" not in state:
        return {"available": False, "reason": "Independent OWLv2 detector is disabled/not loaded"}
    processor = state["owl_processor"]
    with torch.inference_mode():
        inputs = processor(text=[classes], images=image, return_tensors="pt")
        outputs = state["independent_detector"](**inputs)
        found = processor.post_process_grounded_object_detection(
            outputs,
            threshold=threshold,
            target_sizes=[(image.height, image.width)],
            text_labels=[classes],
        )[0]
    rows = []
    for box, score, label in zip(
        found["boxes"].tolist(), found["scores"].tolist(), found["labels"].tolist(), strict=True
    ):
        x1, y1, x2, y2 = box
        x1, y1, x2, y2 = max(0, x1), max(0, y1), min(image.width, x2), min(image.height, y2)
        if x2 > x1 and y2 > y1:
            rows.append(
                {
                    "class_name": classes[int(label)],
                    "confidence": float(score),
                    "box": [
                        x1 / image.width,
                        y1 / image.height,
                        (x2 - x1) / image.width,
                        (y2 - y1) / image.height,
                    ],
                }
            )
    return {
        "available": True,
        "annotations": bounded_annotations(rows),
        "model": MODELS["independent_detector"],
        "revision": state.get("revisions", {}).get("independent_detector"),
        "calibrated": False,
        "threshold": threshold,
    }


def localize(image, classes, label_type, box_threshold=0.35, text_threshold=0.25):
    import torch

    warmup("bbox")
    processor, detector = state["processor"], state["detector"]
    rows = []
    with torch.inference_mode():
        for name in classes:
            inputs = processor(images=image, text=name + ".", return_tensors="pt")
            outputs = detector(**inputs)
            found = processor.post_process_grounded_object_detection(
                outputs,
                inputs.input_ids,
                threshold=box_threshold,
                text_threshold=text_threshold,
                target_sizes=[(image.height, image.width)],
            )[0]
            for box, score in zip(found["boxes"].tolist(), found["scores"].tolist(), strict=True):
                x1, y1, x2, y2 = box
                x1, y1, x2, y2 = (
                    max(0.0, x1),
                    max(0.0, y1),
                    min(image.width, x2),
                    min(image.height, y2),
                )
                if x2 > x1 and y2 > y1:
                    rows.append(
                        {
                            "class_name": name,
                            "confidence": float(score),
                            "box": [
                                x1 / image.width,
                                y1 / image.height,
                                (x2 - x1) / image.width,
                                (y2 - y1) / image.height,
                            ],
                        }
                    )
        rows = bounded_annotations(rows)
        if label_type == "mask" and rows:
            warmup("mask")
            # One object at a time bounds peak memory and keeps class/box association exact.
            for row in rows:
                x, y, w, h = row["box"]
                inputs = state["sam_processor"](
                    images=image,
                    input_boxes=[
                        [
                            [
                                x * image.width,
                                y * image.height,
                                (x + w) * image.width,
                                (y + h) * image.height,
                            ]
                        ]
                    ],
                    return_tensors="pt",
                )
                outputs = state["segmenter"](**inputs)
                masks = state["sam_processor"].image_processor.post_process_masks(
                    outputs.pred_masks, inputs["original_sizes"], inputs["reshaped_input_sizes"]
                )[0]
                best = int(outputs.iou_scores[0, 0].argmax())
                mask = masks[0, best].cpu().numpy().astype("uint8") * 255
                binary = Image.fromarray(mask, mode="L")
                bounds = binary.getbbox()
                if not bounds:
                    row["mask_error"] = "Segmenter returned an empty mask"
                    continue
                stream = io.BytesIO()
                binary.save(stream, format="PNG")
                row["mask_png"] = base64.b64encode(stream.getvalue()).decode()
                row["mask_area_ratio"] = float((mask > 0).mean())
    return {
        "annotations": rows,
        "independent_detector": independent_boxes(image, classes, box_threshold),
        "models": MODELS,
        "revisions": state.get("revisions", {}),
        "width": image.width,
        "height": image.height,
        "calibrated": False,
        "box_threshold": box_threshold,
        "text_threshold": text_threshold,
    }
