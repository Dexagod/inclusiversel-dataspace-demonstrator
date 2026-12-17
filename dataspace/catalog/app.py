"""DCAT catalog: publishers register datasets (metadata + API location + OpenAPI), agents search them.

Registration records (JSON files on a volume) are the source of truth; the DCAT graph is derived from them.
"""

import asyncio
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Literal
from pathlib import Path

import httpx
import yaml
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request, Response
from rdflib import URIRef
from pydantic import AnyHttpUrl, BaseModel, Field, ValidationError, field_validator, model_validator

from auth import require_admin
import mirror
from dcat import CATALOGS, FREQUENCIES, LANGUAGES, build_graph, extract_dataset

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data")) / "datasets"
BASE_URL = os.environ.get("CATALOG_BASE_URL", "http://localhost:8001").rstrip("/")
EXTERNAL_DIR = DATA_DIR.parent / "external"
# External catalogs mirrored into sub-catalogs (ADR 0013), keyed by id; records on disk in EXTERNAL_DIR.
external: dict[str, dict] = {}


def all_catalogs() -> dict[str, dict]:
    """Built-in sub-catalogs (kind local) and mirrored external ones (kind external)."""
    out = {cid: {**c, "kind": "local"} for cid, c in CATALOGS.items()}
    out.update({cid: {"title": e.get("title") or cid, "country": e.get("country"), "kind": "external"}
                for cid, e in external.items()})
    return out


class Publisher(BaseModel):
    name: str = Field(min_length=1)
    url: AnyHttpUrl | None = None


class Standard(BaseModel):
    url: AnyHttpUrl = Field(description="URL of the schema, data model or vocabulary, e.g. https://gtfs.org/documentation/schedule/reference/")
    title: str = Field(min_length=1)


Method = Literal["certified", "official", "self_declared", "crowd_sourced"]


class Assessment(BaseModel):
    methods: list[Method] = Field(min_length=1, description=(
        "How the facts were collected. certified: a label or on-site check by an independent body; official: "
        "published by the owner or operator of the infrastructure (municipality, transport operator, government); "
        "self_declared: filled in by the venue itself; crowd_sourced: anyone can add or edit it"))
    note: str = Field(min_length=1, description="Which field tells the method per record, and what a label covers")


RecordMethod = Literal["certified", "official", "self_declared", "crowd_sourced", "unknown"]


class Basis(BaseModel):
    method: RecordMethod
    by: str | None = Field(default=None, description="Who checked or stated it; plain text, {field} placeholders allowed")
    label: str | None = Field(default=None, description="The label or certificate, e.g. 'Tourisme & Handicap: {handicaps_attribues}'")
    note: str | None = None


class BasisRule(Basis):
    field: str = Field(min_length=1, description="Dotted path in a record, e.g. 'confirmed_by_inter'")
    equals: str | bool | int | None = Field(default=None, description="The rule applies when the field has this value")
    present: bool = Field(default=False, description="The rule applies when the field is filled in")

    @model_validator(mode="after")
    def _condition(self):
        if self.equals is None and not self.present:
            raise ValueError("a basis rule needs 'equals' or 'present': true")
        return self


class Records(BaseModel):
    """Where a source answer keeps its records, and which fields give each record's page, date and basis (ADR 0008)."""
    at: list[str] = Field(default=[], description="Dotted paths to the records in an answer (a list, or one "
                                                  "record under a key), tried in order; otherwise the answer itself is one record")
    name: list[str] = Field(min_length=1, description="Field(s) holding the record's name, first filled one wins")
    url: list[str] = Field(default=[], description="Field(s) or templates ('https://x.org/{slug}') for the record's own page")
    date: list[str] = Field(default=[], description="Field(s) holding when the record was assessed or last changed")
    website: list[str] = Field(default=[], description="Field(s) or templates for the place's own website, next to "
                                                       "`url`, the page that backs its facts")
    basis: list[BasisRule] = Field(default=[], description="First matching rule gives the record's basis")
    default: Basis | None = Field(default=None, description="Basis when no rule matches")


