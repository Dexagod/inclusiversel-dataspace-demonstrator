import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import jwt

import auth
from conftest import token
from test_catalog import REG

REAL_SIGNING_KEY = auth._signing_key  # the autouse fixture replaces it; these tests want the real one


def put(client, tok=None):
    headers = {"Authorization": f"Bearer {tok}"} if tok else {}
    client.headers.pop("Authorization", None)
    return client.put("/datasets/test-places", json=REG, headers=headers)


def test_write_without_token_401(client):
    r = put(client)
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"


def test_write_user_role_403(client):
    assert put(client, token(roles=["user"])).status_code == 403


def test_write_wrong_audience_401(client):
    assert put(client, token(aud="dataspace-connector")).status_code == 401


def test_write_expired_401(client):
    assert put(client, token(exp_in=-10)).status_code == 401


def test_write_wrong_issuer_401(client):
    assert put(client, token(iss="http://evil.example/realms/dataspace")).status_code == 401


def test_write_admin_ok(client):
    assert put(client, token()).status_code == 200


def test_reads_open(client):
    client.headers.pop("Authorization")
    for path in ("/datasets", "/catalog", "/health"):
        assert client.get(path).status_code == 200


def test_jwks_unreachable_503(client, monkeypatch):
    def down(t):
        raise auth.Unavailable("login service unreachable")

    monkeypatch.setattr(auth, "_signing_key", down)
    r = put(client, token())
    assert r.status_code == 503 and "login service" in r.text


def test_jwks_connection_failure_maps_to_503(client, monkeypatch):
    monkeypatch.setattr(auth, "_signing_key", REAL_SIGNING_KEY)
    monkeypatch.setattr(auth, "_jwks", jwt.PyJWKClient("http://127.0.0.1:1/certs"))
    r = put(client, token())
    assert r.status_code == 503 and "login service" in r.text


def test_unknown_kid_is_401(client, monkeypatch):
    class Jwks(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"keys": []}).encode())

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Jwks)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(auth, "_signing_key", REAL_SIGNING_KEY)
        monkeypatch.setattr(auth, "_jwks", jwt.PyJWKClient(f"http://127.0.0.1:{server.server_port}/certs"))
        r = put(client, token(headers={"kid": "rotated-away"}))
    finally:
        server.shutdown()
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
