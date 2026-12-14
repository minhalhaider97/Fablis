"""Authenticated request quotas, atomically shared across API processes."""

import math
from uuid import UUID

from fastapi import HTTPException
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.settings import get_settings

# Check every bucket before incrementing any. An upload also consumes a general
# request, but a rejected upload does not partly consume unrelated buckets.
LIMIT_SCRIPT = """
for index,key in ipairs(KEYS) do
  local limit=tonumber(ARGV[(index-1)*2+1])
  local period=tonumber(ARGV[(index-1)*2+2])
  local used=tonumber(redis.call('GET',key) or '0')
  if used>=limit then
    local ttl=redis.call('PTTL',key)
    if ttl<1 then redis.call('PEXPIRE',key,period); ttl=period end
    return {index,ttl}
  end
end
for index,key in ipairs(KEYS) do
  local period=tonumber(ARGV[(index-1)*2+2])
  redis.call('INCR',key)
  if redis.call('PTTL',key)<0 then redis.call('PEXPIRE',key,period) end
end
return {0,0}
"""


def quota_exceeded(message, retry_after):
    raise HTTPException(
        429,
        {"code": "rate_limit_exceeded", "message": message},
        headers={"Retry-After": str(max(1, math.ceil(retry_after)))},
    )


async def enforce_authenticated_limit(request, user_id):
    settings = get_settings()
    identifier = str(UUID(str(user_id)))
    buckets = [(f"fablis:rate:user:{{{identifier}}}", settings.api_requests_per_user_per_minute)]
    path = request.url.path
    if request.method == "POST" and (
        path.endswith("/assets/uploads") or ("/assets/" in path and path.endswith("/complete"))
    ):
        buckets.append(
            (f"fablis:rate:upload:{{{identifier}}}", settings.upload_requests_per_user_per_minute)
        )
    try:
        async with Redis.from_url(
            settings.redis_url, socket_connect_timeout=2, socket_timeout=2
        ) as client:
            blocked, ttl_ms = await client.eval(
                LIMIT_SCRIPT,
                len(buckets),
                *[key for key, _ in buckets],
                *[value for _, limit in buckets for value in (limit, 60_000)],
            )
    except RedisError:
        # Quota enforcement never fails open or leaks Redis URLs/credentials.
        raise HTTPException(
            503,
            {
                "code": "quota_service_unavailable",
                "message": "Request quota service is temporarily unavailable",
            },
            headers={"Retry-After": "5"},
        ) from None
    if blocked:
        quota_exceeded(
            "Too many upload requests" if blocked == 2 else "Too many requests", ttl_ms / 1000
        )
