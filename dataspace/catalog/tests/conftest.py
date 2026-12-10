import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

import auth

OPENAPI = {"openapi": "3.1.0", "info": {"title": "Test", "version": "1"}, "paths": {}}
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(roles=("admin",), aud="dataspace-catalog", iss=auth.ISSUER, exp_in=300, headers=None):
    claims = {"iss": iss, "aud": [aud], "exp": int(time.time()) + exp_in, "realm_access": {"roles": list(roles)}}
    return jwt.encode(claims, KEY, algorithm="RS256", headers=headers)


@pytest.fixture(autouse=True)
def signing_key(monkeypatch):
    monkeypatch.setattr(auth, "_signing_key", lambda t: KEY.public_key())


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    import importlib

    import app as app_module

    importlib.reload(app_module)

    async def ok(url):
        if "broken" in url:
            raise app_module.HTTPException(422, "openapi_url could not be fetched")
        return OPENAPI

    monkeypatch.setattr(app_module, "fetch_openapi", ok)
    with TestClient(app_module.app, headers={"Authorization": f"Bearer {token()}"}) as c:
        yield c


