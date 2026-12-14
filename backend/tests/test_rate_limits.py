"""Offline request-quota and sanitized transition-audit contracts."""

import asyncio
import json
import time
from types import SimpleNamespace
from uuid import uuid4

import jwt
import pytest
from fastapi import HTTPException
from redis.exceptions import ConnectionError as RedisConnectionError

from app.platform.identity import security
from app.platform.integrations import events
from app.platform.shared import rate_limits


def request(path="/api/v1/jobs/fixture", method="GET", headers=None):
    return SimpleNamespace(
        url=SimpleNamespace(path=path), method=method, headers=headers or {}, cookies={}
    )


def limiter(monkeypatch, result=(0, 0), error=None):
    calls = []

    class Connection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def eval(self, *args):
            calls.append(args)
            if error:
                raise error
            return result

    monkeypatch.setattr(rate_limits.Redis, "from_url", lambda *_a, **_kw: Connection())
    monkeypatch.setattr(
        rate_limits,
        "get_settings",
        lambda: SimpleNamespace(
            redis_url="redis://fixture.invalid/0",
            api_requests_per_user_per_minute=600,
            upload_requests_per_user_per_minute=120,
        ),
    )
    return calls


@pytest.mark.parametrize(
    "path", ["/api/v1/projects/fixture/assets/uploads", "/api/v1/assets/fixture/complete"]
)
def test_upload_quota_and_user_quota_are_checked_in_one_atomic_operation(monkeypatch, path):
    user = uuid4()
    calls = limiter(monkeypatch)
    asyncio.run(rate_limits.enforce_authenticated_limit(request(path, "POST"), user))
    script, nkeys, *args = calls[0]
    assert nkeys == 2
    assert args == [
        f"fablis:rate:user:{{{user}}}",
        f"fablis:rate:upload:{{{user}}}",
        600,
        60000,
        120,
        60000,
    ]
    assert "PEXPIRE" in script and "INCR" in script and "PTTL" in script


def test_normal_authenticated_reads_use_only_user_bucket(monkeypatch):
    calls = limiter(monkeypatch)
    asyncio.run(rate_limits.enforce_authenticated_limit(request(), uuid4()))
    assert calls[0][1] == 1 and calls[0][-2:] == (600, 60000)


@pytest.mark.parametrize("bucket", [1, 2])
def test_throttled_response_has_rounded_up_retry_after(monkeypatch, bucket):
    limiter(monkeypatch, result=(bucket, 5001))
    with pytest.raises(HTTPException) as failure:
        asyncio.run(
            rate_limits.enforce_authenticated_limit(
                request("/api/v1/assets/x/complete", "POST"), uuid4()
            )
        )
    assert failure.value.status_code == 429
    assert failure.value.headers["Retry-After"] == "6"
    assert failure.value.detail["code"] == "rate_limit_exceeded"


def test_quota_backend_failure_does_not_fail_open_or_expose_credentials(monkeypatch):
    limiter(monkeypatch, error=RedisConnectionError("redis://private-credential@fixture.invalid"))
    with pytest.raises(HTTPException) as failure:
        asyncio.run(rate_limits.enforce_authenticated_limit(request(), uuid4()))
    assert failure.value.status_code == 503 and failure.value.headers["Retry-After"] == "5"
    assert "private-credential" not in str(failure.value)


@pytest.mark.parametrize("api_key", [False, True])
def test_authenticated_identity_is_limited_once_for_session_and_api_key(monkeypatch, api_key):
    user_id, key_id, workspace_id = uuid4(), uuid4(), uuid4()
    calls = []

    async def check(req, identifier):
        calls.append((req, identifier))

    async def one(*_a, **_kw):
        return {"id": user_id}

    async def query(_db, statement, **_kw):
        identity = {
            "id": str(key_id),
            "workspace_id": str(workspace_id),
            "created_by": str(user_id),
            "scopes": ["jobs:read"],
        }
        return SimpleNamespace(scalar=lambda: identity)

    async def tenant(*_a):
        return None

    monkeypatch.setattr(security, "enforce_authenticated_limit", check)
    signing_key = "unit-fixture-signing-key-with-32-bytes-minimum"
    monkeypatch.setattr(security, "get_settings", lambda: SimpleNamespace(jwt_secret=signing_key))
    monkeypatch.setattr(security, "one", one)
    monkeypatch.setattr(security, "query", query)
    monkeypatch.setattr(security, "set_tenant", tenant)
    token = jwt.encode(
        {
            "sub": str(user_id),
            "sid": str(uuid4()),
            "iat": int(time.time()),
            "exp": int(time.time()) + 60,
        },
        signing_key,
        algorithm="HS256",
    )
    req = request(
        headers={"X-API-Key": "unit-fixture"} if api_key else {"authorization": "Bearer " + token}
    )
    assert asyncio.run(security.current_user(req, None))["id"] == user_id
    assert calls == [(req, user_id)]


