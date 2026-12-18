# 0014: Hub writes need an admin; the call log on a shared volume

Admins manage the vocabulary hub's documents from the viewer
([design](../../../docs/superpowers/specs/2026-12-17-vochub-documents-design.md), piece 4 of the pilot catalogs and
auth design). Until now the hub's writes had no authentication and were kept private by not publishing its port.

**Hub writes.** `POST /documents` (upload), `POST /documents/url`, and `DELETE /documents/{id}` need
a Bearer token with the realm role `admin`, checked by the hub itself (the catalog's check, copied: services share no
code). Reads (`GET /documents`, `/search`, `/health`) stay open; the connector only reads. The hub accepts
the existing audience `dataspace-catalog`, so the viewer's and the seeder's tokens work unchanged and the Keycloak realm
needs no change; a token meant for the catalog is therefore also good for the hub, and both accept only admins. A
separate audience can come with the publisher connector.

**Who added what.** Each document records `added_by`: the token's `preferred_username`, or its client id. The seeder's
is `service-account-seeder`. `seed.py clear-knowledge` (and `make reset-knowledge`) removes only documents with no
`added_by` (from before this record) or the seeder's; documents people added stay, because their originals are not
kept and a reset would lose them for good. `make public` still removes every document tagged `licence-restricted`,
whoever added it: that switch is about what may be published.

**Add by URL.** The hub fetches only http(s) URLs whose host resolves to public addresses, checked at every redirect
hop (at most 3), within 30 s; the reason never names an internal address. As in the catalog's mirror, the check and
the connection resolve the name separately (DNS rebinding, a `shortcut:` comment marks it).

(The hub's permanent context went to the connector: [ADR 0015](0015-agent-rules-in-the-connector.md).)

**Viewer.** Three more allowlisted write routes forward the user's token to the hub: the upload as multipart, passed
on unchanged (at most 51 MiB, the hub's 50 MB plus form fields), the others as JSON (at most 64 KiB), with a 300 s
timeout because embedding a long document takes time.

**Call log.** With `CALL_LOG=1` the connector also appends each call-log line to `CALL_LOG_FILE`
(`/logs/calls.jsonl` on the volume `accessibility-dataspace-call-logs`) and keeps it to the last 1,000 lines once it
passes 4 MiB. The viewer mounts the volume read-only and reads the file. This replaces the collector process and the
demo Compose override: the Logs tab is live after every start, restart or reboot, and no container needs the Docker
socket. `CALL_LOG` stays the one switch; the log holds the users' questions and every signed-in account can see it, so a
connector started with `CALL_LOG` off removes the file.
