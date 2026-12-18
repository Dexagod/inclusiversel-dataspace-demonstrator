"""Every write to the hub needs an admin token; reads stay open. Who added a document is recorded."""
import pytest
from fastapi.testclient import TestClient

import app as vochub
from conftest import bearer

client = TestClient(vochub.app)  # no lifespan: no embedding model or Qdrant
WRITES = [("post", "/documents/url", {"json": {"url": "https://example.org/"}}),
          ("put", "/context", {"json": {"text": "x"}}), ("delete", "/documents/0123456789abcdef", {})]
FILES = {"file": ("a.md", b"# A\ntext", "text/markdown")}


@pytest.fixture(autouse=True)
def captured(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(vochub, "ingest", lambda data, kind, name, meta: seen.append(meta) or {"doc_id": "x", **meta})
    monkeypatch.setattr(vochub, "CONTEXT_FILE", tmp_path / "context.md")
    return seen


@pytest.mark.parametrize("method,path,kw", WRITES)
def test_write_needs_admin_token(method, path, kw):
    assert getattr(client, method)(path, **kw).status_code == 401
    assert getattr(client, method)(path, headers=bearer(["user"]), **kw).status_code == 403


def test_upload_needs_admin_and_records_who(captured):
    assert client.post("/documents", files=FILES).status_code == 401
    assert client.post("/documents", files=FILES, headers=bearer(["user"])).status_code == 403
    r = client.post("/documents", files=FILES, headers=bearer(["admin"], username="ruben"))
    assert r.status_code == 201 and captured[-1]["added_by"] == "ruben"


def test_client_token_records_client(captured):
    r = client.post("/documents", files=FILES, headers=bearer(["admin"], username=None))
    assert r.status_code == 201 and captured[-1]["added_by"] == "viewer"


def test_reads_stay_open():
    assert client.get("/context").status_code == 200


def test_ingest_does_not_block_the_event_loop(monkeypatch):
    """Embedding a long document takes minutes: searches must still be answered meanwhile."""
    import asyncio
    import io
    import threading

    from fastapi import UploadFile

    released = threading.Event()

    def slow_ingest(data, kind, name, meta):
        if not released.wait(2):
            raise RuntimeError("event loop was blocked")
        return {"doc_id": "x"}

    monkeypatch.setattr(vochub, "ingest", slow_ingest)

    async def main():
        async def release():
            await asyncio.sleep(0.05)
            released.set()

        out, _ = await asyncio.gather(vochub.upload(UploadFile(io.BytesIO(b"# A"), filename="a.md"), None, None, None,
                                                    None, None, None, claims={"preferred_username": "x"}), release())
        return out

    assert asyncio.run(main()) == {"doc_id": "x"}
