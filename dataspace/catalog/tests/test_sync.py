import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import mirror
from test_catalog import REG

CAT = "https://data.testville.example/catalog.ttl"
OK_API = {"openapi": "3.1.0", "info": {"title": "t", "version": "1"},
          "paths": {"/items": {"get": {"operationId": "getItems"}}}}


def dcat(*datasets):
    """A small pilot catalog: one dataset and service per (slug, endpoint, openapi_url)."""
    out = ["@prefix dcat: <http://www.w3.org/ns/dcat#> . @prefix dct: <http://purl.org/dc/terms/> .",
           "@prefix foaf: <http://xmlns.com/foaf/0.1/> ."]
    for slug, endpoint, openapi in datasets:
        out.append(f"""<https://data.testville.example/{slug}> a dcat:Dataset ; dct:identifier "{slug}" ;
          dct:title "Dataset {slug}" ; dct:description "About {slug}." ; dct:publisher [ foaf:name "Testville" ] ;
          dct:license <https://creativecommons.org/licenses/by/4.0/> .
        <https://data.testville.example/{slug}-api> a dcat:DataService ; dcat:endpointURL <{endpoint}> ;
          dcat:endpointDescription <{openapi}> ; dcat:servesDataset <https://data.testville.example/{slug}> .""")
    return "\n".join(out)


GOOD = ("good", "https://api.testville.example/good/", "https://api.testville.example/good/openapi.json")


