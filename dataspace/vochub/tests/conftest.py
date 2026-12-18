import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

import auth

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(roles=("admin",), username="admin", aud="dataspace-catalog"):
    claims = {"iss": auth.ISSUER, "aud": [aud], "exp": int(time.time()) + 300, "azp": "viewer",
              "realm_access": {"roles": list(roles)}}
    if username:
        claims["preferred_username"] = username
    return jwt.encode(claims, KEY, algorithm="RS256")


def bearer(roles=("admin",), **kw):
    return {"Authorization": f"Bearer {token(roles, **kw)}"}


@pytest.fixture(autouse=True)
def signing_key(monkeypatch):
    monkeypatch.setattr(auth, "_signing_key", lambda t: KEY.public_key())
