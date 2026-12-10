# Pilot catalogs and authentication: design

Date: 2026-12-09. Status: approved 2026-12-09. Scope: pieces 1 and 2 of 4 (below).

## Why

Version 0.1.0 is done: one catalog, filled by `sources/seed.py`, no authentication anywhere, online only during
presentations. Next, the pilot projects of the data space must be able to **publish their own metadata catalogs**,
hosted by themselves, and have the datasets in them **found and used through the one MCP connector**. At the same
time the data space must be able to stay online without being careful about what is reachable: the connector and
the viewer go behind login, and managing which catalogs are included needs authorization.

## The four pieces, in order

1. **Identity**: a self-hosted Keycloak in the data space's Compose project, preset accounts, login required on the
   MCP connector (OAuth) and on the viewer. *This document.*
2. **Mirroring external catalogs**: the central catalog copies the metadata of pilots' DCAT catalogs into one
   sub-catalog each, on a schedule and on demand; an admin page in the viewer manages them. *This document.*
3. **API keys per account**: keys for sources stored on the user's Keycloak account and bound to an API base URL.
   Short follow-up design.
4. **Managing vocabulary-hub documents in the viewer**. Short follow-up design.

After these: a design for a **data publisher connector** (a component a pilot runs in front of its APIs: serves its
DCAT catalog, accepts data space tokens instead of per-user keys, logs use). Pieces 1 and 2 must not block it:
the external catalog URL is whatever such a connector would serve, and tokens carry an audience a publisher could check.

## Goals

- A pilot hosts a DCAT(-AP) catalog at a URL; an admin adds that URL; its datasets appear in `catalog_search` and
  can be called with `call_source_operation`, with no change to the connector's tools.
- Mirroring is **metadata only**. Sources are never copied; the connector calls them live, as now.
- Each external catalog is synced every N minutes (per catalog) and on a "sync now" button.
- Adding, editing, removing external catalogs: `admin`. Syncing and changing the interval of their own pilot's
  catalogs: `pilot-editor` of that pilot.
- Login on the MCP connector that ChatGPT, Claude.ai and Claude Code accept (OAuth 2.1, dynamic client registration).
- Login on the viewer; the viewer acts with the user's token.
- Accounts, roles and pilots preset in a file loaded at start-up; secrets via environment variables.

## Non-goals

- A custom vocabulary. The user will design an "accessibility-dcat-ap" profile later. Until then the three fields
  without a standard term travel as provisional JSON literals (below), deliberately not a vocabulary.
- Mirroring or hosting source data. The proxies in `sources/` are a demonstrator stopgap; nothing here depends on them.
- Per-account API keys (piece 3), hub document management (piece 4), the publisher connector (later).
- Federated search across live remote catalogs (rejected, see Approaches).
- Sign-up, password reset, e-mail. Accounts are preset or made by an admin in Keycloak.

## Anti-goals (a failure even if it works)

- A mirrored dataset can make the connector send an existing API key to a server of its choice.
- A mirrored dataset or catalog URL can make the catalog or connector reach internal addresses (Docker names,
  localhost, LAN).
- A failed or malicious sync wipes a pilot's last good mirror, or touches datasets outside its own sub-catalog.
- The catalog trusts the viewer to have checked a role: every write is authorized by the catalog itself.
- Secrets (passwords, client secrets, API keys) in git or in a token.

## Constraints

- Project rules in `AGENTS.md` hold: nothing source-specific in `dataspace/`; a contract change needs an ADR in
  `dataspace/docs/adr/`; tests run offline on fixtures; done means `make check`, `make test`, `make e2e` green.
- The connector uses `mcp` 2.3 (`MCPServer`), which takes `token_verifier` and `auth: AuthSettings` and then serves
  OAuth protected-resource metadata pointing at the authorization server.
- On the server, Caddy runs on the host (not in Docker) and forwards to ports bound to `127.0.0.1`.
- The viewer is standard-library Python with a static front end and a strict CSP.
- `seed.py` keeps registering the existing sources into the four built-in sub-catalogs.

