"""Deterministic worker tests; PostgreSQL/MinIO checks are explicitly opt-in."""

import asyncio
import hashlib
import io
import json
import os
import time
from uuid import UUID, uuid4, uuid5

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.core.settings import get_settings
from app.main import app
from app.platform.generation import gpu
from app.platform.identity.security import Db, current_user
from app.platform.persistence import storage
from app.platform.persistence.database import factory, one, query, set_tenant
from gpu_worker import PullWorker


def test_explicit_review_requires_all_criteria_and_cannot_override_hard_failures(stack):
    client, (wid, _), sql, _, _, seed = stack
    ids = seed(wid)
    image, category = uuid4(), uuid4()
    sql(wid, "UPDATE jobs SET state='preview_ready' WHERE id=:id RETURNING id", id=ids["job"])
    sql(
        wid,
        """INSERT INTO job_classes(id,workspace_id,job_id,name,kind)
        VALUES (:id,:wid,:job,'fixture_class','object') RETURNING id""",
        id=category,
        wid=wid,
        job=ids["job"],
    )
    sql(
        wid,
        """INSERT INTO images(id,workspace_id,job_id,stage_run_id,origin,storage_key,
        width,height,byte_size,sha256,params,status,is_preview) VALUES
        (:id,:wid,:job,:run,'generated',:key,80,80,100,:sha,CAST(:params AS jsonb),'review',true)
        RETURNING id""",
        id=image,
        wid=wid,
        job=ids["job"],
        run=ids["run"],
        key=f"{wid}/contract-fixture.png",
        sha=b"x" * 32,
        params=json.dumps(
            {"visual_requirements": [{"id": "subject", "description": "Contract fixture only"}]}
        ),
    )
    sql(
        wid,
        """INSERT INTO labels(id,workspace_id,job_id,image_id,class_id,type,source)
        VALUES (:id,:wid,:job,:image,:class,'classification','human') RETURNING id""",
        id=uuid4(),
        wid=wid,
        job=ids["job"],
        image=image,
        **{"class": category},
    )
    for check, outcome in [("V01", "pass"), ("V12", "pass"), ("S01", "warn"), ("V14", "error")]:
        sql(
            wid,
            """INSERT INTO verification_results(workspace_id,job_id,image_id,check_id,
            check_version,outcome,details) VALUES (:wid,:job,:image,:check,3,
            CAST(:outcome AS check_outcome),'{"source": "CONTRACT FIXTURE, NOT INFERENCE"}')
            RETURNING id""",
            wid=wid,
            job=ids["job"],
            image=image,
            check=check,
            outcome=outcome,
        )
    path = f"/api/v1/images/{image}/decision"
    assert client.patch(path, json={"decision": "accepted"}).status_code == 409
    review = {
        "decision": "accepted",
        "reviewed_requirements": ["subject"],
        "content_safe": True,
        "review_note": "Contract fixture authorization check, not a real image quality review",
    }
    assert client.patch(path, json={**review, "reviewed_requirements": []}).status_code == 422
    assert client.patch(path, json={**review, "review_note": " " * 12}).status_code == 422
    result = client.patch(path, json=review)
    assert result.status_code == 200, result.text
    evidence = sql(
        wid,
        """SELECT details FROM verification_results WHERE image_id=:id AND check_id='S01'
        ORDER BY created_at DESC,id DESC LIMIT 1""",
        id=image,
    )["details"]
    assert (
        evidence["source"] == "explicit_user_visual_review"
        and evidence["automatic_inference"] is False
    )
    sql(
        wid,
        """INSERT INTO verification_results(workspace_id,job_id,image_id,check_id,
        check_version,outcome) VALUES (:wid,:job,:image,'V14',3,'fail') RETURNING id""",
        wid=wid,
        job=ids["job"],
        image=image,
    )
    assert client.patch(path, json=review).status_code == 409


def test_quality_review_checks_real_fixture_hashes_cohorts_and_hard_evidence(stack, monkeypatch):
    import hashlib

    from app.platform.management import admin
    from app.platform.verification.quality import implementation_signatures, pipeline_signature

    client, (wid, _), sql, _provision, _signed, seed = stack
    ids = seed(wid)
    basis = {
        "generation_revision": "a" * 40,
        "generation_implementation": implementation_signatures()["worker"],
        "auxiliary": {},
        "verification": {
            "dino_revision": "b" * 40,
            "clip_revision": "c" * 40,
            "implementation_sha256": implementation_signatures()["verifier"],
        },
        "localization": {},
    }

    async def registry(*_):
        return {
            "diffusers_t2i": {
                "validation_basis": basis,
                "operation_contract": {"output_label_types": ["classification"]},
            }
        }

    monkeypatch.setattr(admin, "generator_registry", registry)
    sql(
        wid,
        "UPDATE stage_runs SET finished_at=now(),status='completed',target_outputs=30,"
        "generated_count=30 WHERE id=:id RETURNING id",
        id=ids["run"],
    )
    sql(
        wid,
        "UPDATE gpu_tasks SET status='failed',error='Unused contract fixture task' "
        "WHERE id=:id RETURNING id",
        id=ids["task"],
    )
    category = uuid4()
    sql(
        wid,
        """INSERT INTO job_classes(id,workspace_id,job_id,name,kind,position)
        VALUES (:id,:wid,:job,'fixture_object','object',0) RETURNING id""",
        id=category,
        wid=wid,
        job=ids["job"],
    )
    reviews = []
    for index in range(30):
        iid = uuid4()
        image = Image.new("RGB", (80, 80), "gray")
        ImageDraw.Draw(image).rectangle((8 + index, 8, 60, 60), fill="blue")
        stream = io.BytesIO()
        image.save(stream, format="PNG")
        raw = stream.getvalue()
        digest = hashlib.sha256(raw).hexdigest()
        key = f"{wid}/contract-fixtures/{iid}.png"
        storage.put(key, raw)
        sql(
            wid,
            """INSERT INTO images(id,workspace_id,job_id,stage_run_id,origin,storage_key,
            width,height,byte_size,sha256,params,is_preview,status) VALUES
            (:id,:wid,:job,:run,'generated',:key,80,80,:size,:sha,
            CAST(:params AS jsonb),true,'review') RETURNING id""",
            id=iid,
            wid=wid,
            job=ids["job"],
            run=ids["run"],
            key=key,
            size=len(raw),
            sha=bytes.fromhex(digest),
            params=json.dumps(
                {
                    "pipeline_signature": pipeline_signature(),
                    "worker_evidence": {
                        "model_revision": "a" * 40,
                        "worker_implementation_sha256": basis["generation_implementation"],
                        "auxiliary_revisions": {},
                        "basis": "CONTRACT FIXTURE, NOT INFERENCE",
                    },
                }
            ),
        )
        sql(
            wid,
            """INSERT INTO labels(id,workspace_id,job_id,image_id,class_id,type,source)
            VALUES (:id,:wid,:job,:image,:class,'classification','detector') RETURNING id""",
            id=uuid4(),
            wid=wid,
            job=ids["job"],
            image=iid,
            **{"class": category},
        )
        for check in ("V01", "V12", "V14", "S01", "V09"):
            sql(
                wid,
                """INSERT INTO verification_results(workspace_id,job_id,image_id,check_id,
                check_version,outcome,details) VALUES (:wid,:job,:image,:check,3,'pass',
                CAST(:evidence AS jsonb)) RETURNING id""",
                wid=wid,
                job=ids["job"],
                image=iid,
                check=check,
                evidence=json.dumps(
                    {"source": "CONTRACT FIXTURE, NOT INFERENCE", "models": basis["verification"]}
                    if check == "V09"
                    else {"source": "CONTRACT FIXTURE, NOT INFERENCE"}
                ),
            )
        reviews.append({"image_id": str(iid), "artifact_sha256": digest, "human_met": True})
    body = {
        "adapter_id": "diffusers_t2i",
        "label_type": "classification",
        "rubric": "Synthetic contract fixture for authorization and storage checks only.",
        "reviews": reviews,
        "approved_min_success_rate": 0.9,
        "independent_review": True,
        "thresholds_approved": True,
        "license_reviewed": True,
    }
    path = f"/api/v1/workspaces/{wid}/quality-reviews"
    sql(wid, "UPDATE plans SET task_spec='{}' WHERE id=:id RETURNING id", id=ids["plan"])
    assert client.post(path, json=body).status_code == 422
    sql(
        wid,
        "UPDATE plans SET task_spec=CAST(:spec AS jsonb) WHERE id=:id RETURNING id",
        spec=json.dumps({"label_type": "classification"}),
        id=ids["plan"],
    )
    invalid = {**body, "reviews": [{**reviews[0], "artifact_sha256": "0" * 64}, *reviews[1:]]}
    assert client.post(path, json=invalid).status_code == 422
    assert (
        client.post(path, json={**body, "reviews": reviews[:-1] + [reviews[0]]}).status_code == 422
    )
    result = client.post(path, json=body)
    assert result.status_code == 201, result.text
    assert result.json()["auto_acceptance_validated"] is False
    memory = client.get(f"/api/v1/workspaces/{wid}/workflows")
    assert memory.status_code == 200, memory.text
    assert memory.json()["items"][0]["plan_id"] == str(ids["plan"])
    assert memory.json()["items"][0]["auto_route_validated"] is False
    assert client.delete(path + "/" + result.json()["id"]).status_code == 204
    assert sql(
        wid, "SELECT revoked_at FROM quality_reviews WHERE id=:id", id=UUID(result.json()["id"])
    )["revoked_at"]
    assert client.get(f"/api/v1/workspaces/{wid}/workflows").json()["items"] == []


