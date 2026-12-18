"""Offline HTTP contract tests. All data is fictional; no external requests."""
import base64
import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, urlsplit
from urllib.request import Request, urlopen
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import base_url, keycloak_logout_url, make_handler, proxy_route, write_route

CATALOGS = [{"id": "belgium", "country": "BEL", "title": "Accessibility data space catalog: Belgium", "datasets": ["fictional-venues"]},
            {"id": "france", "country": "FRA", "title": "Accessibility data space catalog: France", "datasets": ["fictional-museums"]},
            {"id": "belgium-mobility", "country": "BEL", "title": "Accessibility data space catalog: Belgium, mobility", "datasets": ["fictional-parking"]},
            {"id": "france-mobility", "country": "FRA", "title": "Accessibility data space catalog: France, mobility", "datasets": []}]
DATASETS = [{"id": "fictional-venues", "title": "Fictional accessible venues", "catalog": "belgium", "publisher": {"name": "Example research publisher", "url": "https://example.org"}, "description": "Fictional public fixture for interface verification. No real places.", "spatial": ["Example region"], "languages": ["nl", "en"], "licence": None, "licence_note": "Fictional fixture: reuse terms not confirmed", "endpoint_url": "http://example.invalid/venues", "openapi_url": "http://example.invalid/openapi.json", "themes": ["accessibility"], "modified": "2026-11-16T10:00:00Z"},
            {"id": "fictional-museums", "title": "Fictional museum accessibility", "catalog": "france", "publisher": {"name": "Example cultural publisher"}, "description": "Fictional museum descriptions.", "spatial": ["Example city"], "languages": ["fr"], "licence": "https://example.org/licence", "themes": ["accessibility"]},
            {"id": "fictional-parking", "title": "Fictional adapted parking spaces", "catalog": "belgium-mobility", "publisher": {"name": "Example mobility publisher"}, "description": "Fictional parking metadata.", "spatial": ["Example region"], "languages": ["nl"], "licence": "https://example.org/licence", "themes": ["mobility"]}]
DOCUMENTS = [{"doc_id": "fixture-guide", "title": "Fictional accessibility terminology guide", "url": "https://example.org/guide", "kind": "pdf", "language": "en", "tags": ["criteria", "labels"], "licence": "https://example.org/licence", "ingested_at": "2026-11-16T09:00:00Z", "chunks": 12},
             {"doc_id": "fixture-schema", "title": "Fictional field documentation", "url": "https://example.org/schema", "kind": "html", "language": "fr", "tags": ["schema"], "licence": None, "chunks": 8}]
PASSAGES = [{"doc_id": "fixture-guide", "title": DOCUMENTS[0]["title"], "url": DOCUMENTS[0]["url"], "text": "Fictional example: a recorded measurement describes one feature of a place. Missing measurements remain unknown; they do not establish accessibility.", "score": 0.7132, "page": 3, "heading": "Interpreting measurements", "language": "en", "tags": ["criteria"], "licence": DOCUMENTS[0]["licence"]}]
RULES = {"instructions": "Read-only access. # How to answer", "skill": "---\nname: x\n---\n# How to answer",
         "tools": {"vochub_search": "Search the hub. # How to search"}}


