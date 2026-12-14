from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health() -> None:
    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_request_logs_exclude_query_secrets_and_use_a_generated_request_id(caplog):
    import json
    import logging

    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        response = client.get("/healthz?code=private-oauth-fixture")
    assert response.headers["X-Request-ID"]
    rows = [json.loads(r.message) for r in caplog.records if '"http_request"' in r.message]
    assert rows[-1]["route"] == "/healthz"
    assert rows[-1]["status"] == 200
    assert "private-oauth-fixture" not in json.dumps(rows)


def test_production_rejects_development_credentials_without_echoing_them():
    import pytest

    from app.core.settings import Settings

    settings = Settings(_env_file=None, environment="production")
    with pytest.raises(RuntimeError, match="jwt_secret") as error:
        settings.validate_deployment()
    assert settings.jwt_secret not in str(error.value)


def test_readiness(monkeypatch) -> None:
    from app.api.routes import health

    async def available():
        return True

    for probe in ("probe_database", "probe_redis", "probe_storage"):
        monkeypatch.setattr(health, probe, available)
    response = client.get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_readiness_reports_actual_dependency_failure_without_secret_details(monkeypatch):
    from app.api.routes import health

    async def available():
        return True

    async def failed():
        raise RuntimeError("secret connection string must never be returned")

    monkeypatch.setattr(health, "probe_database", failed)
    monkeypatch.setattr(health, "probe_redis", available)
    monkeypatch.setattr(health, "probe_storage", available)
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["dependencies"] == ["database"]
    assert "secret" not in response.text


def test_public_config_matches_documented_limits() -> None:
    response = client.get("/api/v1/config")

    assert response.status_code == 200
    assert response.json() == {
        "max_upload_bytes": 25 * 1024 * 1024,
        "max_image_pixels_longest_side": 8_000,
        "max_references": 100,
        "max_target_count": 50_000,
        "allowed_mime_types": ["image/jpeg", "image/png", "image/webp"],
        "plan_ttl_hours": 72,
        "preview_count": 5,
    }


def test_openapi_exposes_versioned_config_contract() -> None:
    response = client.get("/openapi.json")

    assert response.status_code == 200
    assert response.json()["openapi"].startswith("3.1.")
    assert "/api/v1/config" in response.json()["paths"]


def test_local_frontend_origin_is_allowed() -> None:
    response = client.options(
        "/api/v1/config",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"
