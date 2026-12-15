"""An HTTP redirect destination is not proof of source-document permission."""
import threading
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest


class ProbeResponse(SimpleNamespace):
    def iter_content(self, chunk_size=8192):
        yield json.dumps(self.json()).encode()

    def close(self):
        pass


PROBES = [
    ('gdrive', '_check_gdrive_access', 'fixture-file'),
    ('github', '_check_github_access', 'fixture/project'),
    ('gitlab', '_check_gitlab_access', '/projects/fixture/issues/1'),
    ('notion', '_check_notion_access', 'fixture-page'),
    ('slack', '_check_slack_access', 'C_FIXTURE'),
]


@pytest.mark.parametrize('provider,function,resource', PROBES)
@pytest.mark.parametrize('status', [301, 302, 303, 307, 308])
def test_redirect_cannot_turn_into_permission_allow(app_modules, monkeypatch, provider, function, resource, status):
    main, _, _, _ = app_modules
    calls = []
    def get(url, **kwargs):
        calls.append(kwargs)
        # Model requests' default redirect-following behavior. The real-server
        # case below independently verifies the same cross-origin failure.
        if kwargs.get('allow_redirects', True):
            return ProbeResponse(status_code=200, headers={}, json=lambda: {'ok': True})
        return ProbeResponse(status_code=status, headers={'Location': 'https://other.invalid/allowed'},
                               json=lambda: pytest.fail('Redirect body must not establish permission'))
    monkeypatch.setattr(main.http_requests, 'get', get)
    assert getattr(main, function)(resource, 'synthetic-token') == main.ACCESS_UNAVAILABLE
    assert len(calls) == 1 and calls[0]['allow_redirects'] is False and calls[0]['timeout'] == 10


@pytest.mark.parametrize('provider,function,resource', PROBES)
def test_direct_provider_success_keeps_permission_contract(app_modules, monkeypatch, provider, function, resource):
    main, _, _, _ = app_modules
    monkeypatch.setattr(main.http_requests, 'get', lambda *args, **kwargs:
                        ProbeResponse(status_code=200, headers={}, json=lambda: {'ok': True}))
    assert getattr(main, function)(resource, 'synthetic-token') == main.ACCESS_ALLOWED


def test_real_cross_origin_redirect_is_never_contacted_or_trusted(app_modules, monkeypatch):
    main, _, _, _ = app_modules
    destination_requests = []
    class Destination(BaseHTTPRequestHandler):
        def do_GET(self):
            destination_requests.append(True)
            self.send_response(200);self.send_header('Content-Length', '2');self.end_headers();self.wfile.write(b'{}')
        def log_message(self, *args):
            pass
    destination = ThreadingHTTPServer(('127.0.0.1', 0), Destination)
    class Source(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header('Location', f'http://127.0.0.1:{destination.server_port}/allowed')
            self.send_header('Content-Length', '0');self.end_headers()
        def log_message(self, *args):
            pass
    source = ThreadingHTTPServer(('127.0.0.1', 0), Source)
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in [source, destination]]
    for thread in threads:
        thread.start()
    original_get = main.http_requests.get
    monkeypatch.setattr(main.http_requests, 'get', lambda url, **kwargs:
                        original_get(f'http://127.0.0.1:{source.server_port}/provider', **kwargs))
    try:
        assert main._check_github_access('fixture/project', 'synthetic-token') == main.ACCESS_UNAVAILABLE
        assert destination_requests == []
    finally:
        for server in [source, destination]:
            server.shutdown();server.server_close()
        for thread in threads:
            thread.join(timeout=2)


def test_redirect_unavailable_is_not_cached_as_allow_or_deny(app_modules, monkeypatch):
    main, _, _, _ = app_modules
    calls = []
    def get(url, **kwargs):
        calls.append(kwargs)
        status = 302 if len(calls) == 1 and kwargs.get('allow_redirects', True) is False else 200
        return ProbeResponse(status_code=status, headers={'Location': 'https://other.invalid/'})
    monkeypatch.setattr(main.http_requests, 'get', get)
    tokens = {'github': 'synthetic-token'}
    assert main._check_access_cached(1, 'github', 'fixture/project', tokens) == main.ACCESS_UNAVAILABLE
    assert main._check_access_cached(1, 'github', 'fixture/project', tokens) == main.ACCESS_ALLOWED
    assert main._check_access_cached(1, 'github', 'fixture/project', tokens) == main.ACCESS_ALLOWED
    assert len(calls) == 2
