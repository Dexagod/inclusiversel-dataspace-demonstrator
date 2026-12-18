"""Hub writes carry the seeder's token; a reset removes only what the seeder added."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
import seed  # noqa: E402

DOCS = [{"doc_id": "a" * 16, "title": "Seeded long ago"},
        {"doc_id": "b" * 16, "title": "Seeded", "added_by": "service-account-seeder"},
        {"doc_id": "c" * 16, "title": "Added by a person", "added_by": "ruben", "tags": [seed.RESTRICTED]}]


class Answer:
    def __init__(self, data=None, status=200):
        self.data, self.status_code, self.is_success, self.text = data, status, status < 400, ""

    def json(self):
        return self.data


@pytest.fixture
def hub(monkeypatch):
    calls = []
    monkeypatch.setattr(seed, "admin", lambda: {"Authorization": "Bearer t"})
    monkeypatch.setattr(seed.httpx, "get", lambda url, **kw: Answer(list(DOCS)))

    def write(method):
        def call(url, **kw):
            calls.append((method, url, kw.get("headers")))
            return Answer({}, 204 if method == "delete" else 200)
        return call

    for method in ("delete", "put", "post"):
        monkeypatch.setattr(seed.httpx, method, write(method))
    monkeypatch.setattr(seed.yaml, "safe_load", lambda text: [])  # no entries to ingest
    return calls


def test_clear_knowledge_keeps_peoples_documents(hub):
    assert seed.clear_knowledge() == 0
    deleted = [url.rsplit("/", 1)[-1] for m, url, _ in hub if m == "delete"]
    assert deleted == ["a" * 16, "b" * 16]
    assert all(h == {"Authorization": "Bearer t"} for _, _, h in hub)


def test_public_removes_restricted_whoever_added(hub):
    seed.knowledge(public=True)
    assert ("delete", f"{seed.VOCHUB}/documents/{'c' * 16}", {"Authorization": "Bearer t"}) in hub
    assert all(h == {"Authorization": "Bearer t"} for _, _, h in hub)  # the context PUT too


def test_new_seed_version_never_drops_a_persons_document():
    person = {"doc_id": "d" * 16, "title": "Guide", "url": "https://example.org/g", "chunks": 9, "added_by": "ruben"}
    seeded = {"doc_id": "e" * 16, "title": "Guide", "url": "https://example.org/g", "chunks": 9}
    new = {"doc_id": "f" * 16, "title": "Guide", "chunks": 10}
    assert seed.earlier_versions(new, {"url": "https://example.org/g"}, [person, seeded]) == [seeded]
