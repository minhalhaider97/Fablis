"""Measure a completed human audit with actual artifact hashes. Never runs inference."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.platform.verification.quality import reviewed_metrics


def evaluate(review_file, artifact_root):
    root = Path(artifact_root).resolve()
    payload = json.loads(Path(review_file).read_text(encoding="utf-8"))
    rows = payload["reviews"]
    cohort = payload["candidate_ids"]
    if len(set(cohort)) != len(cohort) or set(cohort) != {r["image_id"] for r in rows}:
        raise ValueError("Include every sampled attempt, including rejected outputs, exactly once")
    if not payload.get("rubric") or not payload.get("held_out"):
        raise ValueError("Record an independent rubric and held-out evaluation declaration")
    for row in rows:
        artifact = (root / row["image_path"]).resolve()
        if not artifact.is_relative_to(root):
            raise ValueError("Audit paths must stay inside the artifact directory")
        with artifact.open("rb") as source:
            actual = hashlib.file_digest(source, "sha256").hexdigest()
        if actual != row["artifact_sha256"]:
            raise ValueError("Reviewed artifact checksum differs from recorded image")
    return {
        "schema_version": "1.0",
        "metrics": reviewed_metrics(rows),
        "rubric": payload["rubric"],
        "model_versions": payload.get("model_versions", {}),
        "automatic_quality_release": False,
        "notice": "Approve thresholds and assess sampling/independence before release",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review_json")
    parser.add_argument("--artifacts", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    output = Path(args.output)
    if output.exists():
        raise ValueError("Choose a new report filename; preserve historical audits")
    result = evaluate(args.review_json, args.artifacts)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result["metrics"]))
