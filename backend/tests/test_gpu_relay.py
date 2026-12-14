import httpx
from fastapi.testclient import TestClient

from app.platform.generation.gpu_relay import app

client = TestClient(app)


def test_tunnel_exposes_no_application_or_storage_management_routes():
    for method, path in [
        ("GET", "/"),
        ("GET", "/docs"),
        ("GET", "/openapi.json"),
        ("POST", "/api/v1/auth/login"),
        ("GET", "/api/v1/workspaces"),
        ("GET", "/minio/admin/v3/info"),
        ("PUT", "/objects/fablis/anything"),
    ]:
        assert client.request(method, path).status_code == 404


def test_gpu_objects_require_presigned_query_and_exact_scoped_path():
    path = "/objects/fablis/" + "/gpu/".join(["0" * 36, "1" * 36]) + "/" + "2" * 36 + ".png"
    assert client.put(path, content=b"test").status_code == 403
    assert (
        client.put(path + "?X-Amz-Signature=fake&unexpected=1", content=b"test").status_code == 403
    )


def test_control_endpoints_reject_query_strings():
    assert client.post("/api/v1/internal/gpu/claim?unexpected=1").status_code == 400


def test_tunnel_rewrites_only_the_presigned_upload_transport(monkeypatch):
    requests = []

    class Upstream:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def request(self, method, url, **kwargs):
            requests.append((method, url, kwargs))
            if url.endswith("/uploads/authorize"):
                return httpx.Response(200)
            if method == "POST":
                return httpx.Response(
                    200,
                    json={
                        "task": {
                            "upload_proof": "a" * 64,
                            "upload_url": "http://localhost:9000/fablis/"
                            + "0" * 36
                            + "/gpu/"
                            + "1" * 36
                            + "/"
                            + "2" * 36
                            + ".png?X-Amz-Signature=example",
                        }
                    },
                )
            return httpx.Response(200)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **_kwargs: Upstream())
    result = client.post(
        "/api/v1/internal/gpu/claim", json={}, headers={"Host": "worker-test.trycloudflare.com"}
    )
    assert result.status_code == 200
    url = result.json()["task"]["upload_url"]
    assert url.startswith("https://worker-test.trycloudflare.com/objects/fablis/")
    assert client.put(url, content=b"png").status_code == 200
    assert requests[-1][2]["headers"]["Host"] == "localhost:9000"
    assert requests[-1][1].endswith(".png?X-Amz-Signature=example")
    assert requests[-1][2]["content"] == b"png"


def test_control_payload_is_bounded_before_forwarding():
    assert client.post("/api/v1/internal/gpu/claim", content=b"x" * (65536 + 1)).status_code == 413
