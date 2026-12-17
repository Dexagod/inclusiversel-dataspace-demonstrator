# External catalogs (piece 2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An admin adds a pilot's DCAT catalog URL; the central catalog mirrors its datasets' metadata into one
sub-catalog on a schedule and on demand; the connector finds and calls them with no tool changes; a viewer tab
manages the list.

**Architecture:** A new pure module `dataspace/catalog/mirror.py` turns a DCAT document into registration
candidates and does the public-address check and the guarded fetch. `app.py` keeps the store
(`/data/external/<id>.json`), the API, the sync orchestration and a once-a-minute background task. Mirrored
datasets are ordinary registration files with an extra `mirror` field, so search, export and the connector see them
without new paths. The connector refuses credentials for records with `mirror` and re-checks their endpoint address.
The viewer proxies five catalog routes with the user's token and adds a "Catalogs" tab.

**Tech Stack:** FastAPI, rdflib, httpx (catalog, connector); PyJWT; standard-library viewer with a static front end;
Keycloak realm import.

**Spec:** `docs/superpowers/specs/2026-12-09-pilot-catalogs-and-auth-design.md`, section "Part 2: mirroring
external catalogs" (approved 2026-12-09).

## Global Constraints

- Nothing source-specific in `dataspace/`; tests run offline on fixtures; done means `make check`, `make test`, `make e2e` green (AGENTS.md).
- **No commits by the agent.** Each task ends with "hand over for the user to commit"; never run `git commit`, never add attribution.
- Never read `.env*` files.
- External catalog id: `^[a-z0-9][a-z0-9-]{1,30}$`, must not equal a key of `CATALOGS` in `dcat.py`.
- Mirrored dataset id: `<catalog-id>--<slug>`, matching the existing `^[a-z0-9][a-z0-9-]{1,62}$`.
- `sync_minutes`: minimum 15, default 1440.
- Only datasets whose `catalog` equals the external catalog's id are ever written or deleted by its sync.
- Mirrored URLs (`url`, `endpoint_url`, `openapi_url`) are `http`/`https` and resolve only to public addresses, except hosts in `MIRROR_ALLOWED_HOSTS` (comma-separated, from `dataspace/.env`, read by catalog and connector, never settable through the API, empty by default).
- Security schemes of a mirrored OpenAPI: none, `apiKey` (header or query) or `http` bearer; anything else → skipped with reason `authentication the connector cannot use yet`.
- Provisional properties: `urn:accessibility-dataspace:provisional:records`, `…:operations`, `…:assessment`, each an `rdf:JSON` literal holding exactly the registration field.
- User agent for outgoing fetches: `accessibility-dataspace-demo/0.1 (open research demonstrator)` (as `viewer/server.py`).
- Viewer: standard library only, strict CSP unchanged, every control labelled, keyboard usable, status not by colour alone.

## Decisions taken here (the spec left them to the builder)

- **Empty catalog rule:** a document with zero candidates counts as a failure (`status: failed`, previous mirror kept, error "no dataset with a data service found; previous mirror kept"). An admin who really wants it empty deletes the catalog. Simpler than "twice in a row" and never loses data.
- **Redirects:** mirror fetches follow at most 3 redirects, checking each hop's address.
- **Connector uses the catalog's OpenAPI copy** (`{CATALOG}/services/{id}/openapi.json`) for mirrored datasets instead of fetching the pilot's again: the copy is what the sync validated.
- **DNS re-check race:** the connector checks the address right before the call; a change between check and connect is accepted (`shortcut:` comment), as the spec asks only for the re-check.
- **Pilot groups:** Keycloak subgroups of `pilots` (`/pilots/<pilot-id>`), read from the `groups` claim (full path). Realm gets role `pilot-editor` and an example group `/pilots/demo`. No new preset account.
- **First sync on add** runs as a background task; `POST …/sync` runs synchronously and returns the outcome. One `asyncio.Lock` serialises all syncs.

## Review Focus

