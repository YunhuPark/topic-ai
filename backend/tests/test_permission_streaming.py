"""Status-only permission checks must not buffer provider document bodies."""
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


PROBES = [('_check_gdrive_access', 'fixture-file'),
          ('_check_github_access', 'fixture/project'),
          ('_check_gitlab_access', '/projects/fixture/repository/files/huge.bin/raw?ref=main'),
          ('_check_notion_access', 'fixture-page')]


class HeadersOnlyResponse:
    def __init__(self, status, headers=None):
        self.status_code = status
        self.headers = headers or {}
        self.closed = False
    @property
    def content(self):
        pytest.fail('Status probe read the response body')
    @property
    def text(self):
        pytest.fail('Status probe decoded the response body')
    def json(self):
        pytest.fail('Status probe parsed a response body')
    def close(self):
        self.closed = True


@pytest.mark.parametrize('function,resource', PROBES)
@pytest.mark.parametrize('status,expected', [(200, 'allowed'), (401, 'auth_failed'),
    (403, 'denied'), (404, 'denied'), (429, 'unavailable'), (302, 'unavailable')])
def test_status_probe_streams_and_closes_without_reading(app_modules, monkeypatch, function, resource, status, expected):
    main, _, _, _ = app_modules
    response = HeadersOnlyResponse(status)
    calls = []
    def get(url, **kwargs):
        calls.append(kwargs)
        return response
    monkeypatch.setattr(main.http_requests, 'get', get)
    assert getattr(main, function)(resource, 'synthetic-token') == expected
    assert calls[0].get('stream') is True
    assert calls[0].get('allow_redirects') is False and calls[0]['timeout'] == 10
    assert response.closed


def test_rate_limit_header_classification_is_preserved_and_closed(app_modules, monkeypatch):
    main, _, _, _ = app_modules
    response = HeadersOnlyResponse(403, {'X-RateLimit-Remaining': '0'})
    monkeypatch.setattr(main.http_requests, 'get', lambda *args, **kwargs: response)
    assert main._check_github_access('fixture/project', 'synthetic-token') == main.ACCESS_UNAVAILABLE
    assert response.closed


def test_classifier_failure_still_closes_response(app_modules, monkeypatch):
    main, _, _, _ = app_modules
    response = HeadersOnlyResponse(200)
    monkeypatch.setattr(main.http_requests, 'get', lambda *args, **kwargs: response)
    def fail(*args):
        raise RuntimeError('Synthetic classifier failure')
    monkeypatch.setattr(main, '_classify_response', fail)
    with pytest.raises(RuntimeError, match='Synthetic classifier failure'):
        main._check_github_access('fixture/project', 'synthetic-token')
    assert response.closed


@pytest.mark.parametrize('status,expected', [(200, 'allowed'), (302, 'unavailable'), (403, 'denied')])
def test_real_large_file_headers_do_not_wait_for_or_download_body(app_modules, monkeypatch, status, expected):
    main, _, _, _ = app_modules
    release = threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            if status == 302:
                self.send_header('Location', '/moved')
            self.send_header('Content-Length', str(1024 ** 3))
            self.end_headers()
            release.wait(3)  # Advertise a large file but send zero body bytes.
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True);thread.start()
    original = main.http_requests.get
    completed = []
    def get(url, **kwargs):
        kwargs['timeout'] = (0.2, 0.2)
        response = original(f'http://127.0.0.1:{server.server_port}/large-file', **kwargs)
        completed.append(response)
        return response
    monkeypatch.setattr(main.http_requests, 'get', get)
    try:
        started = time.monotonic()
        assert main._check_gitlab_access('/projects/fixture/repository/files/huge.bin/raw?ref=main', 'synthetic-token') == expected
        assert len(completed) == 1, 'Transport tried to buffer the stalled body before returning headers'
        assert time.monotonic() - started < 1.5
    finally:
        release.set();server.shutdown();server.server_close();thread.join(timeout=2)
