"""Access token for the seeder client (Keycloak client credentials), for the catalog's write API."""

import os

import httpx


def seeder_token(transport: httpx.BaseTransport | None = None) -> str:
    secret = os.environ.get("SEEDER_CLIENT_SECRET", "").strip().strip("'\"")  # .env values may be quoted
    if not secret:
        raise SystemExit("SEEDER_CLIENT_SECRET is not set: run through make, with it set in dataspace/.env")
    base = os.environ.get("AUTH_URL", "http://localhost:8080/auth").rstrip("/")
    with httpx.Client(transport=transport, timeout=30) as c:
        r = c.post(f"{base}/realms/dataspace/protocol/openid-connect/token",
                   data={"grant_type": "client_credentials", "client_id": "seeder", "client_secret": secret})
    if not r.is_success:
        raise SystemExit(f"Keycloak refused the seeder token: {r.status_code}")
    return r.json()["access_token"]
