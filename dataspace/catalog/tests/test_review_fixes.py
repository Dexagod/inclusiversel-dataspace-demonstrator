"""Regressions from the whole-branch review of the external-catalog mirror."""
import asyncio
import json
import threading

import httpx
import pytest

import mirror
from test_sync import CAT, GOOD, OK_API, add_and_sync, dcat, mirrored, web  # noqa: F401  (fixture)


def test_jsonld_remote_context_refused():
    doc = json.dumps({"@context": "http://auth:8080/ctx", "@id": "https://x.example/d", "@type": "dcat:Dataset"})
    with pytest.raises(ValueError, match="@context"):
        mirror.candidates(doc, "application/ld+json", "testville")
    nested = json.dumps({"@context": [{"dcat": "http://www.w3.org/ns/dcat#"}, "http://169.254.169.254/x"], "@graph": []})
    with pytest.raises(ValueError, match="@context"):
        mirror.candidates(nested, "application/ld+json", "testville")


def test_jsonld_inline_context_still_works():
    doc = json.dumps({"@context": {"dcat": "http://www.w3.org/ns/dcat#"}, "@id": "https://x.example/d",
                      "@type": "dcat:Dataset"})
    found, skipped = mirror.candidates(doc, "application/ld+json", "testville")
    assert not found and "no data service" in skipped[0]["reason"]


def test_malformed_openapi_skips_one_dataset_only(web):
    web.docs["serve"]("https://api.testville.example/odd.json", json.dumps({"openapi": "3.1.0", "paths": ["x"]}),
                      "application/json")
    rec = add_and_sync(web, dcat(GOOD, ("odd", "https://api.testville.example/odd/", "https://api.testville.example/odd.json")))
    assert rec["status"] == "ok" and rec["datasets"] == ["testville--good"]
    assert [s["title"] for s in rec["skipped"]] == ["Dataset odd"]


def test_unhashable_operation_id_skips(web):
    web.docs["serve"](GOOD[2], json.dumps({"openapi": "3.1.0", "paths": {"/a": {"get": {"operationId": ["x"]}}}}),
                      "application/json")
    rec = add_and_sync(web, dcat(GOOD))
    assert rec["status"] == "failed" and rec["last_attempt"] and rec["skipped"]


def test_yaml_aliases_refused(web):
    bomb = "openapi: '3.1.0'\na: &a [x, x]\nb: &b [*a, *a]\nc: [*b, *b]\npaths: {/i: {get: {operationId: g}}}\n"
    web.docs["serve"](GOOD[2], bomb, "application/yaml")
    rec = add_and_sync(web, dcat(GOOD))
    assert "alias" in rec["skipped"][0]["reason"]


def test_parse_error_reason_has_no_body_text(web):
    web.docs["serve"](GOOD[2], "openapi: [unclosed SECRET-BODY-TEXT", "application/yaml")
    rec = add_and_sync(web, dcat(GOOD))
    assert "SECRET-BODY-TEXT" not in json.dumps(rec)


def test_private_reason_does_not_show_internal_ip(web):
    rec = add_and_sync(web, dcat(GOOD, ("p", "https://private.example/", GOOD[2])))
    assert "10.0.0.7" not in json.dumps(web.get("/external-catalogs").json())


def test_fetch_has_a_deadline(monkeypatch):
    monkeypatch.setattr(mirror, "resolve", lambda h: ["93.184.216.34"])
    monkeypatch.setattr(mirror, "FETCH_SECONDS", 0.2)

    async def slow(request):
        await asyncio.sleep(2)
        return httpx.Response(200, text="late")

    with pytest.raises(ValueError, match="too long"):
        asyncio.run(mirror.fetch("https://pilot.example/d.ttl", "text/turtle", transport=httpx.MockTransport(slow),
                                 allowed=set()))


def test_dns_lookup_does_not_block_the_event_loop(monkeypatch):
    released = threading.Event()

    def resolve(host):  # returns only once the event loop has run the other coroutine
        if not released.wait(2):
            raise OSError("event loop was blocked")
        return ["93.184.216.34"]

    monkeypatch.setattr(mirror, "resolve", resolve)

    async def main():
        async def release():
            await asyncio.sleep(0.05)
            released.set()

        transport = httpx.MockTransport(lambda r: httpx.Response(200, text="ok"))
        r, _ = await asyncio.gather(mirror.fetch("https://pilot.example/d", "text/turtle", transport=transport,
                                                 allowed=set()), release())
        return r.text

    assert asyncio.run(main()) == "ok"


def test_candidate_cap_and_openapi_fetched_once(web, monkeypatch):
    monkeypatch.setattr(mirror, "MAX_CANDIDATES", 2)
    fetched = []
    real = mirror.fetch

    async def counting(url, accept, **kw):
        fetched.append(url)
        return await real(url, accept, **kw)

    monkeypatch.setattr(mirror, "fetch", counting)
    web.docs["serve"](CAT, dcat(GOOD, ("b", GOOD[1], GOOD[2]), ("c", GOOD[1], GOOD[2])))
    web.post("/external-catalogs", json={"id": "testville", "title": "Testville", "url": CAT})  # first sync
    fetched.clear()
    rec = web.post("/external-catalogs/testville/sync").json()
    assert len(rec["datasets"]) == 2 and any("more than 2" in s["reason"] for s in rec["skipped"])
    assert fetched.count(GOOD[2]) == 1


def test_delete_during_sync_leaves_no_orphans(web):
    app = web.app
    web.docs["serve"](CAT, dcat(GOOD))
    web.post("/external-catalogs", json={"id": "testville", "title": "Testville", "url": CAT})
    gate = asyncio.Event
    real = mirror.fetch

    async def scenario():
        opened = gate()
        go = gate()

        async def slow_fetch(url, accept, **kw):
            if url == GOOD[2]:
                opened.set()
                await go.wait()
            return await real(url, accept, **kw)

        mirror.fetch = slow_fetch
        try:
            syncing = asyncio.create_task(app.sync("testville"))
            await opened.wait()
            deleting = asyncio.create_task(app.delete_external("testville"))
            await asyncio.sleep(0.05)
            go.set()
            await asyncio.gather(syncing, deleting)
        finally:
            mirror.fetch = real

    asyncio.run(scenario())
    assert "testville" not in app.external
    assert not [i for i, d in app.datasets.items() if d.get("catalog") == "testville"]


def test_bad_record_does_not_stop_the_schedule(web, monkeypatch):
    app = web.app
    web.docs["serve"](CAT, dcat(GOOD))
    web.post("/external-catalogs", json={"id": "testville", "title": "Testville", "url": CAT})
    app.external["broken"] = {"id": "broken", "enabled": True, "last_attempt": "not a date"}
    app.external["testville"]["last_attempt"] = None
    asyncio.run(app.tick())  # must not raise
    assert app.external["testville"]["status"] == "ok"