class Stub(BaseHTTPRequestHandler):
    requests = []
    auth = []  # Authorization header of every request received

    def log_message(self, *_args):
        pass

    writes = []  # (method, path, Authorization, body) of every catalog or hub write received
    content_types = []  # Content-Type of every write received

    def catalog_write(self):
        body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
        self.writes.append((self.command, self.path, self.headers.get('Authorization'), body))
        self.content_types.append(self.headers.get('Content-Type'))
        if self.path.endswith('/bad'):
            status, data = 422, {'detail': 'url: pilot.invalid must resolve to public addresses only'}
        else:
            status, data = (204, None) if self.command == 'DELETE' else (200, {'id': 'testville', 'status': 'ok'})
        self.send_response(status)
        if data is not None:
            raw = json.dumps(data).encode()
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        else:
            self.end_headers()

    do_PATCH = do_DELETE = do_PUT = catalog_write

    def do_POST(self):
        if self.path.startswith(('/external-catalogs', '/documents')):
            return self.catalog_write()
        self.auth.append(self.headers.get('Authorization'))
        payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        assert self.path == '/demo/replay'
        assert payload == {'tool': 'catalog_search', 'args': {'query': 'fictional'}}
        assert self.headers['X-Demo-Client-Id'] == 'fixture-client'
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(b'{"replayed_at":"2026-11-24T10:00:00Z","result":{"content":[]}}')

    def do_GET(self):
        self.requests.append(self.path)
        self.auth.append(self.headers.get('Authorization'))
        path = urlsplit(self.path).path
        query = parse_qs(urlsplit(self.path).query)
        if path == "/datasets/redirect":
            self.send_response(302)
            self.send_header("Location", "/should-not-follow")
            self.end_headers()
            return
        if path == "/datasets/failure":
            self.send_error(503)
            return
        if path == "/datasets/missing":
            self.send_error(404)
            return
        if path == "/datasets/html":
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<script>not allowed</script>")
            return
        data = {"/health": {"status": "ok"}, "/catalogs": CATALOGS, "/external-catalogs": [], "/datasets": DATASETS, "/documents": DOCUMENTS, "/rules": RULES, "/search": [] if query.get("tag") == ["empty"] else PASSAGES}.get(path)
        if path.startswith("/datasets/"):
            data = next((d for d in DATASETS if path.endswith('/' + d['id'])), None)
        if path == "/catalog":
            kind = "application/ld+json" if query.get("format") == ["jsonld"] else "text/turtle"
            body = b'[{"@id":"https://example.org/catalog"}]' if kind == "application/ld+json" else b"@prefix dcat: <http://www.w3.org/ns/dcat#> ."
        else:
            kind, body = "application/json", json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.end_headers()
        self.wfile.write(body)


