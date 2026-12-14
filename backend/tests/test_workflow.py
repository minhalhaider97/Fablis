"""Integration tests for the Docker stack. Live Groq inference is opt-in."""

import hashlib
import io
import os
import re
import time
from uuid import uuid4

import httpx
import pytest
from PIL import Image, ImageDraw

pytestmark = pytest.mark.skipif(
    not os.environ.get("FABLIS_TEST_URL"), reason="Requires the Docker stack"
)


def checked(response, status=200):
    assert response.status_code == status, response.text[:1000]
    return response.json()


def account(client):
    suffix = uuid4().hex[:12]
    email = f"fablis-{suffix}@example.com"
    password = "Local-smoke-password-123!"
    checked(
        client.post(
            "/auth/register",
            json={
                "email": email,
                "password": password,
                "display_name": "Specification smoke",
            },
        ),
        201,
    )
    token = None
    for _ in range(20):
        messages = httpx.get("http://localhost:8025/api/v1/messages").json()["messages"]
        for message in messages:
            if any(to["Address"] == email for to in message["To"]):
                text = httpx.get("http://localhost:8025/api/v1/message/" + message["ID"]).json()[
                    "Text"
                ]
                token = re.search(r"token=([A-Za-z0-9_-]+)", text).group(1)
                break
        if token:
            break
        time.sleep(0.2)
    assert token, "Verification email was not delivered"
    checked(client.post("/auth/email/verify", json={"token": token}))
    checked(client.post("/auth/login", json={"email": email, "password": password}))
    client.headers["X-CSRF-Token"] = client.cookies["dl_csrf"]
    return suffix


def workspace_project(client, suffix):
    workspace = checked(
        client.post(
            "/workspaces",
            json={
                "name": "Specification verification",
                "slug": "spec-" + suffix,
            },
        ),
        201,
    )
    project = checked(
        client.post(
            f"/workspaces/{workspace['id']}/projects",
            json={
                "name": "Reference planning",
                "description": "Spec integration test",
            },
        ),
        201,
    )
    return workspace, project


def test_authentication_and_workspace_isolation():
    with httpx.Client(base_url=os.environ["FABLIS_TEST_URL"], timeout=30) as owner:
        workspace, project = workspace_project(owner, account(owner))
        assert checked(owner.get("/workspaces"))["items"][0]["id"] == workspace["id"]
        assert checked(owner.get("/projects/" + project["id"]))["name"] == "Reference planning"
        project_list = checked(owner.get(f"/workspaces/{workspace['id']}/projects"))
        assert project_list["items"][0]["id"] == project["id"]
        assert checked(owner.get(f"/workspaces/{workspace['id']}/jobs"))["items"] == []
        with httpx.Client(base_url=os.environ["FABLIS_TEST_URL"], timeout=30) as other:
            account(other)
            assert other.get("/projects/" + project["id"]).status_code == 404
            assert other.get("/workspaces/" + workspace["id"] + "/jobs").status_code == 404
        owner.headers.pop("X-CSRF-Token")
        assert (
            owner.post(
                f"/workspaces/{workspace['id']}/projects", json={"name": "Blocked"}
            ).status_code
            == 403
        )


@pytest.mark.skipif(
    not os.environ.get("FABLIS_LIVE_PLANNER_TEST"), reason="Opt-in required for Groq inference"
)
def test_live_groq_planning():
    with httpx.Client(base_url=os.environ["FABLIS_TEST_URL"], timeout=60) as client:
        suffix = account(client)
        workspace, project = workspace_project(client, suffix)
        image = Image.new("RGB", (320, 240), "#45586e")
        ImageDraw.Draw(image).rectangle((60, 60, 260, 180), fill="#e8c62a")
        data = io.BytesIO()
        image.save(data, format="PNG")
        raw = data.getvalue()
        upload = checked(
            client.post(
                f"/projects/{project['id']}/assets/uploads",
                json=[
                    {
                        "filename": "rectangle.png",
                        "mime": "image/png",
                        "bytes": len(raw),
                        "sha256": hashlib.sha256(raw).hexdigest(),
                    }
                ],
            ),
            201,
        )["items"][0]
        assert (
            httpx.put(
                upload["upload_url"], content=raw, headers={"Content-Type": "image/png"}
            ).status_code
            == 200
        )
        asset = checked(client.post(f"/assets/{upload['asset_id']}/complete"))
        assert asset["status"] == "ready"
        request = {
            "prompt": "Create 4 classification images of yellow rectangles "
            "using only procedural_cv "
            "brightness and contrast variations of this reference. One class: yellow "
            "rectangle. No damage, no multiview, no questions needed.",
            "reference_asset_ids": [asset["id"]],
            "overrides": {
                "target_count": 4,
                "label_type": "classification",
                "quality_level": "fast",
            },
        }
        job = checked(
            client.post(
                f"/projects/{project['id']}/jobs", json=request, headers={"Idempotency-Key": suffix}
            ),
            201,
        )
        repeated = checked(
            client.post(
                f"/projects/{project['id']}/jobs", json=request, headers={"Idempotency-Key": suffix}
            ),
            201,
        )
        assert repeated["id"] == job["id"]

        def wait():
            for _ in range(120):
                detail = checked(client.get("/jobs/" + job["id"]))
                if detail["state"] != "planning":
                    return detail
                time.sleep(1)
            pytest.fail("Planner did not complete")

        detail = wait()
        assert detail["state"] in {"plan_ready", "needs_input"}, detail.get("error")
        plan = detail["current_plan"]
        assert plan["task_spec"]["label_type"] == "classification"
        assert plan["task_spec"]["target_count"] == 4
        assert plan["understanding"]["summary"] and plan["stages"]
        assert plan["estimates"]["basis"] in {"defaults", "history"}
        assert plan["estimates"]["credits"]["low"] <= plan["estimates"]["credits"]["high"]
        checked(
            client.post(
                f"/jobs/{job['id']}/plan/revise",
                json={
                    "instruction": "Change target to 6 classification images. "
                    "Keep the CPU variation adapter.",
                },
            ),
            202,
        )
        detail = wait()
        assert detail["current_plan"]["version"] == 2, detail.get("error")
        assert detail["current_plan"]["task_spec"]["target_count"] == 6
        assert client.post(f"/jobs/{job['id']}/plans/1/approve", json={}).status_code == 409
