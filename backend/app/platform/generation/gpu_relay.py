"""Narrow development tunnel origin. No frontend, database or S3 management routes."""

import json
import os
import re
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request, Response

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
UUID = r"[0-9a-fA-F-]{36}"
CONTROL = re.compile(rf"/api/v1/internal/gpu/(?:claim|enroll|tasks/{UUID}/(?:heartbeat|complete))")
OBJECT = re.compile(rf"/objects/fablis/{UUID}/gpu/{UUID}/{UUID}\.png")


@app.get("/healthz")
async def health():
    return {"status": "ok"}


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD"])
async def relay(request: Request, path: str):
    path = "/" + path
    control = request.method == "POST" and CONTROL.fullmatch(path)
    upload = request.method == "PUT" and OBJECT.fullmatch(path)
    if not control and not upload:
        return Response(status_code=404)
    if control and request.url.query:
        return Response(status_code=400)
    if upload and (
        not request.query_params.get("X-Amz-Signature")
        or not request.query_params.get("dl_gpu_proof")
        or any(
            not key.startswith("X-Amz-") and key != "dl_gpu_proof" for key in request.query_params
        )
    ):
        return Response(status_code=403)
    limit = 64 * 1024 if control else 25 * 1024 * 1024
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            return Response(status_code=413)
        chunks.append(chunk)
    if control:
        url = os.environ.get("GPU_RELAY_API", "http://127.0.0.1:8000") + path
        headers = {
            key: request.headers[key]
            for key in (
                "Authorization",
                "Content-Type",
                "X-Worker-Timestamp",
                "X-Worker-Nonce",
                "X-Worker-Signature",
            )
            if key in request.headers
        }
    else:
        # The URL was signed for localhost:9000. Keep that Host when forwarding;
        # only the transport address changes to the Docker-internal MinIO service.
        url = os.environ.get("GPU_RELAY_S3", "http://127.0.0.1:9000")
        query = "&".join(
            part for part in request.url.query.split("&") if not part.startswith("dl_gpu_proof=")
        )
        url += path.removeprefix("/objects") + "?" + query
        headers = {"Content-Type": "image/png", "Host": "localhost:9000"}
    async with httpx.AsyncClient(timeout=120, follow_redirects=False) as client:
        try:
            if upload:
                parts = path.split("/")
                authorization = await client.request(
                    "POST",
                    os.environ.get("GPU_RELAY_API", "http://127.0.0.1:8000")
                    + "/api/v1/internal/gpu/uploads/authorize",
                    json={
                        "workspace_id": parts[3],
                        "task_id": parts[5],
                        "lease_id": parts[6].removesuffix(".png"),
                        "proof": request.query_params["dl_gpu_proof"],
                    },
                )
                if authorization.status_code != 200:
                    return Response(status_code=403)
            response = await client.request(
                request.method, url, content=b"".join(chunks), headers=headers
            )
        except httpx.HTTPError:
            return Response(status_code=502)
    if control and response.status_code == 200 and path.endswith("/claim"):
        data = response.json()
        if data.get("task"):
            original = urlsplit(data["task"]["upload_url"])
            hostname = request.headers.get("host", "")
            if not re.fullmatch(r"[a-z0-9-]+\.trycloudflare\.com", hostname):
                return Response(status_code=400)
            data["task"]["upload_url"] = "https://" + hostname + "/objects" + original.path
            data["task"]["upload_url"] += "?" + original.query
            data["task"]["upload_url"] += "&dl_gpu_proof=" + data["task"].pop("upload_proof")
        return Response(json.dumps(data), media_type="application/json")
    return Response(
        response.content,
        status_code=response.status_code,
        media_type=response.headers.get("content-type", "application/octet-stream"),
    )
