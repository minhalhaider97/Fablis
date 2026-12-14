"""Optional OAuth login using existing identities and session issuance."""

import base64
import hashlib
import hmac
import secrets
from urllib.parse import urlencode, urlparse

import httpx
import jwt
from fastapi import APIRouter, Query, Request
from fastapi.responses import RedirectResponse
from pydantic import EmailStr, TypeAdapter
from uuid6 import uuid7

from app.core.settings import get_settings
from app.platform.identity.security import Db, issue_session, token_hash
from app.platform.persistence.database import one, query
from app.platform.shared.errors import problem

router = APIRouter(tags=["auth"])
PROVIDERS = {
    "google": (
        "https://accounts.google.com/o/oauth2/v2/auth",
        "https://oauth2.googleapis.com/token",
        "openid email profile",
    ),
    "github": (
        "https://github.com/login/oauth/authorize",
        "https://github.com/login/oauth/access_token",
        "read:user user:email",
    ),
}


def configuration(provider):
    settings = get_settings()
    if provider not in PROVIDERS:
        problem(404, "oauth_provider_unknown", "Unknown sign-in provider")
    client = getattr(settings, f"oauth_{provider}_client_id")
    secret = getattr(settings, f"oauth_{provider}_client_secret")
    if not client or not secret:
        problem(503, "oauth_not_configured", "This sign-in provider is not configured")
    origin = settings.app_origins[0].rstrip("/")
    parsed = urlparse(origin)
    if parsed.scheme != "https" and not (
        settings.environment in {"development", "test"}
        and parsed.hostname in {"localhost", "127.0.0.1"}
    ):
        problem(503, "oauth_configuration_invalid", "OAuth requires an HTTPS application origin")
    return client, secret, origin + f"/api/v1/auth/oauth/{provider}/callback"


def pkce(verifier):
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")


@router.get("/auth/providers")
async def providers():
    settings = get_settings()
    return {
        "items": [
            name
            for name in PROVIDERS
            if getattr(settings, f"oauth_{name}_client_id")
            and getattr(settings, f"oauth_{name}_client_secret")
        ]
    }