def start_server(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{server.server_port}"


class ViewerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream, cls.upstream_url = start_server(Stub)
        cls.viewer, cls.url = start_server(make_handler(cls.upstream_url, cls.upstream_url, timeout=1, connector_url=cls.upstream_url))

    @classmethod
    def tearDownClass(cls):
        for server in [cls.viewer, cls.upstream]:
            server.shutdown()
            server.server_close()

    def request(self, path, method="GET"):
        try:
            response = urlopen(Request(self.url + path, method=method), timeout=3)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, response.headers, response.read()

    def test_replay_proxy_and_cross_origin_rejection(self):
        payload = json.dumps({'tool': 'catalog_search', 'args': {'query': 'fictional'}, 'viewer_id': 'fixture-client'}).encode()
        req = Request(self.url + '/api/logs/replay', data=payload, headers={'Content-Type': 'application/json'})
        with urlopen(req) as response:
            self.assertIn('result', json.load(response))
        req.add_header('Origin', 'https://unrelated.example')
        with self.assertRaises(HTTPError) as error:
            urlopen(req)
        self.assertEqual(error.exception.code, 403)
        self.assertEqual(self.request('/api/logs/replay', 'POST')[0], 415)

    def replay(self, **headers):
        payload = json.dumps({'tool': 'catalog_search', 'args': {'query': 'fictional'}, 'viewer_id': 'fixture-client'}).encode()
        Stub.auth.clear()
        with urlopen(Request(self.url + '/api/logs/replay', data=payload, headers={'Content-Type': 'application/json', **headers})):
            pass
        return list(Stub.auth)

    def test_replay_forwards_access_token(self):
        self.assertEqual(self.replay(**{'X-Forwarded-Access-Token': 'abc'}), ['Bearer abc'])

    def test_replay_without_token_sends_none(self):
        self.assertEqual(self.replay(), [None])

    def test_me_reads_forwarded_headers(self):
        def b64(d):
            return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b'=').decode()
        token = f"{b64({'alg': 'none'})}.{b64({'realm_access': {'roles': ['user', 'admin']}})}.sig"
        req = Request(self.url + '/api/me', headers={'X-Forwarded-Preferred-Username': 'ana', 'X-Forwarded-Groups': '/pilots/ghent,/pilots/leuven', 'X-Forwarded-Access-Token': token})
        with urlopen(req) as response:
            self.assertEqual(json.load(response), {'user': 'ana', 'groups': ['/pilots/ghent', '/pilots/leuven'], 'roles': ['user', 'admin'], 'logout_url': 'oauth2/sign_out'})
            self.assertEqual(response.headers['Cache-Control'], 'no-store')

    def test_me_without_headers_or_with_garbage_token(self):
        for headers in ({}, {'X-Forwarded-Access-Token': 'not-a-jwt'}):
            with urlopen(Request(self.url + '/api/me', headers=headers)) as response:
                self.assertEqual(json.load(response), {'user': None, 'groups': [], 'roles': [], 'logout_url': 'oauth2/sign_out'})

    def test_upstream_reads_send_no_token(self):
        Stub.auth.clear()
        req = Request(self.url + '/api/catalog/datasets', headers={'X-Forwarded-Access-Token': 'abc'})
        with urlopen(req):
            pass
        self.assertEqual(Stub.auth, [None])

    def test_logout_url_ends_keycloak_session(self):
        url = keycloak_logout_url('http://localhost:8080/auth', 'https://example.org/viewer')
        self.assertEqual(url, 'oauth2/sign_out?rd=' + quote('http://localhost:8080/auth/realms/dataspace/protocol/openid-connect/logout?client_id=viewer&post_logout_redirect_uri=https%3A%2F%2Fexample.org%2Fviewer%2F', safe=''))

    def test_assets_and_health(self):
        for path in ["/", "/app.js", "/logs.mjs", "/styles.css", "/model.mjs", "/markdown.mjs", "/vendor/markdown-it.mjs", "/favicon.svg", "/health"]:
            status, headers, body = self.request(path)
            self.assertEqual(status, 200)
            self.assertTrue(body)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.request("/", "HEAD")[2], b"")

    def test_metadata_and_full_registration(self):
        self.assertFalse(json.loads(self.request('/api/logs')[2])['configured'])
        for path, expected in [("/api/catalog/catalogs", CATALOGS), ("/api/catalog/datasets", DATASETS), ("/api/vochub/documents", DOCUMENTS), ("/api/connector/rules", RULES), ("/api/catalog/datasets/fictional-venues", DATASETS[0])]:
            status, _, body = self.request(path)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), expected)

    def test_rag_parameters_and_citations_are_preserved(self):
        path = "/api/vochub/search?q=What+does+A%2B+%26+B+mean%3F&k=3&language=en&tag=criteria"
        status, _, body = self.request(path)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), PASSAGES)
        self.assertEqual(parse_qs(urlsplit(Stub.requests[-1]).query), {"q": ["What does A+ & B mean?"], "k": ["3"], "language": ["en"], "tag": ["criteria"]})
        self.assertEqual(json.loads(self.request('/api/vochub/search?q=unknown&tag=empty')[2]), [])

    def test_dcat_exports(self):
        for fmt, kind in [("turtle", "text/turtle"), ("jsonld", "application/ld+json")]:
            status, headers, _ = self.request('/api/catalog/catalog?format=' + fmt)
            self.assertEqual(status, 200)
            self.assertIn(kind, headers['Content-Type'])

    def test_writes_never_reach_upstream(self):
        before = len(Stub.requests)
        for method in ['POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS']:
            self.assertEqual(self.request('/api/catalog/datasets', method)[0], 405)
        self.assertEqual(len(Stub.requests), before)

    def test_unknown_paths_and_invalid_queries_never_reach_upstream(self):
        before = len(Stub.requests)
        for path in ['/../server.py', '/server.py', '/api/catalog/sparql', '/api/vochub/documents/url', '/api/catalog/datasets/%2e%2e', '/api/catalog//example.org']:
            self.assertEqual(self.request(path)[0], 404, path)
        for path in ['/api/catalog/datasets?url=https://example.org', '/api/catalog/catalog?format=html', '/api/vochub/search?q=x', '/api/vochub/search?q=ok&k=51', '/api/vochub/search?q=ok&q=again', '/api/vochub/search?q=ok&k=one']:
            self.assertEqual(self.request(path)[0], 400, path)
        self.assertEqual(len(Stub.requests), before)

    def test_upstream_errors_and_redirects(self):
        for name, code in [('redirect', 502), ('failure', 502), ('missing', 404), ('html', 502)]:
            self.assertEqual(self.request('/api/catalog/datasets/' + name)[0], code)
        self.assertNotIn('/should-not-follow', Stub.requests)
        with patch('urllib.request.OpenerDirector.open', side_effect=TimeoutError):
            self.assertEqual(self.request_direct('/api/catalog/health')[0], 504)
        with patch('urllib.request.OpenerDirector.open', side_effect=OSError):
            self.assertEqual(self.request_direct('/api/catalog/health')[0], 502)

    def request_direct(self, path):
        # http.client avoids patching the test client's own urllib request.
        from http.client import HTTPConnection
        conn = HTTPConnection('127.0.0.1', self.viewer.server_port, timeout=3)
        conn.request('GET', path)
        response = conn.getresponse()
        result = response.status, response.read()
        conn.close()
        return result

    def test_response_size_limit(self):
        with patch('server.MAX_RESPONSE', 10):
            self.assertEqual(self.request('/api/catalog/datasets')[0], 502)

    def test_url_configuration_and_absolute_request_rejection(self):
        for value in ['file:///etc/passwd', 'https://user:secret@example.org', 'http://example.org?q=x']:
            with self.assertRaises(ValueError):
                base_url(value)
        with self.assertRaises(ValueError):
            proxy_route('https://example.org/api/catalog/health')
        self.assertEqual(base_url('http://catalog:8000/'), 'http://catalog:8000')


