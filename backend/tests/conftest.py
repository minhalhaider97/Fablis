"""Offline by default: fixtures cannot accidentally call paid/external providers."""

import os

import httpx
import pytest


@pytest.fixture(autouse=True)
def offline_provider_guard(monkeypatch):
    if os.environ.get("FABLIS_EXPLICIT_LIVE_TESTS") == "1":
        return
    allowed = {"localhost", "127.0.0.1", "::1", "testserver", "minio", "verifier", "backend"}
    sync_request, async_request = httpx.Client.request, httpx.AsyncClient.request

    def check(client, url):
        target = client.base_url.join(url)
        if isinstance(client._transport, (httpx.MockTransport, httpx.ASGITransport)):
            return
        if target.host not in allowed:
            raise AssertionError(
                "Offline test blocked external inference/network request: " + target.host
            )

    def request(client, method, url, *args, **kwargs):
        check(client, url)
        return sync_request(client, method, url, *args, **kwargs)

    async def async_call(client, method, url, *args, **kwargs):
        check(client, url)
        return await async_request(client, method, url, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "request", request)
    monkeypatch.setattr(httpx.AsyncClient, "request", async_call)