@router.get("/auth/oauth/{provider}/start")
async def start(
    provider: str, db: Db, next_page: str = Query(default="/", alias="next", max_length=2048)
):
    client, _secret, redirect = configuration(provider)
    if (
        not next_page.startswith("/")
        or next_page.startswith("//")
        or "\\" in next_page
        or any(ord(c) < 32 for c in next_page)
    ):
        problem(422, "oauth_return_invalid", "Return to an internal application page")
    state, verifier, nonce = (secrets.token_urlsafe(32) for _ in range(3))
    await query(db, "DELETE FROM oauth_states WHERE expires_at<now()")
    await query(
        db,
        """INSERT INTO oauth_states(token_hash,provider,verifier,nonce_hash,expires_at,return_to)
        VALUES (:hash,:provider,:verifier,:nonce,now()+interval '10 minutes',:return_to)""",
        hash=token_hash(state),
        provider=provider,
        verifier=verifier,
        nonce=token_hash(nonce),
        return_to=next_page,
    )
    response = RedirectResponse(
        PROVIDERS[provider][0]
        + "?"
        + urlencode(
            {
                "client_id": client,
                "redirect_uri": redirect,
                "response_type": "code",
                "scope": PROVIDERS[provider][2],
                "state": state,
                "nonce": nonce,
                "code_challenge": pkce(verifier),
                "code_challenge_method": "S256",
            }
        ),
        302,
    )
    response.set_cookie(
        "dl_oauth_state",
        state,
        max_age=600,
        httponly=True,
        secure=get_settings().cookie_secure,
        samesite="lax",
        path="/api/v1/auth/oauth",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


async def provider_identity(provider, client_id, tokens, nonce_hash, client):
    if provider == "google":
        token = tokens["id_token"]
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256":
            raise ValueError("Unexpected signing algorithm")
        response = await client.get("https://www.googleapis.com/oauth2/v3/certs")
        response.raise_for_status()
        key = next((k for k in response.json()["keys"] if k["kid"] == header["kid"]), None)
        if key is None:
            raise ValueError("Unknown signing key")
        claims = jwt.decode(
            token,
            jwt.PyJWK.from_dict(key).key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=["https://accounts.google.com", "accounts.google.com"],
            options={"require": ["exp", "iat", "sub", "aud", "iss", "nonce"]},
        )
        if (
            not hmac.compare_digest(token_hash(claims["nonce"]), bytes(nonce_hash))
            or claims.get("email_verified") is not True
        ):
            raise ValueError("Nonce or verified email missing")
        if claims.get("azp", client_id) != client_id:
            raise ValueError("Unexpected authorized party")
        return str(claims["sub"]), claims["email"], str(claims.get("name", claims["email"]))[:100]
    headers = {
        "Authorization": "Bearer " + tokens["access_token"],
        "Accept": "application/vnd.github+json",
    }
    identity = await client.get("https://api.github.com/user", headers=headers)
    identity.raise_for_status()
    emails = await client.get("https://api.github.com/user/emails", headers=headers)
    emails.raise_for_status()
    email = next(
        (
            row["email"]
            for row in emails.json()
            if row.get("verified") is True and row.get("primary") is True
        ),
        None,
    )
    if not email:
        raise ValueError("Provider needs a verified primary email")
    data = identity.json()
    return str(data["id"]), email, str(data.get("name") or data["login"])[:100]


@router.get("/auth/oauth/{provider}/callback")
async def callback(
    provider: str,
    request: Request,
    db: Db,
    code: str = Query(max_length=4096),
    state: str = Query(min_length=32, max_length=200),
):
    client_id, secret, redirect = configuration(provider)
    if not hmac.compare_digest(state, request.cookies.get("dl_oauth_state", "")):
        problem(403, "oauth_state_invalid", "Start sign-in again from this browser")
    challenge = await one(
        db,
        """DELETE FROM oauth_states WHERE token_hash=:hash AND provider=:provider
        AND expires_at>now() RETURNING verifier,nonce_hash,return_to""",
        hash=token_hash(state),
        provider=provider,
    )
    if not challenge:
        problem(403, "oauth_state_invalid", "Sign-in challenge expired or was already used")
    try:
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            response = await client.post(
                PROVIDERS[provider][1],
                data={
                    "client_id": client_id,
                    "client_secret": secret,
                    "code": code,
                    "redirect_uri": redirect,
                    "grant_type": "authorization_code",
                    "code_verifier": challenge["verifier"],
                },
                headers={"Accept": "application/json"},
            )
            response.raise_for_status()
            subject, email, name = await provider_identity(
                provider, client_id, response.json(), challenge["nonce_hash"], client
            )
            email = str(TypeAdapter(EmailStr).validate_python(email))
    except (httpx.HTTPError, ValueError, KeyError, StopIteration, jwt.PyJWTError):
        problem(401, "oauth_identity_invalid", "Provider sign-in failed; start again")
    # Serialize email linking; never merge into an unverified/inactive local account.
    await query(db, "SELECT pg_advisory_xact_lock(hashtext(:email))", email=email.lower())
    identity = await one(
        db,
        """SELECT u.* FROM oauth_identities o JOIN users u ON u.id=o.user_id
        WHERE o.provider=:provider AND o.provider_user_id=:subject""",
        provider=provider,
        subject=subject,
    )
    if not identity:
        identity = await one(db, "SELECT * FROM users WHERE email=:email", email=email)
        if identity and (identity["status"] != "active" or not identity["email_verified_at"]):
            problem(
                403,
                "oauth_account_link_blocked",
                "Verify or recover the existing local account first",
            )
        if not identity:
            identity = await one(
                db,
                """INSERT INTO users(id,email,display_name,email_verified_at)
                VALUES (:id,:email,:name,now()) RETURNING *""",
                id=uuid7(),
                email=email,
                name=name,
            )
        await query(
            db,
            """INSERT INTO oauth_identities(id,user_id,provider,provider_user_id)
            VALUES (:id,:user,:provider,:subject)""",
            id=uuid7(),
            user=identity["id"],
            provider=provider,
            subject=subject,
        )
    if identity["status"] != "active":
        problem(403, "account_unavailable", "This account is not active")
    response = RedirectResponse(
        get_settings().app_origins[0].rstrip("/") + challenge["return_to"], 303
    )
    response.delete_cookie("dl_oauth_state", path="/api/v1/auth/oauth")
    response.headers["Cache-Control"] = "no-store"
    await issue_session(db, identity["id"], response)
    await query(db, "UPDATE users SET last_login_at=now() WHERE id=:id", id=identity["id"])
    return response