## Approaches

**Where pilot catalogs live.** Considered:
(a) *federation*: each pilot runs a catalog service, the connector searches them all live;
(b) *harvesting/mirroring*: pilots publish DCAT anywhere, the central catalog copies the metadata;
(c) *hosted*: pilots edit their entries in the central catalog.
**Chosen: (b)** (user decision). Pilots keep ownership and only need static hosting; the central catalog keeps
validating everything and the connector stays the single checked door. (a) spreads keys, checks and availability over
every pilot; (c) does not let pilots host their catalog.

**Input format.** Considered: plain DCAT-AP with standard terms; our own registration JSON. **Chosen: DCAT(-AP)**
(user decision), standard terms wherever they exist, our three extra fields as provisional literals for now.

**Identity.** Considered: self-hosted Keycloak; a hosted provider (Auth0 and the like); the MCP SDK's built-in
authorization server. **Chosen: Keycloak in the same Compose project** (user decision): one account per person for
connector, viewer and admin; realm import presets accounts; supports dynamic client registration. The SDK server
would cover only the connector; a hosted provider puts partner identities outside the project.

**Viewer login.** Chosen (my call): an **oauth2-proxy** container in front of the viewer, so the standard-library
viewer gets no OIDC code. It passes the user's access token and groups in headers; the viewer forwards the token
to the catalog.

## Part 1: identity

### Keycloak

