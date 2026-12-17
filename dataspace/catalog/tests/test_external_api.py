import pytest
from rdflib import Graph

import mirror
from conftest import token
from test_catalog import REG

PILOT = {"id": "testville", "title": "Pilot Testville", "url": "https://data.testville.example/catalog.ttl"}


@pytest.fixture
def api(client, monkeypatch):
    """The catalog client with public DNS for every name and a recording stand-in for the sync."""
    import app as app_module

    monkeypatch.setattr(mirror, "resolve", lambda host: ["127.0.0.1"] if host == "localhost" else ["93.184.216.34"])
    synced = []

    async def fake_sync(catalog_id):
        synced.append(catalog_id)
        return app_module.external[catalog_id]

    monkeypatch.setattr(app_module, "sync", fake_sync)
    client.synced = synced
    return client


def as_role(roles):
    return {"Authorization": f"Bearer {token(roles=roles)}"}


def test_add_requires_admin(api):
    api.headers.pop("Authorization")
    assert api.post("/external-catalogs", json=PILOT).status_code == 401
    assert api.post("/external-catalogs", json=PILOT, headers=as_role(["user"])).status_code == 403
    r = api.post("/external-catalogs", json=PILOT, headers=as_role(["admin"]))
    assert r.status_code == 201 and r.json()["sync_minutes"] == 1440 and r.json()["enabled"] is True
    assert api.synced == ["testville"]  # first sync triggered


def test_id_clash_with_builtin_422(api):
    assert api.post("/external-catalogs", json={**PILOT, "id": "belgium"}).status_code == 422


def test_duplicate_id_409(api):
    api.post("/external-catalogs", json=PILOT)
    assert api.post("/external-catalogs", json=PILOT).status_code == 409


def test_private_url_422(api):
    r = api.post("/external-catalogs", json={**PILOT, "url": "http://localhost/catalog.ttl"})
    assert r.status_code == 422 and "public" in r.text


def test_interval_minimum(api):
    assert api.post("/external-catalogs", json={**PILOT, "sync_minutes": 14}).status_code == 422


def test_list_is_open(api):
    api.post("/external-catalogs", json=PILOT)
    api.headers.pop("Authorization")
    r = api.get("/external-catalogs")
    assert r.status_code == 200 and [c["id"] for c in r.json()] == ["testville"]
    assert r.json()[0]["status"] == "never synced"


def test_edit_needs_admin_and_keeps_id(api):
    api.post("/external-catalogs", json=PILOT)
    assert api.patch("/external-catalogs/testville", json={"sync_minutes": 60},
                     headers=as_role(["user"])).status_code == 403
    r = api.patch("/external-catalogs/testville", json={"sync_minutes": 60, "enabled": False})
    assert r.status_code == 200 and r.json()["sync_minutes"] == 60 and r.json()["enabled"] is False
    assert api.patch("/external-catalogs/testville", json={"id": "other"}).status_code == 422
    assert api.patch("/external-catalogs/nope", json={"enabled": True}).status_code == 404


def test_sync_now_needs_admin(api):
    api.post("/external-catalogs", json=PILOT)
    assert api.post("/external-catalogs/testville/sync", headers=as_role(["user"])).status_code == 403
    assert api.post("/external-catalogs/testville/sync").status_code == 200
    assert api.post("/external-catalogs/nope/sync").status_code == 404


def test_registration_accepts_external_catalog_id(api):
    api.post("/external-catalogs", json=PILOT)
    assert api.put("/datasets/test-places", json={**REG, "catalog": "testville"}).status_code in (200, 201)


def test_delete_removes_mirrored_datasets(api):
    api.post("/external-catalogs", json=PILOT)
    api.put("/datasets/testville--a", json={**REG, "id": "testville--a", "catalog": "testville"})
    api.put("/datasets/test-places", json={**REG, "catalog": "belgium"})
    assert api.delete("/external-catalogs/testville", headers=as_role(["user"])).status_code == 403
    assert api.delete("/external-catalogs/testville").status_code == 204
    assert [d["id"] for d in api.get("/datasets").json()] == ["test-places"]
    assert api.get("/external-catalogs").json() == []


def test_external_in_catalogs_and_export(api):
    api.post("/external-catalogs", json={**PILOT, "country": "BEL"})
    cats = {c["id"]: c for c in api.get("/catalogs").json()}
    assert cats["testville"]["kind"] == "external" and cats["belgium"]["kind"] == "local"
    assert cats["testville"]["title"] == "Pilot Testville"
    g = Graph().parse(data=api.get("/catalog").text, format="turtle")
    assert any(str(s).endswith("/catalogs/testville") for s in g.subjects())
    assert api.get("/catalogs/testville").status_code == 200


def test_store_survives_restart(api, tmp_path, monkeypatch):
    api.post("/external-catalogs", json=PILOT)
    import importlib

    import app as app_module
    importlib.reload(app_module)
    from fastapi.testclient import TestClient
    with TestClient(app_module.app) as fresh:
        assert [c["id"] for c in fresh.get("/external-catalogs").json()] == ["testville"]