if __name__ == '__main__':
    unittest.main()


class ExternalCatalogWriteTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.upstream, cls.upstream_url = start_server(Stub)
        cls.viewer, cls.url = start_server(make_handler(cls.upstream_url, cls.upstream_url, timeout=1, connector_url=cls.upstream_url))

    @classmethod
    def tearDownClass(cls):
        for server in [cls.viewer, cls.upstream]:
            server.shutdown()
            server.server_close()

    def send(self, method, path, body=None, **headers):
        data = json.dumps(body).encode() if body is not None else None
        req = Request(self.url + path, data=data, method=method,
                      headers={'Content-Type': 'application/json', 'X-Forwarded-Access-Token': 'tok', **headers})
        try:
            response = urlopen(req, timeout=3)
        except HTTPError as exc:
            response = exc
        with response:
            return response.status, response.read()

    def test_write_route_allowlist(self):
        self.assertEqual(write_route('POST', '/api/catalog/external-catalogs'), ('catalog', '/external-catalogs'))
        self.assertEqual(write_route('PATCH', '/api/catalog/external-catalogs/testville'), ('catalog', '/external-catalogs/testville'))
        self.assertEqual(write_route('DELETE', '/api/catalog/external-catalogs/testville'), ('catalog', '/external-catalogs/testville'))
        self.assertEqual(write_route('POST', '/api/catalog/external-catalogs/testville/sync'), ('catalog', '/external-catalogs/testville/sync'))
        for method, path in [('POST', '/api/catalog/datasets'), ('DELETE', '/api/catalog/external-catalogs'),
                             ('PATCH', '/api/catalog/external-catalogs/../datasets'), ('POST', '/api/catalog/external-catalogs/x/sync?a=1'),
                             ('PUT', '/api/catalog/external-catalogs/testville'), ('POST', '/api/vochub/external-catalogs')]:
            with self.assertRaises(LookupError, msg=(method, path)):
                write_route(method, path)

    def test_list_is_readable(self):
        with urlopen(self.url + '/api/catalog/external-catalogs') as response:
            self.assertEqual(json.load(response), [])

    def test_write_forwards_user_token_and_body(self):
        Stub.writes.clear()
        status, _ = self.send('PATCH', '/api/catalog/external-catalogs/testville', {'sync_minutes': 60})
        self.assertEqual(status, 200)
        self.assertEqual(Stub.writes, [('PATCH', '/external-catalogs/testville', 'Bearer tok', b'{"sync_minutes": 60}')])
        self.assertEqual(self.send('DELETE', '/api/catalog/external-catalogs/testville')[0], 204)
        self.assertEqual(self.send('POST', '/api/catalog/external-catalogs/testville/sync', {})[0], 200)

    def test_write_cross_site_refused(self):
        Stub.writes.clear()
        self.assertEqual(self.send('POST', '/api/catalog/external-catalogs', {}, Origin='https://unrelated.example')[0], 403)
        self.assertEqual(self.send('POST', '/api/catalog/external-catalogs', {}, **{'Sec-Fetch-Site': 'cross-site'})[0], 403)
        self.assertEqual(Stub.writes, [])

    def test_catalog_error_passed_through(self):
        status, body = self.send('PATCH', '/api/catalog/external-catalogs/bad', {'url': 'https://pilot.invalid/'})
        self.assertEqual(status, 422)
        self.assertIn('public addresses', json.loads(body)['error'])

    def test_other_writes_still_refused(self):
        self.assertEqual(self.send('PUT', '/api/catalog/datasets/x', {})[0], 405)


def _raw_post(self, length):
    from http.client import HTTPConnection
    conn = HTTPConnection(self.url.split('//')[1], timeout=3)
    conn.putrequest('POST', '/api/catalog/external-catalogs')
    conn.putheader('Content-Type', 'application/json')
    conn.putheader('Content-Length', length)
    conn.endheaders()
    status = conn.getresponse().status
    conn.close()
    return status


