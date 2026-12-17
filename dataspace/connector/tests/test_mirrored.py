"""Mirrored datasets (from a pilot's external catalog): never a configured key, and a public endpoint only."""
import asyncio
import json

import httpx
import pytest

import openapi_calls
import server

API = {"openapi": "3.1.0", "info": {"title": "t", "version": "1"}, "paths": {"/items": {"get": {
    "operationId": "getItems", "parameters": [{"name": "q", "in": "query", "schema": {"type": "string"}}]}}},
    "components": {"securitySchemes": {"k": {"type": "apiKey", "in": "header", "name": "X-Key"}}}, "security": [{"k": []}]}
MIRRORED = {"id": "testville--items", "catalog": "testville", "title": "Items", "description": "Items.",
            "publisher": {"name": "Testville"}, "licence": None, "endpoint_url": "https://api.testville.example/",
            "openapi_url": "https://api.testville.example/openapi.json",
            "mirror": {"catalog": "testville", "source_uri": "https://data.testville.example/items"}}


@pytest.fixture
def web(monkeypatch):
    """Record every outgoing request; the catalog serves the OpenAPI copy, the source answers 200."""
    sent = []

    def handler(request):
        sent.append(request)
        if request.url.path == "/services/testville--items/openapi.json":
            return httpx.Response(200, json=API)
        return httpx.Response(200, json={"items": []})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(server, "_specs", {})
    monkeypatch.setattr(server, "load_credentials", lambda path: {"testville--items": {"api_key": "SECRET"}})
    monkeypatch.setattr(openapi_calls, "resolve", lambda host: ["93.184.216.34"])

    async def dataset(dataset_id):
        return MIRRORED

    monkeypatch.setattr(server, "_dataset", dataset)
    return sent


def result(coro):
    return json.loads(asyncio.run(coro).text)


def test_no_credential_for_mirrored(web):
    out = result(server.call_source_operation("testville--items", "getItems", {"q": "x"}))
    source_calls = [r for r in web if r.url.host == "api.testville.example"]
    assert len(source_calls) == 1 and "x-key" not in source_calls[0].headers
    assert "SECRET" not in json.dumps(out)


def test_mirrored_spec_from_catalog_copy(web):
    result(server.get_openapi("testville--items"))
    assert [str(r.url) for r in web] == [f"{server.CATALOG}/services/testville--items/openapi.json"]


def test_credentials_configured_false_for_mirrored(web, monkeypatch):
    out = result(server.get_openapi("testville--items"))
    assert out["credentials_configured"] is False

    async def get_json(url, **params):
        return [{**MIRRORED, "assessment": None}, {**MIRRORED, "id": "plain", "mirror": None}]

    monkeypatch.setattr(server, "_get_json", get_json)
    monkeypatch.setattr(server, "load_credentials", lambda path: {"testville--items": {}, "plain": {}})
    hits = {h["id"]: h for h in result(server.catalog_search())["results"]}
    assert hits["testville--items"]["credentials_configured"] is False and hits["plain"]["credentials_configured"]


def test_private_endpoint_refused_at_call(web, monkeypatch):
    monkeypatch.setattr(openapi_calls, "resolve", lambda host: ["10.0.0.1"])
    out = result(server.call_source_operation("testville--items", "getItems", {"q": "x"}))
    assert "public" in out["error"]
    assert not [r for r in web if r.url.host == "api.testville.example"]


def test_check_public_rules():
    with pytest.raises(ValueError):
        openapi_calls.check_public("ftp://x.example/", set())
    openapi_calls.check_public("http://catalog:8000/", {"catalog"})


def test_source_url_map_not_applied_to_mirrored(web, monkeypatch):
    monkeypatch.setattr(server, "SOURCE_URL_MAP", [("https://api.testville.example/", "http://internal:8000/")])
    result(server.call_source_operation("testville--items", "getItems", {"q": "x"}))
    assert not [r for r in web if r.url.host == "internal"]
    assert [r for r in web if r.url.host == "api.testville.example"]


def test_dns_check_does_not_block_the_event_loop(web, monkeypatch):
    import threading
    released = threading.Event()

    def resolve(host):
        if not released.wait(2):
            raise OSError("event loop was blocked")
        return ["93.184.216.34"]

    monkeypatch.setattr(openapi_calls, "resolve", resolve)

    async def main():
        async def release():
            await asyncio.sleep(0.05)
            released.set()

        out, _ = await asyncio.gather(server.call_source_operation("testville--items", "getItems", {"q": "x"}), release())
        return json.loads(out.text)

    assert "error" not in asyncio.run(main())