@pytest.fixture
def web(client, monkeypatch):
    """Serve documents by URL; *.example names are public except private.example."""
    import app as app_module

    docs = {}
    monkeypatch.setattr(mirror, "resolve", lambda h: ["10.0.0.7"] if h.startswith("private") else ["93.184.216.34"])

    def handler(request):
        status, kind, body = docs.get(str(request.url), (404, "text/plain", "missing"))
        return httpx.Response(status, headers={"content-type": kind}, text=body)

    real_fetch = mirror.fetch

    async def fetch(url, accept, **kw):
        return await real_fetch(url, accept, transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(mirror, "fetch", fetch)
    docs["serve"] = lambda url, body, kind="text/turtle", status=200: docs.__setitem__(url, (status, kind, body))
    docs[GOOD[2]] = (200, "application/json", json.dumps(OK_API))
    client.docs, client.app = docs, app_module
    return client


def add_and_sync(web, body):
    web.docs["serve"](CAT, body)
    if not web.get("/external-catalogs").json():
        web.post("/external-catalogs", json={"id": "testville", "title": "Testville", "url": CAT})
    return web.post("/external-catalogs/testville/sync").json()


def mirrored(web):
    return sorted(d["id"] for d in web.get("/datasets", params={"catalog": "testville"}).json())


def test_sync_mirrors_valid_datasets(web):
    rec = add_and_sync(web, dcat(GOOD))
    assert rec["status"] == "ok" and rec["datasets"] == ["testville--good"] and rec["error"] is None
    stored = web.get("/datasets/testville--good").json()
    assert stored["catalog"] == "testville" and stored["mirror"]["source_uri"].endswith("/good")
    assert web.get("/services/testville--good/openapi.json").json() == OK_API  # the copy the connector uses


def test_skip_reasons(web):
    serve = web.docs["serve"]
    serve("https://api.testville.example/swagger.json", json.dumps({"swagger": "2.0", "paths": {}}), "application/json")
    serve("https://api.testville.example/oauth.json", json.dumps({**OK_API, "components": {"securitySchemes": {
        "o": {"type": "oauth2", "flows": {}}}}}), "application/json")
    rec = add_and_sync(web, dcat(GOOD,
                                 ("swagger", "https://api.testville.example/s/", "https://api.testville.example/swagger.json"),
                                 ("oauth", "https://api.testville.example/o/", "https://api.testville.example/oauth.json"),
                                 ("private", "https://private.example/", GOOD[2])))
    reasons = {s["title"]: s["reason"] for s in rec["skipped"]}
    assert "OpenAPI 3" in reasons["Dataset swagger"]
    assert "authentication the connector cannot use yet" in reasons["Dataset oauth"]
    assert "public" in reasons["Dataset private"]
    assert rec["status"] == "ok" and rec["datasets"] == ["testville--good"]


def test_key_protected_source_is_mirrored(web):
    web.docs["serve"](GOOD[2], json.dumps({**OK_API, "components": {"securitySchemes": {
        "k": {"type": "apiKey", "in": "header", "name": "X-Key"}}}}), "application/json")
    assert add_and_sync(web, dcat(GOOD))["datasets"] == ["testville--good"]


def test_id_owned_by_other_catalog_skipped(web):
    web.put("/datasets/testville--good", json={**REG, "id": "testville--good", "catalog": "belgium"})
    rec = add_and_sync(web, dcat(GOOD))
    assert "belgium" in rec["skipped"][0]["reason"] and rec["status"] == "failed"
    assert web.get("/datasets/testville--good").json()["catalog"] == "belgium"  # untouched


def test_removed_dataset_deleted(web):
    other = ("other", GOOD[1], GOOD[2])
    assert add_and_sync(web, dcat(GOOD, other))["datasets"] == ["testville--good", "testville--other"]
    web.put("/datasets/test-places", json={**REG, "catalog": "belgium"})
    assert add_and_sync(web, dcat(GOOD))["datasets"] == ["testville--good"]
    assert mirrored(web) == ["testville--good"] and web.get("/datasets/test-places").status_code == 200


def test_failed_fetch_keeps_mirror(web):
    add_and_sync(web, dcat(GOOD))
    web.docs["serve"](CAT, "boom", status=500)
    rec = web.post("/external-catalogs/testville/sync").json()
    assert rec["status"] == "failed" and "500" in rec["error"]
    assert rec["datasets"] == ["testville--good"] and mirrored(web) == ["testville--good"]
    assert rec["last_success"] and rec["last_attempt"] >= rec["last_success"]


def test_unparseable_document_keeps_mirror(web):
    add_and_sync(web, dcat(GOOD))
    rec = add_and_sync(web, "this is not turtle {")
    assert rec["status"] == "failed" and mirrored(web) == ["testville--good"]


def test_all_candidates_fail_keeps_mirror(web):
    add_and_sync(web, dcat(GOOD))
    rec = add_and_sync(web, dcat(("bad", "https://private.example/", GOOD[2])))
    assert rec["status"] == "failed" and "previous mirror kept" in rec["error"]
    assert mirrored(web) == ["testville--good"] and rec["skipped"]


def test_empty_document_keeps_mirror(web):
    add_and_sync(web, dcat(GOOD))
    rec = add_and_sync(web, dcat())
    assert rec["status"] == "failed" and "no dataset with a data service" in rec["error"]
    assert mirrored(web) == ["testville--good"]


def test_due_catalogs(web):
    web.docs["serve"](CAT, dcat(GOOD))
    web.post("/external-catalogs", json={"id": "testville", "title": "Testville", "url": CAT, "sync_minutes": 60})
    app = web.app
    now = datetime.now(timezone.utc)
    rec = app.external["testville"]
    rec["last_attempt"] = (now - timedelta(minutes=59)).isoformat(timespec="seconds")
    assert app.due(now) == []
    rec["last_attempt"] = (now - timedelta(minutes=61)).isoformat(timespec="seconds")
    assert app.due(now) == ["testville"]
    rec["enabled"] = False
    assert app.due(now) == []


def test_search_hits_say_they_are_mirrored(web):
    add_and_sync(web, dcat(GOOD))
    web.put("/datasets/test-places", json=REG)
    hits = {h["id"]: h for h in web.get("/datasets").json()}
    assert hits["testville--good"]["mirror"]["catalog"] == "testville" and hits["test-places"]["mirror"] is None