1. A pilot DCAT where the same dataset is served by two services, or a service with no `endpointDescription` → one candidate or one readable skip, never a crash. (Task 2 test `test_dataset_served_twice_one_candidate`, `test_service_without_description_skipped`.)
2. A catalog `url` that redirects to `http://localhost/…` or a Docker name → sync fails with an address reason, nothing fetched there. (Task 1 test `test_redirect_to_private_refused`.)
3. A pilot-editor sending `PATCH` with `url` or `pilot` changed → 403, record unchanged. (Task 3 test `test_pilot_editor_cannot_change_url`.)
4. A mirrored dataset whose slug collides with a dataset of another catalog (same full id) → skipped, the other untouched. (Task 4 test `test_id_owned_by_other_catalog_skipped`.)
5. Catalog restart in the middle of a schedule → records and statuses reload from disk, the scheduler resumes from `last_attempt`. (Task 4 test `test_store_reloads_after_restart`.)

---

### Task 1: Address check and guarded fetch

**Files:**
- Create: `dataspace/catalog/mirror.py`
- Test: `dataspace/catalog/tests/test_mirror_fetch.py`

**Interfaces:**
- Produces:
  - `ALLOWED_HOSTS: set[str]` from env `MIRROR_ALLOWED_HOSTS`
  - `check_public(url: str, allowed: set[str] = ALLOWED_HOSTS) -> None`, raises `ValueError(reason)`; uses module function `resolve(host: str) -> list[str]` (wraps `socket.getaddrinfo`, monkeypatched in tests)
  - `async fetch(url: str, accept: str, transport: httpx.AsyncBaseTransport | None = None, max_bytes: int = 5_000_000) -> httpx.Response`, raises `ValueError` for address, size, redirect count or HTTP status

- [ ] **Step 1: Write failing tests**

```python
def test_public_ok(monkeypatch):            # resolve -> ["93.184.216.34"]; check_public("https://pilot.example/dcat.ttl") passes
def test_private_refused(monkeypatch):      # "10.0.0.5", "127.0.0.1", "169.254.1.1", "172.18.0.3" each -> ValueError containing "public"
def test_unresolvable_refused(monkeypatch): # resolve raises OSError -> ValueError
def test_scheme_refused():                  # "file:///etc/passwd", "ftp://x" -> ValueError
def test_allowed_host_skips_check(monkeypatch):  # check_public("http://catalog:8000/x", {"catalog"}) passes without resolve
async def test_redirect_to_private_refused(monkeypatch):  # MockTransport: 302 Location http://localhost/ -> ValueError, second URL never requested
async def test_too_many_redirects(monkeypatch):           # 4 hops -> ValueError
async def test_size_limit(monkeypatch):                   # body max_bytes+1 -> ValueError
```

- [ ] **Step 2:** `cd dataspace/catalog && pytest tests/test_mirror_fetch.py -q` → fails (no module).
- [ ] **Step 3: Implement.** Public means every resolved address has `ipaddress.ip_address(a).is_global`. `fetch` uses `follow_redirects=False` and loops over up to 3 `Location` hops, calling `check_public` before every request; sends the user agent and `accept`; streams and stops past `max_bytes`.
- [ ] **Step 4:** tests pass.
- [ ] **Step 5:** hand over for the user to commit.

### Task 2: DCAT document → registration candidates, and provisional properties in our export

**Files:**
- Modify: `dataspace/catalog/mirror.py`, `dataspace/catalog/dcat.py` (`build_graph`)
- Create: `dataspace/catalog/tests/fixtures/pilot-catalog.ttl` (fictional publisher "Pilot Testville", ≥4 datasets: one complete with every mapped field, one served twice, one without a service, one whose service lacks `endpointDescription`)
- Test: `dataspace/catalog/tests/test_mirror_map.py`