class Distribution(BaseModel):
    url: AnyHttpUrl = Field(description="Where the file or page is published, e.g. the original PDF")
    media_type: str = Field(pattern=r"^[a-z]+/[a-z0-9.+-]+$", description="IANA media type, e.g. application/pdf, text/html")
    title: str | None = None


class Registration(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$", description="Stable slug, e.g. 'acceslibre'")
    catalog: str | None = Field(default=None, description=f"Sub-catalog the dataset belongs to: {sorted(CATALOGS)} "
                                "or an external catalog's id")
    title: str = Field(min_length=1)
    description: str = Field(min_length=1, description="Plain-language description an agent can use to judge relevance")
    publisher: Publisher
    licence: AnyHttpUrl | None = Field(default=None, description="URL of the licence, e.g. https://creativecommons.org/licenses/by/4.0/. "
                                       "Leave empty only while reuse terms are unknown, and explain in licence_note")
    licence_note: str | None = Field(default=None, description="Reuse conditions in words, e.g. 'terms not yet confirmed'")
    endpoint_url: AnyHttpUrl = Field(description="Base URL of the API; OpenAPI paths are resolved against it")
    openapi_url: AnyHttpUrl = Field(description="URL of the OpenAPI 3.x document describing the API")
    operations: list[str] = Field(default=[], description="Operation ids agents need, when the OpenAPI document "
                                  "describes a whole portal (Opendatasoft); get_openapi then shows only these")
    source_dcat_url: AnyHttpUrl | None = Field(default=None, description="URL of the publisher's own DCAT description of "
                                               "this dataset (one dcat:Dataset; Turtle, RDF/XML or JSON-LD); it is copied "
                                               "into this catalog and linked with dct:source")
    conforms_to: list[Standard] = Field(default=[], description="Published schemas, data models or vocabularies the "
                                        "source data follows; exported as dct:conformsTo on the dataset")
    distributions: list[Distribution] = Field(default=[], description="Further distributions besides the API, e.g. "
                                              "the web page or PDF the API reads; exported as dcat:Distribution")
    records: Records | None = Field(default=None, description="Per-record evidence: where the records are, their own "
                                                              "page, date and basis; the connector adds it to provenance (ADR 0008)")
    assessment: Assessment | None = Field(default=None, description="How the facts were collected; exported as "
                                          "dct:provenance. Agents use it to rank sources, so fill it in")
    keywords: list[str] = []
    themes: list[str] = Field(default=["accessibility"], description="Theme slugs")
    languages: list[str] = Field(default=[], description=f"ISO 639-1 codes: {sorted(LANGUAGES)}")
    spatial: list[str] = Field(default=[], description="Covered areas as labels, e.g. 'Flanders', 'Ghent'")
    update_frequency: str | None = Field(default=None, description=f"One of {sorted(FREQUENCIES)}")
    landing_page: AnyHttpUrl | None = None
    contact_email: str | None = None
    access_note: str | None = Field(default=None, description="How consumers obtain access, e.g. where to request an API key")

    @model_validator(mode="after")
    def _licence_or_note(self):
        if not (self.licence or self.licence_note):
            raise ValueError("give a licence URL, or a licence_note explaining why there is none yet")
        return self

    @field_validator("languages")
    @classmethod
    def _languages(cls, v):
        bad = [x for x in v if x not in LANGUAGES]
        if bad:
            raise ValueError(f"unknown language codes {bad}; use one of {sorted(LANGUAGES)}")
        return v

    @field_validator("catalog")
    @classmethod
    def _catalog(cls, v):
        if v is not None and v not in all_catalogs():
            raise ValueError(f"unknown catalog {v!r}; use one of {sorted(all_catalogs())}")
        return v

    @field_validator("update_frequency")
    @classmethod
    def _frequency(cls, v):
        if v is not None and v not in FREQUENCIES:
            raise ValueError(f"unknown frequency {v!r}; use one of {sorted(FREQUENCIES)}")
        return v

    @field_validator("themes")
    @classmethod
    def _themes(cls, v):
        bad = [x for x in v if not re.fullmatch(r"[a-z0-9-]+", x)]
        if bad:
            raise ValueError(f"themes must be lowercase slugs, got {bad}")
        return v


datasets: dict[str, dict] = {}


async def fetch_openapi(url: str) -> dict:
    """The OpenAPI 3.x document; reject the registration if it cannot be fetched or is not OpenAPI 3.x."""
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as client:
            r = await client.get(url)
            r.raise_for_status()
        doc = yaml.safe_load(r.text)  # YAML is a superset of JSON
    except Exception as e:
        raise HTTPException(422, f"openapi_url could not be fetched or parsed: {e}") from e
    if not isinstance(doc, dict) or not str(doc.get("openapi", "")).startswith("3"):
        raise HTTPException(422, "openapi_url must point to an OpenAPI 3.x document (Swagger 2 is not supported)")
    return doc


async def fetch_source_dcat(url: str) -> dict:
    """Fetch the publisher's DCAT for this dataset; reject the registration if it is not one readable dcat:Dataset."""
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
            r = await client.get(url, headers={"accept": "text/turtle, application/rdf+xml;q=0.9, application/ld+json;q=0.8"})
            r.raise_for_status()
        uri, turtle = extract_dataset(r.text, r.headers.get("content-type", ""))
    except Exception as e:
        raise HTTPException(422, f"source_dcat_url could not be fetched or read as DCAT: {e}") from e
    return {"uri": uri, "turtle": turtle}


def save(record: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = DATA_DIR / f"{record['id']}.json.tmp"
    tmp.write_text(json.dumps(record, indent=2, ensure_ascii=False))
    tmp.replace(DATA_DIR / f"{record['id']}.json")
    datasets[record["id"]] = record


async def register(reg: Registration) -> dict:
    record = reg.model_dump(mode="json")
    # A copy, so the DCAT export links a description that resolves even when openapi_url is Docker-internal.
    record["openapi"] = await fetch_openapi(record["openapi_url"])
    known = {o.get("operationId") for p in record["openapi"].get("paths", {}).values() for o in p.values()
             if isinstance(o, dict)}
    if unknown := sorted(set(reg.operations) - known):
        raise HTTPException(422, f"operations not in the OpenAPI document: {unknown}")
    if record.get("source_dcat_url"):
        record["source_dcat"] = await fetch_source_dcat(record["source_dcat_url"])
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    record["registered_at"] = datasets.get(reg.id, {}).get("registered_at", now)
    record["modified"] = now
    save(record)
    return record


class ExternalCatalogEdit(BaseModel):
    model_config = {"extra": "forbid"}  # id and sync outcome fields cannot be set through the API
    title: str | None = Field(default=None, min_length=1)
    url: AnyHttpUrl | None = Field(default=None, description="The pilot's DCAT document (Turtle, RDF/XML or JSON-LD)")
    country: str | None = Field(default=None, pattern=r"^[A-Z]{3}$", description="EU country code, e.g. BEL")
    sync_minutes: int | None = Field(default=None, ge=15)
    enabled: bool | None = None


class ExternalCatalog(ExternalCatalogEdit):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,30}$", description="Becomes the sub-catalog id and dataset id prefix")
    title: str = Field(min_length=1)
    url: AnyHttpUrl
    sync_minutes: int = Field(default=1440, ge=15)
    enabled: bool = True


def save_external(rec: dict) -> None:
    EXTERNAL_DIR.mkdir(parents=True, exist_ok=True)
    tmp = EXTERNAL_DIR / f"{rec['id']}.json.tmp"
    tmp.write_text(json.dumps(rec, indent=2, ensure_ascii=False))
    tmp.replace(EXTERNAL_DIR / f"{rec['id']}.json")
    external[rec["id"]] = rec


def _public(url: str) -> None:
    try:
        mirror.check_public(url)
    except ValueError as e:
        raise HTTPException(422, f"url: {e}") from e


def _external(catalog_id: str) -> dict:
    if catalog_id not in external:
        raise HTTPException(404, "external catalog not found")
    return external[catalog_id]


log = logging.getLogger("catalog.mirror")
DCAT_ACCEPT = "text/turtle, application/rdf+xml;q=0.9, application/ld+json;q=0.8"
_sync_lock = asyncio.Lock()  # one sync at a time: the scheduler and "sync now" never interleave


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def _mirror_record(catalog_id: str, c: dict, openapis: dict) -> dict:
    """A validated registration record for one candidate; ValueError with a readable reason otherwise.
    openapis caches the parsed OpenAPI documents of this sync by URL."""
    owner = datasets.get(c["id"], {}).get("catalog")
    if c["id"] in datasets and owner != catalog_id:
        raise ValueError(f"its id {c['id']!r} is already used by a dataset of catalog {owner!r}")
    try:
        reg = Registration(**{k: v for k, v in c.items() if k not in ("source_dcat", "mirror")})
    except ValidationError as e:
        raise ValueError("; ".join(f"{'.'.join(map(str, err['loc'])) or 'record'}: {err['msg']}"
                                   for err in e.errors())) from e
    record = reg.model_dump(mode="json")
    await asyncio.to_thread(mirror.check_public, record["endpoint_url"])
    url = record["openapi_url"]
    if url not in openapis:
        try:
            r = await mirror.fetch(url, "application/json, application/yaml;q=0.9")
            openapis[url] = await asyncio.to_thread(mirror.parse_openapi, r.text)
        except ValueError as e:
            openapis[url] = e  # one failure per URL, not one fetch per dataset
    if isinstance(openapis[url], ValueError):
        raise openapis[url]
    record["openapi"] = openapis[url]
    if reason := mirror.supported(record["openapi"], reg.operations):
        raise ValueError(reason)
    known = {o.get("operationId") for p in record["openapi"].get("paths", {}).values() for o in p.values()
             if isinstance(o, dict)}
    if unknown := sorted(set(reg.operations) - known):
        raise ValueError(f"operations not in its OpenAPI document: {unknown}")
    now = _now()
    record.update(source_dcat=c["source_dcat"], mirror=c["mirror"], modified=now,
                  registered_at=datasets.get(c["id"], {}).get("registered_at", now))
    return record


async def sync(catalog_id: str) -> dict:
    """Mirror one external catalog; returns its updated record. A failure keeps the previous mirror (ADR 0013)."""
    async with _sync_lock:
        if catalog_id not in external:  # removed while this sync waited for the lock
            return None
        rec = dict(external[catalog_id])
        rec["last_attempt"] = _now()
        skipped, accepted = [], []
        try:
            r = await mirror.fetch(rec["url"], DCAT_ACCEPT)
            found, skipped = await asyncio.to_thread(mirror.candidates, r.text, r.headers.get("content-type", ""),
                                                     catalog_id)
        except ValueError as e:  # our own reasons: refusals, HTTP status, remote JSON-LD context
            found, error = [], f"the catalog could not be fetched or read: {e}"
        except Exception:  # parser messages can quote the document; the reason is public, details go to the log
            log.exception("reading the catalog of %s failed", catalog_id)
            found, error = [], "the catalog could not be read as Turtle, RDF/XML or JSON-LD"
        else:
            error = None
            for c in found[mirror.MAX_CANDIDATES:]:
                skipped.append({"source_uri": c["mirror"]["source_uri"], "title": c["title"] or c["id"],
                                "reason": f"the catalog lists more than {mirror.MAX_CANDIDATES} served datasets; "
                                          "only the first are mirrored"})
            openapis = {}
            for c in found[:mirror.MAX_CANDIDATES]:
                try:
                    accepted.append(await _mirror_record(catalog_id, c, openapis))
                except Exception as e:  # one bad dataset never stops the others
                    if not isinstance(e, ValueError):
                        log.exception("mirroring %s failed", c["id"])
                    skipped.append({"source_uri": c["mirror"]["source_uri"], "title": c["title"] or c["id"],
                                    "reason": str(e) if isinstance(e, ValueError)
                                    else "its OpenAPI document has an unexpected structure"})
            if not found:  # an empty catalog counts as a failure, so a broken export never wipes a mirror
                error = "no dataset with a data service found; previous mirror kept"
            elif not accepted:
                error = "every dataset was skipped; previous mirror kept"
        outcome = {"last_attempt": rec["last_attempt"], "skipped": skipped}
        if error:
            outcome.update(status="failed", error=error)
            log.warning("sync of %s failed: %s", catalog_id, error)
        else:
            for record in accepted:
                save(record)
            keep = {record["id"] for record in accepted}
            for dataset_id in [i for i, d in list(datasets.items()) if d.get("catalog") == catalog_id and i not in keep]:
                delete(dataset_id)
            outcome.update(status="ok", error=None, last_success=rec["last_attempt"], datasets=sorted(keep))
        rec = {**external[catalog_id], **outcome}  # edits and deletes wait for the lock, so the record is current
        save_external(rec)
        return rec


def due(now: datetime) -> list[str]:
    """Enabled external catalogs whose interval has passed since their last attempt; unreadable records are skipped."""
    out = []
    for cid, e in sorted(external.items()):
        try:
            if e.get("enabled") and (not e.get("last_attempt") or now - datetime.fromisoformat(e["last_attempt"])
                                     >= timedelta(minutes=e["sync_minutes"])):
                out.append(cid)
        except (KeyError, TypeError, ValueError):
            log.warning("external catalog %s has an unreadable record; not scheduled", cid)
    return out


async def tick() -> None:
    """One round of the schedule: sync every due catalog, one at a time."""
    for catalog_id in due(datetime.now(timezone.utc)):
        try:
            await sync(catalog_id)
        except Exception:  # keep the schedule alive; the record shows the last attempt
            log.exception("sync of %s crashed", catalog_id)


async def scheduler() -> None:
    while True:
        await asyncio.sleep(60)
        await tick()


@asynccontextmanager
async def lifespan(_app):
    for f in sorted(DATA_DIR.glob("*.json")):
        datasets[f.stem] = json.loads(f.read_text())
    for f in sorted(EXTERNAL_DIR.glob("*.json")):
        external[f.stem] = json.loads(f.read_text())
    task = asyncio.create_task(scheduler())
    yield
    task.cancel()


app = FastAPI(
    title="Accessibility data space catalog",
    version="0.1.0",
    description="Register datasets with their API and OpenAPI document; search them; export the catalog as DCAT.",
    lifespan=lifespan,
)


def summary(d: dict) -> dict:
    keys = ["id", "catalog", "title", "description", "publisher", "themes", "spatial", "languages", "licence",
            "licence_note", "assessment", "endpoint_url", "openapi_url", "access_note", "mirror"]
    return {k: d.get(k) for k in keys}


@app.get("/health")
def health():
    return {"status": "ok", "datasets": len(datasets)}


@app.post("/datasets", status_code=201, dependencies=[Depends(require_admin)], operation_id="register_dataset", summary="Register a new dataset")
async def create(reg: Registration):
    if reg.id in datasets:
        raise HTTPException(409, f"dataset {reg.id!r} exists; use PUT /datasets/{reg.id} to update it")
    return await register(reg)


@app.put("/datasets/{dataset_id}", dependencies=[Depends(require_admin)], operation_id="upsert_dataset", summary="Create or replace a dataset registration")
async def upsert(dataset_id: str, reg: Registration):
    if reg.id != dataset_id:
        raise HTTPException(422, "id in body must match the path")
    return await register(reg)


@app.delete("/datasets/{dataset_id}", status_code=204, dependencies=[Depends(require_admin)], operation_id="delete_dataset", summary="Remove a dataset")
def delete(dataset_id: str):
    if datasets.pop(dataset_id, None) is None:
        raise HTTPException(404, "dataset not found")
    (DATA_DIR / f"{dataset_id}.json").unlink(missing_ok=True)


@app.get("/datasets", operation_id="search_datasets", summary="Search datasets by text and filters")
def search(
    q: str = Query("", description="Free text; datasets matching more words rank higher"),
    theme: str | None = None,
    spatial: str | None = Query(None, description="Substring of a covered area label"),
    language: str | None = Query(None, description="ISO 639-1 code"),
    catalog: str | None = Query(None, description=f"Only datasets of this sub-catalog: {sorted(CATALOGS)}"),
):
    words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 2]
    hits = []
    for d in datasets.values():
        if theme and theme not in d["themes"]:
            continue
        if spatial and not any(spatial.lower() in s.lower() for s in d["spatial"]):
            continue
        if language and language not in d["languages"]:
            continue
        if catalog and d.get("catalog") != catalog:
            continue
        hay = json.dumps([d["title"], d["description"], d["keywords"], d["themes"], d["spatial"],
                          d["publisher"]["name"]], ensure_ascii=False).lower()
        score = sum(w in hay for w in words)
        if words and not score:
            continue
        hits.append((score, d["id"], summary(d)))
    return [h[2] for h in sorted(hits, key=lambda h: (-h[0], h[1]))]