@pytest.mark.parametrize("kind", ["preview", "plan"])
def test_failed_run_retry_preserves_approved_run_kind(stack, kind):
    client, (wid, _), sql, _, _, seed = stack
    ids = seed(wid)
    sql(
        wid,
        """UPDATE jobs SET state='failed',current_plan_id=:plan
        WHERE id=:job RETURNING id""",
        plan=ids["plan"],
        job=ids["job"],
    )
    path = f"/api/v1/jobs/{ids['job']}/retry"
    assert client.post(path).status_code == 409
    sql(
        wid,
        """INSERT INTO plan_approvals(id,workspace_id,job_id,plan_id,kind,decision,decided_by)
        SELECT :id,:wid,:job,:plan,CAST(:kind AS approval_kind),'approved',created_by
        FROM jobs WHERE id=:job RETURNING id""",
        id=uuid4(),
        wid=wid,
        job=ids["job"],
        plan=ids["plan"],
        kind=kind,
    )
    result = client.post(path)
    assert result.status_code == 202, result.text
    assert result.json()["state"] == ("preview_running" if kind == "preview" else "queued")
    payload = sql(
        wid,
        """SELECT payload FROM task_outbox WHERE job_id=:job AND task_name='run'
        ORDER BY created_at DESC LIMIT 1""",
        job=ids["job"],
    )["payload"]
    assert payload["preview"] is (kind == "preview")


def test_profile_patch_is_scoped_to_current_user_and_validates_fields(stack):
    client, _, _, _, _, _ = stack
    response = client.patch(
        "/api/v1/me", json={"display_name": "  Fixture profile  ", "locale": "en-US"}
    )
    assert response.status_code == 200, response.text
    assert response.json()["display_name"] == "Fixture profile"
    assert response.json()["locale"] == "en-US"
    for invalid in (
        {"display_name": "   "},
        {"email": "other@example.com"},
        {"display_name": None},
        {"avatar_url": "javascript:alert(1)"},
    ):
        assert client.patch("/api/v1/me", json=invalid).status_code == 422


def test_explicit_source_selection_reaches_remote_task_without_inference(stack):
    from app.platform.execution import orchestrator as execution

    _, (wid, _), sql, _, _, seed = stack
    ids = seed(wid)
    sql(wid, "DELETE FROM gpu_tasks WHERE id=:id RETURNING id", id=ids["task"])
    sources = []
    for color in ("red", "navy"):
        asset, image_id = uuid4(), uuid4()
        stream = io.BytesIO()
        Image.new("RGB", (80, 80), color).save(stream, format="PNG")
        raw = stream.getvalue()
        key = f"{wid}/contract-fixtures/{asset}.png"
        storage.put(key, raw)
        sql(
            wid,
            """INSERT INTO assets(id,workspace_id,project_id,storage_key,
            original_filename,mime_type,byte_size,width,height,status,created_by)
            SELECT :id,workspace_id,id,:key,'source.png','image/png',:size,80,80,'ready',created_by
            FROM projects WHERE id=:project RETURNING id""",
            id=asset,
            key=key,
            size=len(raw),
            project=ids["project"],
        )
        sql(
            wid,
            """INSERT INTO images(id,workspace_id,job_id,asset_id,origin,storage_key,
            width,height,byte_size,sha256,status,is_synthetic)
            VALUES (:id,:wid,:job,:asset,'reference',:key,80,80,:size,:sha,'accepted',false)
            RETURNING id""",
            id=image_id,
            wid=wid,
            job=ids["job"],
            asset=asset,
            key=key,
            size=len(raw),
            sha=hashlib.sha256(raw).digest(),
        )
        sources.append(asset)
    sql(
        wid,
        """UPDATE plan_stages SET adapter_id='diffusers_img2img',params=CAST(:params AS jsonb)
        WHERE id=:id RETURNING id""",
        id=ids["stage"],
        params=json.dumps({"source_asset_id": str(sources[1]), "width": 512, "height": 512}),
    )
    asyncio.run(execution.execute(str(wid), str(ids["job"]), preview=True))
    task = sql(wid, "SELECT request FROM gpu_tasks WHERE job_id=:job", job=ids["job"])["request"]
    assert task["source_asset_id"] == str(sources[1])
    with Image.open(io.BytesIO(storage.get(task["image_key"]))) as source:
        assert source.size == (512, 512) and source.getpixel((256, 256)) == (0, 0, 128)


def test_budget_changes_release_excess_reservations_and_reject_terminal_jobs(stack):
    from decimal import Decimal

    client, (wid, _), sql, _, _, seed = stack
    ids = seed(wid)
    sql(
        wid,
        """INSERT INTO credit_ledger(workspace_id,entry_type,amount,balance_after)
        VALUES (:wid,'grant',100,100) RETURNING id""",
        wid=wid,
    )
    sql(
        wid,
        """INSERT INTO credit_ledger(workspace_id,entry_type,amount,balance_after,job_id)
        VALUES (:wid,'hold',-10,90,:job) RETURNING id""",
        wid=wid,
        job=ids["job"],
    )
    sql(
        wid,
        "UPDATE jobs SET credits_spent=2,credits_held=8 WHERE id=:id RETURNING id",
        id=ids["job"],
    )
    path = f"/api/v1/jobs/{ids['job']}/budget"
    response = client.patch(path, json={"budget_cap_credits": 5})
    assert response.status_code == 200, response.text
    assert (
        sql(wid, "SELECT credits_held FROM jobs WHERE id=:id", id=ids["job"])["credits_held"] == 3
    )
    ledger = sql(wid, "SELECT * FROM credit_ledger ORDER BY id DESC LIMIT 1")
    assert ledger["entry_type"] == "release" and ledger["amount"] == 5
    assert ledger["balance_after"] == 95
    response = client.patch(path, json={"budget_cap_credits": 8})
    assert response.status_code == 200, response.text
    assert (
        sql(wid, "SELECT credits_held FROM jobs WHERE id=:id", id=ids["job"])["credits_held"] == 6
    )
    assert sql(wid, "SELECT balance_after FROM credit_ledger ORDER BY id DESC LIMIT 1")[
        "balance_after"
    ] == Decimal(92)
    sql(wid, "UPDATE jobs SET state='completed' WHERE id=:id RETURNING id", id=ids["job"])
    assert client.patch(path, json={"budget_cap_credits": 9}).status_code == 409