**Interfaces:**
- Produces:
  - `PROVISIONAL = {"records": URIRef("urn:accessibility-dataspace:provisional:records"), "operations": …, "assessment": …}` in `dcat.py`
  - `candidates(text: str, content_type: str, catalog_id: str) -> tuple[list[dict], list[dict]]` in `mirror.py`: registration dicts (fields as in the spec's mapping table, plus `source_dcat: {"uri", "turtle"}` and `mirror: {"catalog": catalog_id, "source_uri": str}`) and skips `{"source_uri", "title", "reason"}`
  - `slug(text: str, room: int) -> str`

- [ ] **Step 1: Write failing tests**

```python
def test_complete_dataset_maps_every_field():    # id "pilot--<identifier>", title prefers en, publisher name+url, licence,
                                                 # endpoint_url, openapi_url, keywords, themes (last URI segment), languages
                                                 # ("nl" from EU authority NLD), spatial label, update_frequency "WEEKLY",
                                                 # landing_page, contact_email (mailto stripped), conforms_to, access_note,
                                                 # records/operations/assessment from the provisional literals
def test_no_licence_gets_note():                 # licence None, licence_note "no licence in the publisher's catalog"
def test_dataset_served_twice_one_candidate():
def test_dataset_without_service_skipped():      # reason mentions "no data service"
def test_service_without_description_skipped():  # reason mentions "endpointDescription"
def test_slug_fits_id_pattern():                 # 80-char identifier -> full id matches ^[a-z0-9][a-z0-9-]{1,62}$
def test_export_has_provisional_properties(client):  # register REG with records+operations+assessment; GET /catalog contains
                                                     # the three URNs with rdf:JSON literals equal to json of the fields
def test_round_trip(client):                     # candidates(our export turtle, "text/turtle", "mirror") gives, for each
                                                 # registered fixture dataset, the same values for every mapped field;
                                                 # openapi_url == f"{BASE_URL}/services/{id}/openapi.json"
```

- [ ] **Step 2:** run, fail.
- [ ] **Step 3: Implement.** Languages map back through `LANGUAGES` inverted; frequency is the last segment of the EU URI if in `FREQUENCIES`. `source_dcat` reuses the cbd-and-skip-bad-IRIs logic of `extract_dataset` (factor that into `dataset_turtle(graph, ds) -> str` in `dcat.py` and use it in both). `build_graph` adds the three provisional literals when the field is set.
- [ ] **Step 4:** tests pass, and `pytest -q` for the whole catalog stays green.
- [ ] **Step 5:** hand over for the user to commit.

### Task 3: External catalog store, API and authorization

**Files:**
- Modify: `dataspace/catalog/auth.py`, `dataspace/catalog/app.py`, `dataspace/catalog/dcat.py`
- Test: `dataspace/catalog/tests/test_external_api.py`; extend `conftest.token(...)` with `groups=()`

**Interfaces:**
- Produces:
  - `auth.require_token(authorization) -> dict` (401/503 as now, no role check); `require_admin` built on it; `auth.pilots(claims) -> set[str]` (`/pilots/x` → `x`); `auth.is_admin(claims) -> bool`
  - `app.external: dict[str, dict]`, loaded in lifespan from `DATA_DIR.parent / "external"`; `app.save_external(rec)`
  - `app.all_catalogs() -> dict[str, dict]`: `CATALOGS` (kind `local`) plus externals (kind `external`, `title`, `country`)
  - `build_graph(records, base, catalogs=CATALOGS)`
  - Routes as in the spec's API table; `ExternalCatalog` pydantic model (`id`, `title`, `url: AnyHttpUrl`, `pilot` slug, `country: str | None` (3 letters), `sync_minutes: int = 1440` with `ge=15`, `enabled: bool = True`)
- Consumes: `mirror.check_public` (validate `url` on add/edit, 422 with its reason)

- [ ] **Step 1: Write failing tests**

```python
def test_add_requires_admin(client):          # no token 401; user 403; pilot-editor 403; admin 201
def test_id_clash_with_builtin_422(client):   # id "belgium"
def test_list_is_open(client):                # GET /external-catalogs without token -> 200, no secrets
def test_pilot_editor_can_sync_own(client):   # roles ["user","pilot-editor"], groups ["/pilots/ghent"], pilot "ghent" -> 200
def test_pilot_editor_other_pilot_403(client):
def test_pilot_editor_can_change_interval(client):   # PATCH {"sync_minutes": 60} -> 200
def test_pilot_editor_cannot_change_url(client):     # PATCH {"url": ...} -> 403, record unchanged
def test_interval_minimum(client):                   # 14 -> 422
def test_delete_removes_mirrored_datasets(client):   # only datasets with catalog == id disappear
def test_external_in_catalogs_and_export(client):    # GET /catalogs lists it with kind "external"; DCAT has /catalogs/<id>
def test_registration_accepts_external_catalog_id(client)
```

- [ ] **Step 2:** run, fail.
- [ ] **Step 3: Implement.** `Registration._catalog` validates against `all_catalogs()`. `catalogs()` and `describe`/`catalog`/`sparql` pass `all_catalogs()` to `build_graph`. Mirror sync is stubbed until Task 4: `POST` schedules `asyncio.create_task(sync(id))` where `sync` is defined in Task 4 (for now a function returning the record).
- [ ] **Step 4:** tests pass, catalog suite green.
- [ ] **Step 5:** hand over for the user to commit.

### Task 4: Sync and scheduler

**Files:**
- Modify: `dataspace/catalog/app.py`, `dataspace/catalog/mirror.py`
- Test: `dataspace/catalog/tests/test_sync.py` (fixtures served through `httpx.MockTransport`, `mirror.resolve` patched to a public address)

**Interfaces:**
- Produces:
  - `mirror.supported(openapi: dict, operations: list[str]) -> str | None` (reason or None: OpenAPI 3.x, ≥1 `get`/`head` operation after `operations` filtering, security schemes per Global Constraints)
  - `async app.sync(catalog_id: str) -> dict` (the updated external record)
  - `async app.scheduler()` started in lifespan, every 60 s syncs enabled catalogs whose `last_attempt` is older than `sync_minutes`, one at a time
- Consumes: Task 1 `fetch`, Task 2 `candidates`, existing `Registration`, `fetch_openapi` replaced for mirrors by `fetch` + YAML parse

- [ ] **Step 1: Write failing tests**

```python
async def test_sync_mirrors_valid_datasets()      # status "ok", datasets list, records saved with catalog id and mirror field
async def test_skip_reasons()                     # Swagger 2, OAuth-only security, private endpoint address, id collision -> skipped with readable reasons
async def test_id_owned_by_other_catalog_skipped()# existing "pilot--x" with catalog "belgium" untouched
async def test_removed_dataset_deleted()          # second sync without one dataset removes only that one
async def test_failed_fetch_keeps_mirror()        # 500 on url -> status "failed", error set, datasets unchanged
async def test_all_candidates_fail_keeps_mirror()
async def test_empty_document_keeps_mirror()      # decision above
async def test_store_reloads_after_restart()      # reload app module; external and datasets back; due computed from last_attempt
def test_sync_now_endpoint_returns_outcome(client)
```

- [ ] **Step 2:** run, fail.
- [ ] **Step 3: Implement.** Per candidate: `Registration(**fields)` (pydantic errors → reason text), `check_public` on `endpoint_url` and `openapi_url`, fetch OpenAPI, `supported(...)`, unknown `operations` → reason. Write all accepted records via `save`, then delete this catalog's ids not in the new set. Times as ISO UTC seconds like `register`.
- [ ] **Step 4:** tests pass; `make -C dataspace test` green.
- [ ] **Step 5:** hand over for the user to commit.

### Task 5: Realm: role and pilot group

**Files:**
- Modify: `dataspace/auth/realm.json`
- Test: `dataspace/catalog/tests/test_realm.py` (reads the file; no Keycloak)

- [ ] **Step 1: Failing test:** realm roles include `pilot-editor`; group `pilots` has subgroup `demo`; the `groups` mapper keeps `full.path: "true"`; `viewer` default scopes include `groups` and `catalog-audience`.
- [ ] **Step 2:** fails on `pilot-editor`.
- [ ] **Step 3:** add role and subgroup.
- [ ] **Step 4:** passes.
- [ ] **Step 5:** hand over; tell the user: on the server, add role `pilot-editor` and group `pilots/demo` in the admin console (no reset needed, so ChatGPT's client survives).

### Task 6: Connector safety rules

**Files:**
- Modify: `dataspace/connector/server.py`, `dataspace/connector/openapi_calls.py`, `dataspace/catalog/app.py` (`summary` adds `mirror`)
- Test: `dataspace/connector/tests/test_mirrored.py`

**Interfaces:**
- Produces: `openapi_calls.check_public(url, allowed)` (same rules as Task 1; a deliberate copy, the services ship as separate images), `ALLOWED_HOSTS` from `MIRROR_ALLOWED_HOSTS`
- Consumes: `mirror` field on catalog records and search summaries

- [ ] **Step 1: Failing tests**

```python
async def test_no_credential_for_mirrored(monkeypatch)       # credentials.yaml has the id; request sent without the key
def test_credentials_configured_false_for_mirrored()
async def test_private_endpoint_refused_at_call(monkeypatch)  # resolve -> 10.0.0.1; error result, no request sent
async def test_mirrored_spec_from_catalog_copy(monkeypatch)   # _spec fetches {CATALOG}/services/{id}/openapi.json
```

- [ ] **Step 2:** run, fail.
- [ ] **Step 3:** implement in `call_source_operation`, `catalog_search`, `get_openapi`, `_spec`. Mark the race with `# shortcut: DNS can change between this check and the connect; pin the address when publishers go live`.
- [ ] **Step 4:** connector suite green.
- [ ] **Step 5:** hand over for the user to commit.

### Task 7: Viewer: proxy routes and "Catalogs" tab

**Files:**
- Modify: `viewer/server.py`, `viewer/static/index.html`, `viewer/static/app.js`, `viewer/static/model.mjs`, `viewer/static/styles.css`
- Test: `viewer/tests/test_server.py`, `viewer/tests/model.test.mjs`

**Interfaces:**
- Produces:
  - `ROUTES` gains `("catalog", "/external-catalogs"): set()` (GET)
  - `write_route(method: str, path: str) -> str` in `server.py`: allows only `POST /api/catalog/external-catalogs`, `PATCH|DELETE /api/catalog/external-catalogs/<id>`, `POST /api/catalog/external-catalogs/<id>/sync`; else `LookupError`
  - `canManage(me, catalog)` and `isAdmin(me)` in `model.mjs` (`me` from `/api/me`: `roles`, `groups`)

- [ ] **Step 1: Failing tests**

```python
def test_write_route_allowlist():            # the four allowed; "/api/catalog/datasets" POST -> LookupError; bad id -> LookupError
def test_write_forwards_user_token():        # fake upstream records Authorization == "Bearer <X-Forwarded-Access-Token>"
def test_write_cross_site_refused():         # Sec-Fetch-Site cross-site -> 403 (same rule as replay)
def test_catalog_error_passed_through():     # upstream 422 {"detail": ...} -> 422 with the detail text
```
```js
test('admin manages all, editor only own pilot', ...)  // canManage({roles:['pilot-editor'],groups:['/pilots/ghent']},{pilot:'ghent'}) === true; other pilot false
```

- [ ] **Step 2:** run, fail.
- [ ] **Step 3: Implement.** `do_POST`/`do_PATCH`/`do_DELETE` share the replay's origin and JSON checks, body ≤ 64 KiB, timeout 120 s, forward the token only to the catalog. The tab follows the spec's sketch: table with Catalog, Pilot, Every, Last sync (text status plus count), actions; "skipped ▸" is a `<details>` listing title and reason; Add/Edit is a `<form>` in the existing `<dialog>` style; catalog errors shown in a `role="status"` region. Nav item hidden unless `isAdmin(me)` or role `pilot-editor`.
- [ ] **Step 4:** `make -C viewer test` (or the repo's viewer test command) green.
- [ ] **Step 5:** hand over for the user to commit.

### Task 8: End to end, ADR and docs

**Files:**
- Modify: `sources/tests/e2e.py`, `dataspace/docker-compose.yml` (pass `MIRROR_ALLOWED_HOSTS` to catalog and connector, default empty)
- Create: `sources/tests/fixtures/e2e-pilot.ttl` (one dataset whose service is the catalog's own API: `endpointURL http://catalog:8000`, `endpointDescription http://catalog:8000/openapi.json`, so `search_datasets` is callable), `dataspace/docs/adr/0013-external-catalogs.md`
- Modify docs: `dataspace/README.md` (External catalogs section; provisional properties marked unstable; `MIRROR_ALLOWED_HOSTS`), `AGENTS.md` (current state, security paragraph), `viewer/README.md`, root `README.md` set-ups

- [ ] **Step 1: e2e step:** serve the fixture from the test process on the host; add it with the seeder token (admin) as `url: http://host.docker.internal:<port>/e2e-pilot.ttl`; `POST …/sync`; assert status `ok`; `catalog_search` returns the mirrored id; `call_source_operation(id, "search_datasets")` returns data; delete the catalog; assert the id is gone. Needs `MIRROR_ALLOWED_HOSTS=host.docker.internal,catalog` in the local `.env`; if the sync reports an address skip, fail with exactly that instruction. On Linux add `extra_hosts: ["host.docker.internal:host-gateway"]` to the catalog service.
- [ ] **Step 2:** `make check`, `make test`, `make up`, `make -C sources register`, `make -C sources e2e` green.
- [ ] **Step 3:** ADR 0013 (API, sync, DCAT mapping, provisional properties, supported-source checks, no credentials for mirrored datasets, the decisions above); docs updated.
- [ ] **Step 4:** hand over for the user to commit, with the server steps: `git pull`, `docker compose up -d --build catalog connector`, `make -C viewer up`, the two realm edits from Task 5.