@app.get("/datasets/{dataset_id}", operation_id="get_dataset", summary="Full registration of one dataset")
def get(dataset_id: str):
    if dataset_id not in datasets:
        raise HTTPException(404, "dataset not found")
    return {k: v for k, v in datasets[dataset_id].items() if k != "openapi"}


@app.get("/services/{dataset_id}/openapi.json", operation_id="get_service_openapi",
         summary="Copy of a data service's OpenAPI document, taken at registration (its dcat:endpointDescription)")
def service_openapi(dataset_id: str):
    if "openapi" not in datasets.get(dataset_id, {}):
        raise HTTPException(404, "no OpenAPI copy for this dataset; register it again")
    return datasets[dataset_id]["openapi"]


@app.get("/catalogs", operation_id="list_catalogs", summary="Sub-catalogs and the ids of their datasets")
def catalogs():
    return [{"id": cid, **c, "datasets": sorted(i for i, d in datasets.items() if d.get("catalog") == cid)}
            for cid, c in all_catalogs().items()]


@app.get("/external-catalogs", operation_id="list_external_catalogs", summary="External catalogs and their last sync")
def list_external():
    return [external[k] for k in sorted(external)]


@app.post("/external-catalogs", status_code=201, dependencies=[Depends(require_admin)],
          operation_id="add_external_catalog", summary="Add a pilot's DCAT catalog; a first sync starts at once")
