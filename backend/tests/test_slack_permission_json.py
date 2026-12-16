import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

LIMIT = 1024 * 1024


class Response:
    def __init__(self, value=None, *, raw=None, status=200, headers=None):
        self.body = raw if raw is not None else json.dumps(value).encode()
        self.status_code = status
        self.headers = headers or {}
        self.closed = False
        self.read_bytes = 0
    def json(self):
        return json.loads(self.body)
    def iter_content(self, chunk_size=8192):
        for pos in range(0, len(self.body), chunk_size):
            chunk = self.body[pos:pos+chunk_size];self.read_bytes += len(chunk)
            yield chunk
    def close(self):
        self.closed = True


BAD = [[], None, 'invalid', {'ok': 'false'}, {'ok': 1}, {'ok': []}, {'ok': {}},
       {'ok': None}, {}, {'ok': False, 'error': []}, {'ok': False, 'error': {}},
       {'ok': False, 'error': None}, {'ok': False, 'error': ''}, {'ok': False, 'error': 'x'*129}]


@pytest.mark.parametrize('value', BAD)
def test_malformed_slack_payload_is_unavailable_never_allowed(app_modules, monkeypatch, value):
    main, _, _, _ = app_modules;response = Response(value)
    monkeypatch.setattr(main.http_requests, 'get', lambda *args, **kwargs: response)
    assert main._check_slack_access('C_FIXTURE', 'synthetic-token') == main.ACCESS_UNAVAILABLE
    assert response.closed


@pytest.mark.parametrize('value,expected', [({'ok': True}, 'allowed'),
    ({'ok': False, 'error': 'invalid_auth'}, 'auth_failed'),
    ({'ok': False, 'error': 'token_revoked'}, 'auth_failed'),
    ({'ok': False, 'error': 'ratelimited'}, 'unavailable'),
    ({'ok': False, 'error': 'not_in_channel'}, 'denied'),
    ({'ok': False, 'error': 'channel_not_found'}, 'denied')])
def test_normal_slack_permission_contract_is_preserved(app_modules, monkeypatch, value, expected):
    main, _, _, _ = app_modules
    monkeypatch.setattr(main.http_requests, 'get', lambda *args, **kwargs: Response(value))
    assert main._check_slack_access('C_FIXTURE', 'synthetic-token') == expected


def test_slack_response_is_bounded_while_streaming(app_modules, monkeypatch):
    main, _, _, _ = app_modules
    response = Response(raw=b'{"ok":true,"padding":"'+b'x'*LIMIT+b'"}')
    options = []
    def get(*args, **kwargs):
        options.append(kwargs);return response
    monkeypatch.setattr(main.http_requests, 'get', get)
    assert main._check_slack_access('C_FIXTURE', 'synthetic-token') == main.ACCESS_UNAVAILABLE
    assert response.closed and response.read_bytes <= LIMIT+8192
    assert options[0]['stream'] is True and options[0]['headers']['Accept-Encoding'] == 'identity'


def test_exact_size_valid_json_is_accepted_and_closed(app_modules, monkeypatch):
    main, _, _, _ = app_modules
    prefix=b'{"ok":true}';response=Response(raw=prefix+b' '*(LIMIT-len(prefix)))
    monkeypatch.setattr(main.http_requests, 'get', lambda *args, **kwargs: response)
    assert main._check_slack_access('C_FIXTURE', 'synthetic-token') == main.ACCESS_ALLOWED
    assert response.closed and response.read_bytes == LIMIT


@pytest.mark.parametrize('encoding', ['gzip', 'deflate', 'br'])
def test_unexpected_compression_is_rejected_without_read(app_modules, monkeypatch, encoding):
    main, _, _, _ = app_modules;response=Response({'ok': True}, headers={'Content-Encoding': encoding})
    monkeypatch.setattr(main.http_requests, 'get', lambda *args, **kwargs: response)
    assert main._check_slack_access('C_FIXTURE', 'synthetic-token') == main.ACCESS_UNAVAILABLE
    assert response.closed and response.read_bytes == 0


@pytest.mark.parametrize('raw', [b'\xff', b'{', b'['*2000+b']'*2000], ids=['bad-encoding','bad-json','excessive-nesting'])
def test_invalid_json_is_closed_and_unavailable(app_modules, monkeypatch, raw):
    main, _, _, _ = app_modules;response=Response(raw=raw)
    monkeypatch.setattr(main.http_requests, 'get', lambda *args, **kwargs: response)
    assert main._check_slack_access('C_FIXTURE', 'synthetic-token') == main.ACCESS_UNAVAILABLE
    assert response.closed


@pytest.mark.parametrize('status,expected', [(302,'unavailable'),(401,'auth_failed'),(403,'denied'),(429,'unavailable'),(500,'unavailable')])
def test_non_success_headers_need_no_body(app_modules, monkeypatch, status, expected):
    main, _, _, _ = app_modules;response=Response(raw=b'not-json', status=status)
    monkeypatch.setattr(main.http_requests, 'get', lambda *args, **kwargs: response)
    assert main._check_slack_access('C_FIXTURE', 'synthetic-token') == expected
    assert response.closed and response.read_bytes == 0


@pytest.mark.parametrize('compressed', [False, True], ids=['stalled-redirect','ignored-identity-gzip'])
def test_real_transport_never_waits_for_redirect_or_decodes_compression(app_modules, monkeypatch, compressed):
    main, _, _, _ = app_modules;release=threading.Event();completed=[]
    packed=gzip.compress(b'{"ok":true,"padding":"'+b'x'*(2*LIMIT)+b'"}')
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if compressed else 302)
            if compressed:
                self.send_header('Content-Encoding','gzip');self.send_header('Content-Length',str(len(packed)))
            else:
                self.send_header('Location','/moved');self.send_header('Content-Length',str(1024**3))
            self.end_headers()
            if compressed:
                try:self.wfile.write(packed)
                except (BrokenPipeError,ConnectionResetError):pass
            else:release.wait(10)
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    original=main.http_requests.get
    def get(url,**kwargs):
        # Allow loaded CI/VMs time to deliver headers. A broken close hook still
        # waits for the stalled body and fails before appending a response.
        kwargs['timeout']=(2,2);response=original(f'http://127.0.0.1:{server.server_port}/probe',**kwargs)
        completed.append(response);return response
    monkeypatch.setattr(main.http_requests,'get',get)
    try:
        assert main._check_slack_access('C_FIXTURE','synthetic-token')==main.ACCESS_UNAVAILABLE
        assert len(completed)==1 and completed[0].raw.closed
        assert completed[0]._content is False or completed[0]._content == b''
    finally:
        release.set();server.shutdown();server.server_close();thread.join(timeout=2)


def test_invalid_shape_is_not_cached_as_permission(app_modules, monkeypatch):
    main, _, _, _=app_modules;responses=[Response({'ok':'false'}),Response({'ok':True})]
    monkeypatch.setattr(main.http_requests,'get',lambda *args,**kwargs:responses.pop(0))
    tokens={'slack':'synthetic-token'}
    assert main._check_access_cached(1,'slack','C_FIXTURE',tokens)==main.ACCESS_UNAVAILABLE
    assert main._check_access_cached(1,'slack','C_FIXTURE',tokens)==main.ACCESS_ALLOWED
    assert main._check_access_cached(1,'slack','C_FIXTURE',tokens)==main.ACCESS_ALLOWED
    assert responses==[]
