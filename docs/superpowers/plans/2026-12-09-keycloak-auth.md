# Keycloak authentication (piece 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A self-hosted Keycloak issues tokens; the MCP connector requires one (OAuth), the viewer sits behind a
Keycloak login, catalog writes need an `admin` token, and `seed.py` / `make e2e` get tokens without a person.

**Architecture:** Keycloak (`auth` service) in `dataspace/docker-compose.yml` with a committed realm file. The catalog
and the connector each get a small `auth.py` that checks JWTs against Keycloak's JWKS (PyJWT). The connector plugs it
into `MCPServer(token_verifier=..., auth=AuthSettings(...))`. oauth2-proxy fronts the viewer. `seed.py` and `e2e.py`
use the `seeder` client's client-credentials grant.

**Tech Stack:** Keycloak 26.x, oauth2-proxy 7.x, PyJWT[crypto] ≥ 2.8, mcp 2.3 (`MCPServer`), FastAPI, httpx.

**Spec:** `docs/superpowers/specs/2026-12-09-pilot-catalogs-and-auth-design.md` (Part 1). Read it first.

## Global Constraints

- Realm name `dataspace`; Keycloak relative path `/auth`; port `8080`, bound to `${AUTH_BIND:-127.0.0.1}`.
- Issuer = `${AUTH_PUBLIC_URL}/realms/dataspace`; locally `AUTH_PUBLIC_URL=http://localhost:8080/auth`.
- JWKS fetched from `AUTH_JWKS_URL`, default `http://auth:8080/auth/realms/dataspace/protocol/openid-connect/certs`.
- Audiences: `dataspace-connector` (connector), `dataspace-catalog` (catalog). Realm roles: `user`, `admin`.
  Groups `/pilots/<pilot-id>` (used in piece 2; create the claim now).
- Clients: `viewer` (confidential, standard flow), `seeder` (confidential, client credentials, roles `admin`+`user`,
  both audiences). MCP clients via anonymous dynamic client registration.
- Secrets only via env vars in `dataspace/.env` / `viewer/.env` (never committed; agents do not read `.env*` files).
  New variables: `AUTH_PUBLIC_URL`, `AUTH_BIND`, `KC_ADMIN_PASSWORD`, `SEEDER_CLIENT_SECRET`, `VIEWER_CLIENT_SECRET`,
  `OAUTH2_PROXY_COOKIE_SECRET`, `CONNECTOR_PUBLIC_URL`, `VIEWER_PUBLIC_URL`, `AUTH_TRUSTED_HOST`, `AUTH_JWKS_URL`, one `PRESET_<NAME>_PASSWORD` per preset account.
- No switch that turns auth off. Offline tests inject a test RSA key.
- Catalog read endpoints and `/health` everywhere stay open.
- Never log or store a token; call logs may hold `sub` and `preferred_username`.
- `make -C dataspace check`, `make -C sources test`, `make -C sources e2e` green at the end (AGENTS.md).
- A contract change needs an ADR: this plan writes ADR 0012.

## Review Focus

- **Expired token mid-session** (an MCP client keeps an old token): connector answers 401 with `WWW-Authenticate`
  pointing at the resource metadata so the client refreshes, not a 500. Test in Task 3.
- **Token issued for the wrong audience** (a viewer token sent to the connector, or a connector token to the catalog
  write API): refused. Tests in Tasks 2 and 3.
- **Keycloak down or JWKS unreachable**: protected calls answer 503 with a readable message, open endpoints keep
  working, nothing crashes at start-up. Tests in Tasks 2 and 3.
- **Public issuer ≠ internal address** (`iss` is `http://localhost:8080/...` while keys come from `http://auth:8080/...`):
  tokens validate. Covered by the e2e run in Task 5 (manual check locally).
- **Viewer reached without oauth2-proxy** (headers forged by a client on the Docker network): the viewer is not
  published, and replay forwards only the token, which the connector checks itself. Test in Task 4.

---

### Task 1: Keycloak service and realm

**Files:**
- Create: `dataspace/auth/realm.json`
- Modify: `dataspace/docker-compose.yml` (new `auth` service, volume `auth-data`; `catalog` and `connector` get
  `AUTH_PUBLIC_URL`, `AUTH_JWKS_URL`)
- Modify: `dataspace/Makefile` (`reset-auth`: drop `auth-data` volume and restart `auth`)