def add_external(cat: ExternalCatalog, background: BackgroundTasks):
    if cat.id in CATALOGS:
        raise HTTPException(422, f"{cat.id!r} is a built-in sub-catalog; choose another id")
    if cat.id in external:
        raise HTTPException(409, f"external catalog {cat.id!r} exists; use PATCH to change it")
    rec = cat.model_dump(mode="json")
    _public(rec["url"])
    rec.update(last_attempt=None, last_success=None, status="never synced", error=None, datasets=[], skipped=[])
    save_external(rec)
    background.add_task(sync, cat.id)
    return rec


@app.patch("/external-catalogs/{catalog_id}", dependencies=[Depends(require_admin)],
           operation_id="edit_external_catalog", summary="Change an external catalog's title, URL, country or interval")
async def edit_external(catalog_id: str, edit: ExternalCatalogEdit):
    async with _sync_lock:  # never in the middle of a sync of this catalog
        return await asyncio.to_thread(_edit_external, catalog_id, edit)


def _edit_external(catalog_id: str, edit: ExternalCatalogEdit):
    rec = dict(_external(catalog_id))
    changes = edit.model_dump(mode="json", exclude_unset=True)
    if changes.get("url"):
        _public(changes["url"])  # runs in a thread: DNS stays off the event loop
    rec.update(changes)
    ExternalCatalog(**{k: rec[k] for k in ExternalCatalog.model_fields if k in rec})  # still a valid record
    save_external(rec)
    return rec


