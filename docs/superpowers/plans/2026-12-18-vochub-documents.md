# Vocabulary-hub documents in the viewer (and automatic call logging) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Admins add (by URL or upload) and remove hub documents and edit the permanent context from the viewer, with
the hub checking every write itself; and the viewer's call log works whenever `CALL_LOG=1`, with no collector.

**Architecture:** The hub gets the catalog's token check (copied) on its four write routes and records `added_by`;
URL ingestion gets the mirror's public-address rule (copied). The viewer's allowlisted write proxy is generalized
from catalog-only to catalog + hub, with a multipart pass-through for uploads. The connector appends call-log lines
to a file on a named volume that the viewer mounts read-only.

**Tech Stack:** FastAPI + PyJWT (hub), standard-library Python + vanilla JS (viewer), httpx (seed), Docker Compose.

**Spec:** `docs/superpowers/specs/2026-12-17-vochub-documents-design.md` (approved 2026-12-17). Call logging: user
request 2026-12-18 ("every time I start or restart, it automatically enables the logging"); design in this plan.

## Global Constraints

- Hub writes (`POST /documents`, `POST /documents/url`, `DELETE /documents/{id}`, `PUT /context`) need a Bearer token
  with realm role `admin`, audience `dataspace-catalog`; reads stay open. 401 without/invalid token, 403 without
  `admin`, 503 when Keycloak's keys are unreachable (same as `dataspace/catalog/auth.py`).
- Services share no code: copy, do not import across `dataspace/catalog`, `dataspace/vochub`, `dataspace/connector`.
- URL ingestion: http(s) only, every hop resolves to public addresses only (`ipaddress.is_global`), at most 3
  redirects, 30 s total; error text never names the resolved IP. 50 MB limit unchanged.
- `added_by` = token `preferred_username`, else `azp`. The seeder's is `service-account-seeder`.
- `clear-knowledge` deletes only documents with no `added_by` or `added_by == "service-account-seeder"`.
- Viewer hub write routes: `POST /api/vochub/documents` (multipart, at most 51 MiB body), `POST
  /api/vochub/documents/url`, `PUT /api/vochub/context` (JSON, at most 64 KiB), `DELETE
  /api/vochub/documents/{16 hex}`; upstream timeout 300 s for the hub, 120 s for the catalog (unchanged).
- Call log: `CALL_LOG=1` in `dataspace/.env` is the only switch. File `/logs/calls.jsonl` on volume
  `accessibility-dataspace-call-logs`; connector writes, viewer reads (`:ro`). File kept to the last 1000 lines once
  it passes 4 MiB.
- No `git commit` by the agent (user rule): "Commit" steps are replaced by a ledger line; the user commits.
- Done = `make check`, `make test` (dataspace, sources, viewer) green; `make e2e` against the rebuilt local stack.

## Review Focus

1. A document added by a person survives `make reset-knowledge` but is still removed by `make public` if tagged
   restricted — Task 3 tests both.
2. A URL that redirects to `http://catalog:8000/` or `169.254.169.254` is refused at the hop — Task 2 tests it.
3. An upload just over 50 MB through the viewer gets a readable 413, not a hang or a 502 — Task 4 tests the viewer cap.
4. A non-admin who crafts the request by hand gets 403 from the hub even though the viewer forwarded it — Task 1.
5. The viewer started before the connector ever logged shows "waiting", not an error — Task 6 (missing file).

---

### Task 1: Hub checks admin tokens and records `added_by`

