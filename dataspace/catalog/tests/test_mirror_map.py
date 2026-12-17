import json
import re
from pathlib import Path

from rdflib import Graph

import mirror
from test_catalog import REG

PILOT = (Path(__file__).parent / "fixtures" / "pilot-catalog.ttl").read_text()


def run():
    found, skipped = mirror.candidates(PILOT, "text/turtle", "testville")
    return {c["id"]: c for c in found}, {s["title"]: s["reason"] for s in skipped}


def test_complete_dataset_maps_every_field():
    c = run()[0]["testville--lift-status"]
    assert c["catalog"] == "testville"
    assert c["title"] == "Lift status" and c["description"] == "Live status of public lifts in Testville."
    assert c["publisher"] == {"name": "City of Testville", "url": "https://testville.example/"}
    assert c["licence"] == "https://creativecommons.org/licenses/by/4.0/" and not c.get("licence_note")
    assert c["endpoint_url"] == "https://api.testville.example/lifts/"
    assert c["openapi_url"] == "https://api.testville.example/lifts/openapi.json"
    assert sorted(c["keywords"]) == ["elevator", "lift"] and c["themes"] == ["tran"]
    assert sorted(c["languages"]) == ["en", "nl"] and c["spatial"] == ["Testville"]
    assert c["update_frequency"] == "WEEKLY" and c["landing_page"] == "https://testville.example/lifts"
    assert c["contact_email"] == "data@testville.example"
    assert c["conforms_to"] == [{"url": "https://example.org/lift-schema", "title": "Lift schema"}]
    assert c["access_note"] == "Free, no key needed."
    assert c["operations"] == ["getLifts"]
    assert c["assessment"] == {"methods": ["official"], "note": "Reported by the operator."}
    assert c["records"] == {"at": ["lifts"], "name": ["name"]}
    assert c["mirror"] == {"catalog": "testville", "source_uri": "https://data.testville.example/lifts"}
    assert c["source_dcat"]["uri"] == "https://data.testville.example/lifts"
    assert "Live status" in c["source_dcat"]["turtle"]


def test_no_licence_gets_note():
    c = run()[0]["testville--parking"]
    assert c["licence"] is None and c["licence_note"] == "Reuse allowed with attribution"


def test_dataset_served_twice_one_candidate():
    assert [i for i in run()[0] if "lift" in i] == ["testville--lift-status"]


def test_dataset_without_service_skipped():
    assert "no data service" in run()[1]["Accessibility report 2026"]


def test_service_without_description_skipped():
    assert "endpointDescription" in run()[1]["Public toilets"]


def test_slug_fits_id_pattern():
    s = mirror.slug("A" * 80 + " / weird ÷ chars", 63 - len("testville--"))
    full = "testville--" + s
    assert re.fullmatch(r"[a-z0-9][a-z0-9-]{1,62}", full) and not s.endswith("-")


FULL = {**REG, "landing_page": "https://example.org/places", "contact_email": "info@example.org",
        "access_note": "Ask for a key at example.org", "themes": ["accessibility", "tourism"],
        "operations": [], "records": {"at": ["places"], "name": ["name"]}}


def test_export_has_provisional_properties(client):
    client.put("/datasets/test-places", json=FULL)
    g = Graph().parse(data=client.get("/catalog").text, format="turtle")
    q = """SELECT ?v WHERE { ?d <http://purl.org/dc/terms/identifier> "test-places" ;
                                <urn:accessibility-dataspace:provisional:%s> ?v }"""
    stored = client.get("/datasets/test-places").json()  # as validated, defaults filled in
    assert [json.loads(str(r.v)) for r in g.query(q % "records")] == [stored["records"]]
    assert [json.loads(str(r.v)) for r in g.query(q % "assessment")] == [FULL["assessment"]]
    assert not list(g.query(q % "operations"))  # empty list: left out, like any empty field


def test_round_trip(client):
    client.put("/datasets/test-places", json=FULL)
    client.put("/datasets/no-licence", json={**REG, "id": "no-licence", "licence": None, "licence_note": "terms unknown"})
    found, skipped = mirror.candidates(client.get("/catalog").text, "text/turtle", "mirror")
    by_id = {c["id"]: c for c in found}
    assert not skipped and set(by_id) == {"mirror--test-places", "mirror--no-licence"}
    c = by_id["mirror--test-places"]
    stored = client.get("/datasets/test-places").json()
    for field in ("title", "description", "publisher", "licence", "endpoint_url", "keywords", "themes", "languages",
                  "spatial", "update_frequency", "landing_page", "contact_email", "conforms_to", "access_note",
                  "records", "assessment"):
        got, want = c.get(field), stored.get(field)
        if isinstance(want, list) and want and not isinstance(want[0], dict):
            got, want = sorted(got), sorted(want)
        if field == "publisher":
            want = {"name": want["name"], "url": None}
        assert got == want, field
    assert c["openapi_url"] == "http://localhost:8001/services/test-places/openapi.json"
    assert by_id["mirror--no-licence"]["licence_note"] == "terms unknown"