@app.delete("/external-catalogs/{catalog_id}", status_code=204, dependencies=[Depends(require_admin)],
            operation_id="delete_external_catalog", summary="Remove an external catalog and every dataset mirrored from it")
async def delete_external(catalog_id: str):
    async with _sync_lock:  # a running sync of this catalog finishes first, so it cannot recreate datasets
        _external(catalog_id)
        for dataset_id in [i for i, d in list(datasets.items()) if d.get("catalog") == catalog_id]:
            delete(dataset_id)
        external.pop(catalog_id)
        (EXTERNAL_DIR / f"{catalog_id}.json").unlink(missing_ok=True)


@app.post("/external-catalogs/{catalog_id}/sync", dependencies=[Depends(require_admin)],
          operation_id="sync_external_catalog", summary="Sync an external catalog now; returns the outcome")
async def sync_now(catalog_id: str):
    _external(catalog_id)
    if (rec := await sync(catalog_id)) is None:
        raise HTTPException(404, "external catalog not found")
    return rec


@app.get("/catalog", operation_id="get_catalog", summary="The whole catalog as DCAT (Turtle or JSON-LD)")
def catalog(request: Request, format: str | None = Query(None, pattern="^(turtle|jsonld)$")):
    return rdf(build_graph(datasets.values(), BASE_URL, all_catalogs()), request, format)