def test_reapproval_replaces_hold_and_retains_historical_spend(stack, monkeypatch):
    from app.platform import api

    client, (wid, _), sql, _, _, seed = stack
    ids = seed(wid)

    async def registry(*_):
        return {"diffusers_t2i": {"enabled": True}}

    monkeypatch.setattr(api, "generator_registry", registry)
    sql(
        wid,
        """UPDATE jobs SET state='preview_ready',current_plan_id=:plan,
        budget_cap_credits=5,credits_spent=2,credits_held=3 WHERE id=:job RETURNING id""",
        plan=ids["plan"],
        job=ids["job"],
    )
    sql(
        wid,
        """UPDATE plans SET estimates=CAST(:estimate AS jsonb),
        feasibility=CAST(:feasibility AS jsonb) WHERE id=:id RETURNING id""",
        estimate=json.dumps({"credits": {"low": 3, "high": 8}}),
        feasibility=json.dumps({"rating": "good"}),
        id=ids["plan"],
    )
    sql(
        wid,
        """INSERT INTO credit_ledger(workspace_id,entry_type,amount,balance_after)
        VALUES (:wid,'grant',100,100) RETURNING id""",
        wid=wid,
    )
    sql(
        wid,
        """INSERT INTO credit_ledger(workspace_id,entry_type,amount,balance_after,job_id)
        VALUES (:wid,'hold',-5,95,:job) RETURNING id""",
        wid=wid,
        job=ids["job"],
    )
    result = client.post(f"/api/v1/jobs/{ids['job']}/preview/approve", json={})
    assert result.status_code == 202, result.text
    row = sql(wid, "SELECT * FROM jobs WHERE id=:id", id=ids["job"])
    assert row["credits_held"] == 3 and row["credits_spent"] == 2
    assert row["budget_cap_credits"] == 5
    assert (
        sql(wid, "SELECT balance_after FROM credit_ledger ORDER BY id DESC LIMIT 1")[
            "balance_after"
        ]
        == 95
    )


def test_metrics_snapshot_is_authenticated_and_tenant_scoped(stack):
    client, (wid, other), sql, _, _, seed = stack
    seed(wid)
    response = client.get(f"/api/v1/workspaces/{wid}/metrics/prometheus")
    assert response.status_code == 200, response.text
    assert 'fablis_jobs_by_state{state="preview_running"} 1' in response.text
    assert (
        "fablis_jobs_by_state"
        not in client.get(f"/api/v1/workspaces/{other}/metrics/prometheus").text
    )
    assert response.headers["cache-control"] == "no-store"


def test_oauth_callback_is_browser_bound_single_use_and_restores_internal_page(stack, monkeypatch):
    from urllib.parse import parse_qs, urlparse

    from app.platform.identity import oauth

    client, *_ = stack
    settings = get_settings()
    monkeypatch.setattr(settings, "oauth_google_client_id", "fixture-client")
    monkeypatch.setattr(settings, "oauth_google_client_secret", "fixture-secret")

    async def token(_client, url, **kwargs):
        assert url == oauth.PROVIDERS["google"][1]
        assert kwargs["data"]["code_verifier"]
        return httpx.Response(200, json={"id_token": "mocked"}, request=httpx.Request("POST", url))

    async def identity(provider, client_id, tokens, nonce_hash, _client):
        assert provider == "google" and client_id == "fixture-client" and nonce_hash
        return "fixture-" + uuid4().hex, "oauth-" + uuid4().hex + "@example.com", "OAuth fixture"

    monkeypatch.setattr(httpx.AsyncClient, "post", token)
    monkeypatch.setattr(oauth, "provider_identity", identity)
    start = client.get(
        "/api/v1/auth/oauth/google/start?next=/invite?token=fixture", follow_redirects=False
    )
    assert start.status_code == 302
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    callback = f"/api/v1/auth/oauth/google/callback?code=fixture-code&state={state}"
    response = client.get(callback, follow_redirects=False)
    assert response.status_code == 303, response.text
    assert response.headers["location"].endswith("/invite?token=fixture")
    assert "dl_session" in response.headers.get(
        "set-cookie", ""
    ) or "dl_access" in response.headers.get("set-cookie", "")
    assert client.get(callback, follow_redirects=False).status_code == 403
    assert (
        client.get(
            "/api/v1/auth/oauth/google/start?next=//evil.test", follow_redirects=False
        ).status_code
        == 422
    )


def test_expired_cache_cleanup_keeps_usage_and_live_payloads(stack):
    from app.platform.execution.workers import prune_expired_caches

    _, (wid, _), sql, _, _, seed = stack
    ids = seed(wid)
    old, current = uuid4(), uuid4()
    for identifier, age in [(old, "48 hours"), (current, "1 hour")]:
        sql(
            wid,
            """INSERT INTO inference_records(id,workspace_id,job_id,purpose,evidence,created_at)
            VALUES (:id,:wid,:job,'plan',CAST(:evidence AS jsonb),
                now()-CAST(CAST(:age AS text) AS interval))
            RETURNING id""",
            id=identifier,
            wid=wid,
            job=ids["job"],
            age=age,
            evidence=json.dumps(
                {"status": "ok", "cost": ".001", "tokens": 10, "response": {"private": "fixture"}}
            ),
        )
    asyncio.run(prune_expired_caches())
    expired = sql(wid, "SELECT evidence FROM inference_records WHERE id=:id", id=old)["evidence"]
    assert expired == {"status": "ok", "cost": ".001", "tokens": 10}
    assert (
        "response"
        in sql(wid, "SELECT evidence FROM inference_records WHERE id=:id", id=current)["evidence"]
    )


def test_invitation_is_email_bound_single_use_and_preserves_existing_role(stack, monkeypatch):
    from urllib.parse import parse_qs, urlparse

    from app.platform.identity import auth

    client, (wid, _), sql, *_rest = stack
    sent = []
    monkeypatch.setattr(auth, "send_local_email", lambda *args: sent.append(args))
    owner = sql(
        wid, "SELECT u.* FROM users u JOIN workspaces w ON w.created_by=u.id WHERE w.id=:id", id=wid
    )
    sql(wid, "UPDATE users SET email_verified_at=now() WHERE id=:id RETURNING id", id=owner["id"])
    response = client.post(
        f"/api/v1/workspaces/{wid}/invitations", json={"email": owner["email"], "role": "viewer"}
    )
    assert response.status_code == 201, response.text
    assert "token" not in response.text and len(sent) == 1
    token = parse_qs(urlparse(sent[0][2]).query)["token"][0]
    accepted = client.post(
        "/api/v1/invitations/accept", json={"workspace_id": str(wid), "token": token}
    )
    assert accepted.status_code == 200, accepted.text
    assert (
        client.post(
            "/api/v1/invitations/accept", json={"workspace_id": str(wid), "token": token}
        ).status_code
        == 404
    )
    members = client.get(f"/api/v1/workspaces/{wid}/members").json()["items"]
    assert members[0]["role"] == "owner"


