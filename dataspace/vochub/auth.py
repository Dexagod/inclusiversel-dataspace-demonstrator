"""Bearer-token check for vocabulary-hub writes: tokens come from Keycloak, signatures are checked against its JWKS."""

import os

import jwt
from fastapi import Header, HTTPException

ISSUER = os.environ.get("AUTH_PUBLIC_URL", "http://localhost:8080/auth").rstrip("/") + "/realms/dataspace"
JWKS_URL = os.environ.get("AUTH_JWKS_URL", "http://auth:8080/auth/realms/dataspace/protocol/openid-connect/certs")
AUDIENCE = "dataspace-catalog"

# Constructing the client does not fetch, so the hub starts and serves reads while Keycloak is down.
_jwks = jwt.PyJWKClient(JWKS_URL, cache_keys=True, lifespan=300, timeout=5)


class Unavailable(Exception):
    """The signing keys could not be fetched."""


def _signing_key(token: str):
    try:
        return _jwks.get_signing_key_from_jwt(token).key
    except jwt.PyJWKClientConnectionError as e:
        raise Unavailable(str(e)) from e
    except ValueError as e:  # the JWKS endpoint answered with something that is not JSON
        raise jwt.InvalidTokenError("unparseable JWKS") from e


def verify(token: str, audience: str) -> dict:
    return jwt.decode(token, _signing_key(token), algorithms=["RS256"], audience=audience, issuer=ISSUER,
                      options={"require": ["exp", "iss", "aud"]})


def require_admin(authorization: str | None = Header(None)) -> dict:
    scheme, _, token = (authorization or "").partition(" ")
    challenge = {"WWW-Authenticate": "Bearer"}
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(401, "a Bearer token is required to change the vocabulary hub", headers=challenge)
    try:
        claims = verify(token, AUDIENCE)
    except Unavailable:
        raise HTTPException(503, "the login service is unreachable, try again shortly")
    except jwt.PyJWTError:  # bad signature, expired, unknown kid, unparseable JWKS: all the caller's 401
        raise HTTPException(401, "invalid or expired token", headers=challenge)
    if "admin" not in (claims.get("realm_access") or {}).get("roles", []):
        raise HTTPException(403, "the admin role is required to change the vocabulary hub")
    return claims