@pytest.mark.parametrize("used", [19, 20])
def test_plan_outbox_quota_counts_pending_and_completed_requests_transactionally(monkeypatch, used):
    calls = []

    async def query(_db, statement, **params):
        calls.append((statement, params))

    async def one(_db, statement, **params):
        assert "task_name='plan'" in statement and "published_at" not in statement
        assert "workspace_id=:wid" in statement
        return {"used": used, "retry_after": 17}

    monkeypatch.setattr(events, "query", query)
    monkeypatch.setattr(events, "one", one)
    monkeypatch.setattr(
        events, "get_settings", lambda: SimpleNamespace(plan_creations_per_workspace_per_hour=20)
    )
    if used == 20:
        with pytest.raises(HTTPException) as failure:
            asyncio.run(events.enqueue(None, uuid4(), uuid4(), "plan"))
        assert failure.value.status_code == 429 and failure.value.headers["Retry-After"] == "17"
        assert len(calls) == 1 and "pg_advisory_xact_lock" in calls[0][0]
    else:
        asyncio.run(events.enqueue(None, uuid4(), uuid4(), "plan"))
        assert "pg_advisory_xact_lock" in calls[0][0] and "INSERT INTO task_outbox" in calls[1][0]


def test_nonplanning_outbox_work_does_not_consume_plan_quota(monkeypatch):
    calls = []

    async def query(_db, statement, **params):
        calls.append(statement)

    monkeypatch.setattr(events, "query", query)
    asyncio.run(events.enqueue(None, uuid4(), uuid4(), "run"))
    assert len(calls) == 1 and "INSERT INTO task_outbox" in calls[0]


def test_liveness_and_gpu_control_plane_do_not_depend_on_authenticated_request_limiter():
    from app.api.routes.health import router as health_router
    from app.platform.generation.gpu import router as gpu_router

    def dependencies(node):
        return [node.call, *[call for child in node.dependencies for call in dependencies(child)]]

    for router, path in (
        (health_router, "/healthz"),
        (gpu_router, "/internal/gpu/claim"),
        (gpu_router, "/internal/gpu/tasks/{task_id}/heartbeat"),
    ):
        route = next(route for route in router.routes if getattr(route, "path", None) == path)
        assert security.current_user not in dependencies(route.dependant)


def test_state_audit_contains_only_identifiers_and_state_codes(monkeypatch):
    writes = []

    async def one(*_a, **_kw):
        return {"id": 7}

    async def query(_db, statement, **params):
        writes.append((statement, params))

    monkeypatch.setattr(events, "one", one)
    monkeypatch.setattr(events, "query", query)
    actor = uuid4()
    job = {"id": uuid4(), "workspace_id": uuid4(), "state": "draft"}
    result = asyncio.run(
        events.change_state(
            None, job, "planning", f"user:{actor}", "raw prompt / private-secret / token fixture"
        )
    )
    audit = [params for statement, params in writes if "INSERT INTO audit_log" in statement][0]
    assert audit["actor"] == actor and audit["id"] == job["id"]
    assert json.loads(audit["metadata"]) == {
        "from_state": "draft",
        "to_state": "planning",
        "reason_code": "draft_to_planning",
        "state_event_id": 7,
        "actor_kind": "user",
    }
    assert "private-secret" not in audit["metadata"] and result["state"] == "planning"
