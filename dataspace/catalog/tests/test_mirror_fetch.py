import asyncio

import httpx
import pytest

import mirror

PUBLIC = "93.184.216.34"


@pytest.fixture
def dns(monkeypatch):
    """Map host names to addresses; unknown names do not resolve."""
    table = {}

    def resolve(host):
        if host not in table:
            raise OSError("unknown host")
        return table[host]

    monkeypatch.setattr(mirror, "resolve", resolve)
    return table


def test_public_ok(dns):
    dns["pilot.example"] = [PUBLIC]
    mirror.check_public("https://pilot.example/dcat.ttl", set())


@pytest.mark.parametrize("addr", ["10.0.0.5", "127.0.0.1", "169.254.1.1", "172.18.0.3", "::1"])
def test_private_refused(dns, addr):
    dns["pilot.example"] = [PUBLIC, addr]  # one private address is enough to refuse
    with pytest.raises(ValueError, match="public"):
        mirror.check_public("https://pilot.example/x", set())


def test_unresolvable_refused(dns):
    with pytest.raises(ValueError, match="resolve"):
        mirror.check_public("https://nowhere.example/x", set())


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://pilot.example/x", "https:///nohost"])
def test_scheme_refused(dns, url):
    with pytest.raises(ValueError):
        mirror.check_public(url, set())


def test_allowed_host_skips_check(dns):
    mirror.check_public("http://catalog:8000/x", {"catalog"})  # not in the DNS table, still allowed


def serve(handler):
    seen = []

    def wrapped(request):
        seen.append(str(request.url))
        return handler(request)

    return httpx.MockTransport(wrapped), seen


def test_fetch_follows_public_redirect(dns):
    dns["pilot.example"] = [PUBLIC]
    dns["cdn.example"] = [PUBLIC]
    transport, seen = serve(lambda r: httpx.Response(302, headers={"location": "https://cdn.example/d.ttl"})
                            if r.url.host == "pilot.example" else httpx.Response(200, text="ok"))
    r = asyncio.run(mirror.fetch("https://pilot.example/d.ttl", "text/turtle", transport=transport, allowed=set()))
    assert r.text == "ok" and seen == ["https://pilot.example/d.ttl", "https://cdn.example/d.ttl"]


def test_redirect_to_private_refused(dns):
    dns["pilot.example"] = [PUBLIC]
    dns["localhost"] = ["127.0.0.1"]
    transport, seen = serve(lambda r: httpx.Response(302, headers={"location": "http://localhost/admin"}))
    with pytest.raises(ValueError, match="public"):
        asyncio.run(mirror.fetch("https://pilot.example/d.ttl", "text/turtle", transport=transport, allowed=set()))
    assert seen == ["https://pilot.example/d.ttl"]


def test_too_many_redirects(dns):
    dns["pilot.example"] = [PUBLIC]
    transport, _ = serve(lambda r: httpx.Response(302, headers={"location": "https://pilot.example/again"}))
    with pytest.raises(ValueError, match="redirect"):
        asyncio.run(mirror.fetch("https://pilot.example/d.ttl", "text/turtle", transport=transport, allowed=set()))


def test_size_limit(dns):
    dns["pilot.example"] = [PUBLIC]
    transport, _ = serve(lambda r: httpx.Response(200, content=b"x" * 101))
    with pytest.raises(ValueError, match="large"):
        asyncio.run(mirror.fetch("https://pilot.example/d.ttl", "text/turtle", transport=transport,
                                 allowed=set(), max_bytes=100))


def test_http_error_is_readable(dns):
    dns["pilot.example"] = [PUBLIC]
    transport, _ = serve(lambda r: httpx.Response(404))
    with pytest.raises(ValueError, match="404"):
        asyncio.run(mirror.fetch("https://pilot.example/d.ttl", "text/turtle", transport=transport, allowed=set()))


def test_gzipped_answer_is_read(dns):
    import gzip
    dns["pilot.example"] = [PUBLIC]
    transport, _ = serve(lambda r: httpx.Response(200, headers={"content-encoding": "gzip"},
                                                  content=gzip.compress(b"<a> <b> <c> .")))
    r = asyncio.run(mirror.fetch("https://pilot.example/d.ttl", "text/turtle", transport=transport, allowed=set()))
    assert r.text == "<a> <b> <c> ."
