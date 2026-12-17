"""Mirroring pilots' DCAT catalogs: the address check, the guarded fetch, and DCAT to registration candidates."""

import asyncio
import ipaddress
import os
import socket
from urllib.parse import urljoin, urlsplit

import httpx

USER_AGENT = "accessibility-dataspace-demo/0.1 (open research demonstrator)"
# Host names exempt from the public-address check; set by the operator in .env, never through the API.
ALLOWED_HOSTS = {h.strip().lower() for h in os.environ.get("MIRROR_ALLOWED_HOSTS", "").split(",") if h.strip()}
MAX_REDIRECTS = 3
FETCH_SECONDS = 30  # per document, redirects included: a slow server cannot hold the sync lock
MAX_CANDIDATES = 200  # served datasets mirrored per catalog; the rest are listed as skipped


def resolve(host: str) -> list[str]:
    return [info[4][0] for info in socket.getaddrinfo(host, None)]


def check_public(url: str, allowed: set[str] | None = None) -> None:
    """Raise ValueError unless url is http(s) and its host resolves only to public addresses (or is allowed)."""
    allowed = ALLOWED_HOSTS if allowed is None else allowed
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"{url!r} is not an http(s) URL with a host")
    host = parts.hostname.lower()
    if host in allowed:
        return
    try:
        addresses = resolve(host)
    except OSError as e:
        raise ValueError(f"{host} does not resolve: {e}") from e
    private = [a for a in addresses if not ipaddress.ip_address(a.split("%")[0]).is_global]
    if private or not addresses:  # the reason is public (GET /external-catalogs): no internal addresses in it
        raise ValueError(f"{host} must resolve to public addresses only")


async def fetch(url: str, accept: str, transport: httpx.AsyncBaseTransport | None = None,
                allowed: set[str] | None = None, max_bytes: int = 5_000_000) -> httpx.Response:
    """GET url, checking the address of every redirect hop; ValueError on any refusal, with a readable reason."""
    try:
        return await asyncio.wait_for(_fetch(url, accept, transport, allowed, max_bytes), FETCH_SECONDS)
    except asyncio.TimeoutError as e:
        raise ValueError(f"{url} took too long (over {FETCH_SECONDS} s)") from e


async def _fetch(url, accept, transport, allowed, max_bytes) -> httpx.Response:
    async with httpx.AsyncClient(timeout=20, follow_redirects=False, transport=transport,
                                 headers={"user-agent": USER_AGENT, "accept": accept}) as client:
        for _ in range(MAX_REDIRECTS + 1):
            # shortcut: httpx resolves the name again after this check (DNS rebinding); pin the checked address
            # in a custom transport if pilots' catalogs are not trusted to that degree
            await asyncio.to_thread(check_public, url, allowed)  # DNS off the event loop
            try:
                async with client.stream("GET", url) as r:
                    if r.is_redirect:
                        url = urljoin(url, r.headers["location"])
                        continue
                    if r.status_code >= 400:
                        raise ValueError(f"{url} answered HTTP {r.status_code}")
                    body = bytearray()
                    async for chunk in r.aiter_bytes():
                        body += chunk
                        if len(body) > max_bytes:
                            raise ValueError(f"{url} is too large (over {max_bytes} bytes)")
                    # the body is already decompressed: drop the headers that describe the compressed form
                    headers = [(k, v) for k, v in r.headers.items() if k not in ("content-encoding", "content-length")]
                    return httpx.Response(r.status_code, headers=headers, content=bytes(body), request=r.request)
            except (httpx.HTTPError, httpx.InvalidURL) as e:
                raise ValueError(f"{url} could not be fetched: {e}") from e
    raise ValueError(f"more than {MAX_REDIRECTS} redirects")


# --- DCAT document to registration candidates -------------------------------------------------------------------

import json  # noqa: E402
import re  # noqa: E402

from rdflib import Graph, Literal, URIRef  # noqa: E402
from rdflib.namespace import DCAT, DCTERMS, FOAF, RDF, RDFS  # noqa: E402

