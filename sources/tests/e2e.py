"""End-to-end check against a running stack (`docker compose up`). Run with `make e2e` in sources/ after `make up register`."""

import asyncio
import json
import os
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from mcp import Client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client

sys.path.insert(0, str(Path(__file__).parent.parent))
from seeder_token import seeder_token  # noqa: E402

CATALOG = os.environ.get("CATALOG", "http://localhost:8001")
VOCHUB = os.environ.get("VOCHUB", "http://localhost:8002")
MCP = os.environ.get("MCP", "http://localhost:8800/mcp")
AUTH = os.environ.get("AUTH_URL", "http://localhost:8080/auth").rstrip("/")

DOC = b"""# Picto Access levels

## Level A
A green pictogram (level A) means the place can be used autonomously.

## Level C
A red pictogram (level C) means the place is not accessible for this disability.
"""


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        raise SystemExit(1)


def payload(result):
    return json.loads(result.content[0].text)


def check_anonymous_client_refused():
    """A client registered anonymously (no account) must not get a token the connector accepts."""
    reg = httpx.post(f"{AUTH}/realms/dataspace/clients-registrations/openid-connect",
                     json={"client_name": "e2e-anonymous", "grant_types": ["client_credentials"]})
    if reg.status_code != 201:
        check(True, f"anonymous client_credentials registration refused ({reg.status_code})")
        return
    client = reg.json()
    try:
        tok = httpx.post(f"{AUTH}/realms/dataspace/protocol/openid-connect/token",
                         data={"grant_type": "client_credentials", "client_id": client["client_id"],
                               "client_secret": client.get("client_secret", "")})
        status = tok.status_code
        if tok.is_success:
            status = httpx.post(MCP, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                headers={"Accept": "application/json, text/event-stream",
                                         "Authorization": f"Bearer {tok.json()['access_token']}"}).status_code
        check(status in (400, 401, 403), f"connector refuses a token of an anonymously registered client ({status})")
    finally:
        httpx.delete(client["registration_client_uri"],
                     headers={"Authorization": f"Bearer {client['registration_access_token']}"})


FIXTURES = Path(__file__).parent / "fixtures"
ALLOWED_HINT = ("set MIRROR_ALLOWED_HOSTS=host.docker.internal,catalog in dataspace/.env and recreate the catalog "
                "and connector (docker compose up -d catalog connector): the test pilot is served from this machine")


