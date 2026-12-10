import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import seeder_token  # not token.py: that would shadow the standard library's token module


def test_posts_client_credentials_and_returns_token(monkeypatch):
    monkeypatch.setenv("SEEDER_CLIENT_SECRET", "s3cret")
    monkeypatch.setenv("AUTH_URL", "http://kc.test/auth")
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["body"] = str(req.url), req.content.decode()
        return httpx.Response(200, json={"access_token": "tok"})

    assert seeder_token.seeder_token(transport=httpx.MockTransport(handler)) == "tok"
    assert seen["url"] == "http://kc.test/auth/realms/dataspace/protocol/openid-connect/token"
    assert {"grant_type=client_credentials", "client_id=seeder", "client_secret=s3cret"} <= set(seen["body"].split("&"))


def test_missing_secret_names_the_variable(monkeypatch):
    monkeypatch.delenv("SEEDER_CLIENT_SECRET", raising=False)
    with pytest.raises(SystemExit, match="SEEDER_CLIENT_SECRET"):
        seeder_token.seeder_token()


def test_refused_credentials_are_readable(monkeypatch):
    monkeypatch.setenv("SEEDER_CLIENT_SECRET", "wrong")
    with pytest.raises(SystemExit, match="401"):
        seeder_token.seeder_token(transport=httpx.MockTransport(lambda r: httpx.Response(401, json={})))
