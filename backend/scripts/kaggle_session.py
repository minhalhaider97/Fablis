"""Manage a private development notebook using the root .env Kaggle token.

Run from the repository root: uv run --project backend --with kaggle python
backend/scripts/kaggle_session.py prepare --tunnel https://NAME.trycloudflare.com
"""

import argparse
import hashlib
import json
import re
import secrets
import time
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
LOCAL = ROOT / ".local"
SESSION = LOCAL / "gpu-session.json"


def login(client, session):
    response = client.post("/auth/login", json=session["login"])
    response.raise_for_status()
    client.headers["X-CSRF-Token"] = client.cookies["dl_csrf"]


def worker_source():
    source = (ROOT / "backend/gpu_worker.py").read_text(encoding="utf-8")
    source = source.rsplit('\nif __name__ == "__main__":', 1)[0]
    return source, hashlib.sha256(source.encode()).hexdigest()


def prepare(
    api,
    tunnel,
    model="stabilityai/stable-diffusion-xl-base-1.0",
    ip_adapter=False,
    controlnet=False,
):
    if not re.fullmatch(r"https://[a-z0-9-]+\.trycloudflare\.com", tunnel):
        raise ValueError("Use the HTTPS hostname from the GPU-only tunnel logs")
    LOCAL.mkdir(exist_ok=True)
    session = json.loads(SESSION.read_text()) if SESSION.exists() else None
    with httpx.Client(base_url="http://localhost:8000/api/v1", timeout=60) as client:
        if session is None:
            suffix = secrets.token_hex(6)
            credentials = {
                "email": f"fablis-dev-{suffix}@example.com",
                "password": secrets.token_urlsafe(32),
            }
            response = client.post(
                "/auth/register", json={**credentials, "display_name": "FABLIS development"}
            )
            response.raise_for_status()
            verification = None
            for _ in range(20):
                messages = httpx.get("http://localhost:8025/api/v1/messages").json()["messages"]
                for mail in messages:
                    if any(to["Address"] == credentials["email"] for to in mail["To"]):
                        text = httpx.get(
                            "http://localhost:8025/api/v1/message/" + mail["ID"]
                        ).json()["Text"]
                        verification = re.search(r"token=([A-Za-z0-9_-]+)", text).group(1)
                        break
                if verification:
                    break
                time.sleep(0.3)
            if not verification:
                raise RuntimeError("Local verification email was not delivered")
            client.post("/auth/email/verify", json={"token": verification}).raise_for_status()
            session = {"login": credentials}
            login(client, session)
            response = client.post(
                "/workspaces", json={"name": "FABLIS development", "slug": "fablis-dev-" + suffix}
            )
            response.raise_for_status()
            session["workspace"] = response.json()
            SESSION.write_text(json.dumps(session, indent=2), encoding="utf-8")
        else:
            login(client, session)
        wid = session["workspace"]["id"]
        if session.get("worker_id"):
            client.delete(
                f"/workspaces/{wid}/gpu-workers/{session['worker_id']}"
            ).raise_for_status()
        response = client.post(
            f"/workspaces/{wid}/gpu-workers",
            json={
                "name": "Kaggle T4 development",
                "models": [model],
                "ttl_hours": 2,
            },
        )
        response.raise_for_status()
        worker = response.json()
        session.update(worker_id=worker["id"], tunnel=tunnel)
        SESSION.write_text(json.dumps(session, indent=2), encoding="utf-8")
    owner = api.config_values["username"]
    folder = LOCAL / "kaggle"
    folder.mkdir(exist_ok=True)
    install = (
        "import subprocess,sys,os\n"
        "subprocess.run([sys.executable,'-m','pip','install','-q',"
        "'diffusers==0.43.0','transformers','accelerate','httpx','safetensors'],check=True)\n"
    )
    setup = (
        "import os\nfrom kaggle_secrets import UserSecretsClient\n"
        + "os.environ['FABLIS_GPU_API_URL']="
        + repr(tunnel + "/api/v1")
        + "\n"
        + "os.environ['FABLIS_GPU_ENROLLMENT_CODE'] = "
        + "UserSecretsClient().get_secret('FABLIS_GPU_ENROLLMENT_CODE')\n"
    )
    source, implementation = worker_source()
    setup += "os.environ['FABLIS_GPU_MODEL']=" + repr(model) + "\n"
    setup += "os.environ['FABLIS_ENABLE_IP_ADAPTER']=" + repr(str(ip_adapter).lower()) + "\n"
    setup += "os.environ['FABLIS_ENABLE_CONTROLNET']=" + repr(str(controlnet).lower()) + "\n"
    setup += "os.environ['FABLIS_GPU_WORKER_IMPLEMENTATION_SHA256']=" + repr(implementation) + "\n"
    cells = [
        {
            "cell_type": "markdown",
            "metadata": {},
            "source": "# FABLIS development GPU worker\n"
            "Add and enable FABLIS_GPU_ENROLLMENT_CODE under Add-ons → Secrets, "
            "using the fresh local enrollment file. Then Run All. "
            "The code is single-use and expires after 30 minutes; "
            "keep the local API/tunnel running.",
        }
    ]
    for code in (install, setup, source, "main()\n"):
        cells.append(
            {
                "cell_type": "code",
                "metadata": {},
                "source": code,
                "execution_count": None,
                "outputs": [],
            }
        )
    notebook = {
        "nbformat": 4,
        "nbformat_minor": 5,
        "cells": cells,
        "metadata": {
            "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
            "language_info": {"name": "python", "version": "3.12"},
        },
    }
    (folder / "worker.ipynb").write_text(json.dumps(notebook, indent=2), encoding="utf-8")
    (LOCAL / "kaggle-enrollment.txt").write_text(worker["enrollment_code"], encoding="utf-8")
    # Remove the superseded local script that contained the now-revoked bootstrap code.
    (folder / "worker.py").unlink(missing_ok=True)
    metadata = {
        "id": owner + "/fablis-development-worker",
        "title": "Fablis Development Worker",
        "code_file": "worker.ipynb",
        "language": "python",
        "kernel_type": "notebook",
        "is_private": True,
        "enable_gpu": True,
        "enable_internet": True,
        "machine_shape": "NvidiaTeslaT4",
        "dataset_sources": [],
        "competition_sources": [],
        "kernel_sources": [],
        "model_sources": [],
    }
    (folder / "kernel-metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    print("Prepared private notebook:", metadata["id"])
    print("Development login is saved locally in .local/gpu-session.json")
    print("Enrollment code expires in 30 minutes and is usable once")
    print("Copy .local/kaggle-enrollment.txt into the Kaggle Secret FABLIS_GPU_ENROLLMENT_CODE")


def refresh_source():
    """Refresh an existing notebook without rotating credentials or contacting Kaggle."""
    path = LOCAL / "kaggle" / "worker.ipynb"
    notebook = json.loads(path.read_text(encoding="utf-8"))
    candidates = []
    for cell in notebook["cells"]:
        value = cell.get("source", "")
        value = "".join(value) if isinstance(value, list) else value
        if cell.get("cell_type") == "code" and "class PullWorker" in value:
            candidates.append(cell)
    if len(candidates) != 1:
        raise ValueError("Expected exactly one worker implementation cell; notebook unchanged")
    source, signature = worker_source()
    pattern = r"(?m)^os\.environ\[['\"]FABLIS_GPU_WORKER_IMPLEMENTATION_SHA256['\"]\]\s*=.*$"
    setups = []
    for cell in notebook["cells"]:
        value = cell.get("source", "")
        value = "".join(value) if isinstance(value, list) else value
        if cell.get("cell_type") == "code" and re.search(pattern, value):
            setups.append((cell, value))
    if len(setups) != 1:
        raise ValueError("Expected one worker signature assignment; notebook unchanged")
    cell, value = setups[0]
    cell.update(
        source=re.sub(
            pattern,
            "os.environ['FABLIS_GPU_WORKER_IMPLEMENTATION_SHA256']=" + repr(signature),
            value,
        ),
        execution_count=None,
        outputs=[],
    )
    candidates[0].update(source=source, execution_count=None, outputs=[])
    path.write_text(json.dumps(notebook, indent=2), encoding="utf-8")
    print("Updated local worker cell; no credentials rotated, no remote session started")
    print("Worker implementation SHA256:", signature)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=["check", "prepare", "push", "save", "status", "refresh-source"]
    )
    parser.add_argument("--tunnel")
    parser.add_argument(
        "--model",
        default="stabilityai/stable-diffusion-xl-base-1.0",
        choices=["stabilityai/stable-diffusion-xl-base-1.0", "SG161222/RealVisXL_V5.0"],
    )
    parser.add_argument("--enable-ip-adapter", action="store_true")
    parser.add_argument("--enable-controlnet", action="store_true")
    args = parser.parse_args()
    if args.action == "refresh-source":
        refresh_source()
        return
    load_dotenv(ROOT / ".env")
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()
    if args.action == "check":
        api.kernels_list(mine=True, page_size=1)
        print("Kaggle account access verified:", api.config_values["username"])
    elif args.action == "prepare":
        prepare(api, args.tunnel or "", args.model, args.enable_ip_adapter, args.enable_controlnet)
    elif args.action in {"push", "save"}:
        result = api.kernels_push(
            str(LOCAL / "kaggle"), timeout="3600", acc="NvidiaTeslaT4", no_run=args.action == "save"
        )
        if result.error:
            raise RuntimeError("Kaggle rejected the notebook update: " + result.error)
        print(
            "Notebook saved without starting:" if args.action == "save" else "Notebook submitted:",
            result.url,
        )
        session = json.loads(SESSION.read_text())
        session["submission"] = {
            "kernel_id": result.kernel_id,
            "version_number": result.version_number,
        }
        SESSION.write_text(json.dumps(session, indent=2), encoding="utf-8")
    else:
        result = api.kernels_status(api.config_values["username"] + "/fablis-development-worker")
        print("Kaggle status:", result.status)


if __name__ == "__main__":
    main()