- Service `auth` in `dataspace/docker-compose.yml`: `quay.io/keycloak/keycloak` (pin a current 26.x), `start` mode
  with its own Postgres or the dev-file database on a volume (builder's call; must survive restarts), realm import
  from `dataspace/auth/realm.json` at start-up (`--import-realm`), served under the relative path `/auth`, port bound
  to `127.0.0.1` like the others, `restart: unless-stopped`.
- Public base URL in `.env` (`AUTH_PUBLIC_URL`, e.g. `https://dataspace.rubendedecker.be/auth`, locally
  `http://localhost:8080/auth`). Tokens carry that issuer. Services fetch keys (JWKS) over the internal Docker name
  but check `iss` against the public issuer.
- Caddy (README section) forwards `/auth/*` to it.

### Realm `dataspace` (file `dataspace/auth/realm.json`, committed)

- **Realm roles**: `user` (may use the connector and the viewer), `admin` (manages catalogs, everything).
- **Groups**: one per pilot, `/pilots/<pilot-id>`. Membership *is* the editor right for that pilot's catalogs
  (my call): Keycloak roles mapped on groups do not say which group gave them, so a separate `pilot-editor` role would
  add nothing. People who only use the connector are in no pilot group. The catalog checks the `groups` claim.
- **Token claims**: `realm_access.roles` (default) and a `groups` claim (group membership mapper, full path).
- **Clients**:
  - `viewer`: confidential, standard flow, for oauth2-proxy; secret from env.
  - `seeder`: confidential, client-credentials only, service account with roles `admin` and `user` and both audiences
    (catalog and connector); used by `seed.py`, `make` and `make e2e`, so no test needs a password login (my call).
  - MCP clients register themselves (dynamic client registration). The realm's anonymous client-registration
    policies must allow the redirect hosts of ChatGPT, Claude.ai and localhost (Claude Code). Each such client gets
    the `user` scope only.
- **Audience**: tokens for the connector carry audience `dataspace-connector` (audience mapper on a client scope);
  tokens the catalog accepts carry `dataspace-catalog`. A future publisher connector would get its own audience.
- **Preset accounts**: listed in the realm file with `${ENV}` placeholders for their passwords (Keycloak replaces
  environment placeholders at import; **verify on the pinned version**). Values live in `dataspace/.env`. A template
  `dataspace/auth/realm.example.env` lists the variables. Accounts present at first import only; later changes in
  the Keycloak admin console (import skips an existing realm). Document that `make reset-auth` re-imports.
- Brute-force protection on; no self-registration.

### Connector

- Keys are fetched from `AUTH_JWKS_URL` (default: Keycloak's internal Docker address). Set-up A (connector on a
  laptop) keeps working by setting it to the public Keycloak URL; Claude Code then logs in through the server's
  Keycloak (my call: keep set-up A, one setting).
- `MCPServer(..., token_verifier=..., auth=AuthSettings(issuer_url=AUTH_PUBLIC_URL realm URL,
  resource_server_url=<public /mcp URL>, required_scopes=[...]))`. The verifier checks signature (JWKS, cached),
  `iss`, `exp`, audience `dataspace-connector` and realm role `user`.
- `/demo/replay` is a custom route, not covered by the SDK's auth: it checks the same bearer token itself.
  `/health` stays open.
- No switch to turn auth off. Offline tests inject a verifier backed by a test key.
- Call logs (ADR 0010) add the token's `sub` and `preferred_username` to `requester`; never the token.

### Viewer

- `viewer/docker-compose.yml` adds `oauth2-proxy` (pinned image), provider `keycloak-oidc`, client `viewer`, cookie
  secret from env, `--pass-access-token`, `--set-xauthrequest`, upstream `http://viewer:8090`. Only oauth2-proxy's
  port is published; the viewer itself is no longer published.
- Every logged-in account sees every viewer page, including other people's call logs (debug tool; user decision).
  Only management actions (catalogs now, documents in piece 4) are limited by role.
- The viewer reads `X-Forwarded-Access-Token`, `X-Forwarded-Groups` and the user name. It sends the access token as
  `Authorization: Bearer` on every upstream call it makes for this user (catalog writes, replay). It shows
  admin pages only to `admin` and `pilot-editor`, but authorization stays with the catalog.
- Logout link to oauth2-proxy's sign-out.
- The viewer must not trust these headers from anywhere but oauth2-proxy: it binds only to the internal network.

### Catalog

- Read endpoints stay open (`GET /datasets`, `/catalog`, SPARQL, …): the DCAT export is meant to be published and
  mirrored by others. Caddy keeps publishing only `GET`/`HEAD`.
- Every write (`POST/PUT/DELETE /datasets…` and all of `/external-catalogs` writes below) requires a bearer token
  with audience `dataspace-catalog`. `PUT/DELETE /datasets` on the built-in sub-catalogs need `admin` (the seeder).
  Mirrored datasets cannot be written directly at all; they change only through sync.

### `seed.py` and Make

- Gets a token from Keycloak with the `seeder` client credentials (`SEEDER_CLIENT_SECRET` from `dataspace/.env`)
  and sends it on catalog writes. Vochub writes are unchanged in this piece (vochub stays internal; piece 4).
- `make e2e` gets a token the same way and talks to the connector with it.

## Part 2: mirroring external catalogs

### Sub-catalogs

- The four built-in sub-catalogs stay in `CATALOGS` in `dcat.py` (kind `local`). External catalogs are stored by the
  catalog service (kind `external`) and merged into the same list: `GET /catalogs`, the `catalog` filter, the DCAT
  export and the `catalog` validator all see both. An external catalog id must not clash with a built-in one.

### External catalog record

Stored as `/data/external/<id>.json`:

| Field | Meaning |
| --- | --- |
| `id` | slug, as dataset ids (`^[a-z0-9][a-z0-9-]{1,30}$`), becomes the sub-catalog id and dataset id prefix |
| `title` | shown in the viewer and as the sub-catalog's `dct:title` |
| `url` | the pilot's DCAT document (Turtle, RDF/XML or JSON-LD, content-negotiated) |
| `pilot` | id of the pilot group that may sync it |
| `country` | optional, EU country code for the sub-catalog's `dct:spatial`, as built-in ones |
| `sync_minutes` | interval; minimum 15, default 1440 |
| `enabled` | sync on schedule or not |
| `last_attempt`, `last_success`, `status`, `error` | outcome of the last sync |
| `datasets` | ids mirrored at the last successful sync |
| `skipped` | `[{source_uri, title, reason}]` from the last sync |

### API (catalog service)

| Method and path | Who | Does |
| --- | --- | --- |
| `GET /external-catalogs` | open | list with status (no secrets in records) |
| `POST /external-catalogs` | admin | add; triggers a first sync |
| `PATCH /external-catalogs/{id}` | admin; pilot-editor of `pilot` for `sync_minutes` and `enabled` only | edit |
| `DELETE /external-catalogs/{id}` | admin | remove the catalog and all its mirrored datasets |
| `POST /external-catalogs/{id}/sync` | admin; pilot-editor of `pilot` | sync now; returns the outcome |

### Sync

1. Fetch `url` (timeout, size limit, no redirects to internal addresses, user agent as in `AGENTS.md`).
   Parse with rdflib.
2. For every `dcat:Dataset` that a `dcat:DataService` serves (`dcat:servesDataset`, or a distribution's
   `dcat:accessService`), build a registration:

   | Registration field | DCAT term |
   | --- | --- |
   | `id` | `<catalog-id>--<slug>`, slug from `dct:identifier`, else from the dataset URI's last segment; collisions skipped |
   | `catalog` | the external catalog's id |
   | `title`, `description` | `dct:title`, `dct:description` (prefer `en`, else any) |
   | `publisher` | `dct:publisher` → `foaf:name`, `foaf:homepage` |
   | `licence` / `licence_note` | `dct:license` (dataset or distribution) / `dct:rights` label; neither → note "no licence in the publisher's catalog" |
   | `endpoint_url` | service `dcat:endpointURL` |
   | `openapi_url` | service `dcat:endpointDescription`; must resolve to OpenAPI 3.x |
   | `keywords`, `themes` | `dcat:keyword`; `dcat:theme` mapped to a slug (last URI segment) |
   | `languages`, `spatial`, `update_frequency` | `dct:language`, `dct:spatial` (label), `dct:accrualPeriodicity` (EU authority codes) |
   | `landing_page`, `contact_email`, `conforms_to` | `dcat:landingPage`, `dcat:contactPoint` → `vcard:hasEmail`, `dct:conformsTo` |
   | `access_note` | service `dct:accessRights` (literal) |
   | `records`, `operations`, `assessment` | provisional JSON literals (below); absent → left empty |
   | `source_dcat` | the dataset's own description from this document, kept and linked with `dct:source`, as now |

3. Each candidate runs the **same validation as `register()`**, plus the **supported-source checks** below. Failures
   go to `skipped` with a readable reason; the rest of the catalog still syncs.
4. Replace atomically: write all new records, then remove this sub-catalog's datasets that are no longer present.
   Only datasets with this `catalog` id are ever touched.
5. If the fetch or parse fails, or **every** candidate fails, keep the previous mirror, set `status: failed` and the
   error. A catalog that legitimately becomes empty is the builder's call (suggest: require it twice in a row).

A background task in the catalog's lifespan wakes every minute and syncs catalogs that are due, one at a time.

### Supported sources (checked per mirrored dataset)

The rules the connector already relies on, made explicit:

- `endpoint_url`, `openapi_url` and the catalog `url` are `https` (or `http`), resolve only to **public** addresses
  (not loopback, private, link-local, or Docker names), for mirrored datasets only; built-in registrations keep
  Docker names.
- Exception (my call): `MIRROR_ALLOWED_HOSTS` in `dataspace/.env`, a comma-separated list of host names exempt from the
  address check, read by both catalog and connector. Set only by the server operator, never through the API. Needed
  for a pilot hosted on the data space's own server (as ToeVla: public name pointed at a LAN address with
  `extra_hosts`) and for `make e2e`'s fixture host. Empty by default.