**Interfaces:**
- Produces: a running realm at `${AUTH_PUBLIC_URL}/realms/dataspace` with the clients, roles and mappers above;
  token endpoint `…/protocol/openid-connect/token`.

- [ ] **Step 1: Compose service.** `quay.io/keycloak/keycloak:26.<latest patch>` with
  `command: start --import-realm`, env `KC_DB=dev-file` (shortcut comment: single-node H2 on a volume; upgrade to
  Postgres before real pilot use), `KC_HTTP_ENABLED=true`, `KC_HTTP_RELATIVE_PATH=/auth`,
  `KC_HOSTNAME=${AUTH_PUBLIC_URL:-http://localhost:8080/auth}`, `KC_HOSTNAME_BACKCHANNEL_DYNAMIC=true`,
  `KC_PROXY_HEADERS=xforwarded`, `KC_HEALTH_ENABLED=true`, `KC_BOOTSTRAP_ADMIN_USERNAME=admin`,
  `KC_BOOTSTRAP_ADMIN_PASSWORD=${KC_ADMIN_PASSWORD}`, the preset/secret variables passed through; mount
  `./auth/realm.json:/opt/keycloak/data/import/realm.json:ro`; volume `auth-data:/opt/keycloak/data/h2`;
  healthcheck on `:9000/auth/health/ready`; `restart: unless-stopped`.
  `catalog` and `connector` `depends_on: auth: {condition: service_healthy}`.
