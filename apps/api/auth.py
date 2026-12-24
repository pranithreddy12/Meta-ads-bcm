"""Clerk session tokens, verified locally. Claims checked per Clerk's manual JWT verification
and session token docs (read 2026-12-24)."""

import os
from functools import lru_cache
from typing import Any

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

bearer = HTTPBearer(auto_error=False)


@lru_cache
def _jwks(issuer: str) -> jwt.PyJWKClient:
    return jwt.PyJWKClient(f"{issuer}/.well-known/jwks.json")


def signing_key(token: str, issuer: str) -> Any:
    return _jwks(issuer).get_signing_key_from_jwt(token).key


def key_source() -> Any:
    """Overridden in tests."""
    return signing_key


def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    lookup: Any = Depends(key_source),
) -> str:
    denied = HTTPException(401, "not authenticated")
    if credentials is None:
        raise denied
    issuer = os.environ["CLERK_ISSUER"]  # the instance's Frontend API URL, exactly as in `iss`
    origins = os.environ.get("CLERK_AUTHORIZED_PARTIES", "").split(",")
    try:
        claims = jwt.decode(
            credentials.credentials,
            lookup(credentials.credentials, issuer),
            algorithms=["RS256"],
            issuer=issuer,
            options={"require": ["exp", "nbf", "iss", "sub"]},
        )
    except jwt.PyJWTError:
        raise denied from None
    if claims.get("azp") and claims["azp"] not in origins:
        raise denied
    if claims.get("sts") == "pending":
        raise denied
    return str(claims["sub"])
