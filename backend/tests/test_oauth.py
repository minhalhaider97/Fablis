import asyncio
import base64
import time

import httpx
import jwt
import pytest
from fastapi import HTTPException

from app.core.settings import get_settings
from app.platform.identity.oauth import configuration, pkce, provider_identity
from app.platform.identity.security import token_hash


def test_pkce_uses_s256_and_unconfigured_providers_are_disabled(monkeypatch):
    assert (
        pkce("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk")
        == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
    )
    settings = get_settings()
    monkeypatch.setattr(settings, "oauth_google_client_id", "")
    with pytest.raises(HTTPException) as error:
        configuration("google")
    assert error.value.status_code == 503


def test_google_identity_requires_valid_signature_audience_nonce_and_verified_email():
    from cryptography.hazmat.primitives.asymmetric import rsa

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = key.public_key().public_numbers()

    def encode(number):
        return (
            base64.urlsafe_b64encode(number.to_bytes((number.bit_length() + 7) // 8, "big"))
            .decode()
            .rstrip("=")
        )

    jwk = {
        "kty": "RSA",
        "kid": "fixture",
        "alg": "RS256",
        "n": encode(numbers.n),
        "e": encode(numbers.e),
    }
    claims = {
        "iss": "https://accounts.google.com",
        "aud": "fixture-client",
        "sub": "fixture-subject",
        "iat": int(time.time()),
        "exp": int(time.time()) + 60,
        "nonce": "fixture-nonce",
        "email": "verified@example.test",
        "email_verified": True,
    }

    async def inspect(nonce_hash, updates=None):
        token = jwt.encode(
            {**claims, **(updates or {})}, key, algorithm="RS256", headers={"kid": "fixture"}
        )
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, json={"keys": [jwk]}))
        ) as client:
            return await provider_identity(
                "google", "fixture-client", {"id_token": token}, nonce_hash, client
            )

    assert asyncio.run(inspect(token_hash("fixture-nonce")))[1] == "verified@example.test"
    for updates in ({"email_verified": False}, {"aud": "other-client"}, {"nonce": "other-nonce"}):
        with pytest.raises((ValueError, jwt.PyJWTError)):
            asyncio.run(inspect(token_hash("fixture-nonce"), updates))