def rdf(graph, request: Request, format: str | None) -> Response:
    if (format or ("jsonld" if "json" in request.headers.get("accept", "") else "turtle")) == "jsonld":
        return Response(graph.serialize(format="json-ld"), media_type="application/ld+json")
    return Response(graph.serialize(format="turtle"), media_type="text/turtle")


@app.get("/{kind}/{item_id}", operation_id="describe", summary="DCAT description of a sub-catalog, data service or theme",
         description="Makes the URIs in the DCAT export resolvable: /catalogs/{id}, /services/{id}, /themes/{slug}.")
def describe(request: Request, kind: Literal["catalogs", "services", "themes"], item_id: str,
             format: str | None = Query(None, pattern="^(turtle|jsonld)$")):
    graph = build_graph(datasets.values(), BASE_URL, all_catalogs())
    uri = URIRef(f"{BASE_URL}/{kind}/{item_id}")
    sub = graph.cbd(uri)
    for s, p in graph.subject_predicates(uri):  # e.g. the datasets of a theme
        sub.add((s, p, uri))
    if not len(sub):
        raise HTTPException(404, f"no {kind[:-1]} {item_id!r} in this catalog")
    return rdf(sub, request, format)


@app.api_route("/sparql", methods=["GET", "POST"], operation_id="sparql", summary="SPARQL query over the DCAT graph")
async def sparql(request: Request, query: str | None = None):
    if query is None and request.method == "POST":
        form = await request.form()
        query = form.get("query")
    if not query:
        raise HTTPException(400, "query is required")
    try:
        result = build_graph(datasets.values(), BASE_URL, all_catalogs()).query(query)
    except Exception as e:
        raise HTTPException(400, f"invalid SPARQL: {e}") from e
    if result.type == "CONSTRUCT" or result.type == "DESCRIBE":
        return Response(result.serialize(format="turtle"), media_type="text/turtle")
    return Response(result.serialize(format="json"), media_type="application/sparql-results+json")