@pytest.mark.parametrize("format", ["yolo", "coco"])
@pytest.mark.parametrize("label_type", ["bbox", "mask"])
@pytest.mark.parametrize("negative", [False, True])
def test_spatial_label_versions_and_real_archive_roundtrip(stack, format, label_type, negative):
    import base64
    import hashlib
    import zipfile

    from app.platform.execution.orchestrator import build_export

    client, (wid, _), sql, _, _, seed = stack
    ids = seed(wid)
    iid, cid = uuid4(), uuid4()
    key = f"{wid}/test-fixtures/{iid}.png"
    image = Image.new("RGB", (80, 80), "gray")
    ImageDraw.Draw(image).rectangle((10, 10, 30, 40), fill="blue")
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    raw = stream.getvalue()
    storage.put(key, raw)
    sql(
        wid,
        "UPDATE jobs SET state='completed',current_plan_id=approved_plan_id "
        "WHERE id=:id RETURNING id",
        id=ids["job"],
    )
    sql(
        wid,
        "UPDATE plans SET task_spec=CAST(:task AS jsonb) WHERE id=:id RETURNING id",
        id=ids["plan"],
        task=json.dumps(
            {"label_type": label_type, "classes": [{"name": "fixture_object"}], "target_count": 1}
        ),
    )
    sql(wid, "UPDATE stage_runs SET run_kind='full' WHERE id=:id RETURNING id", id=ids["run"])
    sql(
        wid,
        """INSERT INTO job_classes(id,workspace_id,job_id,name,kind,position)
        VALUES (:id,:wid,:jid,'fixture_object','object',3) RETURNING id""",
        id=cid,
        wid=wid,
        jid=ids["job"],
    )
    sql(
        wid,
        """INSERT INTO images(id,workspace_id,job_id,stage_run_id,origin,storage_key,
        width,height,byte_size,sha256,is_preview,status) VALUES
        (:id,:wid,:jid,:run,'generated',:key,80,80,:size,:sha,false,'review') RETURNING id""",
        id=iid,
        wid=wid,
        jid=ids["job"],
        run=ids["run"],
        key=key,
        size=len(raw),
        sha=hashlib.sha256(raw).digest(),
    )
    body = {
        "reason": "Correct two visible fixture objects",
        "labels": [
            {"class_id": str(cid), "type": label_type, "box": box}
            for box in ([0.1, 0.1, 0.3, 0.4], [0.6, 0.2, 0.2, 0.5])
        ],
    }
    if negative:
        cid = uuid4()
        sql(
            wid,
            """INSERT INTO job_classes(id,workspace_id,job_id,name,kind,position,is_negative)
            VALUES (:id,:wid,:jid,'empty','object',4,true) RETURNING id""",
            id=cid,
            wid=wid,
            jid=ids["job"],
        )
        body = {
            "reason": "Human confirms no target objects in fixture",
            "labels": [{"class_id": str(cid), "type": "classification"}],
        }
    if label_type == "mask" and not negative:
        for annotation in body["labels"]:
            mask = Image.new("L", (80, 80))
            x, y, w, h = annotation["box"]
            ImageDraw.Draw(mask).rectangle(
                (round(x * 80), round(y * 80), round((x + w) * 80) - 1, round((y + h) * 80) - 1),
                fill=255,
            )
            buffer = io.BytesIO()
            mask.save(buffer, format="PNG")
            annotation["mask_png"] = base64.b64encode(buffer.getvalue()).decode()
    response = client.put(f"/api/v1/images/{iid}/labels", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["label_version"] == 1
    response = client.put(f"/api/v1/images/{iid}/labels", json=body)
    assert response.status_code == 200 and response.json()["label_version"] == 2
    labels = client.get(f"/api/v1/images/{iid}").json()["labels"]
    assert len(labels) == (2 if negative else 4)
    assert sum(label["is_current"] for label in labels) == (1 if negative else 2)
    # Annotation corrections cannot manufacture safety or semantic evidence.
    assert (
        client.patch(f"/api/v1/images/{iid}/decision", json={"decision": "accepted"}).status_code
        == 409
    )
    for check in ("V01", "V12", "V14", "S01"):
        sql(
            wid,
            """INSERT INTO verification_results(workspace_id,job_id,image_id,check_id,
            check_version,outcome,details) VALUES (:wid,:jid,:iid,:check,1,'pass',
            '{"source":"synthetic contract fixture, not inference"}') RETURNING id""",
            wid=wid,
            jid=ids["job"],
            iid=iid,
            check=check,
        )
    decision = client.patch(f"/api/v1/images/{iid}/decision", json={"decision": "accepted"})
    assert decision.status_code == 200, decision.text
    summary = client.get(f"/api/v1/jobs/{ids['job']}/report").json()["summary"]
    assert summary["generated"] == 1 and summary["accepted"] == 1
    result = client.post(f"/api/v1/jobs/{ids['job']}/exports", json={"format": format})
    assert result.status_code == 202, result.text
    eid = result.json()["id"]
    asyncio.run(build_export(str(wid), str(ids["job"]), eid))
    export = sql(wid, "SELECT * FROM exports WHERE id=:id", id=UUID(eid))
    assert export["status"] == "ready", export.get("error")
    with zipfile.ZipFile(io.BytesIO(storage.get(export["storage_key"]))) as archive:
        assert len(archive.namelist()) == len(set(archive.namelist()))
        manifest = json.loads(archive.read("manifest.json"))
        assert len(manifest["images"]) == 1 and manifest["classes"][0]["id"] == 0
        entry = manifest["images"][0]
        assert hashlib.sha256(archive.read(entry["path"])).hexdigest() == entry["sha256"]
        if format == "yolo":
            label_file = next(n for n in archive.namelist() if n.endswith(".txt"))
            lines = archive.read(label_file).decode().splitlines()
            assert len(lines) == (0 if negative else 2) and all(
                line.startswith("0 ") for line in lines
            )
        else:
            documents = [
                json.loads(archive.read(f"annotations/{split}.json"))
                for split in ("train", "val", "test")
            ]
            document = next(d for d in documents if d["images"])
            assert len(document["annotations"]) == (0 if negative else 2)
            assert type(document["images"][0]["id"]) is int
            if not negative:
                assert {a["image_id"] for a in document["annotations"]} == {
                    document["images"][0]["id"]
                }
            if label_type == "mask":
                assert all(
                    a["area"] == sum(a["segmentation"]["counts"][1::2])
                    for a in document["annotations"]
                )
            if os.environ.get("FABLIS_STANDARD_EXPORT_LOADERS"):
                import tempfile
                from pathlib import Path

                from pycocotools import mask as mask_utils
                from pycocotools.coco import COCO

                with tempfile.TemporaryDirectory() as folder:
                    annotation_file = Path(folder) / "annotations.json"
                    annotation_file.write_text(json.dumps(document))
                    dataset = COCO(str(annotation_file))
                    assert len(dataset.getImgIds()) == 1
                    if label_type == "mask":
                        for annotation in dataset.anns.values():
                            decoded = mask_utils.decode(dataset.annToRLE(annotation))
                            assert (
                                decoded.shape == (80, 80)
                                and int(decoded.sum()) == annotation["area"]
                            )


def test_sdxl_startup_uses_current_vae_api_without_gpu_or_downloads(monkeypatch):
    import sys
    from types import SimpleNamespace

    from gpu_worker import sdxl_generator

    calls = []
    pipeline = SimpleNamespace(
        vae=SimpleNamespace(enable_slicing=lambda: calls.append("vae_slicing")),
        enable_model_cpu_offload=lambda: calls.append("offload"),
    )
    factory = SimpleNamespace(from_pretrained=lambda *a, **kw: pipeline)
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: True), float16="fixture_fp16",
    ))
    monkeypatch.setitem(sys.modules, "diffusers", SimpleNamespace(
        AutoPipelineForText2Image=factory, AutoPipelineForImage2Image=factory,
        AutoPipelineForInpainting=factory,
    ))
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(
        model_info=lambda *a: SimpleNamespace(sha="a" * 40),
    ))
    monkeypatch.setenv("FABLIS_ENABLE_IP_ADAPTER", "false")
    monkeypatch.setenv("FABLIS_ENABLE_CONTROLNET", "false")
    generate = sdxl_generator()
    assert calls == ["offload", "vae_slicing"]
    assert generate.operations == ["text_to_image", "image_to_image", "inpaint"]


def test_notebook_worker_uses_the_server_signature_contract():
    calls = []

    def transport(request):
        calls.append(request)
        expected = gpu.signature(
            "test-token",
            request.headers["X-Worker-Timestamp"],
            request.headers["X-Worker-Nonce"],
            "POST",
            request.url.path,
            request.content,
        )
        assert request.headers["X-Worker-Signature"] == expected
        return httpx.Response(200, json={"task": None})

    worker = PullWorker("https://example.test/api/v1", "test-token", lambda *_: b"")
    worker.client.close()
    worker.client = httpx.Client(transport=httpx.MockTransport(transport))
    assert worker.once() is False
    assert str(calls[0].url) == "https://example.test/api/v1/internal/gpu/claim"
    worker.close()