- [ ] **Step 2: Realm file.** `realm.json` with: realm `dataspace`, `bruteForceProtected: true`,
  `registrationAllowed: false`; realm roles `user`, `admin`; default roles include `user`; group `pilots` (no
  subgroups yet); client scopes `connector-audience` (audience mapper → `dataspace-connector`, added to access token)
  and `catalog-audience` (→ `dataspace-catalog`), plus a `groups` scope (group membership mapper, full path, claim
  `groups`); `connector-audience` and `groups` as realm **default default-client-scopes** so dynamically registered
  clients get them; clients `viewer` (secret `${VIEWER_CLIENT_SECRET}`, redirect URIs
  `http://localhost:8090/oauth2/callback` and `${VIEWER_PUBLIC_URL}/oauth2/callback`) and `seeder` (secret
  `${SEEDER_CLIENT_SECRET}`, service account with `admin`+`user`, default scopes include both audiences);
  client-registration policy "Trusted Hosts" allowing `claude.ai`, `claude.com`, `chatgpt.com`, `openai.com`,
  `localhost`, `127.0.0.1` and `${AUTH_TRUSTED_HOST}` (the server's own name), with "client URIs must match" on;
  preset users (at least one `admin`, one `user`) with `credentials: [{type: password, value: "${PRESET_<NAME>_PASSWORD}"}]`.
- [ ] **Step 3: Verify start and placeholders.** Run: `make -C dataspace up` then
  `curl -s -d grant_type=client_credentials -d client_id=seeder -d client_secret=$SEEDER_CLIENT_SECRET
  http://localhost:8080/auth/realms/dataspace/protocol/openid-connect/token | python3 -c "import sys,json,jwt;
  print(jwt.decode(json.load(sys.stdin)['access_token'], options={'verify_signature': False}))"`.
  Expected: `iss` = `http://localhost:8080/auth/realms/dataspace`, `aud` contains both audiences, roles contain
  `admin`. Log in once as a preset user at `http://localhost:8080/auth/realms/dataspace/account` to confirm the
  `${...}` password placeholder was replaced. **If placeholders are not replaced**, stop and report: the fallback is
  creating preset users with a small `kcadm.sh` init script, which changes this task.
- [ ] **Step 4: Commit** `dataspace/auth/realm.json dataspace/docker-compose.yml dataspace/Makefile` —
  "auth: Keycloak service with preset realm".

### Task 2: Catalog write authorization

**Files:**
- Create: `dataspace/catalog/auth.py`
- Modify: `dataspace/catalog/app.py` (dependency on `POST/PUT/DELETE /datasets…`)
- Modify: `dataspace/catalog/requirements.txt` (`pyjwt[crypto]>=2.8`)
- Test: `dataspace/catalog/tests/test_auth.py`, adjust `dataspace/catalog/tests/test_catalog.py` (writes send a token)

**Interfaces:**
- Produces: `auth.verify(token: str, audience: str) -> dict` (claims; raises `jwt.InvalidTokenError`, or
  `auth.Unavailable` when JWKS cannot be fetched); `auth._signing_key(token: str)` (the only function tests patch);
  FastAPI dependency `auth.require_admin(authorization: str | None = Header(None)) -> dict`.
  Task 3 copies `verify` / `_signing_key` / `Unavailable` into the connector with the same names.

- [ ] **Step 1: Failing tests** in `test_auth.py`, with a fixture that generates an RSA key, patches
  `auth._signing_key` to return its public key, and a helper `token(roles=["admin"], aud="dataspace-catalog",
  iss=ISSUER, exp_in=300)`:
  - `test_write_without_token_401`: `PUT /datasets/test-places` without header → 401, header `WWW-Authenticate: Bearer`.
  - `test_write_user_role_403`: roles `["user"]` → 403.
  - `test_write_wrong_audience_401`: `aud="dataspace-connector"` → 401.
  - `test_write_expired_401`, `test_write_wrong_issuer_401` → 401.
  - `test_write_admin_ok`: roles `["admin"]` → 200 (with the existing OpenAPI fetch stub of `test_catalog.py`).
  - `test_reads_open`: `GET /datasets`, `/catalog`, `/health` without token → 200.
  - `test_jwks_unreachable_503`: `_signing_key` raises `auth.Unavailable` → 503, body mentions the login service.
- [ ] **Step 2: Run** `cd dataspace/catalog && uv run --python 3.12 --with-requirements requirements.txt --with pytest pytest -q tests/test_auth.py` — expect failures (no `auth` module).
- [ ] **Step 3: Implement `auth.py`.** `ISSUER = AUTH_PUBLIC_URL + "/realms/dataspace"`; `_signing_key` uses one
  module-level `jwt.PyJWKClient(AUTH_JWKS_URL, cache_keys=True, lifespan=300)` and maps `PyJWKClientConnectionError`
  to `Unavailable`; `verify` = `jwt.decode(token, key, algorithms=["RS256"], audience=audience, issuer=ISSUER,
  options={"require": ["exp", "iss", "aud"]})`; `require_admin` parses `Bearer <t>`, 401 on missing/invalid
  (with `WWW-Authenticate: Bearer`), 403 without realm role `admin` in `realm_access.roles`, 503 on `Unavailable`.
  Add `dependencies=[Depends(require_admin)]` to the three write routes.
- [ ] **Step 4: Run** the whole catalog suite (`… pytest -q`) — all pass, including the adjusted `test_catalog.py`.
- [ ] **Step 5: Commit** — "catalog: writes need an admin token".

### Task 3: Connector OAuth

**Files:**
- Create: `dataspace/connector/auth.py`
- Modify: `dataspace/connector/server.py` (`MCPServer(...)` args; `/demo/replay` token check)
- Modify: `dataspace/connector/request_identity.py` (add `user` and `subject` from the verified token)
- Modify: `dataspace/connector/requirements.txt` (`pyjwt[crypto]>=2.8`), `dataspace/docker-compose.yml`
  (connector env `CONNECTOR_PUBLIC_URL`, default `http://localhost:8800`)
- Test: `dataspace/connector/tests/test_auth.py`

**Interfaces:**
- Consumes: the `verify` / `_signing_key` / `Unavailable` shape from Task 2 (copied, audience `dataspace-connector`).
- Produces: `auth.KeycloakVerifier` implementing `mcp.server.auth.provider.TokenVerifier`:
  `async verify_token(token: str) -> AccessToken | None` (None when invalid or role `user` missing;
  `AccessToken(token=..., client_id=claims["azp"], scopes=claims["scope"].split(), expires_at=claims["exp"],
  subject=claims["sub"], claims=claims)`); `auth.check_bearer(request) -> dict | JSONResponse` for custom routes.

- [ ] **Step 1: Failing tests** (same key fixture as Task 2, built with the Starlette test client on
  `mcp.streamable_http_app()` or the SDK's equivalent for `MCPServer`):
  - `test_mcp_without_token_401`: POST `/mcp` initialize without header → 401 and `WWW-Authenticate` containing
    `resource_metadata=`.
  - `test_protected_resource_metadata`: GET `/.well-known/oauth-protected-resource/mcp` (or the path the SDK serves)
    → JSON with `authorization_servers == [ISSUER]`.
  - `test_expired_token_401` and `test_catalog_audience_401` (token with `aud="dataspace-catalog"`) → 401.
  - `test_no_user_role_401`: valid token without `user` → 401 (or 403 as the SDK maps it; assert not 2xx).
  - `test_valid_token_lists_tools`: initialize + `tools/list` with a valid token → the five tools.
  - `test_replay_requires_token`: `POST /demo/replay` without token → 401; with valid token → 200.
  - `test_health_open`: `/health` → 200 without token.
  - `test_jwks_unreachable`: `_signing_key` raises `Unavailable` → `/mcp` answers 401/503, never 500.
- [ ] **Step 2: Run** `cd dataspace/connector && uv run --python 3.12 --with-requirements requirements.txt --with pytest pytest -q tests/test_auth.py` — failures expected.
- [ ] **Step 3: Implement.** `MCPServer(..., token_verifier=KeycloakVerifier(), auth=AuthSettings(issuer_url=ISSUER,
  resource_server_url=CONNECTOR_PUBLIC_URL + "/mcp", validate_token_resource=False))`. `/demo/replay` calls
  `check_bearer` first. `capture_requester` adds `user` (`preferred_username`) and `subject` (`sub`) from
  `get_access_token()` when present — never the token.
- [ ] **Step 4: Run** the whole connector suite — all pass (existing tests that call tools directly via
  `mcp.call_tool` need no token).
- [ ] **Step 5: Commit** — "connector: OAuth via Keycloak".

### Task 4: Viewer behind oauth2-proxy; replay forwards the token

**Files:**
- Modify: `viewer/docker-compose.yml` (service `oauth2-proxy`; `viewer` loses its published port)
- Modify: `viewer/server.py` (replay sends `Authorization: Bearer <X-Forwarded-Access-Token>`; `GET /api/me`)
- Modify: `viewer/static/index.html`, `viewer/static/app.js` (user name + "Log out" link to `oauth2/sign_out`)
- Test: `viewer/tests/test_server.py`

**Interfaces:**
- Consumes: Keycloak client `viewer` (Task 1); connector replay check (Task 3).
- Produces: `GET /api/me` → `{"user": <X-Forwarded-Preferred-Username or null>, "groups": [...], "roles": [...]}`
  (roles read from the forwarded access token's payload without verifying; display only). Piece 2's admin tab uses it.

- [ ] **Step 1: Failing tests** in `test_server.py`:
  - `test_replay_forwards_access_token`: replay POST with header `X-Forwarded-Access-Token: abc` → the stub connector
    received `Authorization: Bearer abc`.
  - `test_replay_without_token_sends_none`: no header → no `Authorization` sent upstream.
  - `test_me_reads_forwarded_headers`: `X-Forwarded-Preferred-Username: ana`, `X-Forwarded-Groups: /pilots/ghent`
    → `{"user": "ana", "groups": ["/pilots/ghent"], ...}`.
  - `test_upstream_reads_send_no_token`: catalog/vochub GET proxying never forwards the token.
- [ ] **Step 2: Run** `cd viewer && python3 -m unittest tests.test_server -v` — new tests fail.
- [ ] **Step 3: Implement** server changes (token only to `replay_url`), the `/api/me` route and the header/logout UI
  (keyboard reachable, visible text, existing styles).
- [ ] **Step 4: Compose.** `quay.io/oauth2-proxy/oauth2-proxy:v7.<latest>` on network `dataspace`, published
  `${VIEWER_BIND:-127.0.0.1}:8090:4180`; args/env: `--provider=keycloak-oidc`, `--client-id=viewer`,
  `--client-secret=${VIEWER_CLIENT_SECRET}`, `--cookie-secret=${OAUTH2_PROXY_COOKIE_SECRET}`,
  `--upstream=http://viewer:8090`, `--http-address=0.0.0.0:4180`, `--email-domain=*`, `--pass-access-token`,
  `--set-xauthrequest`, `--reverse-proxy`, `--oidc-issuer-url=${AUTH_PUBLIC_URL}/realms/dataspace`,
  `--skip-oidc-discovery`, `--login-url=${AUTH_PUBLIC_URL}/realms/dataspace/protocol/openid-connect/auth`,
  `--redeem-url` and `--oidc-jwks-url` on `http://auth:8080/auth/realms/dataspace/...` (public login, internal
  back channel — the issuer-mismatch fix), `--redirect-url=${VIEWER_PUBLIC_URL:-http://localhost:8090}/oauth2/callback`,
  `--proxy-prefix` default `/oauth2` (Caddy keeps stripping `/viewer`, so set `--redirect-url` to
  `https://<host>/viewer/oauth2/callback` on the server), `--skip-auth-route=^/health$`. `viewer` keeps no `ports:`.
- [ ] **Step 5: Manual check.** `make -C viewer up`, open `http://localhost:8090` → Keycloak login → viewer shows the
  user name; a replay from the logs tab works; "Log out" ends the session.
- [ ] **Step 6: Commit** — "viewer: login through Keycloak (oauth2-proxy), replay with the user's token".

### Task 5: Tokens for seed.py and e2e

**Files:**
- Create: `sources/token.py` — `seeder_token() -> str` (client credentials against
  `${AUTH_URL:-http://localhost:8080/auth}/realms/dataspace/protocol/openid-connect/token`, `client_id=seeder`,
  secret `SEEDER_CLIENT_SECRET`; clear error naming the variable when it is unset)
- Modify: `sources/seed.py` (catalog `PUT`/`DELETE` send `Authorization: Bearer`), `sources/tests/e2e.py` (MCP client
  with the bearer header; add check "connector refuses a call without token" → 401)
- Modify: root `Makefile` `SEED` line and `sources/Makefile` (`register`, `full`, `public`, `e2e` export
  `SEEDER_CLIENT_SECRET` from `../dataspace/.env` with `set -a; . ../dataspace/.env; set +a`)
- Test: `sources/tests/test_token.py` (httpx `MockTransport`: posts the right form; missing secret raises with the
  variable name)

**Interfaces:**
- Consumes: `seeder` client (Task 1); catalog `require_admin` (Task 2); connector OAuth (Task 3).

- [ ] **Step 1: Failing test** `test_token.py` as above. Run `make -C sources test` — fails.
- [ ] **Step 2: Implement** `token.py`, wire into `seed.py` (fetch once per run) and `e2e.py`
  (`mcp.Client(MCP, headers={"Authorization": f"Bearer {tok}"})` or the SDK's equivalent auth hook).
- [ ] **Step 3: Run** `make -C sources test` → pass; then with the stack up: `make full` and `make -C sources e2e` → pass,
  including the new 401 check.
- [ ] **Step 4: Commit** — "seed and e2e authenticate with the seeder client".

### Task 6: Connect a real MCP client (spike result) and docs

**Files:**
- Create: `dataspace/docs/adr/0012-authentication-keycloak.md`
- Modify: `AGENTS.md` (security paragraph, layout, commands), `dataspace/README.md` (Keycloak, presets, Caddy
  `/auth/*` and viewer redirect URL, connecting Claude Code / Claude.ai / ChatGPT with OAuth, set-up A with
  `AUTH_JWKS_URL` pointing at the public Keycloak), `viewer/README.md`, root `README.md`
- Modify: memory note `connector-no-auth.md` (now: OAuth via Keycloak since this change)

- [ ] **Step 1: Local client.** `claude mcp add --transport http dataspace http://localhost:8800/mcp`, connect, log in
  as a preset user in the browser, call `catalog_search`. Expected: dynamic registration succeeds and the tool answers.
  If registration is refused, adjust the Trusted Hosts policy in `realm.json` and note what was needed in the ADR.
- [ ] **Step 2: Server check (with the user, on `dataspace.rubendedecker.be`):** Caddy routes `/auth/*` to
  `127.0.0.1:8080` and `/viewer/*` to oauth2-proxy; Claude.ai and ChatGPT connect to `https://<host>/mcp` and
  complete login. Record any extra policy needed in the ADR. This step needs the user; do not block the branch on it.
- [ ] **Step 3: ADR 0012** (half a page, style of 0010): Keycloak in Compose, realm presets, audiences, roles and pilot
  groups, connector `token_verifier`, viewer via oauth2-proxy, catalog writes `admin`, seeder client; supersedes the
  2026-11-19 "no authentication" decision.
- [ ] **Step 4: Docs** as listed; `make -C dataspace check` green.
- [ ] **Step 5: Commit** — "docs: authentication with Keycloak (ADR 0012)".
