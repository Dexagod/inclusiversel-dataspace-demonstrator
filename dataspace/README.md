# Accessibility data space demonstrator

A small, runnable data space for accessibility information: publishers register their APIs in a DCAT catalog, a vocabulary hub holds domain knowledge, and an MCP connector lets an AI agent find a source, read its OpenAPI and query it, with per-source API keys handled by the connector.

Research demonstrator of the [KNoWS team](https://knows.idlab.ugent.be) (Ghent University). Open source, public data only. The connector and the viewer need a login (Keycloak), see [Keycloak login](#keycloak-login).

## Components

| Service | Port | What it does |
| --- | --- | --- |
| `catalog` | 8001 | Dataset registration API, search, DCAT export (Turtle, JSON-LD) and SPARQL. Docs at http://localhost:8001/docs |
| `vochub` + `vochub-vectors` | 8002 | Ingests PDFs, office files, HTML and web pages; returns cited passages (multilingual embeddings, Qdrant). Docs at http://localhost:8002/docs |
| `connector` | 8800 | MCP server (`/mcp`, streamable HTTP) with five read-only tools; injects source API keys |
Data sources (proxies, registrations, source notes, domain-knowledge seed) live outside the data space in [../sources](../sources/README.md); they talk to it only through its HTTP APIs.

```text
agent ──MCP──▶ connector ──▶ vochub        (terms, criteria, cited passages)
                         ──▶ catalog       (which sources, their API + OpenAPI)
                         ──▶ source APIs   (OpenAPI-validated GETs, API key added from config/credentials.yaml)
publisher ──POST /datasets──▶ catalog
```

## Run

Requirements: Docker with Compose, and [uv](https://docs.astral.sh/uv/) for tests.

```bash
make up        # copies .env.example to .env on first run, builds, waits until healthy
make check     # offline unit tests + compose build
make clean     # stop and delete volumes
```

The first build downloads the embedding model (about 220 MB) into the vochub image. The data space starts empty; to add the demo sources and domain knowledge, see [../sources](../sources/README.md).

## Running on a remote server

The stack runs the same way on a server. Clone the repository there, copy the PictoAccess place files (git-ignored) into `sources/pictoaccess/pictoaccess_dump/places/` (see the [repository README](../README.md#deploy-to-a-server) for the `rsync` command), then run `make up` in `dataspace/` and `make up public` in `sources/` (`make up full` if the connector is not published; see [Public and full content](../sources/README.md#public-and-full-content)). The [repository README](../README.md#deploy-to-a-server) compares the two set-ups: A, the connector on your machine (keys stay local), and B, everything on the server with the connector published for ChatGPT and other web-hosted agents, behind the Keycloak login.

- **By default every port is bound to `127.0.0.1`**, so nothing is reachable from outside until you open it on purpose. The services reach each other over Docker's network, not over these ports.
- **Every service restarts after a reboot** (`restart: unless-stopped`); registrations, vectors and the transit cache are on Docker volumes and survive. Stop the stack for good with `make down`.
- **First start:** building vochub downloads the embedding model (about 220 MB); the transit proxy then downloads about 300 MB of timetables, and its calls return 503 until that is done.
- **Updating:** `git pull`, then `make up` here and `make up public` (or `make up full`) in `../sources`. Loading again is safe: each entry is replaced, and copied source DCAT is fetched again.

### Ports

| Port | Service | Open to the outside? |
| --- | --- | --- |
| **8800** | connector, MCP endpoint `/mcp` | **Yes: this is the only port an agent needs.** Publish it through a reverse proxy with HTTPS; it needs a Keycloak login (see below) |
| 8001 | catalog: DCAT export, search, SPARQL, registration | Optional, to publish the DCAT catalog. Writes need an `admin` token, but expose only `GET` anyway (see below) |
| 8002 | vocabulary hub | No. Writes need an admin token, but reads are open; reach it through an SSH tunnel |
| 8102 to 8107 | source proxies (in `../sources`) | No. The catalog and connector call them over the Docker network, and the PictoAccess proxy serves non-public data |
| 8090 | [viewer](../viewer/README.md) (separate Compose project), served by oauth2-proxy | Optional, through the reverse proxy under `/viewer/`; login required |
| 8080 | Keycloak (`auth`), login pages and token endpoint | **Yes, if the connector or viewer is published:** through the reverse proxy under `/auth/` (agents and browsers log in there) |

### Settings

In `dataspace/.env` (read by Compose; restart with `make up` after a change):

| Variable | Default | What to set on a server |
| --- | --- | --- |
| `CATALOG_BASE_URL` | `http://localhost:8001` | **The public address of the catalog, without a trailing slash**, e.g. `https://dataspace.example.org/catalog`. Every URI in the DCAT export (catalog, sub-catalogs, datasets, services, themes) starts with it, and each resolves under it. If the catalog is not public, leave the default |
| `CONNECTOR_BIND` | `127.0.0.1` | Keep `127.0.0.1` when a reverse proxy on the same host forwards to the connector; `0.0.0.0` publishes port 8800 directly (only behind a firewall that allows your own addresses) |
| `CATALOG_BIND` | `127.0.0.1` | Same, for port 8001 |
| `VOCHUB_BIND` | `127.0.0.1` | Keep |
| `ACCESLIBRE_API_KEY`, `TOEVLA_API_TOKEN` | | Source API keys, as on a laptop |
| `MIRROR_ALLOWED_HOSTS` | empty | Host names exempt from the public-address check of [external catalogs](#external-catalogs-from-pilots), comma-separated: only for a pilot hosted on this server itself. Locally, `make e2e` needs `host.docker.internal,catalog` |
| `CALL_LOG` | `0` | `1` logs every tool call of the connector (see [Logging tool calls](#logging-tool-calls)); it records the users' questions, so switch it on only to analyse. The lines also go to a file the viewer's Logs tab reads (volume `accessibility-dataspace-call-logs`) |

The login settings are in [Keycloak login](#keycloak-login) below. The six secrets there have no default: the five of Keycloak, the seeder and the preset accounts are needed by **every `docker compose` command in this folder (and `make -C ../viewer up`), which fails until they are set in `dataspace/.env`**; the cookie secret is needed by the viewer.

In `sources/.env`: `SOURCES_BIND` (default `127.0.0.1`, keep it).

The registrations keep their Docker-internal addresses (`http://src-…:8000/`); that is correct on a server too, because only the catalog and connector call them. Those addresses do appear in the DCAT export and in the viewer as the `dcat:endpointURL` of the proxied datasets, where they do not open from a browser. That is on purpose: the proxies are not published, and the connector is the only way in, so every call is checked against the source's OpenAPI and gets its API key in one place. Sources with their own public API (Acceslibre, the open data portals, ToeVla) show a public address.

### Sources on the same server

A source API hosted on the same machine as the data space, under a public name (such as the ToeVla API), may be unreachable from inside the containers: the request goes to the server's own public address and the router does not send it back in (no hairpin NAT). Registering then fails with `422 openapi_url could not be fetched or parsed:` and an empty reason (a connection timeout), because the catalog fetches the OpenAPI at registration; the connector would fail the same way on every call.

Fix it on that server only, with a `docker-compose.override.yml` next to `docker-compose.yml` (Compose reads it automatically; do not commit it), which resolves the name to the address the reverse proxy listens on:

```yaml
services:
  catalog:
    extra_hosts: ["toevla-api.example.org:192.168.1.55"]
  connector:
    extra_hosts: ["toevla-api.example.org:192.168.1.55", "host.docker.internal:host-gateway"]
```

Use the address from `sudo ss -ltnp '( sport = :443 )'`: `host-gateway` works when the proxy listens on all interfaces, the LAN address when it is bound to one (as Caddy is next to Tailscale). Then `make up` and `make register` in `../sources`. If the LAN address changes, update the file. `SOURCE_URL_MAP` is no alternative here: only the connector reads it, not the catalog.

### Keycloak login

The connector and the viewer need a login; the catalog needs an `admin` token for writes ([ADR 0012](docs/adr/0012-authentication-keycloak.md)). A Keycloak service (`auth`, port 8080, path `/auth`) runs in this Compose project, with realm `dataspace` from `auth/realm.json`.

- **Accounts:** `admin` (roles `admin` and `user`) and `user` (role `user`), with the passwords from `PRESET_ADMIN_PASSWORD` and `PRESET_USER_PASSWORD`. Both can use the connector and the viewer. More accounts are made in the Keycloak admin console at `AUTH_PUBLIC_URL` + `/admin` (locally `http://localhost:8080/auth/admin`, on a server `https://dataspace.yourdomain.org/auth/admin`; log in to the master realm as `admin` with `KC_ADMIN_PASSWORD`; that user is unrelated to the realm's preset `admin`). The console only works at that one address: it checks its login against the master realm at the public URL, so it cannot be reached through an SSH tunnel or another host name. **Give each new account the `user` role** (Role mapping, Assign role); without it the connector refuses its tokens. New accounts need an e-mail address (Keycloak asks for one at the first login), not a verified one.
- **Import happens once.** `realm.json` is read only when Keycloak starts on an empty database. Changing it, or a preset password, needs `make reset-auth`, which drops Keycloak's volume and imports again. It **deletes accounts made by hand** and the dynamic client registrations (agents log in again).
- **Scopes:** the connector's metadata lists `connector-audience`, `roles` and `profile`, and it accepts a token only when they are in its `scope` claim. A client that names its own scopes at registration (the MCP Inspector does) gets exactly those from Keycloak; without that list in the metadata its tokens lacked the audience (`token rejected: Token is missing the "aud" claim`).
- **Sessions:** a login lasts 30 days without use and 90 days at most (`ssoSessionIdleTimeout`, `ssoSessionMaxLifespan` in `realm.json`), and survives restarts. With Keycloak's default of 30 minutes, ChatGPT lost its login after half an hour without use and had to be added again.
- **Testing with the MCP Inspector without OAuth:** `make mcp-token` prints a Bearer token valid for one hour (the `seeder` client: roles `admin` and `user`). In the Inspector choose Streamable HTTP, the `/mcp` URL, and paste it under Authentication as the Bearer token. Run it on the server, or on your laptop with an SSH tunnel to port 8080. The token is a credential: do not share it.
- **Check:** `make auth-check` fetches a token for the `seeder` client and prints its issuer, audience, client and roles (never the token).
- **No sign-up, e-mail or password reset.**

Set these in `dataspace/.env` (the viewer reads the same file; there is no separate one). Generate each secret with `openssl rand -base64 24`, except the cookie secret.

| Variable | Local default | On a server (`https://dataspace.example.org`) |
| --- | --- | --- |
| `KC_ADMIN_PASSWORD` | **required** | a long random password; Keycloak console login |
| `SEEDER_CLIENT_SECRET` | **required** | random; used by `seed.py` and the end-to-end test |
| `VIEWER_CLIENT_SECRET` | **required** | random; used by oauth2-proxy |
| `OAUTH2_PROXY_COOKIE_SECRET` | **required** | **exactly 32 bytes:** `openssl rand -base64 32 \| head -c 32` |
| `PRESET_ADMIN_PASSWORD`, `PRESET_USER_PASSWORD` | **required** | passwords of the preset accounts |
| `AUTH_PUBLIC_URL` | `http://localhost:8080/auth` | `https://dataspace.example.org/auth`: the issuer in every token and the address in browsers |
| `AUTH_PUBLIC_HOST` | `localhost:8080` | `dataspace.example.org`: host[:port] of `AUTH_PUBLIC_URL`, **bare** (no `https://`, no `/`); oauth2-proxy only lets the logout redirect go there, and with any other value logging out loops ("redirected you too many times") |
| `CONNECTOR_PUBLIC_URL` | `http://localhost:8800` | `https://dataspace.example.org`: the connector advertises `<this>/mcp` to clients |
| `VIEWER_PUBLIC_URL` | `http://localhost:8090` | `https://dataspace.example.org/viewer`: login redirect target |
| `VIEWER_COOKIE_SECURE` | `false` | `true` (the server is HTTPS) |
| `AUTH_TRUSTED_HOST` | `localhost` | `dataspace.example.org`: added to the hosts whose agents may register themselves (next to claude.ai, claude.com, chatgpt.com, openai.com, github.com, localhost, 127.0.0.1). The check covers every address a client registers, its homepage (`client_uri`) too: the MCP Inspector names github.com there |
| `AUTH_JWKS_URL` | `http://auth:8080/auth/realms/dataspace/protocol/openid-connect/certs` | keep, unless the connector or catalog runs elsewhere (set-up A below) |
| `AUTH_BIND` | `127.0.0.1` | keep; the reverse proxy forwards `/auth/` |

Changing `AUTH_PUBLIC_URL`, `VIEWER_PUBLIC_URL` or `AUTH_TRUSTED_HOST` on a Keycloak that already has its database needs `make reset-auth` too (they are filled into the realm at import). Any other change in `.env` needs the containers recreated, not restarted: `make up` here, `make -C ../viewer up` for the viewer (Compose reads `.env` only when it creates a container).

`sources/seed.py` and the end-to-end test log in as the `seeder` client. Through `make` (`make -C ../sources register`, `e2e`, the root `make start`) that is automatic, because the Makefiles read `SEEDER_CLIENT_SECRET` (only that) from `dataspace/.env`. Running `python seed.py` by hand needs `SEEDER_CLIENT_SECRET` exported, and `AUTH_URL` (default `http://localhost:8080/auth`) if Keycloak is elsewhere.

### HTTPS and authentication

**The connector needs a login.** An MCP client without a token gets `401` with a pointer to Keycloak; with one for the `dataspace-connector` audience and the `user` role it gets all five tools. So the server may stay online. Behind the login it still reads every source with your API keys and returns the PictoAccess snapshot and every hub passage to any account, so a published server loads `make -C ../sources public` and gives accounts only to people you trust.

What still holds:

- **The source proxies have no authentication, and the vochub's reads are open.** Keep ports 8002 and 8102 to 8107
  private. Writes to the vochub need an admin token ([ADR 0014](docs/adr/0014-hub-writes-and-call-log.md)).
- **The catalog's read API is open** (search, DCAT export, `/datasets`); its writes (`POST`/`PUT`/`DELETE /datasets`) need an `admin` token. The proxy examples below still pass only `GET` and `HEAD` of the catalog.
- **Keycloak down:** the catalog and the connector still start and open endpoints work; a catalog write answers 503, the connector answers 401.
- A source's own API may still require a key or token; the connector adds it (see [API keys for sources](#api-keys-for-sources)).
- Keycloak uses its built-in single-node database (`KC_DB: dev-file`); move to Postgres before real pilot use.

A reverse proxy on the server adds HTTPS; see [Reverse proxy: Caddy or nginx](#reverse-proxy-caddy-or-nginx).

### Licence-restricted documents in a published hub

Whatever the data space holds is readable by anyone who reaches the connector: every source through `call_source_operation`, every hub passage through `vochub_search`. Some content is meant for local use and closed demos only: documents whose site forbids reproduction (tagged `licence-restricted`, see the [domain-knowledge inventory](../sources/domain-knowledge-inventory.md)) and data sources marked `"visibility": "private"` in their registration. Before publishing the connector, load the public set instead of the full one, in `../sources`:

```bash
make public   # only what may be published; removes private sources and restricted documents if present
make full     # everything, for local use and closed demos
```

Either switches a running data space to that set. Details in [Public and full content](../sources/README.md#public-and-full-content).

### Reverse proxy: Caddy or nginx

The reverse proxy runs on the server itself (not in Docker). It handles HTTPS and forwards requests to the ports that Compose binds to `127.0.0.1`. Use Caddy or nginx; both configurations below forward the same paths:

| Public path | Forwards to | Protection |
| --- | --- | --- |
| `/mcp` and `/.well-known/oauth-protected-resource…` | `127.0.0.1:8800`, the connector | Keycloak login (OAuth); that metadata path tells clients where to log in |
| `/auth/…` | `127.0.0.1:8080/auth/…`, Keycloak | its own login and the admin console; the **prefix is kept** (Keycloak is configured for `/auth`). The admin console is then on the internet: protect it as in step 5 of [Connecting ChatGPT](#connecting-chatgpt-or-another-web-hosted-agent) |
| `/.well-known/oauth-authorization-server…` and `/.well-known/openid-configuration…` | Keycloak's metadata of realm `dataspace` | public; MCP clients and checkers that look for it at the root (or RFC 8414's `/.well-known/oauth-authorization-server/auth/realms/dataspace`) find it there |
| `/catalog/…` (optional) | `127.0.0.1:8001/…`, the catalog | read-only: only `GET` and `HEAD` pass |
| `/viewer/…` (optional) | `127.0.0.1:8090/…`, oauth2-proxy in front of the [viewer](../viewer/README.md), with `X-Forwarded-Uri` set to the original path (otherwise the login returns to `/` instead of `/viewer/`) | Keycloak login; the viewer is read-only by design: it answers only `GET` and `HEAD`, on a fixed list of paths (and the replay of read-only tools) |
| `/profile/…` (optional) | `127.0.0.1:8095/…`, the [profile context tool](../user-profile/context-tool/README.md) | `GET`, `HEAD`, and `POST /generate` only; it stores and logs nothing, so keep the proxy's access log off |
| anything else | nothing | 404 |

Replace `dataspace.example.org` with your host name. To publish the viewer, start it on the server with `make -C ../viewer up` (after `make up` here; set `VIEWER_PUBLIC_URL`, `VIEWER_COOKIE_SECURE=true` and the other [login settings](#keycloak-login) first); it uses relative paths, so it works under `/viewer/` (the proxy strips the prefix) or at the root. The profile context tool is published the same way under `/profile/` (`make -C ../user-profile/context-tool up`); its sidebar then links to `/viewer/` by itself. The root `make start` starts both. If you publish the catalog, set `CATALOG_BASE_URL=https://dataspace.example.org/catalog` in `.env` and run `make up`; the DCAT export is then at `https://dataspace.example.org/catalog/catalog`.

**Caddy** (2.8 or later) fetches and renews the certificate itself. Put this in `/etc/caddy/Caddyfile`, then run `sudo systemctl reload caddy`:

```caddyfile
dataspace.example.org {
    # The connector (OAuth: clients log in through Keycloak). The well-known path is where it tells them so.
    handle /mcp* {
        reverse_proxy 127.0.0.1:8800
    }
    handle /.well-known/oauth-protected-resource* {
        reverse_proxy 127.0.0.1:8800
    }
    # Keycloak's server metadata where MCP clients also look: at the root and RFC 8414's path-inserted form
    handle /.well-known/oauth-authorization-server* {
        rewrite * /auth/realms/dataspace/.well-known/oauth-authorization-server
        reverse_proxy 127.0.0.1:8080
    }
    handle /.well-known/openid-configuration* {
        rewrite * /auth/realms/dataspace/.well-known/openid-configuration
        reverse_proxy 127.0.0.1:8080
    }

    # Keycloak: keep the /auth prefix (handle, not handle_path), Keycloak is configured for it
    handle /auth/* {
        reverse_proxy 127.0.0.1:8080
    }

    # Optional: the DCAT catalog, read-only
    handle_path /catalog/* {
        @write not method GET HEAD
        respond @write 405
        reverse_proxy 127.0.0.1:8001
    }

    # Optional: the viewer under /viewer/ (port 8090 is oauth2-proxy: login first, then the read-only viewer)
    redir /viewer /viewer/ 308
    handle_path /viewer/* {
        # The full path, so oauth2-proxy sends you back to /viewer/… after login, not to /
        reverse_proxy 127.0.0.1:8090 {
            header_up X-Forwarded-Uri {http.request.orig_uri}
        }
    }

    # Optional: the profile context tool under /profile/ (POST only for /generate)
    redir /profile /profile/ 308
    handle_path /profile/* {
        @write {
            not method GET HEAD
            not path /generate
        }
        respond @write 405
        reverse_proxy 127.0.0.1:8095
    }

    handle {
        respond 404
    }
}
```

Caddy passes the connector's streamed responses through without extra settings. It writes no access log unless you add `log`.

**nginx** needs a certificate before it starts with this file. Get one with `sudo certbot certonly --nginx -d dataspace.example.org`; certbot renews it automatically. Put this in `/etc/nginx/sites-available/dataspace`, link it into `sites-enabled/`, then run `sudo nginx -t && sudo systemctl reload nginx`:

```nginx
server {
    listen 80;
    server_name dataspace.example.org;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name dataspace.example.org;
    ssl_certificate     /etc/letsencrypt/live/dataspace.example.org/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/dataspace.example.org/privkey.pem;

    # The connector streams its answers (server-sent events), and some source calls take a while
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header Connection "";
    proxy_buffering off;
    proxy_read_timeout 300s;

    # The connector (OAuth: clients log in through Keycloak). The well-known path is where it tells them so.
    location /mcp {
        access_log off;   # no record of who asked what
        proxy_pass http://127.0.0.1:8800;
    }
    location /.well-known/oauth-protected-resource {
        proxy_pass http://127.0.0.1:8800;
    }
    # Keycloak's server metadata where MCP clients also look: at the root and RFC 8414's path-inserted form
    location /.well-known/oauth-authorization-server {
        rewrite ^ /auth/realms/dataspace/.well-known/oauth-authorization-server break;  # also for the path-inserted form
        proxy_pass http://127.0.0.1:8080;
    }
    location /.well-known/openid-configuration {
        rewrite ^ /auth/realms/dataspace/.well-known/openid-configuration break;  # also for the path-inserted form
        proxy_pass http://127.0.0.1:8080;
    }

    # Keycloak: keep the /auth prefix (no URI after proxy_pass), Keycloak is configured for it
    location /auth/ {
        proxy_set_header Host $host;  # a proxy_set_header here replaces the ones inherited from the server block
        proxy_set_header Connection "";
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Forwarded-Host $host;
        proxy_pass http://127.0.0.1:8080;
    }

    # Optional: the DCAT catalog, read-only (other methods get 403)
    location /catalog/ {
        limit_except GET { deny all; }
        proxy_pass http://127.0.0.1:8001/;
    }

    # Optional: the viewer under /viewer/ (port 8090 is oauth2-proxy: login first, then the read-only viewer)
    location = /viewer { return 301 /viewer/; }
    location /viewer/ {
        access_log off;   # search questions are in the query string
        proxy_pass http://127.0.0.1:8090/;
        proxy_set_header X-Forwarded-Uri $request_uri;  # back to /viewer/… after login, not to /
    }

    # Optional: the profile context tool under /profile/ (profiles are health data: no access log)
    location = /profile { return 301 /profile/; }
    location = /profile/generate {
        access_log off;
        limit_except POST { deny all; }
        client_max_body_size 100k;
        proxy_pass http://127.0.0.1:8095/generate;
    }
    location /profile/ {
        access_log off;
        limit_except GET { deny all; }
        proxy_pass http://127.0.0.1:8095/;
    }

    location / { return 404; }
}
```

`limit_except GET` also allows `HEAD`. Without `proxy_buffering off`, nginx holds back the connector's streamed answers and agents time out.

Open ports 80 and 443 for either proxy: 443 for the agent, and 80 for certificate issuance and renewal. Check the result with the `curl` commands in step 6 of the next section. 

### Connecting an agent to the server

Use the public MCP address, for example in Claude Code:

```bash
claude mcp add --transport http accessibility-dataspace https://dataspace.example.org/mcp
```

The first call opens the browser for the Keycloak login (see [Connecting an agent](#connecting-an-agent)). In VS Code, put the same address as `"url"` in the server entry. For web-hosted agents, see the next section.

### Connecting ChatGPT or another web-hosted agent

A web-hosted agent calls the connector from its own servers, so the whole stack runs on your server and the connector and Keycloak are published, over HTTPS. ChatGPT accepts only OAuth or no login at all; the connector uses OAuth through Keycloak ([Keycloak login](#keycloak-login)).

1. **DNS:** point a name at the server's public IP, e.g. `dataspace.yourdomain.org` (certificates are not issued for a bare IP).
2. **Ports:** open, and forward on the router if the server is behind NAT:

   | External port | Goes to | Why |
   | --- | --- | --- |
   | 443/tcp | Caddy → `127.0.0.1:8800` (connector) and `127.0.0.1:8080` (Keycloak) | the agent connects and logs in over HTTPS only |
   | 80/tcp | Caddy | Let's Encrypt certificate issuance and renewal |
   | 22/tcp | SSH | administration |

   Nothing else: catalog, vochub and the proxies stay on `127.0.0.1` (keep the `*_BIND` defaults and leave `SOURCE_URL_MAP` empty).
3. **Stack:** on the server, `make up` here and `make up public` in `../sources` (the connector is published, so no private sources or restricted documents); put the source API keys (`ACCESLIBRE_API_KEY`, `TOEVLA_API_TOKEN`) and the [login settings](#keycloak-login) (secrets, `AUTH_PUBLIC_URL=https://dataspace.yourdomain.org/auth`, `AUTH_PUBLIC_HOST`, `CONNECTOR_PUBLIC_URL`, `AUTH_TRUSTED_HOST`) in this server's `.env`. Load the sources with `make -C ../sources register` or `public`; they log in as the `seeder` client.
4. **Reverse proxy:** use the Caddy or nginx configuration from [Reverse proxy: Caddy or nginx](#reverse-proxy-caddy-or-nginx), all of it: a missing block shows up only as a client that cannot log in. Every path other than `/mcp`, the `/.well-known/` metadata, `/auth/` (Keycloak, its admin console included), the optional `/catalog` and the optional viewer returns 404.
5. **Check** from any machine: the first call returns 401 (a token is required), the second 404, the next four 200 (the last is the Keycloak admin console).

   Then protect the admin console, which is now on the internet, in that console (master realm, logged in as `admin`): **Realm settings → Security defenses → Brute force detection: Lockout**, and **Users → admin → Required user actions: Configure OTP** (at the next login, scan the code with an authenticator app). Keep the Keycloak image up to date.

   ```bash
   curl -s -o /dev/null -w "%{http_code}\n" -X POST https://dataspace.yourdomain.org/mcp \
     -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
     -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"check","version":"0"}}}'
   curl -s -o /dev/null -w "%{http_code}\n" https://dataspace.yourdomain.org/other
   curl -s -o /dev/null -w "%{http_code}\n" https://dataspace.yourdomain.org/auth/realms/dataspace/.well-known/openid-configuration
   curl -s -o /dev/null -w "%{http_code}\n" https://dataspace.yourdomain.org/.well-known/oauth-protected-resource/mcp
   curl -s -o /dev/null -w "%{http_code}\n" https://dataspace.yourdomain.org/.well-known/oauth-authorization-server
   curl -s -o /dev/null -w "%{http_code}\n" https://dataspace.yourdomain.org/auth/admin/master/console/
   ```
6. **ChatGPT or Claude.ai:** add a custom connector (custom MCP connectors may require developer mode) with the URL `https://dataspace.yourdomain.org/mcp` and OAuth as the authentication (no client ID or secret: the client registers itself, which Keycloak's Trusted Hosts policy allows for claude.ai, claude.com, chatgpt.com, openai.com, github.com (the MCP Inspector's homepage) and localhost). It opens the Keycloak login; sign in as a preset or made-up account with the `user` role. The five tools of the connector should appear.

   **If the agent says it could not confirm the connection** after a successful login (ChatGPT: "We konden de verbinding niet bevestigen" / "We couldn't confirm the connection"), the failure is after the login. Look in both logs; neither prints tokens or secrets:

   ```bash
   docker compose logs auth --since 15m 2>&1 | grep WARN | tail     # Keycloak refused to hand out a token, with the reason
   docker compose logs connector --since 15m 2>&1 | grep 'token rejected' | tail   # the connector refused the token, with the reason
   ```

   ChatGPT asks for an offline token (scope `offline_access`, so it stays connected). The account needs the realm's default roles for that; the preset accounts and accounts made in the console have them. `Offline tokens not allowed for the user or client` in Keycloak's log means the account lacks them (Role mapping, assign `default-roles-dataspace`), or the realm predates the fix (`make reset-auth`).

To also publish the DCAT catalog read-only, keep the `/catalog` block in that configuration and set `CATALOG_BASE_URL=https://dataspace.yourdomain.org/catalog`.

### Registering sources and ingesting documents from your laptop

Either run `make register` and `make knowledge` in `sources/` on the server, or tunnel the two private ports and run them locally (they use `localhost` by default):

```bash
ssh -N -L 8001:127.0.0.1:8001 -L 8002:127.0.0.1:8002 user@server   # leave running
make -C ../sources register knowledge
```

`CATALOG_URL` and `VOCHUB_URL` point `seed.py` and the end-to-end test elsewhere if needed; the end-to-end test also takes `MCP`, e.g. `MCP=https://dataspace.example.org/mcp` 

## Running components separately

Each component can run on its own machine; they only talk HTTP to each other.

```bash
make up-catalog     # catalog (the broker) only
make up-vochub      # vocabulary hub + its vector store only
make up-connector   # connector only, pointed at a catalog, vochub and sources elsewhere
make up             # everything on one machine (default)
```

### Example: catalog and vocabulary hub on a server, connector on your laptop

The connector holds the source API keys and is what your agent talks to, so running it locally keeps the keys on your machine. It needs three things on the server: the catalog, the vocabulary hub, and the source proxies (their registered addresses, such as `http://src-pictoaccess:8000/`, only resolve on the server).

1. On the server: `make up-catalog up-vochub` here, then `make up full` in `../sources` (nothing is published in this set-up). Keep every port bound to `127.0.0.1`.
2. On the laptop, open an SSH tunnel to the five ports and leave it running:
   ```bash
   ssh -N -L 8001:127.0.0.1:8001 -L 8002:127.0.0.1:8002 \
       -L 8102:127.0.0.1:8102 -L 8103:127.0.0.1:8103 -L 8104:127.0.0.1:8104 -L 8105:127.0.0.1:8105 -L 8106:127.0.0.1:8106 -L 8107:127.0.0.1:8107 user@server
   ```
3. On the laptop, add to `dataspace/.env` (the connector runs in Docker, so it reaches the tunnel on the host as `host.docker.internal`):
   ```bash
   CATALOG_URL=http://host.docker.internal:8001
   VOCHUB_URL=http://host.docker.internal:8002
   SOURCE_URL_MAP=http://src-iedereenoveral:8000/=http://host.docker.internal:8102/,http://src-pictoaccess:8000/=http://host.docker.internal:8103/,http://src-be-transit:8000/=http://host.docker.internal:8104/,http://src-osm:8000/=http://host.docker.internal:8105/,http://src-toerismevlaanderen:8000/=http://host.docker.internal:8106/,http://src-documents:8000/=http://host.docker.internal:8107/
   ACCESLIBRE_API_KEY=...
   TOEVLA_API_TOKEN=...
   ```
4. On the laptop: `make up-connector`, and connect the agent to `http://localhost:8800/mcp` as usual.

| Connector setting | Default (all in one Compose project) | Meaning |
| --- | --- | --- |
| `CATALOG_URL` | `http://catalog:8000` | where the connector finds the catalog |
| `VOCHUB_URL` | `http://vochub:8000` | where it finds the vocabulary hub |
| `SOURCE_URL_MAP` | empty | comma-separated `from=to` URL prefixes: registered source addresses that are not reachable from this connector, and where to reach them instead. Sources with public URLs (Acceslibre, the open data portals) need no entry |

Set-up A with a login: the local connector verifies tokens against the server's Keycloak, so in the laptop's `dataspace/.env` set `AUTH_PUBLIC_URL=https://dataspace.example.org/auth` and `AUTH_JWKS_URL=https://dataspace.example.org/auth/realms/dataspace/protocol/openid-connect/certs` (the default `http://auth:8080/...` only exists in the server's Compose project), and `CONNECTOR_PUBLIC_URL=http://localhost:8800`. The laptop's `make up-connector` does not start Keycloak, but Compose still insists on the five required secrets (all but the cookie secret) in that `.env` (any value will do there), and the agent's browser login goes to the server's Keycloak; the server's `AUTH_TRUSTED_HOST` and the realm's `localhost` entry already allow the registration. Seeding through the tunnel needs the server's `SEEDER_CLIENT_SECRET` and `AUTH_URL=https://dataspace.example.org/auth`.

Instead of SSH tunnels you can publish the catalog, vochub and proxies over HTTPS behind a reverse proxy with authentication (see [Running on a remote server](#running-on-a-remote-server)) and map to those addresses. Do not publish the vocabulary hub or the PictoAccess proxy without authentication. Without a variable set, `make up-connector` falls back to the defaults, which only work next to a local catalog and vochub.

## Publishing a dataset

A publisher registers a dataset with its metadata, the base URL of its API and the URL of its OpenAPI 3.x document. The catalog fetches the OpenAPI document and rejects the registration if it is missing or not OpenAPI 3. It keeps a copy, served at `/services/{id}/openapi.json`, so the DCAT export links a description that resolves from outside even when `openapi_url` is a Docker-internal address.

```bash
curl -X PUT http://localhost:8001/datasets/my-source -H 'content-type: application/json' -d '{
  "id": "my-source",
  "title": "Accessible venues in Leuven",
  "description": "Wheelchair and hearing accessibility of cafes and restaurants in Leuven.",
  "publisher": {"name": "City of Leuven", "url": "https://leuven.be"},
  "licence": "https://creativecommons.org/licenses/by/4.0/",
  "endpoint_url": "https://api.example.org/v1/",
  "openapi_url": "https://api.example.org/v1/openapi.json",
  "keywords": ["wheelchair", "cafe", "rolstoel"],
  "themes": ["accessibility"],
  "languages": ["nl", "en"],
  "spatial": ["Leuven", "Flanders", "Belgium"],
  "update_frequency": "WEEKLY",
  "conforms_to": [{"url": "https://gtfs.org/documentation/schedule/reference/", "title": "GTFS Schedule reference"}],
  "access_note": "Request an API key at https://api.example.org/keys"
}'
```

| Field | Required | Notes |
| --- | --- | --- |
| `id` | yes | lowercase slug; also the key used in `config/credentials.yaml` |
| `title`, `description` | yes | written for an agent deciding whether the source is relevant |
| `publisher.name` | yes | `publisher.url` optional |
| `licence` | yes* | licence URL; *may be left out only while terms are unknown, with `licence_note` saying so |
| `endpoint_url` | yes | base URL; OpenAPI paths are appended to it |
| `openapi_url` | yes | OpenAPI 3.x, JSON or YAML |
| `keywords`, `themes`, `spatial` | no | improve search (see below); themes are slugs. Write keywords in Dutch, French and English. `spatial` lists the country, the regions and the main towns covered, with their names in the local languages (Gent, Ghent, Gand) |
| `languages` | no | `nl`, `fr`, `en`, `de` |
| `update_frequency` | no | `CONT`, `DAILY`, `WEEKLY`, `MONTHLY`, `QUARTERLY`, `ANNUAL`, `IRREG`, `UNKNOWN` |
| `licence_note` | no | reuse conditions in words |
| `landing_page`, `contact_email`, `access_note` | no | `access_note` tells consumers how to get a key |
| `catalog` | no | sub-catalog, see below |
| `assessment` | no, but agents rank sources by it | how the facts were collected: `methods` from `certified` (a label or on-site check by an independent body), `official` (the owner or operator: transport operator, municipality, government), `self_declared` (the venue itself), `crowd_sourced` (anyone can edit); and a `note` naming the field that tells the method per record. Shown in search results; exported as `dct:provenance` ([ADR 0006](docs/adr/0006-assessment-methods.md)) |
| `records` | no, but agents cite each record with it | where the records sit in an answer and which fields give each record's own page, date and basis (`at`, `name`, `url`, `website`, `date`, `basis` rules, `default`); the connector turns it into `provenance.records` with a link and a basis per record ([ADR 0008](docs/adr/0008-evidence-per-record.md)) |
| `operations` | no | the operation ids agents need, when the OpenAPI describes a whole portal (Opendatasoft: `getRecords`, `getRecord`); `get_openapi` shows only these, and the catalog rejects ids that are not in the OpenAPI ([ADR 0009](docs/adr/0009-lean-answers.md)) |
| `conforms_to` | no | published schemas, data models or vocabularies the data follows (`url`, `title`); exported as `dct:conformsTo` ([ADR 0004](docs/adr/0004-schemas-in-dcat.md)) |
| `distributions` | no | further distributions besides the API (`url`, `media_type`, `title`), e.g. the web page or PDF a document dataset reads; exported as `dcat:Distribution` with `dcat:mediaType` ([ADR 0005](docs/adr/0005-documents-as-datasets.md)) |
| `source_dcat_url` | no | the publisher's own DCAT for this dataset; copied into the catalog and linked with `dct:source` ([ADR 0003](docs/adr/0003-mobility-catalogs-source-dcat-optional-keys.md)) |

When a provider's own API is hard for an agent to use (huge responses, numeric ids, no descriptions), put a thin adapter in front of it and register the adapter instead; [../sources/iedereenoveral](../sources/iedereenoveral/README.md) is an example.

Datasets belong to a sub-catalog through the optional `catalog` field: `belgium`, `france`, `belgium-mobility` or `france-mobility`. In the DCAT export both are `dcat:Catalog`s linked from the root catalog with `dcat:catalog`; `GET /catalogs` lists them with their dataset ids, and `GET /datasets?catalog=france` filters search ([ADR](docs/adr/0001-country-sub-catalogs.md)).

**How search works.** `GET /datasets?q=` (and the connector's `catalog_search`) scans every registration in memory: a dataset scores one point for each query word (longer than two letters) found inside its title, description, keywords, themes, spatial names or publisher. No meaning, no stemming, no accent folding, so "wheelchair" does not find "rolstoel" and "Liege" does not find "Liège". The filters `theme`, `spatial` (text inside a `spatial` name), `language` and `catalog` narrow the list first. The permanent context therefore tells agents to search in Dutch, French and English, and to filter at most on the country: deciding which dataset covers a town is left to the agent, which knows that Flanders covers Gent ([Vocabulary hub](#vocabulary-hub)). `shortcut: word matching over a few dozen datasets; add a search index or embeddings when the catalog grows to hundreds.`

Other calls: `POST /datasets` (create only), `DELETE /datasets/{id}`, `GET /datasets?q=&theme=&spatial=&language=`, `GET /catalog?format=turtle|jsonld`, `GET /catalogs/{id}`, `/services/{id}` and `/themes/{slug}` (DCAT description of each URI in the export), `GET /services/{id}/openapi.json` (the OpenAPI copy), `GET|POST /sparql`. Registrations are stored on the `catalog-data` volume.

## External catalogs from pilots

A pilot publishes a DCAT(-AP) catalog at a URL of its own (Turtle, RDF/XML or JSON-LD). An admin adds that URL, in the viewer's **Catalogs** tab or with `POST /external-catalogs`; the catalog then copies the metadata of every dataset that a `dcat:DataService` serves into one sub-catalog, named after the external catalog's id, every `sync_minutes` (default 1440, at least 15) and on **Sync now**. Only metadata is copied; the connector calls the pilot's API live, as for any source ([ADR 0013](docs/adr/0013-external-catalogs.md)).

```bash
curl -X POST http://localhost:8001/external-catalogs -H "Authorization: Bearer $ADMIN_TOKEN" \
  -H 'content-type: application/json' \
  -d '{"id": "testville", "title": "Pilot Testville", "url": "https://data.testville.example/catalog.ttl"}'
```

- **Mapping.** Standard DCAT terms map to the registration fields of [Publishing a dataset](#publishing-a-dataset): `dct:title` and `dct:description` (English preferred), `dct:publisher`, `dct:license` (or the `dct:rights` label as `licence_note`), the service's `dcat:endpointURL` and `dcat:endpointDescription` (the OpenAPI 3.x document), `dcat:keyword`, `dcat:theme`, `dct:language`, `dct:spatial`, `dct:accrualPeriodicity`, `dcat:landingPage`, `dcat:contactPoint`, `dct:conformsTo` and the service's `dct:accessRights`. Dataset ids become `<catalog-id>--<dct:identifier>`.
- **Skipped datasets** are listed with a reason (no data service, no OpenAPI 3, authentication other than an API key or bearer token, an address that is not public, an id already taken); the rest still syncs.
- **A failed sync keeps the last good mirror**: an unreachable or unreadable document, every dataset skipped, or **a catalog with no served dataset at all**. An empty catalog counts as a failure on purpose, so a broken export never wipes a pilot's datasets; to empty it, remove the catalog.
- **Addresses.** The catalog URL, the API and its OpenAPI document must resolve to public addresses, not Docker names, localhost or the LAN; `MIRROR_ALLOWED_HOSTS` exempts named hosts. JSON-LD must carry its `@context` inline, not as a URL.
- **Limits.** 30 seconds and 5 MB per document, at most 200 served datasets per catalog (the rest are listed as skipped).
- **No API keys.** The connector never sends a configured key to a mirrored dataset; keys per account come later.
- **Provisional properties (unstable).** `records`, `operations` and `assessment` have no DCAT term yet; they travel as `rdf:JSON` literals under `urn:accessibility-dataspace:provisional:records`, `…:operations` and `…:assessment`. This catalog's own export carries them too, so one data space can mirror another. They will be replaced by the accessibility-dcat-ap profile.

Adding, editing, syncing and removing need the `admin` role; `GET /external-catalogs` is open and shows each catalog's last outcome.

## API keys for sources

The connector, not the agent, holds the keys. Add an entry per dataset id to `config/credentials.yaml` that refers to an environment variable, and put the value in `.env`:

```yaml
# config/credentials.yaml
acceslibre:
  api_key: ${ACCESLIBRE_API_KEY}
```

```bash
# .env
ACCESLIBRE_API_KEY=...
```

Restart the connector after changing `.env` (`docker compose up -d connector`); edits to `credentials.yaml` apply on the next call. Where the key goes is read from the source's OpenAPI `securitySchemes` (`apiKey` in header or query, or HTTP bearer). If the OpenAPI declares none, set `in`, `name` and optionally `prefix` in the entry. Keys never appear in tool results; `catalog_search` and `get_openapi` only report `credentials_configured`.

## Vocabulary hub

The hub holds domain knowledge: what labels, pictograms, criteria and data standards mean, as cited passages. It does not hold the catalog's dataset metadata; agents find datasets with `catalog_search`. Loading dataset descriptions into the hub as well was considered and left out for now: it would duplicate the catalog and need re-ingesting after every registration. The demo documents, including the project's literature study, are listed in [`../sources/domain-knowledge.yaml`](../sources/domain-knowledge.yaml) and loaded with `make knowledge` in `../sources`; decisions in [ADR 0007](docs/adr/0007-vocabulary-hub-context-summaries-hybrid-search.md).

Adding, removing and the permanent context need a token with the `admin` role, as for the catalog (admins use the
viewer's Vocabulary hub page; `seed.py` uses the seeder's token). The hub records who added each document
(`added_by`), and `make reset-knowledge` removes only the documents the seeder added. "Add by URL" fetches only
public addresses, checked at every redirect ([ADR 0014](docs/adr/0014-hub-writes-and-call-log.md)).

```bash
TOKEN=...  # an admin's access token
curl -H "Authorization: Bearer $TOKEN" -F file=@guide.pdf -F language=nl -F tags=criteria -F summary="Inter's guide to ..." http://localhost:8002/documents
curl -X POST http://localhost:8002/documents/url -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' \
     -d '{"url": "https://access-i.be/en/?p=1453", "language": "en", "tags": ["access-i"], "summary": "Access-i audits places ..."}'
curl 'http://localhost:8002/search?q=rolstoeltoegankelijk+toilet&k=5'
```

Supported: PDF (with page numbers; the PDF's table of contents gives each page its heading), HTML and web pages (main content only), DOCX, PPTX, XLSX, CSV, Markdown, text and other formats [markitdown](https://github.com/microsoft/markitdown) reads. Documents are split on headings into chunks of up to 60 words, because the default model reads only 128 tokens; each chunk is embedded with its document title and heading in front, so a passage like "vert/A (accessible en autonomie)" is still found for "Picto Access". Chunks with fewer than 5 real words (a page number, an empty table row) are dropped. Identical content is ingested once.

**Summary per document.** Each upload can carry a `summary`: a few sentences on what the document is, which label or standard, for whom and where. It is stored with the document and indexed as a passage of its own, so broad questions ("which labels exist?") find the document itself. Without one, the hub uses the document's own description (the HTML meta description or the PDF subject), when it has one. Writing summaries automatically would need a language model, which the hub deliberately does not have.

**Search.** Every chunk has two vectors: one for meaning (the embedding model) and one for keywords (BM25, without stemming, so names and codes such as "A+" or "PMR" match as written). `GET /search` asks both, merges the two rankings over all candidates (reciprocal rank fusion), and then keeps at most 2 passages per document, so one long document cannot fill the answer (when fewer documents match, for example with a `tag` that selects one, the next best passages fill the remaining places). The `score` only orders the hits; it is not a similarity or a confidence.

**After changing the chunking or the search:** the vectors live in the Qdrant collection `passages`. Delete it (or run `make clean`) and run `make knowledge` again. An older collection `chunks` (meaning-only vectors) is no longer read and can be deleted. The embedding model is set with the `EMBED_MODEL` build argument (default `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`; `intfloat/multilingual-e5-large` is more accurate, reads 512 tokens and is about ten times larger). Changing it requires `make clean`, because vector sizes differ.

**Permanent context** ([ADR 0007](docs/adr/0007-vocabulary-hub-context-summaries-hybrid-search.md)). One Markdown text that the connector returns as `context` with every `vochub_search`, before the passages: rules that hold for every question, such as how to compare sources. Set it with `curl -X PUT http://localhost:8002/context -H 'content-type: application/json' -d '{"text": "…"}'` (at most 20,000 characters) and read it with `GET /context`. It is stored in the `vochub-data` volume. The viewer shows it on the vocabulary hub page. The demo text is [`sources/permanent-context.md`](../sources/permanent-context.md), set by `make knowledge`. Keep it short: agents get it with every search (moving it to the server instructions is considered in [ADR 0009](docs/adr/0009-lean-answers.md)).

## Connecting an agent

Connect the external agent to the **`accessibility-dataspace` MCP connector**, at `http://localhost:8800/mcp` (Streamable HTTP). This single server exposes the vocabulary hub, catalog and registered source APIs. Source APIs and the catalog are REST APIs, not MCP servers; do not connect the agent to them directly.

The connector needs a login ([Keycloak login](#keycloak-login)). For Claude Code:

```bash
claude mcp add --transport http accessibility-dataspace http://localhost:8800/mcp
```

then start `claude`, run `/mcp`, choose the server and authenticate: the browser opens the Keycloak login (locally `user` with `PRESET_USER_PASSWORD`). Claude Code registers itself with Keycloak (dynamic client registration, allowed for `localhost`). On a server, Claude.ai and ChatGPT use `https://<host>/mcp` and the same login; see [Connecting ChatGPT or another web-hosted agent](#connecting-chatgpt-or-another-web-hosted-agent). Tokens last 5 minutes and clients refresh them.

For VS Code, add this server in the workspace MCP configuration:

```json
{
  "servers": {
    "accessibility-dataspace": {
      "type": "http",
      "url": "http://localhost:8800/mcp"
    }
  }
}
```

For other clients supporting Streamable HTTP, configure the same URL. `localhost` only works when the agent's MCP client runs on the Docker host. A client on the same Compose network can use `http://connector:8800/mcp`; a client in another Docker Desktop container can use `http://host.docker.internal:8800/mcp`. For a stack on another machine, see [Running on a remote server](#running-on-a-remote-server).

The connector provides these tools:

| Tool | Use it to |
| --- | --- |
| `vochub_search` | learn terms and criteria first; returns `{context, results}`: the permanent context (rules for every question) and the passages |
| `catalog_search` | find sources by text, theme, area, language; hits carry the first 300 characters of each description |
| `catalog_get_dataset` | check licence, coverage, update frequency |
| `get_openapi` | read a source's full description and its operations and parameters (only those in the registration's `operations`, if set) |
| `call_source_operation` | run a read-only operation; parameters are checked against the OpenAPI and the API key is added. Provenance lists per record the page that backs it, the place's website, basis (certified, official, self-declared, crowd-sourced), by whom and date ([ADR 0008](docs/adr/0008-evidence-per-record.md)). Empty fields are left out; an answer over 20,000 characters keeps its first records and says how many it dropped (`records_cut`) ([ADR 0009](docs/adr/0009-lean-answers.md)) |

## Logging tool calls

To see what an agent asks and where the time goes, set `CALL_LOG=1` in `.env` and restart the connector (`docker compose up -d connector`; for one session also `CALL_LOG=1 docker compose up -d connector`). It then writes one JSON line per tool call to its log, and the same line to `/logs/calls.jsonl` on the volume `accessibility-dataspace-call-logs`, which the viewer's Logs tab reads (kept to the last 1,000 calls once over 4 MiB; removed when the connector starts with `CALL_LOG=0`): start time, tool, arguments, duration in ms, size of the answer in characters, and for source calls the HTTP status, an error, and whether the answer was cut off (`truncated`, `records_cut`). The returned data itself is never logged, nor the API keys (they are added after the arguments are logged).

```bash
make calls             # every logged call, grouped per question
make calls SINCE=30m   # only the last 30 minutes
```

`make calls` groups calls that follow each other within two minutes into one block (usually one question) and shows per call the **gap**: the time since the previous call ended, which is the agent thinking or searching the web. Per block it gives the time inside the tools against the time between calls, and how often each source operation was called. Note that the log holds the users' questions; the reverse proxy examples deliberately log nothing, so switch `CALL_LOG` off again after analysing. The log lives with the container: recreating the connector (`docker compose up -d connector` after a change, or `make down`) deletes it, so run `make calls` first.

New call entries also include a unique `call_id` and an allowlisted `requester`
object: request ID, reported MCP session/client ID, client name/version/title when
available, protocol, user-agent, peer address and forwarded-for. Credentials,
cookies, arbitrary headers and response bodies are not captured. The connector
remains stateless; some clients supply no stable identity, and proxy addresses
may be shared. These fields identify reported clients, not authenticated people.

The viewer can repeat a read-only tool through `POST /demo/replay` (`{tool,args}`).
This uses the same SDK argument validation and source checks as MCP, returns a
fresh result, and logs the replay as a viewer call. See
[ADR 0010](docs/adr/0010-demo-request-identity-and-replay.md) and the
[viewer log instructions](../viewer/README.md#demonstrating-connector-logs).

## Layout

```text
catalog/          registration API, DCAT builder (rdflib), search
vochub/           extraction (PyMuPDF, trafilatura, markitdown), chunking, embeddings (fastembed), Qdrant
connector/        MCP server; openapi_calls.py holds validation and key injection; evidence.py builds the per-record
                  evidence from a registration's `records`; calls.py summarises the call log
config/           credentials.yaml: the connector's per-dataset API keys (references to env vars only)
auth/             realm.json: the Keycloak realm (clients, roles, audiences, preset accounts, registration policy)
docs/adr/         decisions (0001 sub-catalogs ... 0013 external catalogs, 0014 hub writes and call log)
```

## Limits of this version

The connector, the viewer and the catalog's writes need a Keycloak login ([ADR 0012](docs/adr/0012-authentication-keycloak.md)); the vochub, the source proxies and the catalog's reads do not. No usage policies; the connector trusts the catalog. No call budget per question yet. Catalog search matches words, not meaning; the vocabulary hub uses a small model without a reranker. Open work is listed in [../AGENTS.md](../AGENTS.md#open-work); the project plan keeps the full roadmap.

## Licence

MIT