def test_remote_notebook_requires_https():
    with pytest.raises(ValueError, match="HTTPS"):
        PullWorker("http://example.test/api/v1", "secret", lambda *_: b"")


def test_worker_oom_is_actionable_permanent_and_does_not_leak_exception_text():
    from gpu_worker import failure_status

    result = failure_status(RuntimeError("CUDA out of memory: private-path/secret"))
    assert result == {"status": "permanent_error", "error_code": "worker_out_of_memory"}
    assert "secret" not in json.dumps(result)
    assert failure_status(httpx.ReadTimeout("unreachable"))["status"] == "transient_error"
    response = httpx.Response(400, request=httpx.Request("POST", "https://example.test"))
    assert (
        failure_status(
            httpx.HTTPStatusError("bad input", request=response.request, response=response)
        )["status"]
        == "permanent_error"
    )


@pytest.fixture
def stack(monkeypatch):
    if not os.environ.get("FABLIS_DATABASE_TESTS"):
        pytest.skip("Set FABLIS_DATABASE_TESTS=1 for local PostgreSQL/MinIO tests")
    settings = get_settings()
    monkeypatch.setattr(settings, "gpu_enabled", True)
    monkeypatch.setattr(
        settings, "s3_endpoint", os.environ.get("FABLIS_TEST_S3_ENDPOINT", "http://localhost:9000")
    )
    storage.client.cache_clear()
    user = uuid4()
    workspaces = [uuid4(), uuid4()]

    async def seed():
        async with factory()() as db, db.begin():
            await query(
                db,
                "INSERT INTO users(id,email,display_name) VALUES (:id,:email,'GPU test')",
                id=user,
                email=f"gpu-{user}@example.com",
            )
            for wid in workspaces:
                await set_tenant(db, wid)
                await query(
                    db,
                    """INSERT INTO workspaces(id,name,slug,created_by)
                    VALUES (:wid,'GPU integration',:slug,:user)""",
                    wid=wid,
                    slug="gpu-" + str(wid),
                    user=user,
                )
                await query(
                    db,
                    """INSERT INTO workspace_members(workspace_id,user_id,role)
                    VALUES (:wid,:user,'owner')""",
                    wid=wid,
                    user=user,
                )

    asyncio.run(seed())

    async def actor(db: Db):
        await query(db, "SELECT set_config('app.user_id',:id,true)", id=str(user))
        return {"id": user}

    app.dependency_overrides[current_user] = actor
    client = TestClient(app)

    def sql(tenant_id, statement, **params):
        async def run():
            async with factory()() as db, db.begin():
                await set_tenant(db, tenant_id)
                return await one(db, statement, **params)

        return asyncio.run(run())

    def token(wid):
        result = client.post(
            f"/api/v1/workspaces/{wid}/gpu-workers",
            json={"name": "Deterministic test worker", "models": list(settings.gpu_allowed_models)},
        )
        assert result.status_code == 201, result.text
        return result.json()

    def signed(token, path, body=None, timestamp=None, nonce=None):
        data = json.dumps(body or {}).encode()
        timestamp, nonce = timestamp or int(time.time()), nonce or uuid4()
        return client.post(
            path,
            content=data,
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
                "X-Worker-Timestamp": str(timestamp),
                "X-Worker-Nonce": str(nonce),
                "X-Worker-Signature": gpu.signature(token, timestamp, nonce, "POST", path, data),
            },
        )

    def task(wid):
        identifiers = {name: uuid4() for name in ("project", "job", "plan", "stage", "run")}

        async def seed_task():
            async with factory()() as db, db.begin():
                await set_tenant(db, wid)
                await query(
                    db,
                    """INSERT INTO projects(id,workspace_id,name,created_by)
                    VALUES (:project,:wid,'GPU test',:user)""",
                    project=identifiers["project"],
                    wid=wid,
                    user=user,
                )
                await query(
                    db,
                    """INSERT INTO jobs(id,workspace_id,project_id,created_by,title,
                    prompt,state,budget_cap_credits,credits_held) VALUES (:job,:wid,:project,
                    :user,'GPU test','A yellow rectangle','preview_running',10,10)""",
                    job=identifiers["job"],
                    wid=wid,
                    project=identifiers["project"],
                    user=user,
                )
                await query(
                    db,
                    """INSERT INTO plans(id,workspace_id,job_id,version,task_spec,
                    understanding,feasibility,estimates,expires_at) VALUES (:plan,:wid,:job,1,
                    '{"label_type":"classification"}','{}','{}','{}',now()+interval '1 hour')""",
                    plan=identifiers["plan"],
                    wid=wid,
                    job=identifiers["job"],
                )
                await query(
                    db,
                    "UPDATE jobs SET approved_plan_id=:plan WHERE id=:job",
                    plan=identifiers["plan"],
                    job=identifiers["job"],
                )
                await query(
                    db,
                    """INSERT INTO plan_stages(id,workspace_id,plan_id,stage_index,
                    type,name,adapter_id,target_outputs) VALUES (:stage,:wid,:plan,0,'create',
                    'SDXL','diffusers_t2i',1)""",
                    stage=identifiers["stage"],
                    wid=wid,
                    plan=identifiers["plan"],
                )
                await query(
                    db,
                    """INSERT INTO stage_runs(id,workspace_id,job_id,plan_stage_id,
                    stage_index,run_kind,status,target_outputs) VALUES (:run,:wid,:job,:stage,0,
                    'preview','running',1)""",
                    run=identifiers["run"],
                    wid=wid,
                    job=identifiers["job"],
                    stage=identifiers["stage"],
                )
                job = await one(db, "SELECT * FROM jobs WHERE id=:id", id=identifiers["job"])
                stage = await one(
                    db, "SELECT * FROM plan_stages WHERE id=:id", id=identifiers["stage"]
                )
                run = {"id": identifiers["run"]}
                image_id = uuid5(identifiers["run"], "0")
                assert await gpu.generation(db, job, stage, run, image_id, 0, True) is None
                return uuid5(image_id, "gpu-generation-v1")

        identifiers["task"] = asyncio.run(seed_task())
        return identifiers

    yield client, workspaces, sql, token, signed, task
    client.close()
    app.dependency_overrides.pop(current_user, None)

    async def cleanup():
        async with factory()() as db, db.begin():
            retained = False
            for wid in workspaces:
                await set_tenant(db, wid)
                await query(db, "DELETE FROM task_outbox WHERE workspace_id=:id", id=wid)
                if await one(db, "SELECT id FROM credit_ledger LIMIT 1"):
                    # Financial history is append-only. Archive ledger-backed fixtures
                    # instead of weakening production constraints for test cleanup.
                    await query(db, "UPDATE workspaces SET deleted_at=now() WHERE id=:id", id=wid)
                    retained = True
                else:
                    await query(db, "DELETE FROM workspaces WHERE id=:id", id=wid)
            if not retained:
                await query(db, "DELETE FROM users WHERE id=:id", id=user)

    asyncio.run(cleanup())
    storage.client.cache_clear()