def _test_bad_content_length_refused(self):
    Stub.writes.clear()
    self.assertEqual(_raw_post(self, '-1'), 400)
    self.assertEqual(_raw_post(self, 'abc'), 400)
    self.assertEqual(Stub.writes, [])


ExternalCatalogWriteTests.test_bad_content_length_refused = _test_bad_content_length_refused


class HubWriteTests(ExternalCatalogWriteTests):
    """Admins' document management: four hub writes, forwarded with the user's token; the hub checks the role."""

    def test_hub_write_routes(self):
        self.assertEqual(write_route('POST', '/api/vochub/documents'), ('vochub', '/documents'))
        self.assertEqual(write_route('POST', '/api/vochub/documents/url'), ('vochub', '/documents/url'))
        self.assertEqual(write_route('DELETE', '/api/vochub/documents/0123456789abcdef'), ('vochub', '/documents/0123456789abcdef'))
        for method, path in [('DELETE', '/api/vochub/documents/../context'), ('DELETE', '/api/vochub/documents/xyz'),
                             ('PUT', '/api/vochub/documents/url'), ('POST', '/api/vochub/context'),
                             ('DELETE', '/api/vochub/context'), ('POST', '/api/vochub/search'),
                             ('PUT', '/api/vochub/context'), ('GET', '/api/connector/mcp')]:
            with self.assertRaises(LookupError, msg=(method, path)):
                write_route(method, path)

    def test_upload_passed_through_unchanged(self):
        Stub.writes.clear(), Stub.content_types.clear()
        body = b'--b0undary\r\nContent-Disposition: form-data; name="file"; filename="a.md"\r\n\r\n# A\r\n--b0undary--\r\n'
        req = Request(self.url + '/api/vochub/documents', data=body, method='POST',
                      headers={'Content-Type': 'multipart/form-data; boundary=b0undary', 'X-Forwarded-Access-Token': 'tok'})
        with urlopen(req, timeout=3) as response:
            self.assertEqual(response.status, 200)
        self.assertEqual(Stub.writes, [('POST', '/documents', 'Bearer tok', body)])
        self.assertEqual(Stub.content_types, ['multipart/form-data; boundary=b0undary'])

    def test_json_hub_writes_forwarded(self):
        Stub.writes.clear()
        self.assertEqual(self.send('POST', '/api/vochub/documents/url', {'url': 'https://example.org/'})[0], 200)
        self.assertEqual(self.send('DELETE', '/api/vochub/documents/0123456789abcdef')[0], 204)
        self.assertEqual([(m, p, a) for m, p, a, _ in Stub.writes],
                         [('POST', '/documents/url', 'Bearer tok'),
                          ('DELETE', '/documents/0123456789abcdef', 'Bearer tok')])

    def test_multipart_only_for_upload(self):
        Stub.writes.clear()
        req = Request(self.url + '/api/vochub/documents/url', data=b'--x--', method='POST',
                      headers={'Content-Type': 'multipart/form-data; boundary=x'})
        with self.assertRaises(HTTPError) as err:
            urlopen(req, timeout=3)
        self.assertEqual(err.exception.code, 415)
        self.assertEqual(Stub.writes, [])

    def test_oversize_upload_refused_before_reading(self):
        from http.client import HTTPConnection
        Stub.writes.clear()
        conn = HTTPConnection(self.url.split('//')[1], timeout=3)
        conn.putrequest('POST', '/api/vochub/documents')
        conn.putheader('Content-Type', 'multipart/form-data; boundary=x')
        conn.putheader('Content-Length', str(51 * 1024 * 1024 + 1))
        conn.endheaders()
        response = conn.getresponse()
        self.assertEqual(response.status, 413)
        self.assertIn('50 MB', json.loads(response.read())['error'])
        conn.close()
        self.assertEqual(Stub.writes, [])

    def test_hub_write_cross_site_refused(self):
        Stub.writes.clear()
        self.assertEqual(self.send('POST', '/api/vochub/documents/url', {'url': 'https://example.org/'}, Origin='https://unrelated.example')[0], 403)
        self.assertEqual(Stub.writes, [])


def _test_only_the_rules_route_of_the_connector(self):
    self.assertEqual(proxy_route('/api/connector/rules'), ('connector', '/rules'))
    for path in ['/api/connector/mcp', '/api/connector/demo/replay', '/api/connector/health']:
        with self.assertRaises(LookupError, msg=path):
            proxy_route(path)


ViewerTests.test_only_the_rules_route_of_the_connector = _test_only_the_rules_route_of_the_connector
