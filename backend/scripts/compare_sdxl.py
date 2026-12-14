"""Opt-in controlled comparison using the existing worker; default is metadata only.

Run on Kaggle only after GPU-quota authorization. Each checkpoint uses a separate
sequential process so model memory is released before loading the next checkpoint.
This does not enable RealVisXL in the application's model registry.
"""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

MODELS = ("stabilityai/stable-diffusion-xl-base-1.0", "SG161222/RealVisXL_V5.0")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--seed", type=int, default=8123)
    parser.add_argument("--output", type=Path, default=Path("sdxl-comparison"))
    parser.add_argument("--run", action="store_true", help="Consumes two GPU candidates")
    parser.add_argument("--model", choices=MODELS, help=argparse.SUPPRESS)
    args = parser.parse_args()
    request = {
        "operation": "text_to_image", "prompt": args.prompt,
        "negative_prompt": "illustration, cartoon, CGI, 3D render",
        "seed": args.seed, "width": 1024, "height": 1024,
        "num_inference_steps": 50, "guidance_scale": 7.5,
    }
    if not args.run:
        print(json.dumps({"status": "not_run", "candidates": 2, "models": MODELS,
                          "scheduler": "DPM++ 2M Karras", "request": request}, indent=2))
        return
    args.output.mkdir(parents=True, exist_ok=True)
    if args.model:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from gpu_worker import sdxl_generator

        os.environ["FABLIS_ENABLE_IP_ADAPTER"] = "false"
        os.environ["FABLIS_ENABLE_CONTROLNET"] = "false"
        generate = sdxl_generator(args.model, comparison_mode=True)
        raw = generate(args.model, request)
        name = args.model.split("/")[-1]
        (args.output / (name + ".png")).write_bytes(raw)
        (args.output / (name + ".json")).write_text(json.dumps({
            "model": args.model, "model_revision": generate.model_revision,
            "request": request, "scheduler": "DPM++ 2M Karras",
            "status": "generated_unreviewed", "quality_validated": False,
        }, indent=2), encoding="utf-8")
        return
    for model in MODELS:
        subprocess.run([
            sys.executable, str(Path(__file__).resolve()), "--run", "--model", model,
            "--prompt", args.prompt, "--seed", str(args.seed), "--output", str(args.output),
        ], check=True)


if __name__ == "__main__":
    main()