**Files:**
- Create: `dataspace/vochub/auth.py` (copy of `dataspace/catalog/auth.py`; messages say "the vocabulary hub")
- Create: `dataspace/vochub/tests/conftest.py` (token helper + signing-key fixture, as in catalog's conftest)
- Create: `dataspace/vochub/tests/test_auth.py`
- Modify: `dataspace/vochub/app.py` (write routes), `dataspace/vochub/tests/test_context.py` (send a token),
  `dataspace/vochub/requirements.txt` (`pyjwt[crypto]>=2.8`), `dataspace/docker-compose.yml` (vochub env
  `AUTH_PUBLIC_URL`, `AUTH_JWKS_URL` as for catalog)

**Interfaces:**
- Produces: `auth.require_admin(authorization) -> dict` (claims); `ingest(data, content_type, name, meta)` where
  `meta["added_by"]` is stored on every passage payload and returned in `GET /documents`.

- [ ] **Step 1: Write the failing tests** in `test_auth.py` (no lifespan; monkeypatch `app.ingest` to capture `meta`):

```python
WRITES = [("post", "/documents/url", {"json": {"url": "https://example.org/"}}),
          ("put", "/context", {"json": {"text": "x"}}), ("delete", "/documents/0123456789abcdef", {})]

@pytest.mark.parametrize("method,path,kw", WRITES)
def test_write_needs_token(method, path, kw):
    assert getattr(client, method)(path, **kw).status_code == 401
    assert getattr(client, method)(path, headers=bearer(["user"]), **kw).status_code == 403

def test_upload_needs_admin_and_records_who():
    files = {"file": ("a.md", b"# A\ntext", "text/markdown")}
    assert client.post("/documents", files=files).status_code == 401
    r = client.post("/documents", files=files, headers=bearer(["admin"], username="ruben"))
    assert r.status_code == 201 and captured[-1]["added_by"] == "ruben"

def test_seeder_token_records_client():  # client-credentials token: preferred_username service-account-seeder
    ...assert captured[-1]["added_by"] == "service-account-seeder"

def test_reads_stay_open():
    assert client.get("/context").status_code == 200
```

- [ ] **Step 2: Run, expect FAIL** — `cd dataspace/vochub && uv run --python 3.12 --with-requirements requirements.txt --with pytest pytest -q tests/test_auth.py` → 201/200 where 401 expected.
- [ ] **Step 3: Implement** `Depends(require_admin)` on the four writes; `upload` and `from_url` take the claims and
  pass `added_by=claims.get("preferred_username") or claims.get("azp")`; `doc` gets `"added_by"`. Update
  `test_context.py` to send an admin token.
- [ ] **Step 4: Run the hub suite, expect PASS.**
- [ ] **Step 5: Ledger line** (no commit).

### Task 2: Public addresses only for "add by URL"

**Files:**
- Modify: `dataspace/vochub/app.py` (`from_url` uses `fetch_public`), add `resolve`, `check_public`,
  `fetch_public` (copied rule from `dataspace/catalog/mirror.py`, without the allowlist)
- Test: `dataspace/vochub/tests/test_fetch.py`

**Interfaces:**
- Produces: `async fetch_public(url: str, transport=None) -> httpx.Response` raising `ValueError` with a readable,
  IP-free reason; `from_url` maps it to 422.

- [ ] **Step 1: Failing tests** (monkeypatch `app.resolve`; `httpx.MockTransport`):
  `test_private_url_refused` (`http://catalog:8000/` → `ValueError` "public"),
  `test_redirect_to_private_refused` (public 302 → `http://169.254.169.254/` refused, second URL never requested),
  `test_public_redirect_followed`, `test_gzipped_page_read` (content-encoding gzip body decodes),
  `test_reason_has_no_ip` (`"10.0.0.7" not in str(err)`), and route-level `test_from_url_private_422` (admin token).
- [ ] **Step 2: Run, expect FAIL** (no `fetch_public`).
- [ ] **Step 3: Implement**: manual redirect loop (`follow_redirects=False`, max 3), `check_public` in
  `asyncio.to_thread` before each hop, `asyncio.wait_for(…, 30)`; `r.content` from a plain `get` (no re-wrapping, so
  no double decompression); keep the 50 MB check and the 502 for upstream HTTP errors. `shortcut:` comment for DNS
  rebinding as in the mirror.
- [ ] **Step 4: Hub suite PASS.** **Step 5: Ledger line.**

### Task 3: Seeder sends its token to the hub; reset keeps people's documents

**Files:**
- Modify: `sources/seed.py` (`ingest`, `knowledge`, `keep_one_version`, `clear_knowledge`: `headers=admin()` on hub
  writes; `clear_knowledge` filter), `sources/tests/e2e.py` (hub upload/delete with the seeder token),
  `sources/Makefile` (`test` also runs `tests/test_seed_knowledge.py`)
- Test: `sources/tests/test_seed_knowledge.py`

**Interfaces:**
- Consumes: `added_by` from Task 1.
- Produces: `seeded(doc: dict) -> bool` in `seed.py` (`not doc.get("added_by") or doc["added_by"] == SEEDER`).

- [ ] **Step 1: Failing tests** (monkeypatch `seed.httpx.get/delete` and `seed.admin`):
  `test_clear_knowledge_keeps_peoples_documents` (docs added_by None / service-account-seeder / "ruben" → only the
  first two deleted, every delete carries `Authorization`); `test_public_removes_restricted_whoever_added`
  (`knowledge(public=True)` deletes a "ruben" doc tagged restricted).
- [ ] **Step 2: FAIL.** **Step 3: Implement**; `clear_knowledge` prints how many it kept (`= kept N documents added
  by people`). **Step 4: `make -C sources test` PASS.** **Step 5: Ledger line.**

### Task 4: Viewer forwards hub writes

**Files:**
- Modify: `viewer/server.py` (`WRITES`, `write_route`, `catalog_write` → `service_write`, `do_POST/PUT/DELETE/PATCH`)
- Test: `viewer/tests/test_server.py` (Stub hub accepts the writes; new `HubWriteTests`)

**Interfaces:**
- Produces: `write_route(method, target) -> (service, path)`; LookupError otherwise. `WRITES` entries
  `(method, service, path_regex)`; hub doc id regex `[0-9a-f]{16}`.

- [ ] **Step 1: Failing tests:** upload multipart is passed through byte-for-byte with its `Content-Type` (boundary)
  and the token; `POST documents/url` and `PUT context` JSON forwarded; `DELETE documents/<16 hex>` forwarded,
  `DELETE documents/../x` refused; multipart refused on the JSON routes (415); body over 51 MiB refused with 413
  before reading; cross-site refused (403); existing catalog write tests still pass; `PUT` on any other path stays
  read-only.
- [ ] **Step 2: FAIL.** **Step 3: Implement:** per-route body rule (multipart only for `POST /documents`, cap
  51 MiB; JSON elsewhere, cap 64 KiB), timeout 300 s for `vochub`, messages name the service ("The vocabulary hub
  refused…"). **Step 4: `make -C viewer test` PASS.** **Step 5: Ledger line.**

### Task 5: Viewer documents admin UI

**Files:**
- Modify: `viewer/static/index.html` (admin bar above the document list: "Add by URL", "Upload file", "Edit
  context" buttons, hidden unless admin; one `<dialog id="document-dialog">` with mode url|file; context editor
  dialog), `viewer/static/app.js`, `viewer/static/model.mjs`, `viewer/static/styles.css` (reuse `.catalog-form`)
- Test: `viewer/tests/model.test.mjs`

**Interfaces:**
- Consumes: Task 4 routes. Produces: `documentMeta(fields) -> object` in `model.mjs` (trims, drops empty, `tags`
  string → array for JSON).

- [ ] **Step 1: Failing test** `documentMeta({title:' A ', tags:'x, y,', language:''})` →
  `{title:'A', tags:['x','y']}`.
- [ ] **Step 2: FAIL.** **Step 3: Implement:** `documentMeta`; in `app.js` `sendForm(path, formData)` (fetch
  without JSON header, 310 s timeout), add/upload/remove (confirm) / save context; a duplicate answer shows
  "Already in the hub"; after each change `loadVocabulary()`; each document row gets "Remove" for admins and shows
  `added_by`. Empty-state text no longer only says "run make". **Step 4: `make -C viewer check` PASS.**
  **Step 5: Ledger line.**

### Task 6: Call log on a shared volume

**Files:**
- Modify: `dataspace/connector/server.py` (`logged` also appends to `CALL_LOG_FILE` when set),
  `dataspace/docker-compose.yml` (connector `CALL_LOG_FILE: /logs/calls.jsonl`, volume `call-logs:/logs`; top-level
  `call-logs: {name: accessibility-dataspace-call-logs}`), `viewer/docker-compose.yml` (viewer
  `VIEWER_LOG_FILE: /logs/calls.jsonl`, external volume mounted `:ro`)
- Delete: `viewer/docker-compose.demo.yml`, `viewer/collect_logs.py`; `viewer/Makefile` targets `logs`, `demo-up`
- Test: `dataspace/connector/tests/test_call_log.py`

**Interfaces:**
- Produces: `append_call_log(path: str, line: str, limit=4 * 1024 * 1024, keep=1000) -> None` in
  `dataspace/connector/server.py`.

- [ ] **Step 1: Failing tests:** `test_logged_appends_to_file` (CALL_LOG on, `CALL_LOG_FILE` tmp → one JSON line
  that `viewer`'s format accepts: `call_log == 1`, `start`, `tool`, `ms`); `test_file_trimmed_to_last_lines`
  (limit 200 bytes, keep 2 → last two lines remain); `test_unwritable_file_does_not_break_the_call` (directory path
  → call still returns, stdout line still printed).
- [ ] **Step 2: FAIL.** **Step 3: Implement** (append; when size > limit rewrite the last `keep` lines via temp file
  + `replace`; `OSError` ignored after one stderr warning). **Step 4: `make -C dataspace test` PASS;**
  `docker compose -f viewer/docker-compose.yml --env-file dataspace/.env config -q` OK. **Step 5: Ledger line.**

### Task 7: ADR, docs, full verification

**Files:**
- Create: `dataspace/docs/adr/0014-hub-writes-and-call-log.md`
- Modify: `dataspace/README.md` (hub auth, `CALL_LOG` now also feeds the viewer, ADR list), `viewer/README.md`
  (documents admin, eight write routes, call log section without collector), `AGENTS.md` (current state),
  root `README.md` if it mentions the collector or read-only hub.

- [ ] **Step 1:** Write ADR 0014 and the doc changes.
- [ ] **Step 2:** `make check && make test` (root), rebuild local stack (`make -C dataspace up`, `make -C viewer up`),
  `make -C sources e2e`. Expected: all green.
- [ ] **Step 3:** Final whole-branch review (fresh reviewer, most capable model), one fix pass, ledger.
