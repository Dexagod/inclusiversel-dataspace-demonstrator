# 0013: External catalogs mirrored as sub-catalogs

Pilots publish their own DCAT(-AP) catalogs; the broker copies the metadata so their datasets can be found with
`catalog_search` and called with `call_source_operation`, with no change to the connector's tools
([design](../../../docs/superpowers/specs/2026-12-09-pilot-catalogs-and-auth-design.md), part 2).
Mirroring is metadata only: sources are never copied.

**Records and API.** An external catalog is stored as `/data/external/<id>.json` (`id`, `title`, `url`, optional
`country`, `sync_minutes` ≥ 15 (default 1440), `enabled`, and the outcome: `last_attempt`, `last_success`, `status`,
`error`, `datasets`, `skipped`). Its id is a sub-catalog id next to the four built-in ones (`GET /catalogs` gives
`kind: local` or `external`) and prefixes its datasets' ids: `<catalog-id>--<slug>`. Routes: `GET
/external-catalogs` (open), `POST /external-catalogs`, `PATCH`/`DELETE /external-catalogs/{id}`, `POST
/external-catalogs/{id}/sync`, all writes for the `admin` role, checked by the catalog. Pilots do not manage their
own entries here: that belongs to the later publisher connector (user decision, 2026-12-11), so there is no
`pilot-editor` role.

**Sync.** The catalog fetches `url` (Turtle, RDF/XML or JSON-LD), and maps each `dcat:Dataset` served by a
`dcat:DataService` (`dcat:servesDataset`, or a distribution's `dcat:accessService`) to a registration: the mapping
table is in the design; the dataset's own description is kept as `source_dcat`, as for registrations. Each candidate
runs the same validation as a registration plus the supported-source checks below; failures are listed in `skipped`
with a reason, the rest still syncs. Accepted records are written, then this catalog's datasets that disappeared are
removed. A sync only ever touches datasets whose `catalog` is its own id. A background task syncs due catalogs once a
minute, one at a time; "sync now" waits for the outcome. Syncs, edits and removals share one lock, so a removal
waits for a running sync instead of racing it. Limits: 30 s per fetched document (redirects included), 5 MB per
document, 200 served datasets per catalog (the rest are listed as skipped), each OpenAPI URL fetched once per sync.

**Failure keeps the last good mirror.** If the fetch or parse fails, if every candidate is skipped, or if the
document has **no served dataset at all**, the previous mirror stays and `status` becomes `failed`. Treating an empty
catalog as a failure (user decision) means a broken export never wipes a pilot's datasets; to empty a mirror on
purpose, an admin removes the catalog.

**Supported sources.** The connector's existing rules, made explicit per mirrored dataset: the catalog `url`,
`endpoint_url` and `openapi_url` are http(s) and resolve only to public addresses (not loopback, private, link-local
or Docker names), checked at every redirect hop (at most 3); the OpenAPI document is 3.x with at least one `get` or
`head` operation (after `operations` filtering); if it declares security schemes, at least one is an API key (header
or query) or an HTTP bearer token, otherwise the reason is "authentication the connector cannot use yet".
JSON-LD with a remote `@context` is refused (the RDF parser would fetch it without these checks; contexts must be
inline), and OpenAPI documents in YAML may not use aliases. Skip reasons and errors are public (`GET
/external-catalogs`), so they never quote a fetched document or name an internal address; details go to the log.
The address check and the connection resolve the name separately, so DNS rebinding could still point a fetch inside
(a `shortcut:` comment marks it; pin the checked address when pilots are not trusted that far).
`MIRROR_ALLOWED_HOSTS` in `dataspace/.env` lists host names exempt from the address check, for a pilot hosted on the
data space's own server and for `make e2e`; it is read by catalog and connector and cannot be set through the API.

**Connector.** No tool changes. Mirrored records carry a `mirror` field (`catalog`, `source_uri`). For them the
connector **never applies a configured API key** (a pilot controls their ids and endpoints; per-account keys bound to a
base URL come in piece 3), takes the OpenAPI document from the catalog's copy (the one the sync validated; cached for
`SPEC_CACHE_S`, one hour), and checks again that the endpoint resolves to a public address right before calling it.
The re-check leaves the same race between check and connect. `SOURCE_URL_MAP` is not applied to mirrored
endpoints.

**Provisional properties.** The three fields without a DCAT term travel as `rdf:JSON` literals on the
`dcat:Dataset`: `urn:accessibility-dataspace:provisional:records`, `…:operations`, `…:assessment`, each holding
exactly the registration field. Our own export adds them too, so one data space can mirror another without loss.
They are **unstable** placeholders until the accessibility-dcat-ap profile exists; URNs on purpose, they promise
nothing and resolve nowhere.

**Viewer.** A "Catalogs" tab, shown to accounts with the `admin` role, lists the external catalogs and adds, edits,
syncs and removes them through four allowlisted viewer write routes (plus the open list) that forward the user's
token to the catalog.
