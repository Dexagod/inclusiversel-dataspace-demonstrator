import json

import pytest
from starlette.testclient import TestClient

import auth
import server
from conftest import token

MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}


@pytest.fixture
def client():
    with TestClient(server.mcp.streamable_http_app(stateless_http=True), base_url="http://127.0.0.1:8800") as c:
        yield c


def post(client, body, tok=None):
    headers = {**MCP_HEADERS, **({"Authorization": f"Bearer {tok}"} if tok else {})}
    return client.post("/mcp", json=body, headers=headers)


def test_mcp_without_token_401(client):
    r = post(client, INIT)
    assert r.status_code == 401 and "resource_metadata=" in r.headers["www-authenticate"]


def test_protected_resource_metadata(client):
    r = client.get("/.well-known/oauth-protected-resource/mcp")
    assert r.status_code == 200 and [u.rstrip("/") for u in r.json()["authorization_servers"]] == [auth.ISSUER]


@pytest.mark.parametrize("tok", [token(exp_in=-10), token(aud="dataspace-catalog"), token(roles=[]),
                                 token(iss="http://evil.example/realms/dataspace")])
def test_bad_tokens_refused(client, tok):
    r = post(client, INIT, tok)
    assert r.status_code == 401 and "resource_metadata=" in r.headers["www-authenticate"]


def test_valid_token_lists_tools(client):
    assert post(client, INIT, token()).status_code == 200
    r = post(client, LIST, token())
    assert r.status_code == 200
    names = {t["name"] for t in json.loads(r.text.split("data: ")[-1])["result"]["tools"]} if "data: " in r.text \
        else {t["name"] for t in r.json()["result"]["tools"]}
    assert names == {"vochub_search", "catalog_search", "catalog_get_dataset", "get_openapi", "call_source_operation"}


def test_replay_requires_token(client, monkeypatch):
    async def get_json(*a, **k):
        return []

    monkeypatch.setattr(server, "_get_json", get_json)
    body = {"tool": "catalog_search", "args": {"query": "x"}}
    assert client.post("/demo/replay", json=body).status_code == 401
    assert client.post("/demo/replay", json=body, headers={"Authorization": f"Bearer {token(roles=[])}"}).status_code == 403
    assert client.post("/demo/replay", json=body, headers={"Authorization": f"Bearer {token()}"}).status_code == 200


def test_health_open(client):
    assert client.get("/health").status_code == 200


def test_jwks_unreachable_never_500(client, monkeypatch):
    def down(t):
        raise auth.Unavailable("login service unreachable")

    monkeypatch.setattr(auth, "_signing_key", down)
    assert post(client, INIT, token()).status_code in (401, 503)
    assert client.post("/demo/replay", json={}, headers={"Authorization": f"Bearer {token()}"}).status_code == 503
    assert client.get("/health").status_code == 200


REAL_SIGNING_KEY = auth._signing_key  # the autouse fixture replaces it; these tests want the real one


def serve_jwks(body):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Jwks(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server_ = HTTPServer(("127.0.0.1", 0), Jwks)
    threading.Thread(target=server_.serve_forever, daemon=True).start()
    return server_


def test_real_jwks_connection_failure(client, monkeypatch):
    import jwt

    monkeypatch.setattr(auth, "_signing_key", REAL_SIGNING_KEY)
    monkeypatch.setattr(auth, "_jwks", jwt.PyJWKClient("http://127.0.0.1:1/certs"))
    r = post(client, INIT, token())
    assert r.status_code not in range(200, 300) and r.status_code != 500
    assert client.post("/demo/replay", json={}, headers={"Authorization": f"Bearer {token()}"}).status_code == 503
    assert client.get("/health").status_code == 200


@pytest.mark.parametrize("body", [b'{"keys": []}', b"not json at all"])
def test_real_jwks_garbage_or_unknown_kid_401(client, monkeypatch, body):
    import jwt

    srv = serve_jwks(body)
    try:
        monkeypatch.setattr(auth, "_signing_key", REAL_SIGNING_KEY)
        monkeypatch.setattr(auth, "_jwks", jwt.PyJWKClient(f"http://127.0.0.1:{srv.server_port}/certs"))
        assert post(client, INIT, token()).status_code == 401
        assert client.post("/demo/replay", json={}, headers={"Authorization": f"Bearer {token()}"}).status_code == 401
    finally:
        srv.shutdown()


def test_metadata_lists_the_scopes_clients_must_request(client):
    r = client.get("/.well-known/oauth-protected-resource/mcp")
    assert r.status_code == 200 and r.json()["scopes_supported"] == ["connector-audience", "roles", "profile"]


def test_token_without_the_scopes_refused(client):
    # a client registered with its own scope list but not ours: Keycloak leaves them out of the token
    r = post(client, INIT, token(scope="openid profile"))
    assert r.status_code == 403 and "insufficient_scope" in r.headers["www-authenticate"]
