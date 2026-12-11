import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

import auth

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(roles=("user",), aud="dataspace-connector", iss=auth.ISSUER, exp_in=300,
          scope="openid profile connector-audience roles"):
    claims = {"iss": iss, "aud": [aud], "exp": int(time.time()) + exp_in, "realm_access": {"roles": list(roles)},
              "sub": "sub-123", "preferred_username": "alice", "azp": "client-1", "scope": scope}
    return jwt.encode(claims, KEY, algorithm="RS256")


@pytest.fixture(autouse=True)
def signing_key(monkeypatch):
    monkeypatch.setattr(auth, "_signing_key", lambda t: KEY.public_key())