- The OpenAPI document is 3.x, and has at least one `get` or `head` operation (after `operations` filtering).
- Security schemes, if any, are API key (header or query) or HTTP bearer; anything else (OAuth flows) → skipped
  with reason "authentication the connector cannot use yet". A key-protected source is still mirrored; the
  connector reports that no key is configured, as today.

### Provisional properties

For the three fields without a DCAT term, a placeholder until the accessibility-dcat-ap profile exists:
`urn:accessibility-dataspace:provisional:records`, `…:operations`, `…:assessment`, each on the `dcat:Dataset`, each
one `rdf:JSON` literal holding exactly the current registration field. URNs on purpose: they promise nothing and
resolve nowhere. Our own DCAT export adds the same three, so one instance of this catalog can mirror another without
losing anything. Mark them in the README as unstable.

### Connector

No tool changes. Two safety rules:

- **Credentials never apply to mirrored datasets** (their `catalog` is external). This stops a mirrored dataset that
  reuses an id or points elsewhere from receiving a configured key. Piece 3 replaces this with keys bound to an API
  base URL.
- Before calling a mirrored dataset's endpoint, check again that it resolves to a public address (DNS can change
  after the sync).

### Viewer: admin page

A "Catalogs" admin tab, shown to `admin` and `pilot-editor`:

