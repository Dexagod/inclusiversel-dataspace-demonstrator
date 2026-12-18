"""Local, read-only viewer. Standard library only; no keys or source records."""

import argparse
import base64
import json
import os
import re
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from call_logs import read_snapshot

STATIC = Path(__file__).parent / "static"
MAX_RESPONSE = 16 * 1024 * 1024
USER_AGENT = "accessibility-dataspace-demo/0.1 (open research demonstrator)"
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/logs.mjs": ("logs.mjs", "text/javascript; charset=utf-8"),
    "/model.mjs": ("model.mjs", "text/javascript; charset=utf-8"),
    "/markdown.mjs": ("markdown.mjs", "text/javascript; charset=utf-8"),
    "/vendor/markdown-it.mjs": ("vendor/markdown-it.mjs", "text/javascript; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
}
ROUTES = {
    ("catalog", "/health"): set(),
    ("catalog", "/catalogs"): set(),
    ("catalog", "/datasets"): {"q", "spatial", "language", "catalog"},
    ("catalog", "/catalog"): {"format"},
    ("catalog", "/external-catalogs"): set(),
    ("vochub", "/health"): set(),
    ("vochub", "/documents"): set(),
    ("connector", "/rules"): set(),  # what agents are told: instructions, skill, tool descriptions
    ("vochub", "/search"): {"q", "k", "language", "tag"},
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def base_url(value):
    parsed = urlsplit(value)
    if (parsed.scheme not in {"http", "https"} or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        raise ValueError("Upstream URLs must be HTTP(S) base URLs without credentials, query or fragment")
    return value.rstrip("/")


def proxy_route(target):
    """Return only an explicitly allowed upstream path; never accept a caller URL."""
    parsed = urlsplit(target)
    if parsed.scheme or parsed.netloc or parsed.fragment or len(parsed.query) > 8000:
        raise ValueError("Invalid request URL")
    match = re.fullmatch(r"/api/(catalog|vochub|connector)(/.*)", parsed.path)
    if not match:
        raise LookupError("Unknown viewer endpoint")
    service, path = match.groups()
    allowed = ROUTES.get((service, path))
    if service == "catalog" and re.fullmatch(r"/datasets/[a-z0-9][a-z0-9-]{1,62}", path):
        allowed = set()
    if allowed is None:
        raise LookupError("This endpoint is not available in the read-only viewer")
    query = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=12)
    if set(query) - allowed or any(len(values) != 1 for values in query.values()):
        raise ValueError("Unsupported or repeated query parameter")
    query = {key: values[0] for key, values in query.items()}
    if path == "/catalog" and query.get("format", "turtle") not in {"turtle", "jsonld"}:
        raise ValueError("Choose turtle or jsonld")
    if path == "/search":
        if not 2 <= len(query.get("q", "").strip()) <= 2000:
            raise ValueError("Enter a question between 2 and 2000 characters")
        if not query.get("k", "5").isdigit() or not 1 <= int(query.get("k", "5")) <= 50:
            raise ValueError("Result count must be between 1 and 50")
    suffix = "?" + urlencode(query) if query else ""
    return service, path + suffix


CATALOG_ID = r"[a-z0-9][a-z0-9-]{1,30}"
DOC_ID = r"[0-9a-f]{16}"
# The few writes the viewer passes on: the admins' Catalogs tab and document management.
WRITES = [("POST", "catalog", r"/external-catalogs"), ("PATCH", "catalog", rf"/external-catalogs/{CATALOG_ID}"),
          ("DELETE", "catalog", rf"/external-catalogs/{CATALOG_ID}"),
          ("POST", "catalog", rf"/external-catalogs/{CATALOG_ID}/sync"),
          ("POST", "vochub", r"/documents"), ("POST", "vochub", r"/documents/url"),
          ("DELETE", "vochub", rf"/documents/{DOC_ID}")]
UPLOAD = ("POST", "vochub", "/documents")  # the one write that carries a file (multipart), not JSON
MAX_UPLOAD = 51 * 1024 * 1024  # the hub's 50 MB file limit plus room for the form fields
SERVICE_NAMES = {"catalog": "catalog", "vochub": "vocabulary hub"}


def write_route(method, target):
    """(service, path) for one of the writes the viewer passes on; else LookupError.
    The service authorizes every write itself, with the user's token."""
    match = re.fullmatch(r"/api/(catalog|vochub)(/[a-z0-9/-]+)", target)
    if match and any((method, match.group(1)) == (m, s) and re.fullmatch(p, match.group(2)) for m, s, p in WRITES):
        return match.group(1), match.group(2)
    raise LookupError("This write is not available in the viewer")


def keycloak_logout_url(auth_public_url, viewer_public_url):
    """Link that clears oauth2-proxy's cookie, then ends the Keycloak session and returns to the viewer."""
    end_session = (auth_public_url.rstrip('/') + '/realms/dataspace/protocol/openid-connect/logout?'
                   + urlencode({'client_id': 'viewer', 'post_logout_redirect_uri': viewer_public_url.rstrip('/') + '/'}))
    return 'oauth2/sign_out?rd=' + quote(end_session, safe='')


def token_roles(token):
    """Realm roles from an access token's payload, unverified: display only, the connector checks the token itself."""
    try:
        payload = token.split('.')[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + '=' * (-len(payload) % 4)))
        return [r for r in claims['realm_access']['roles'] if isinstance(r, str)]
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return []


