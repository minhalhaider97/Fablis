import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import Depends, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession
from uuid6 import uuid7

from app.core.settings import get_settings
from app.platform.persistence.database import get_db, one, query, set_tenant
from app.platform.shared.errors import problem
from app.platform.shared.rate_limits import enforce_authenticated_limit

Db = Annotated[AsyncSession, Depends(get_db)]
passwords = PasswordHasher()


def token_hash(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


def verify_password(hashed: str, value: str) -> bool:
    try:
        return passwords.verify(hashed, value)
    except VerificationError:
        return False


async def issue_session(db, user_id, response: Response, family_id=None):
    settings = get_settings()
    session_id, family_id = uuid7(), family_id or uuid7()
    refresh = secrets.token_urlsafe(48)
    now = datetime.now(UTC)
    await query(
        db,
        """INSERT INTO sessions(id,user_id,family_id,token_hash,expires_at)
        VALUES (:id,:user,:family,:hash,:expires)""",
        id=session_id,
        user=user_id,
        family=family_id,
        hash=token_hash(refresh),
        expires=now + timedelta(days=30),
    )
    access = jwt.encode(
        {
            "sub": str(user_id),
            "sid": str(session_id),
            "iat": now,
            "exp": now + timedelta(minutes=15),
        },
        settings.jwt_secret,
        algorithm="HS256",
    )
    for name, value, age, http_only in [
        ("dl_access", access, 900, True),
        ("dl_refresh", refresh, 2592000, True),
        ("dl_csrf", secrets.token_urlsafe(24), 2592000, False),
    ]:
        response.set_cookie(
            name,
            value,
            max_age=age,
            httponly=http_only,
            secure=settings.cookie_secure,
            samesite="lax",
            path="/",
        )
    return session_id


async def current_user(request: Request, db: Db):
    api_key = request.headers.get("X-API-Key")
    if api_key:
        identity = (
            await query(db, "SELECT resolve_api_key(:hash)", hash=token_hash(api_key))
        ).scalar()
        if not identity:
            problem(401, "unauthenticated", "API key is invalid or revoked")
        management = {
            "/me",
            "/auth/",
            "/members",
            "/invitations",
            "/api-keys",
            "/webhooks",
            "/adapters",
            "/credits",
            "/gpu-workers",
            "/quality-reviews",
            "/operations",
            "/annotations/warmup",
        }
        path = request.url.path
        if path.endswith("/workspaces") or any(part in path for part in management):
            problem(403, "forbidden", "This endpoint requires a browser session")
        required = (
            "exports:read"
            if "/exports/" in path
            else ("jobs:read" if request.method == "GET" else "jobs:write")
        )
        if required not in identity["scopes"]:
            problem(403, "forbidden", "API key does not have the required scope")
        user = await one(
            db,
            """SELECT id,email,display_name,email_verified_at FROM users
            WHERE id=:id AND status='active'""",
            id=UUID(identity["created_by"]),
        )
        if not user:
            problem(401, "unauthenticated", "API key account is unavailable")
        await enforce_authenticated_limit(request, user["id"])
        await query(db, "SELECT set_config('app.user_id',:id,true)", id=str(user["id"]))
        await query(db, "SELECT set_config('app.api_key_id',:id,true)", id=str(identity["id"]))
        await set_tenant(db, identity["workspace_id"])
        await query(
            db, "UPDATE api_keys SET last_used_at=now() WHERE id=:id", id=UUID(identity["id"])
        )
        return {**user, "api_key_workspace_id": identity["workspace_id"]}
    access = request.cookies.get("dl_access")
    bearer = request.headers.get("authorization", "")
    if bearer.startswith("Bearer "):
        access = bearer[7:]
    if not access:
        problem(401, "unauthenticated", "Sign in to continue")
    try:
        claims = jwt.decode(
            access,
            get_settings().jwt_secret,
            algorithms=["HS256"],
            options={"require": ["sub", "sid", "iat", "exp"]},
        )
        user_id, session_id = UUID(claims["sub"]), UUID(claims["sid"])
    except (jwt.PyJWTError, ValueError, KeyError):
        problem(401, "unauthenticated", "Your session expired")
    user = await one(
        db,
        """SELECT u.id,u.email,u.display_name,u.email_verified_at
        FROM users u JOIN sessions s ON s.user_id=u.id
        WHERE u.id=:id AND s.id=:session AND s.revoked_at IS NULL
          AND s.expires_at>now() AND u.status='active'""",
        id=user_id,
        session=session_id,
    )
    if not user:
        problem(401, "unauthenticated", "Session revoked or expired")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and not bearer:
        csrf = request.cookies.get("dl_csrf", "")
        if not csrf or not hmac.compare_digest(csrf, request.headers.get("X-CSRF-Token", "")):
            problem(403, "csrf_failed", "Refresh the page and try again")
    await query(db, "SELECT set_config('app.user_id',:id,true)", id=str(user["id"]))
    await enforce_authenticated_limit(request, user["id"])
    return user


User = Annotated[dict, Depends(current_user)]
ROLES = {"viewer": 0, "editor": 1, "admin": 2, "owner": 3}


async def workspace(db, user, workspace_id, minimum="viewer"):
    if user.get("api_key_workspace_id") and str(workspace_id) != user["api_key_workspace_id"]:
        problem(404, "not_found", "Workspace not found")
    membership = await one(
        db, "SELECT * FROM my_memberships() WHERE workspace_id=:id", id=UUID(str(workspace_id))
    )
    if not membership:
        problem(404, "not_found", "Workspace not found")
    if ROLES[membership["role"]] < ROLES[minimum]:
        problem(403, "forbidden", "Your role cannot perform this action")
    await set_tenant(db, workspace_id)
    return membership


async def resource(db, user, table, identifier, minimum="viewer"):
    wid = (
        await query(
            db, "SELECT resource_workspace(:kind,:id)", kind=table, id=UUID(str(identifier))
        )
    ).scalar()
    if not wid:
        problem(404, "not_found", "Resource not found")
    await workspace(db, user, wid, minimum)
    row = await one(db, f"SELECT * FROM {table} WHERE id=:id", id=UUID(str(identifier)))
    if row is None or row.get("deleted_at"):
        problem(404, "not_found", "Resource not found")
    return row