```
External catalogs                                   [+ Add catalog]   (admin)
┌──────────────┬───────────┬──────────┬────────────────────┬──────────────┐
│ Catalog      │ Pilot     │ Every    │ Last sync          │              │
├──────────────┼───────────┼──────────┼────────────────────┼──────────────┤
│ Pilot Ghent  │ ghent     │ 24 h     │ ok · 12 datasets   │ [Sync now]   │
│              │           │          │ 2 skipped ▸        │ [Edit]       │
│ Pilot Lille  │ lille     │ 6 h      │ failed: 404 ▸      │ [Sync now]   │
└──────────────┴───────────┴──────────┴────────────────────┴──────────────┘
```

Expanding "skipped" lists each dataset and its reason. Add and edit are forms over the API above; errors from the
catalog are shown as they come. Works by keyboard, labels on every control, status not by colour alone.

## ADRs to write

- 0012: authentication with Keycloak (connector OAuth, viewer behind oauth2-proxy, catalog write authorization,
  roles and pilot groups). Supersedes the "no authentication" decision of 2026-11-19.
- 0013: external catalogs mirrored as sub-catalogs (API, sync, DCAT mapping, provisional properties, supported-source
  checks, no credentials for mirrored datasets).

## Tests (offline)

- Token verification with a locally generated key and JWKS: valid, expired, wrong issuer, wrong audience, missing role.
- Catalog: writes without token / with `user` / with `pilot-editor` of another pilot are refused; allowed cases pass.
- Sync on fixture DCAT files (fictional publishers): mapping of every field, `skipped` reasons (no service, Swagger 2,
  OAuth-only security, private address, id collision), atomic replace, failed fetch keeps the last mirror.
- Round trip: our DCAT export of fixture registrations (public URLs) mirrors back with the same values for every
  field the mapping table lists. `openapi_url` comes back as our catalog's copy (`/services/{id}/openapi.json`),
  which is correct: that is what our export publishes. No export change beyond the provisional properties.
- Connector: no credential on a mirrored dataset with an id that has one configured.
- `make e2e`: seed with the seeder token; one MCP call with a user token; one external catalog served from a fixture
  file inside the test network.

## Docs to update

`AGENTS.md` (current state, security paragraph), `dataspace/README.md` (Keycloak, presets, Caddy `/auth`,
connecting ChatGPT/Claude with OAuth, external catalogs), `viewer/README.md`, root `README.md` set-ups, and the
memory note "connector has no auth".

## Left to the builder

Keycloak database choice; exact image versions; library for JWT checks (PyJWT with its JWKS client is the obvious
one); file layout inside the catalog service; how the sync task is structured; the empty-catalog rule; the
form layout of the admin page within the existing viewer style.

## Risks to check early (spike before the plan's main work)

- Dynamic client registration from ChatGPT and Claude.ai against Keycloak: redirect-host policies and audience. If it
  does not work cleanly, this blocks the connector part, not the rest.
- `${ENV}` placeholders in Keycloak realm import on the pinned version.
- Issuer mismatch between public URL and internal Docker name.