def test_leases_isolation_recovery_and_idempotent_completion(stack, monkeypatch):
    client, (wid, other), sql, provision, signed, seed_task = stack
    owner, outsider = provision(wid), provision(other)
    ids = seed_task(wid)
    claim_path = "/api/v1/internal/gpu/claim"
    assert signed(outsider["token"], claim_path).json() == {"task": None}
    nonce = uuid4()
    response = signed(owner["token"], claim_path, nonce=nonce)
    assert response.status_code == 200, response.text
    task = response.json()["task"]
    assert task["id"] == str(ids["task"])
    assert signed(owner["token"], claim_path, nonce=nonce).status_code == 409
    assert signed(owner["token"], claim_path).json()["task"] is None
    assert signed(owner["token"], claim_path, timestamp=int(time.time()) - 120).status_code == 401
    path = "/api/v1/internal/gpu/tasks/" + task["id"]
    assert (
        signed(owner["token"], path + "/heartbeat", {"lease_id": task["lease_id"]}).status_code
        == 200
    )
    assert (
        signed(outsider["token"], path + "/heartbeat", {"lease_id": task["lease_id"]}).status_code
        == 409
    )
    sql(
        wid,
        "UPDATE gpu_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=:id RETURNING id",
        id=ids["task"],
    )
    replacement = signed(owner["token"], claim_path).json()["task"]
    assert replacement["lease_id"] != task["lease_id"]
    assert (
        signed(owner["token"], path + "/complete", {"lease_id": task["lease_id"]}).status_code
        == 409
    )
    lease = {"lease_id": replacement["lease_id"]}
    assert signed(owner["token"], path + "/complete", lease).status_code == 422
    image = Image.new("RGB", (80, 80), "navy")
    ImageDraw.Draw(image).rectangle((20, 20, 60, 60), fill="yellow")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    storage.put("test-reference", buffer.getvalue())
    upload = httpx.put(
        replacement["upload_url"], content=buffer.getvalue(), headers={"Content-Type": "image/png"}
    )
    assert upload.status_code == 200
    assert signed(owner["token"], path + "/complete", lease).json()["status"] == "completed"
    assert signed(owner["token"], path + "/complete", lease).json()["status"] == "completed"
    assert (
        sql(
            wid,
            "SELECT count(*) AS n FROM task_outbox WHERE job_id=:id AND task_name='run'",
            id=ids["job"],
        )["n"]
        == 1
    )
    sql(
        wid,
        """INSERT INTO job_classes(id,workspace_id,job_id,name,kind)
        VALUES (:id,:wid,:jid,'rectangle','object') RETURNING id""",
        id=uuid4(),
        wid=wid,
        jid=ids["job"],
    )
    asset_id = uuid4()
    sql(
        wid,
        """INSERT INTO assets(id,workspace_id,project_id,storage_key,
        original_filename,mime_type,byte_size,created_by,status)
        SELECT :id,workspace_id,id,'test-reference','reference.png','image/png',100,created_by,
        'ready' FROM projects WHERE id=:project RETURNING id""",
        id=asset_id,
        project=ids["project"],
    )
    sql(
        wid,
        """INSERT INTO images(id,workspace_id,job_id,asset_id,origin,storage_key,width,height,
        byte_size,sha256,is_synthetic,status) VALUES (:id,:wid,:jid,:asset,
        'reference','test-reference',
        80,80,100,:sha,false,'accepted') RETURNING id""",
        id=uuid4(),
        asset=asset_id,
        wid=wid,
        jid=ids["job"],
        sha=b"a" * 32,
    )
    sql(
        wid,
        """INSERT INTO credit_ledger(workspace_id,entry_type,amount,balance_after,job_id)
        VALUES (:wid,'hold',-10,90,:jid) RETURNING id""",
        wid=wid,
        jid=ids["job"],
    )
    from app.platform.execution import orchestrator as execution

    async def classify(*_args):
        return {"class_name": "rectangle", "confidence": 0.99, "safe": True}

    monkeypatch.setattr(execution, "label_image", classify)
    asyncio.run(execution.execute(str(wid), str(ids["job"]), preview=True))
    result = sql(
        wid, "SELECT state,credits_spent,credits_held FROM jobs WHERE id=:id", id=ids["job"]
    )
    assert result["state"] == "preview_ready"
    assert result["credits_spent"] == 1 and result["credits_held"] == 0
    asyncio.run(execution.execute(str(wid), str(ids["job"]), preview=True))
    assert (
        sql(
            wid,
            "SELECT count(*) AS n FROM images WHERE job_id=:id AND origin='generated'",
            id=ids["job"],
        )["n"]
        == 1
    )
    assert (
        sql(
            wid,
            "SELECT count(*) AS n FROM credit_ledger WHERE job_id=:id AND entry_type='debit'",
            id=ids["job"],
        )["n"]
        == 1
    )
    response = client.delete(f"/api/v1/workspaces/{wid}/gpu-workers/{owner['id']}")
    assert response.status_code == 204
    assert signed(owner["token"], claim_path).status_code == 401


@pytest.mark.parametrize("mode", ["repair", "budget", "missing_verifier", "reference_free"])
def test_refinement_loop_stops_at_evidence_budget_or_missing_verifier(stack, monkeypatch, mode):
    """Exercise orchestration with fixture pixels; no model or remote worker is called."""
    from app.platform.execution import orchestrator as execution

    _, (wid, _), sql, _, _, seed_task = stack
    ids = seed_task(wid)
    key = f"test-refinement/{wid}/reference.png"
    samples = []
    for color in ("yellow", "cyan"):
        image = Image.new("RGB", (80, 80), "navy")
        ImageDraw.Draw(image).rectangle((20, 20, 60, 60), fill=color)
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        samples.append(buffer.getvalue())
    storage.put(key, samples[0])
    asset = uuid4()
    sql(
        wid,
        """INSERT INTO assets(id,workspace_id,project_id,storage_key,
        original_filename,mime_type,byte_size,created_by,status)
        SELECT :asset,workspace_id,id,:key,'fixture.png','image/png',100,created_by,
        'ready' FROM projects WHERE id=:project RETURNING id""",
        asset=asset,
        key=key,
        project=ids["project"],
    )
    sql(
        wid,
        """INSERT INTO images(id,workspace_id,job_id,asset_id,origin,storage_key,
        width,height,byte_size,sha256,is_synthetic,status)
        SELECT :id,:wid,:job,:asset,'reference',:key,80,80,100,:sha,false,'accepted'
        WHERE :with_reference
        RETURNING id""",
        id=uuid4(),
        wid=wid,
        job=ids["job"],
        asset=asset,
        key=key,
        sha=b"r" * 32,
        with_reference=mode != "reference_free",
    )
    sql(
        wid,
        """INSERT INTO job_classes(id,workspace_id,job_id,name,kind)
        VALUES (:id,:wid,:job,'rectangle','object') RETURNING id""",
        id=uuid4(),
        wid=wid,
        job=ids["job"],
    )
    params = {
        "classes": ["rectangle"],
        "visual_requirements": [
            {
                "id": "pattern",
                "description": "Visible pattern",
                "positive_prompt": "rectangle with visible pattern",
                "negative_prompt": "rectangle without pattern",
                "hard": True,
            }
        ],
        "refinement": {"enabled": True, "max_rounds": 2, "max_extra_candidates": 2},
    }
    sql(
        wid,
        "UPDATE plan_stages SET params=CAST(:params AS jsonb) WHERE id=:id RETURNING id",
        params=json.dumps(params),
        id=ids["stage"],
    )
    cap = 1 if mode == "budget" else 3
    sql(
        wid,
        """UPDATE jobs SET budget_cap_credits=:cap,credits_held=:cap
        WHERE id=:id RETURNING id""",
        cap=cap,
        id=ids["job"],
    )
    sql(
        wid,
        """INSERT INTO credit_ledger(workspace_id,entry_type,amount,balance_after,job_id)
        VALUES (:wid,'hold',:amount,90,:job) RETURNING id""",
        wid=wid,
        amount=-cap,
        job=ids["job"],
    )

    async def semantic(raw, *_args):
        met = raw == samples[1] or mode == "reference_free"
        return {
            "class_name": "rectangle" if met else None,
            "confidence": 0.99,
            "safe": True,
            "requirements": [
                {
                    "id": "pattern",
                    "met": met,
                    "confidence": 0.99,
                    "observed": "Pattern visible" if met else "No pattern",
                }
            ],
        }

    async def independent(*_args):
        return {
            "outcome": "error"
            if mode == "missing_verifier"
            else "skip"
            if mode == "reference_free"
            else "warn",
            "details": {"clip": {"positive": [0.4], "negative": [0.1]}},
        }

    monkeypatch.setattr(execution, "semantics", semantic)
    monkeypatch.setattr(execution, "independent_checks", independent)

    def complete(index):
        output = f"test-refinement/{wid}/{index}.png"
        storage.put(output, samples[index])
        task = uuid5(uuid5(ids["run"], str(index)), "gpu-generation-v1")
        assert sql(
            wid,
            """UPDATE gpu_tasks SET status='completed',output_key=:key
            WHERE id=:id RETURNING id""",
            key=output,
            id=task,
        )

    complete(0)
    asyncio.run(execution.execute(str(wid), str(ids["job"]), preview=True))
    if mode == "repair":
        queued = sql(
            wid,
            """SELECT request FROM gpu_tasks WHERE job_id=:id
            AND status='queued'""",
            id=ids["job"],
        )
        assert queued and "pattern" in queued["request"]["prompt"].lower()
        complete(1)
        asyncio.run(execution.execute(str(wid), str(ids["job"]), preview=True))
    result = sql(
        wid, "SELECT state,credits_spent,credits_held FROM jobs WHERE id=:id", id=ids["job"]
    )
    assert result["state"] == ("paused_budget" if mode == "budget" else "preview_ready")
    assert result["credits_spent"] == (2 if mode == "repair" else 1)
    assert result["credits_held"] == 0
    if mode == "reference_free":
        row = sql(
            wid,
            """SELECT parent_image_id FROM images
            WHERE stage_run_id=:id AND origin='generated'""",
            id=ids["run"],
        )
        assert row and row["parent_image_id"] is None
    assert sql(wid, "SELECT count(*) AS n FROM gpu_tasks WHERE job_id=:id", id=ids["job"])["n"] == (
        2 if mode == "repair" else 1
    )