import yaml  # noqa: E402

from dcat import FREQUENCIES, LANGUAGES, PROVISIONAL, VCARD, dataset_turtle, parse_rdf  # noqa: E402

LANGUAGE_CODES = {v: k for k, v in LANGUAGES.items()}


def slug(text: str, room: int) -> str:
    """Lowercase id part of at most room characters, from an identifier or URI segment."""
    s = re.sub(r"[^a-z0-9-]+", "-", text.lower()).strip("-")
    return s[:room].rstrip("-")


def _text(g: Graph, node, prop) -> str | None:
    """A literal, preferring English, then untagged, then any."""
    values = [o for o in g.objects(node, prop) if isinstance(o, Literal)]
    for pick in (lambda o: o.language == "en", lambda o: not o.language, lambda o: True):
        hit = sorted(str(o) for o in values if pick(o))
        if hit:
            return hit[0]
    return None


def _uri(g: Graph, node, prop) -> str | None:
    hits = sorted(str(o) for o in g.objects(node, prop) if isinstance(o, URIRef))
    return hits[0] if hits else None


def _last(uri: str) -> str:
    return re.split(r"[/#]", uri.rstrip("/"))[-1]


def _service(g: Graph, ds):
    """The first data service serving ds, directly or through a distribution's accessService."""
    found = set(g.subjects(DCAT.servesDataset, ds))
    for dist in g.objects(ds, DCAT.distribution):
        found.update(g.objects(dist, DCAT.accessService))
    with_endpoint = sorted((s for s in found if _uri(g, s, DCAT.endpointURL)), key=str)
    return with_endpoint[0] if with_endpoint else None


def _candidate(g: Graph, ds, catalog_id: str) -> dict:
    svc = _service(g, ds)
    if svc is None:
        raise ValueError("no data service with an endpointURL serves this dataset")
    openapi = _uri(g, svc, DCAT.endpointDescription)
    if not openapi:
        raise ValueError("its data service has no endpointDescription (an OpenAPI document)")
    ident = _text(g, ds, DCTERMS.identifier) or _last(str(ds))
    part = slug(ident, 63 - len(catalog_id) - 2)
    if not part:
        raise ValueError(f"no usable identifier in {ident!r}")
    pub = next(iter(sorted(g.objects(ds, DCTERMS.publisher), key=str)), None)
    licence = _uri(g, ds, DCTERMS.license) or next(
        (_uri(g, d, DCTERMS.license) for d in g.objects(ds, DCAT.distribution) if _uri(g, d, DCTERMS.license)), None)
    rights = next(iter(sorted(g.objects(ds, DCTERMS.rights), key=str)), None)
    rights_label = (_text(g, rights, RDFS.label) or (str(rights) if isinstance(rights, Literal) else None)) if rights else None
    cp = next(iter(g.objects(ds, DCAT.contactPoint)), None)
    email = _uri(g, cp, VCARD.hasEmail) if cp is not None else None
    freq = _uri(g, ds, DCTERMS.accrualPeriodicity)
    c = {
        "id": f"{catalog_id}--{part}",
        "catalog": catalog_id,
        "title": _text(g, ds, DCTERMS.title),
        "description": _text(g, ds, DCTERMS.description),
        "publisher": {"name": _text(g, pub, FOAF.name) if pub is not None else None,
                      "url": _uri(g, pub, FOAF.homepage) if pub is not None else None},
        "licence": licence,
        "licence_note": rights_label if licence is None and rights_label else
                        (None if licence else "no licence in the publisher's catalog"),
        "endpoint_url": _uri(g, svc, DCAT.endpointURL),
        "openapi_url": openapi,
        "keywords": sorted(str(k) for k in g.objects(ds, DCAT.keyword)),
        "themes": sorted({slug(_last(str(t)), 40) for t in g.objects(ds, DCAT.theme)} - {""}) or ["accessibility"],
        "languages": sorted(LANGUAGE_CODES[_last(str(lang))] for lang in g.objects(ds, DCTERMS.language)
                            if _last(str(lang)) in LANGUAGE_CODES),
        "spatial": sorted(filter(None, (_text(g, s, RDFS.label) or (str(s) if isinstance(s, Literal) else None)
                                         for s in g.objects(ds, DCTERMS.spatial)))),
        "update_frequency": _last(freq) if freq and _last(freq) in FREQUENCIES else None,
        "landing_page": _uri(g, ds, DCAT.landingPage),
        "contact_email": email.removeprefix("mailto:") if email else None,
        "conforms_to": [{"url": str(s), "title": _text(g, s, DCTERMS.title) or str(s)}
                        for s in sorted(g.objects(ds, DCTERMS.conformsTo), key=str) if isinstance(s, URIRef)],
        "access_note": _text(g, svc, DCTERMS.accessRights),
        "source_dcat": {"uri": str(ds), "turtle": dataset_turtle(g, ds)},
        "mirror": {"catalog": catalog_id, "source_uri": str(ds)},
    }
    for field, prop in PROVISIONAL.items():
        raw = next(iter(g.objects(ds, prop)), None)
        if raw is not None:
            try:
                c[field] = json.loads(str(raw))
            except ValueError as e:
                raise ValueError(f"{prop} is not valid JSON: {e}") from e
    return c