async def check_external_catalog(mcp):
    """Mirror a fixture pilot catalog served from this machine, call its dataset through the connector, remove it."""
    handler = partial(SimpleHTTPRequestHandler, directory=str(FIXTURES))
    handler.log_message = lambda *a: None
    server = ThreadingHTTPServer(("0.0.0.0", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    admin = {"Authorization": f"Bearer {seeder_token()}"}
    url = f"http://host.docker.internal:{server.server_port}/e2e-pilot.ttl"
    try:
        httpx.delete(f"{CATALOG}/external-catalogs/e2e-pilot", headers=admin)  # left over from an aborted run
        r = httpx.post(f"{CATALOG}/external-catalogs", headers=admin,
                       json={"id": "e2e-pilot", "title": "E2E test pilot", "url": url})
        if r.status_code != 201 and "public" in r.text:
            check(False, ALLOWED_HINT)
        check(r.status_code == 201, f"external catalog added ({r.status_code}{' ' + r.text[:200] if r.status_code != 201 else ''})")
        rec = httpx.post(f"{CATALOG}/external-catalogs/e2e-pilot/sync", headers=admin, timeout=120).json()
        reasons = " ".join([rec.get("error") or ""] + [s["reason"] for s in rec.get("skipped", [])])
        if rec["status"] != "ok" and "public" in reasons:
            check(False, ALLOWED_HINT)
        check(rec["status"] == "ok" and rec["datasets"] == ["e2e-pilot--directory"],
              f"external catalog mirrored{' (' + reasons + ')' if reasons.strip() else ''}")
        hits = payload(await mcp.call_tool("catalog_search", {"query": "E2E pilot directory"}))["results"]
        check(any(h["id"] == "e2e-pilot--directory" and not h["credentials_configured"] for h in hits),
              "catalog_search finds the mirrored dataset, without credentials")
        res = payload(await mcp.call_tool("call_source_operation", {
            "dataset_id": "e2e-pilot--directory", "operation_id": "search_datasets", "params": {"q": "pictoaccess"}}))
        check(res["provenance"]["status"] == 200 and any(d["id"] == "pictoaccess" for d in res["data"]),
              "call_source_operation calls the mirrored dataset's API")
    finally:
        httpx.delete(f"{CATALOG}/external-catalogs/e2e-pilot", headers=admin)
        server.shutdown()
    check(httpx.get(f"{CATALOG}/datasets/e2e-pilot--directory").status_code == 404,
          "removing the external catalog removes its mirrored dataset")


async def main():
    ids = [d["id"] for d in httpx.get(f"{CATALOG}/datasets").json()]
    check({"iedereenoveral-food-and-drink", "iedereenoveral-toilets", "pictoaccess", "acceslibre"} <= set(ids), f"catalog lists the registered datasets ({ids})")
    check("endpointDescription" in httpx.get(f"{CATALOG}/catalog").text, "catalog exports DCAT with endpointDescription")

    # Fictional test document: searched only within its own tag, and always removed again.
    hub_admin = {"Authorization": f"Bearer {seeder_token()}"}
    upload = {"files": {"file": ("e2e-levels.md", DOC, "text/markdown")}, "data": {"language": "en", "tags": "e2e-test"}}
    check(httpx.post(f"{VOCHUB}/documents", **upload, timeout=60).status_code == 401, "vochub refuses an upload without a token")
    r = httpx.post(f"{VOCHUB}/documents", **upload, headers=hub_admin, timeout=60)
    check(r.status_code == 201, f"vochub ingests a Markdown file ({r.status_code})")
    try:
        hits = httpx.get(f"{VOCHUB}/search",
                         params={"q": "Que signifie un pictogramme vert ?", "k": 1, "tag": "e2e-test"}).json()
        check(hits and hits[0]["heading"].endswith("Level A"), "French question finds the English 'Level A' passage")
    finally:
        httpx.delete(f"{VOCHUB}/documents/{r.json()['doc_id']}", headers=hub_admin)
    left = [d for d in httpx.get(f"{VOCHUB}/documents").json() if "e2e-test" in d["tags"]]
    check(not left, "the test document is removed from vochub again")

    denied = httpx.post(MCP, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                        headers={"Accept": "application/json, text/event-stream"})
    check(denied.status_code == 401, f"connector refuses an MCP call without a token ({denied.status_code})")
    check_anonymous_client_refused()

    # The seeder token carries the connector audience; real MCP clients get theirs through the OAuth flow.
    http = create_mcp_http_client(headers={"Authorization": f"Bearer {seeder_token()}"})
    async with Client(streamable_http_client(MCP, http_client=http)) as mcp:
        listed = {t.name: t for t in (await mcp.list_tools()).tools}
        check(set(listed) == {"vochub_search", "catalog_search", "catalog_get_dataset", "get_openapi",
                              "call_source_operation"}, f"connector lists the five tools")
        check("# How to search" in listed["vochub_search"].description,
              "vochub_search's description carries the search rules (dataspace/config/search-rules.md)")
        vh = payload(await mcp.call_tool("vochub_search", {"question": "accessibility label", "k": 1}))
        check(vh.get("results") and "context" not in vh, "vochub_search returns passages only")
        hits = payload(await mcp.call_tool("catalog_search", {"query": "wheelchair restaurant Ghent"}))["results"]
        check(any(h["id"] == "iedereenoveral-food-and-drink" for h in hits), "catalog_search via MCP")
        api = payload(await mcp.call_tool("get_openapi", {"dataset_id": "pictoaccess"}))
        check("pictoaccess_search_places" in [o["operation_id"] for o in api["operations"]], "get_openapi condenses operations")
        res = payload(await mcp.call_tool("call_source_operation", {
            "dataset_id": "pictoaccess", "operation_id": "pictoaccess_search_places",
            "params": {"city": "Limoges", "mobility": ["autonomous"], "limit": 1}}))
        check(res["provenance"]["status"] == 200 and res["data"]["total"] > 0,
              "call_source_operation returns data with provenance (PictoAccess snapshot)")
        bad = payload(await mcp.call_tool("call_source_operation", {
            "dataset_id": "pictoaccess", "operation_id": "pictoaccess_search_places", "params": {"town": "Gent"}}))
        check("not in the OpenAPI" in bad.get("error", ""), "invented parameters are refused")

        # Live, with a real key: only when ACCESLIBRE_API_KEY is set for the connector.
        al = payload(await mcp.call_tool("catalog_search", {"query": "Acceslibre"}))["results"]
        if next(h for h in al if h["id"] == "acceslibre")["credentials_configured"]:
            res = payload(await mcp.call_tool("call_source_operation", {
                "dataset_id": "acceslibre", "operation_id": "listErps", "params": {"commune": "Rouen", "page_size": 1}}))
            check(res["provenance"]["status"] == 200, "call_source_operation injects the Acceslibre API key")
        else:
            print("skip Acceslibre key check: ACCESLIBRE_API_KEY not configured")

        # Live: needs internet, calls the IedereenOveral API through its adapter.
        res = payload(await mcp.call_tool("call_source_operation", {
            "dataset_id": "iedereenoveral-food-and-drink", "operation_id": "iedereenoveral_food_and_drink_search_places",
            "params": {"town": "Gent", "limit": 5}}))
        places = res["data"]["places"]
        check(res["provenance"]["status"] == 200 and places and len(json.dumps(res)) < 6000,
              f"IedereenOveral search for Gent returns {res['data']['total']} compact places")
        res = payload(await mcp.call_tool("call_source_operation", {
            "dataset_id": "iedereenoveral-food-and-drink", "operation_id": "iedereenoveral_food_and_drink_get_place",
            "params": {"place_id": places[0]["id"]}}))
        check(res["data"].get("accessibility") is not None and not res.get("truncated"),
              f"IedereenOveral place detail fits untruncated ({len(json.dumps(res))} chars)")
        await check_external_catalog(mcp)
    print("e2e passed")


asyncio.run(main())
