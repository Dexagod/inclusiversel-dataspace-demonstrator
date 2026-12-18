# Managing vocabulary-hub documents in the viewer: design

Date: 2026-12-17. Status: draft. Piece 4 of 4 of the
[pilot catalogs and auth design](2026-12-09-pilot-catalogs-and-auth-design.md) (piece 3, per-account API keys, is
postponed).

## Why

Documents reach the vocabulary hub only through `sources/domain-knowledge.yaml` and `seed.py`. Admins should be able
to add and remove documents from the viewer: documentation pages, information pages (for example how equipment can be
reserved for an initiative), now and then a file that is not online. The exact scope of documents is still open, so
nothing here is specific to one kind.

## Goals

- An admin adds a document by URL or by uploading a file, removes a document, and edits the permanent context, from
  the viewer.
- The hub itself checks every write (admin role), like the catalog; it never trusts the viewer.
- Documents added in the viewer survive `make reset-knowledge`.

## Non-goals

- Roles for pilots or document owners (admins only, user decision 2026-12-17).
- Editing a document's metadata in place (a document's id is a hash of its text: remove and add it again).
- Keeping uploaded originals or versions.
- Per-account API keys (piece 3, postponed).

## Anti-goals

- "Add by URL" lets someone make the hub fetch an internal address (Docker names, localhost, LAN).
- A reset or a switch of content set silently deletes documents an admin added by hand.
- Hub writes reachable without an admin token.

## Approaches

1. **The hub checks tokens; the viewer offers URL and upload** (chosen, user decision): same rule as the catalog;
   uploads pass through the viewer unchanged.
2. URL only: simpler (small JSON only), but a document that is not online cannot be added.
3. Hub stays without login and the viewer checks the role: rejected, it breaks "every service authorizes its own
   writes" and leaves the hub open to anyone who reaches it.

## Design

**Hub (`dataspace/vochub`).**
- `POST /documents`, `POST /documents/url`, `DELETE /documents/{id}` and `PUT /context` need a Bearer token with the
  `admin` realm role, checked as in `dataspace/catalog/auth.py` (copied: the services share no code). Reads (`GET
  /documents`, `/search`, `/context`, `/health`) stay open; the connector only reads.
- *My call:* the hub accepts the existing audience `dataspace-catalog`, so the viewer's and the seeder's tokens work
  unchanged and Keycloak (realm import, server console) needs no change. Cost: a token meant for the catalog is
  also good for the hub; both accept only admins. A separate audience can come with the publisher connector.
- Each document records `added_by` (the token's `preferred_username`, or the client id for the seeder), shown in
  the list.
- "Add by URL" checks that the address is http(s) and public at every redirect hop (at most 3), with the same rule
  and error wording as the catalog's mirror (copied), and a 30 s limit; the 50 MB limit stays.

**Seeding and reset (`sources/seed.py`).**
- Hub writes send the seeder token, as catalog writes already do.
- `clear-knowledge` (and so `make reset-knowledge`) removes only documents the seeder added (no `added_by`, or the
  seeder's service account); documents added by people stay, and the command says how many it kept. To remove those,
  an admin deletes them in the viewer.
- `make public` keeps removing every document tagged as restricted, whoever added it: that switch is about what may
  be published.

**Viewer.**
- The existing documents view gets, for admins: "Add by URL" and "Upload file" (fields: URL or file, title,
  language, tags, licence, summary; all optional except URL/file), a remove button per document (with a
  confirmation), and an editor for the permanent context. A duplicate answers "already in the hub".
- Four new allowlisted write routes forwarding the user's token: `POST /api/vochub/documents` (multipart passed
  through as is, up to 50 MB), `POST /api/vochub/documents/url` and `PUT /api/vochub/context` (JSON), `DELETE
  /api/vochub/documents/{id}`. Same Origin and fetch-metadata checks as the catalog writes; a longer timeout for
  ingestion (*my call:* 300 s, large PDFs take a while to embed).

**Docs and tests.** ADR 0014 (hub writes need admin, `added_by`, reset keeps people's documents); READMEs of
dataspace, viewer and root; `make e2e` uploads and removes its test document with a token. Offline tests: 401/403
on each hub write, private URL refused (also after a redirect), `added_by` stored, `clear-knowledge` keeps
people's documents, viewer forwards multipart and refuses oversize, cross-site and non-admin.

## Left to the builder

Layout of the forms in the documents view; how the upload progress is shown; exact wording of messages.
