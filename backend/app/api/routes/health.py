import asyncio
from typing import Literal

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

router = APIRouter(tags=["operations"])


class HealthResponse(BaseModel):
    status: Literal["ok", "ready"]


@router.get("/healthz", response_model=HealthResponse)
async def health() -> HealthResponse:
    return HealthResponse(status="ok")


@router.get("/readyz", response_model=HealthResponse)
async def readiness() -> HealthResponse:
    results = await asyncio.gather(
        *[
            asyncio.wait_for(probe(), timeout=4)
            for probe in (probe_database, probe_redis, probe_storage)
        ],
        return_exceptions=True,
    )
    failed = [
        name
        for name, result in zip(("database", "redis", "storage"), results, strict=True)
        if isinstance(result, BaseException)
    ]
    if failed:
        return JSONResponse({"status": "not_ready", "dependencies": failed}, status_code=503)
    return HealthResponse(status="ready")


async def probe_database():
    from app.platform.persistence.database import factory, query

    async with factory()() as db:
        await query(db, "SELECT request_overrides,resume_preview FROM jobs LIMIT 0")
        await query(db, "SELECT id FROM inference_records LIMIT 0")
        await query(db, "SELECT signature FROM quality_reviews LIMIT 0")
        await query(db, "SELECT return_to FROM oauth_states LIMIT 0")
        if not (
            await query(db, "SELECT to_regprocedure('datalift.prune_expired_caches()') IS NOT NULL")
        ).scalar():
            raise RuntimeError("Required cache maintenance migration is missing")


async def probe_redis():
    from redis.asyncio import Redis

    from app.core.settings import get_settings

    async with Redis.from_url(
        get_settings().redis_url, socket_connect_timeout=2, socket_timeout=2
    ) as client:
        if not await client.ping():
            raise RuntimeError("Redis unavailable")


async def probe_storage():
    from app.core.settings import get_settings
    from app.platform.persistence import storage

    await asyncio.to_thread(storage.client().head_bucket, Bucket=get_settings().s3_bucket)
