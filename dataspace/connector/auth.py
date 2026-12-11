"""Bearer-token check for the connector: tokens come from Keycloak, signatures are checked against its JWKS."""

import asyncio
import logging
import os

import jwt
from mcp.server.auth.provider import AccessToken
from starlette.responses import JSONResponse

ISSUER = os.environ.get("AUTH_PUBLIC_URL", "http://localhost:8080/auth").rstrip("/") + "/realms/dataspace"
JWKS_URL = os.environ.get("AUTH_JWKS_URL", "http://auth:8080/auth/realms/dataspace/protocol/openid-connect/certs")
AUDIENCE = "dataspace-connector"
# Advertised as scopes_supported, so a client that names its own scopes at registration still asks for these;
# a Keycloak client holds only the scopes it registered with (an empty list gives a token without audience or roles).
# The SDK also requires them in the token's scope claim, which realm.json fills for all three.
SCOPES = ["connector-audience", "roles", "profile"]
log = logging.getLogger("connector.auth")

# Constructing the client does not fetch, so the connector starts and /health answers while Keycloak is down.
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


def _has_user_role(claims: dict) -> bool:
    return "user" in (claims.get("realm_access") or {}).get("roles", [])


class KeycloakVerifier:
    """mcp TokenVerifier. None means 401 with a resource_metadata challenge; Keycloak unreachable is also None (the SDK has no 503 path), never a 500."""

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            claims = await asyncio.to_thread(verify, token, AUDIENCE)  # blocking JWKS fetch stays off the event loop
        except Unavailable as e:
            log.warning("token not checked, signing keys unavailable: %s", e)
            return None  # shortcut: the SDK has no 503 path for verifiers, so Keycloak down reads as 401; refine if clients loop
        except jwt.PyJWTError as e:
            log.warning("token rejected: %s", e)  # the reason only, never the token
            return None
        if not _has_user_role(claims):
            log.warning("token rejected: no user role (client %s)", claims.get("azp"))
            return None
        return AccessToken(token=token, client_id=claims.get("azp", ""), scopes=claims.get("scope", "").split(),
                           expires_at=claims["exp"], subject=claims.get("sub"), claims=claims)


async def check_bearer(request) -> dict | JSONResponse:
    """For custom routes: the verified claims, or the error response to return."""
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    challenge = {"WWW-Authenticate": "Bearer"}
    if scheme.lower() != "bearer" or not token:
        return JSONResponse({"error": "a Bearer token is required"}, status_code=401, headers=challenge)
    try:
        claims = await asyncio.to_thread(verify, token, AUDIENCE)
    except Unavailable:
        return JSONResponse({"error": "the login service is unreachable, try again shortly"}, status_code=503)
    except jwt.PyJWTError:
        return JSONResponse({"error": "invalid or expired token"}, status_code=401, headers=challenge)
    if not _has_user_role(claims):
        return JSONResponse({"error": "the user role is required"}, status_code=403)
    return claims


def identity(claims: dict) -> dict:
    return {k: str(v)[:512] for k, v in (("user", claims.get("preferred_username")), ("subject", claims.get("sub"))) if v}