def test_reference_free_request_persists_job_without_assets(stack, monkeypatch):
    from app.platform.execution import workers
    from app.platform.shared.contracts import PlannerProposal

    client, (wid, _), sql, _, _, seed_task = stack
    ids = seed_task(wid)
    response = client.post(
        f"/api/v1/projects/{ids['project']}/jobs",
        json={
            "prompt": "Create three classification images of a ceramic cup",
            "overrides": {"target_count": 3, "label_type": "classification"},
        },
    )
    assert response.status_code == 201, response.text
    jid = response.json()["id"]
    assert sql(wid, "SELECT count(*) AS n FROM job_assets WHERE job_id=:id", id=jid)["n"] == 0
    assert (
        sql(
            wid,
            "SELECT count(*) AS n FROM task_outbox WHERE job_id=:id AND task_name='plan'",
            id=jid,
        )["n"]
        == 1
    )

    proposal = PlannerProposal.model_validate(
        {
            "summary": "Create ceramic cups",
            "task_spec": {
                "use_case": "classification",
                "classes": [{"name": "cup"}],
                "label_type": "classification",
                "target_count": 3,
            },
            "stages": [
                {
                    "index": 0,
                    "type": "create",
                    "name": "Cups",
                    "adapter_id": "diffusers_t2i",
                    "target_outputs": 3,
                }
            ],
            "factors": [],
            "policy_allowed": True,
            "reference_analysis": [],
            "visual_requirements": [
                {
                    "id": "cup",
                    "description": "Visible ceramic cup",
                    "positive_prompt": "a ceramic cup",
                    "negative_prompt": "empty scene",
                }
            ],
            "strategy": {"rationale": "New images need no source pixels", "reference_mode": "none"},
            "questions": [
                {
                    "id": "gpu",
                    "text": "Worker offline",
                    "options": ["Reconnect"],
                    "default": "Reconnect",
                    "blocking": True,
                    "kind": "runtime",
                }
            ],
        }
    )
    calls = []

    def propose(*args):
        calls.append(args)
        return proposal, []

    monkeypatch.setattr(workers, "propose", propose)
    asyncio.run(workers.create_plan(str(wid), jid))
    job = sql(wid, "SELECT state,current_plan_id FROM jobs WHERE id=:id", id=jid)
    assert job["state"] == "plan_ready"  # Offline worker is not a semantic question.
    plan = sql(
        wid, "SELECT questions,feasibility FROM plans WHERE id=:id", id=job["current_plan_id"]
    )
    assert plan["questions"] == [] and plan["feasibility"]["blockers"]
    assert len(calls) == 1


def test_graph_persists_a_tenant_scoped_zero_paid_call_plan(stack, monkeypatch):
    from app.platform.execution import workers

    client, (wid, other), sql, _, _, seed_task = stack
    ids = seed_task(wid)
    response = client.post(
        f"/api/v1/projects/{ids['project']}/jobs",
        json={"prompt": "Create 3 classification images of ceramic cups"},
    )
    assert response.status_code == 201
    jid = response.json()["id"]
    settings = get_settings()
    monkeypatch.setattr(settings, "planner_graph_mode", "enabled")
    monkeypatch.setattr(settings, "planner_max_calls", 0)
    monkeypatch.setattr(settings, "planner_api_key", "")
    monkeypatch.setattr(settings, "verifier_url", "")
    monkeypatch.setattr(httpx.Client, "post", lambda *_a, **_kw: pytest.fail("No paid call"))
    asyncio.run(workers.create_plan(str(wid), jid))
    job = sql(wid, "SELECT state,current_plan_id FROM jobs WHERE id=:id", id=jid)
    assert job["state"] == "plan_ready"
    trace = sql(wid, "SELECT route,trace FROM planning_runs WHERE job_id=:id", id=jid)
    assert trace["route"] == "deterministic" and "compile_prompts" in trace["trace"]
    assert sql(other, "SELECT count(*) AS n FROM planning_runs WHERE job_id=:id", id=jid)["n"] == 0
    assert (
        sql(wid, "SELECT count(*) AS n FROM inference_records WHERE job_id=:id", id=jid)["n"] == 0
    )
    original = sql(wid, "SELECT * FROM plans WHERE id=:id", id=job["current_plan_id"])
    clone = client.post(f"/api/v1/jobs/{jid}/clone")
    assert clone.status_code == 201, clone.text
    cloned_id = clone.json()["id"]
    asyncio.run(workers.create_plan(str(wid), cloned_id, template_plan_id=str(original["id"])))
    cloned_job = sql(wid, "SELECT * FROM jobs WHERE id=:id", id=cloned_id)
    cloned_plan = sql(wid, "SELECT * FROM plans WHERE id=:id", id=cloned_job["current_plan_id"])
    assert cloned_plan["task_spec"] == original["task_spec"]
    assert cloned_plan["understanding"]["orchestration"]["template_plan_id"] == str(original["id"])
    assert (
        sql(wid, "SELECT status FROM plans WHERE id=:id", id=original["id"])["status"]
        == original["status"]
    )
    assert (
        sql(wid, "SELECT count(*) AS n FROM inference_records WHERE job_id=:id", id=cloned_id)["n"]
        == 0
    )


