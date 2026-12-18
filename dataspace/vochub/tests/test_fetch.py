"""'Add by URL' fetches public addresses only, checked at every redirect hop."""
import asyncio
import gzip

import httpx
import pytest
from fastapi.testclient import TestClient

import app as vochub
from conftest import bearer

ADDRESSES = {"pilot.example": ["93.184.216.34"], "cdn.example": ["93.184.216.34"], "catalog": ["172.18.0.4"],
             "169.254.169.254": ["169.254.169.254"], "lan.example": ["10.0.0.7"]}


@pytest.fixture(autouse=True)
def dns(monkeypatch):
    def resolve(host):
        if host not in ADDRESSES:
            raise OSError("unknown host")
        return ADDRESSES[host]
    monkeypatch.setattr(vochub, "resolve", resolve)


def fetch(url, handler):
    seen = []

    def wrapped(request):
        seen.append(str(request.url))
        return handler(request)

    return asyncio.run(vochub.fetch_public(url, transport=httpx.MockTransport(wrapped))), seen


def test_private_url_refused():
    with pytest.raises(ValueError, match="public"):
        fetch("http://catalog:8000/datasets", lambda r: httpx.Response(200, text="secret"))


def test_redirect_to_private_refused():
    with pytest.raises(ValueError, match="public"):
        fetch("https://pilot.example/doc", lambda r: httpx.Response(302, headers={"location": "http://169.254.169.254/x"}))


def test_public_redirect_followed():
    r, seen = fetch("https://pilot.example/doc", lambda r: httpx.Response(302, headers={"location": "https://cdn.example/d"})
                    if r.url.host == "pilot.example" else httpx.Response(200, text="ok"))
    assert r.text == "ok" and seen == ["https://pilot.example/doc", "https://cdn.example/d"]


def test_too_many_redirects():
    with pytest.raises(ValueError, match="redirect"):
        fetch("https://pilot.example/a", lambda r: httpx.Response(302, headers={"location": "https://pilot.example/a"}))


def test_gzipped_page_read():
    r, _ = fetch("https://pilot.example/doc", lambda r: httpx.Response(
        200, headers={"content-encoding": "gzip"}, content=gzip.compress(b"<p>hello</p>")))
    assert r.content == b"<p>hello</p>"


def test_reason_has_no_ip():
    with pytest.raises(ValueError) as err:
        fetch("https://lan.example/doc", lambda r: httpx.Response(200))
    assert "10.0.0.7" not in str(err.value)


def test_from_url_private_422():
    r = TestClient(vochub.app).post("/documents/url", json={"url": "http://catalog:8000/"}, headers=bearer())
    assert r.status_code == 422 and "public" in r.json()["detail"]