def make_handler(catalog_url, vochub_url, timeout=45, log_file=None, connector_url='http://localhost:8800',
                 logout_url='oauth2/sign_out'):
    upstreams = {"catalog": base_url(catalog_url), "vochub": base_url(vochub_url), "connector": base_url(connector_url)}
    opener = build_opener(ProxyHandler({}), NoRedirect())
    replay_url = base_url(connector_url) + '/demo/replay'

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # Queries can contain user questions: do not log their contents.
            if args and isinstance(args[0], str):
                print(f"viewer: {self.command} {urlsplit(self.path).path} {args[1] if len(args) > 1 else ''}", flush=True)

        def respond(self, status, data, content_type="application/json; charset=utf-8"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
            if status == 405:
                self.send_header("Allow", "GET, HEAD")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def error(self, status, message):
            self.respond(status, json.dumps({"error": message}).encode())

        def do_GET(self):
            parsed = urlsplit(self.path)
            if self.path == '/api/logs':
                try:
                    self.respond(200, json.dumps(read_snapshot(log_file)).encode())
                except (OSError, ValueError, UnicodeError):
                    self.error(502, 'Cannot read the call log. Check the call-logs volume and its file permissions.')
                return
            if not parsed.scheme and not parsed.netloc and parsed.path in ASSETS:
                name, kind = ASSETS[parsed.path]
                self.respond(200, (STATIC / name).read_bytes(), kind)
                return
            if self.path == '/api/me':
                groups = self.headers.get('X-Forwarded-Groups', '')
                self.respond(200, json.dumps({'user': self.headers.get('X-Forwarded-Preferred-Username'),
                                              'groups': [g for g in groups.split(',') if g],
                                              'roles': token_roles(self.headers.get('X-Forwarded-Access-Token', '')),
                                              'logout_url': logout_url}).encode())
                return
            if self.path == "/health":
                self.respond(200, b'{"status":"ok"}')
                return
            try:
                service, path = proxy_route(self.path)
            except LookupError as exc:
                self.error(404, str(exc))
                return
            except ValueError as exc:
                self.error(400, str(exc))
                return
            try:
                req = Request(upstreams[service] + path, headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/turtle, application/ld+json"})
                with opener.open(req, timeout=timeout) as response:
                    data = response.read(MAX_RESPONSE + 1)
                    if len(data) > MAX_RESPONSE:
                        self.error(502, "Service response is too large to display")
                        return
                    kind = response.headers.get_content_type()
                    if kind not in {"application/json", "application/ld+json", "text/turtle"}:
                        self.error(502, "Service returned an unexpected response format")
                        return
                    self.respond(200, data, kind + "; charset=utf-8")
            except HTTPError as exc:
                status = exc.code if 400 <= exc.code < 500 else 502
                exc.close()
                self.error(status, f"The {service} service returned HTTP {exc.code}. Refresh or check the service.")
            except (TimeoutError, socket.timeout):
                self.error(504, f"The {service} service took too long to respond. Please try again.")
            except (URLError, OSError):
                self.error(502, f"Cannot reach the {service} service. Start the data space and check the viewer's upstream URL.")

        do_HEAD = do_GET

        def readonly(self):
            self.error(405, "The viewer is read-only; only GET and HEAD are allowed")

        def cross_site(self):
            origin = self.headers.get('Origin')
            return (self.headers.get('Sec-Fetch-Site') == 'cross-site'
                    or bool(origin and urlsplit(origin).netloc != self.headers.get('Host')))

        def service_write(self):
            try:
                service, path = write_route(self.command, self.path)
            except LookupError:
                return self.readonly()
            name = SERVICE_NAMES[service]
            upload = (self.command, service, path) == UPLOAD
            if self.cross_site():
                return self.error(403, 'Changes must come from this viewer')
            try:
                length = int(self.headers.get('Content-Length') or 0)
            except ValueError:
                length = -1
            if length < 0:
                return self.error(400, 'Invalid Content-Length')
            kind = self.headers.get('Content-Type', '')
            if length and kind.split(';')[0] != ('multipart/form-data' if upload else 'application/json'):
                return self.error(415, 'A file upload (multipart form) required' if upload else 'JSON required')
            if length > (MAX_UPLOAD if upload else 65536):
                return self.error(413, 'The file must be at most 50 MB' if upload else 'Request must be at most 64 KiB')
            body = self.rfile.read(length) if length else None
            headers = {'User-Agent': USER_AGENT, 'Accept': 'application/json'}
            if body is not None:
                headers['Content-Type'] = kind  # for an upload: multipart with its boundary, passed on unchanged
            token = self.headers.get('X-Forwarded-Access-Token')  # set by oauth2-proxy; the service checks it
            if token:
                headers['Authorization'] = 'Bearer ' + token
            try:
                req = Request(upstreams[service] + path, data=body, method=self.command, headers=headers)
                # a catalog sync fetches every listed OpenAPI document; the hub embeds a whole document
                with opener.open(req, timeout=300 if service == 'vochub' else 120) as response:
                    raw = response.read(MAX_RESPONSE + 1)
                    if len(raw) > MAX_RESPONSE:
                        return self.error(502, f'The {name} response is too large to display')
                    self.respond(response.status, raw)
            except HTTPError as exc:
                try:
                    detail = json.loads(exc.read(65536)).get('detail')
                except (ValueError, AttributeError):
                    detail = None
                exc.close()
                if isinstance(detail, list):  # FastAPI validation errors
                    detail = '; '.join(f"{'.'.join(map(str, d.get('loc', [])[1:]))}: {d.get('msg')}" for d in detail)
                if 400 <= exc.code < 500:
                    return self.error(exc.code, str(detail or f'The {name} refused the change (HTTP {exc.code})'))
                self.error(502, f'The {name} returned HTTP {exc.code}')
            except (TimeoutError, socket.timeout):
                self.error(504, f'The {name} took too long; the change may still complete. Refresh to check.')
            except (URLError, OSError):
                self.error(502, f'Cannot reach the {name} service')

        def do_POST(self):
            if self.path.startswith(('/api/catalog/', '/api/vochub/')):
                return self.service_write()
            if self.path != '/api/logs/replay':
                return self.readonly()
            if self.cross_site():
                return self.error(403, 'Replay requests must come from this viewer')
            if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                return self.error(415, 'JSON required')
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 65536:
                    return self.error(413, 'Replay request must be at most 64 KiB')
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict) or body.get('tool') not in {'vochub_search', 'catalog_search', 'catalog_get_dataset', 'get_openapi', 'call_source_operation'} or not isinstance(body.get('args'), dict):
                    raise ValueError()
                viewer_id = body.get('viewer_id', '')
                if not isinstance(viewer_id, str) or not re.fullmatch(r'[a-zA-Z0-9-]{1,80}', viewer_id):
                    raise ValueError()
            except (ValueError, TypeError):
                return self.error(400, 'Invalid tool, arguments or viewer identifier')
            headers = {'Content-Type': 'application/json', 'Accept': 'application/json',
                       'User-Agent': 'accessibility-dataspace-viewer-replay/0.1',
                       'X-Demo-Client-Id': viewer_id}
            token = self.headers.get('X-Forwarded-Access-Token')  # set by oauth2-proxy; sent only to the connector
            if token:
                headers['Authorization'] = 'Bearer ' + token
            try:
                req = Request(replay_url, data=json.dumps({'tool': body['tool'], 'args': body['args']}).encode(), headers=headers)
                with opener.open(req, timeout=75) as response:
                    raw = response.read(MAX_RESPONSE + 1)
                    if len(raw) > MAX_RESPONSE:
                        return self.error(502, 'Replay response is too large to display')
                    if response.headers.get_content_type() != 'application/json':
                        return self.error(502, 'Connector returned an unexpected replay response')
                    self.respond(200, raw)
            except HTTPError as exc:
                exc.close()
                if exc.code in (401, 403):
                    return self.error(exc.code, 'The connector refused your login for replay. Log out and sign in again.')
                self.error(502, f'Connector replay returned HTTP {exc.code}; check the tool arguments and connector version')
            except (TimeoutError, socket.timeout):
                self.error(504, 'Replay timed out; the request may still have completed at the source')
            except (URLError, OSError):
                self.error(502, 'Cannot reach the connector for replay; check CONNECTOR_URL')

        do_PATCH = do_DELETE = do_PUT = service_write
        do_OPTIONS = readonly

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.environ.get("VIEWER_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("VIEWER_PORT", "8090")))
    args = parser.parse_args()
    handler = make_handler(os.environ.get("CATALOG_URL", "http://localhost:8001"),
                           os.environ.get("VOCHUB_URL", "http://localhost:8002"),
                           log_file=os.environ.get('VIEWER_LOG_FILE'),
                           connector_url=os.environ.get('CONNECTOR_URL', 'http://localhost:8800'),
                           logout_url=keycloak_logout_url(os.environ.get('AUTH_PUBLIC_URL', 'http://localhost:8080/auth'),
                                                          os.environ.get('VIEWER_PUBLIC_URL', 'http://localhost:8090')))
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"Data space viewer: http://{args.host}:{server.server_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