def test_inference_reservation_is_durable_across_retries_and_tenant_scoped(stack):
    from app.platform.planning.inference_budget import InferenceBudget, inference_context

    _, (wid, other), sql, _, _, seed_task = stack
    ids = seed_task(wid)
    token = inference_context.set(
        {"workspace_id": str(wid), "job_id": str(ids["job"]), "request_key": str(uuid4())}
    )
    body = {"model": "fixture", "messages": [{"content": "fixture"}], "max_completion_tokens": 50}
    try:
        budget = InferenceBudget(1, 1000)

        async def reserve_under_job_lock():
            from app.platform.integrations.events import locked_job

            async with factory()() as db, db.begin():
                await set_tenant(db, wid)
                await locked_job(db, ids["job"])
                return await asyncio.wait_for(asyncio.to_thread(budget.reserve, body), timeout=8)

        record = asyncio.run(reserve_under_job_lock())
        budget.finish(record, httpx.Response(200, json={"usage": {"total_tokens": 20}}))
        reused = InferenceBudget(1, 1000)
        assert reused.reserve(body)["status"] == "cache_hit" and reused.calls == 0
        with pytest.raises(ValueError, match="Durable inference"):
            InferenceBudget(1, 1000).reserve({**body, "messages": [{"content": "different"}]})
        row = sql(wid, "SELECT evidence FROM inference_records WHERE job_id=:id", id=ids["job"])
        assert row["evidence"]["status"] == "ok" and row["evidence"]["actual_tokens"] == 20
        assert row["evidence"]["cost"] is None
        from app.platform.planning.inference_budget import cached_call, invalidate_response

        invalid = httpx.Response(200, json={"invalid": "fixture"})
        invalid.extensions["fablis_inference_record"] = record
        asyncio.run(invalidate_response(invalid))
        after = sql(wid, "SELECT evidence FROM inference_records WHERE job_id=:id", id=ids["job"])
        assert after["evidence"]["status"] == "invalid_response"
        assert after["evidence"]["actual_tokens"] == 20
        assert (
            asyncio.run(cached_call(inference_context.get(), record["request_fingerprint"])) is None
        )
        assert (
            sql(wid, "SELECT count(*) AS n FROM inference_records WHERE job_id=:id", id=ids["job"])[
                "n"
            ]
            == 1
        )
        assert (
            sql(
                other, "SELECT count(*) AS n FROM inference_records WHERE job_id=:id", id=ids["job"]
            )["n"]
            == 0
        )
    finally:
        inference_context.reset(token)


def test_required_reference_loss_does_not_become_text_only_generation(stack):
    from app.platform.execution import orchestrator as execution

    _, (wid, _), sql, _, _, seed_task = stack
    ids = seed_task(wid)
    sql(
        wid,
        "UPDATE plans SET task_spec=CAST(:spec AS jsonb) WHERE id=:id RETURNING id",
        spec=json.dumps({"label_type": "classification", "references": [str(uuid4())]}),
        id=ids["plan"],
    )
    sql(
        wid,
        "UPDATE plan_stages SET params=CAST(:params AS jsonb) WHERE id=:id RETURNING id",
        params=json.dumps({"visual_requirements": [{"id": "subject"}]}),
        id=ids["stage"],
    )
    sql(
        wid,
        """INSERT INTO credit_ledger(workspace_id,entry_type,amount,balance_after,job_id)
        VALUES (:wid,'hold',-10,90,:job) RETURNING id""",
        wid=wid,
        job=ids["job"],
    )
    asyncio.run(execution.execute(str(wid), str(ids["job"]), preview=True))
    job = sql(wid, "SELECT state,credits_spent FROM jobs WHERE id=:id", id=ids["job"])
    assert job["state"] == "preview_ready" and job["credits_spent"] == 0
    assert (
        sql(
            wid,
            "SELECT count(*) AS n FROM images WHERE job_id=:id AND origin='generated'",
            id=ids["job"],
        )["n"]
        == 0
    )


def test_kaggle_transport_disabled_in_production(stack, monkeypatch):
    client, (wid, _), _, _, _, _ = stack
    monkeypatch.setattr(get_settings(), "environment", "production")
    result = client.post(
        f"/api/v1/workspaces/{wid}/gpu-workers",
        json={"name": "Blocked", "models": list(get_settings().gpu_allowed_models)},
    )
    assert result.status_code == 404


def test_notebook_enrollment_is_single_use_and_rotates_worker_token(stack):
    client, (wid, _), _, provision, signed, _ = stack
    worker = provision(wid)
    response = client.post("/api/v1/internal/gpu/enroll", json={"code": worker["enrollment_code"]})
    assert response.status_code == 200
    session_token = response.json()["token"]
    assert session_token != worker["token"]
    assert (
        client.post(
            "/api/v1/internal/gpu/enroll", json={"code": worker["enrollment_code"]}
        ).status_code
        == 401
    )
    assert signed(worker["token"], "/api/v1/internal/gpu/claim").status_code == 401
    assert signed(session_token, "/api/v1/internal/gpu/claim").status_code == 200


def test_upload_requires_an_active_lease_proof(stack):
    client, (wid, _), sql, provision, signed, seed_task = stack
    worker = provision(wid)
    ids = seed_task(wid)
    task = signed(worker["token"], "/api/v1/internal/gpu/claim").json()["task"]
    body = {
        "workspace_id": str(wid),
        "task_id": task["id"],
        "lease_id": task["lease_id"],
        "proof": task["upload_proof"],
    }
    path = "/api/v1/internal/gpu/uploads/authorize"
    assert client.post(path, json={**body, "proof": "0" * 64}).status_code == 403
    assert client.post(path, json=body).status_code == 200
    sql(
        wid,
        "UPDATE gpu_tasks SET lease_expires_at=now()-interval '1 second' WHERE id=:id RETURNING id",
        id=ids["task"],
    )
    assert client.post(path, json=body).status_code == 403


def test_old_worker_never_claims_an_operation_it_cannot_execute(stack):
    _, (wid, _), sql, provision, signed, seed_task = stack
    worker = provision(wid)
    ids = seed_task(wid)
    sql(
        wid,
        'UPDATE gpu_tasks SET request=request||\'{"operation":"inpaint"}\'::jsonb '
        "WHERE id=:id RETURNING id",
        id=ids["task"],
    )
    path = "/api/v1/internal/gpu/claim"
    assert signed(worker["token"], path).json()["task"] is None
    result = signed(
        worker["token"], path, {"protocol_version": 2, "operations": ["text_to_image", "inpaint"]}
    )
    assert result.status_code == 200
    assert result.json()["task"]["id"] == str(ids["task"])


def test_conditioned_task_transports_real_image_and_mask_pixels_with_exact_parameters(stack):
    import base64

    _, (wid, _), sql, provision, signed, seed_task = stack
    worker = provision(wid)
    ids = seed_task(wid)
    sql(wid, "DELETE FROM gpu_tasks WHERE id=:id RETURNING id", id=ids["task"])
    params = {
        "region": [0.25, 0.25, 0.5, 0.5],
        "region_confirmed": True,
        "width": 512,
        "height": 512,
        "guidance_scale": 9.0,
        "num_inference_steps": 44,
        "strength": 0.6,
    }
    sql(
        wid,
        "UPDATE plan_stages SET adapter_id='diffusers_inpaint',type='edit',"
        "params=CAST(:p AS jsonb) "
        "WHERE id=:id RETURNING id",
        id=ids["stage"],
        p=json.dumps(params),
    )
    source_key = f"{wid}/test/source.png"
    buffer = io.BytesIO()
    Image.new("RGB", (64, 64), "navy").save(buffer, format="PNG")
    storage.put(source_key, buffer.getvalue())

    async def prepare():
        async with factory()() as db, db.begin():
            await set_tenant(db, wid)
            job = await one(db, "SELECT * FROM jobs WHERE id=:id", id=ids["job"])
            stage = await one(db, "SELECT * FROM plan_stages WHERE id=:id", id=ids["stage"])
            await gpu.generation(
                db,
                job,
                stage,
                {"id": ids["run"]},
                uuid5(ids["run"], "0"),
                0,
                True,
                parent={"storage_key": source_key},
            )

    asyncio.run(prepare())
    task = signed(
        worker["token"],
        "/api/v1/internal/gpu/claim",
        {"protocol_version": 2, "operations": ["inpaint"]},
    ).json()["task"]
    request = task["request"]
    from app.platform.planning.planning_intelligence import candidate_seed

    assert request["seed"] == candidate_seed(ids["plan"], 0, 0)
    assert request["candidate_index"] == 0
    assert request["guidance_scale"] == 9 and request["num_inference_steps"] == 44
    assert request["strength"] == 0.6 and request["operation"] == "inpaint"
    assert "image_key" not in request and "mask_key" not in request
    with Image.open(io.BytesIO(base64.b64decode(request["image_base64"]))) as image:
        assert image.size == (512, 512) and image.getpixel((256, 256)) == (0, 0, 128)
    with Image.open(io.BytesIO(base64.b64decode(request["mask_base64"]))) as mask:
        assert mask.getpixel((256, 256)) == 255 and mask.getpixel((0, 0)) == 0