def candidates(text: str, content_type: str, catalog_id: str) -> tuple[list[dict], list[dict]]:
    """Registration candidates for every served dataset in a DCAT document, and the datasets skipped, with reasons."""
    g = parse_rdf(text, content_type)
    found, skipped, ids = [], [], set()
    for ds in sorted(set(g.subjects(RDF.type, DCAT.Dataset)), key=str):
        title = _text(g, ds, DCTERMS.title) or str(ds)
        try:
            c = _candidate(g, ds, catalog_id)
            if c["id"] in ids:
                raise ValueError(f"its id {c['id']!r} is already used by another dataset in this catalog")
        except ValueError as e:
            skipped.append({"source_uri": str(ds), "title": title, "reason": str(e)})
            continue
        ids.add(c["id"])
        found.append(c)
    return found, skipped


def supported(openapi, operations: list[str]) -> str | None:
    """Why the connector could not use this API, or None. Mirrors the rules the connector relies on (ADR 0013)."""
    if not isinstance(openapi, dict) or not str(openapi.get("openapi", "")).startswith("3"):
        return "its endpointDescription is not an OpenAPI 3.x document (Swagger 2 is not supported)"
    reads = [o for p in (openapi.get("paths") or {}).values() if isinstance(p, dict)
             for m, o in p.items() if m in ("get", "head") and isinstance(o, dict)]
    if operations:
        reads = [o for o in reads if o.get("operationId") in operations]
    if not reads:
        return "its API has no get or head operation the connector could call"
    schemes = ((openapi.get("components") or {}).get("securitySchemes") or {}).values()
    usable = [s for s in schemes if isinstance(s, dict) and (
        (s.get("type") == "apiKey" and s.get("in") in ("header", "query"))
        or (s.get("type") == "http" and str(s.get("scheme", "")).lower() == "bearer"))]
    if schemes and not usable:
        return "authentication the connector cannot use yet (only an API key or a bearer token)"
    return None


def parse_openapi(text: str):
    """An OpenAPI document from JSON or YAML; YAML aliases are refused (a few lines can expand to gigabytes)."""
    try:
        return json.loads(text)
    except ValueError:
        pass
    try:
        if any(isinstance(event, yaml.AliasEvent) for event in yaml.parse(text, Loader=yaml.SafeLoader)):
            raise ValueError("its OpenAPI document uses YAML aliases, which are not accepted")
        return yaml.safe_load(text)
    except yaml.YAMLError as e:  # the message quotes the document: keep it out of the public reason
        raise ValueError("its OpenAPI document could not be parsed as JSON or YAML") from e
