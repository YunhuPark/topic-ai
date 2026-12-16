import json
import threading
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


def configured(auth, monkeypatch):
    for name in ['_google_oauth_config', '_kakao_oauth_config', '_slack_oauth_config', '_notion_oauth_config']:
        monkeypatch.setattr(auth, name, lambda: ('fixture-client', 'fixture-secret'))
    for config in auth.OAUTH_PROVIDERS.values():
        config.update(client_id='fixture-client', client_secret='fixture-secret')
    monkeypatch.setattr(auth, '_sync_after_link_background', lambda *args: None)


def invoke(auth, db, mode, monkeypatch):
    if mode == 'google_refresh':
        return auth.refresh_google_access_token('fixture-refresh')
    if mode == 'gitlab_refresh':
        monkeypatch.setattr(db, 'get_refresh_snapshot', lambda *args: {'id':1,'provider_email':'fixture','linked_at':'fixture',
            'access_token':'fixture-access','refresh_token':'fixture-refresh'})
        return auth.refresh_provider_access_token(1, 'gitlab')
    provider = mode.removesuffix('_login')
    if mode == 'google':
        from urllib.parse import parse_qs,urlsplit
        # This callback now uses RAM state/PKCE and streaming bounded JSON.
        original_post=auth.http_requests.post;original_get=auth.http_requests.get
        def adapt(response, token=False):
            response.close=lambda:None
            def chunks(chunk_size=8192):
                body=response.json()
                if token:body={**body,'scope':auth.GOOGLE_DRIVE_SCOPE}
                yield json.dumps(body).encode()
            response.iter_content=chunks
            return response
        monkeypatch.setattr(auth.http_requests,'post',lambda *a,**k:adapt(original_post(*a,**k),True))
        monkeypatch.setattr(auth.http_requests,'get',lambda *a,**k:adapt(original_get(*a,**k)))
        state=parse_qs(urlsplit(auth.get_google_authorize_url(0)).query)['state'][0]
        return auth.complete_google_link('fixture-code',state)
    state = db.create_oauth_state(0, mode if mode.endswith('_login') else provider)
    if mode == 'google_login':
        return auth.complete_google_login('fixture-code', state)
    if mode == 'kakao_login':
        return auth.complete_kakao_login('fixture-code', state)
    if mode == 'google':
        return auth.complete_google_link('fixture-code', state)
    if mode == 'slack':
        return auth.complete_slack_link('fixture-code', state)
    if mode == 'notion':
        return auth.complete_notion_link('fixture-code', state)
    return auth.complete_oauth_link(mode, 'fixture-code', state)


@pytest.mark.parametrize('mode', ['google_login', 'kakao_login', 'google', 'github', 'gitlab', 'slack', 'notion', 'google_refresh', 'gitlab_refresh'])
@pytest.mark.parametrize('status', [302, 307, 308])
def test_all_token_paths_disable_redirects_and_never_parse_redirect_json(app_modules, monkeypatch, mode, status):
    _, auth, db, _ = app_modules
    configured(auth, monkeypatch)
    calls = []

    def post(url, **kwargs):
        calls.append(kwargs)
        assert kwargs.get('allow_redirects') is False
        assert kwargs['timeout'] == 10
        return types.SimpleNamespace(status_code=status, ok=True, headers={}, close=lambda:None,
                                     json=lambda: pytest.fail('redirect JSON must not be trusted'))

    monkeypatch.setattr(auth.http_requests, 'post', post)
    try:
        result = invoke(auth, db, mode, monkeypatch)
        assert result is None or result['ok'] is False
    except auth.AuthError:
        assert mode == 'google_refresh'
    assert len(calls) == 1


@pytest.mark.parametrize('status', [307, 308])
def test_real_redirect_cannot_replay_refresh_secret_body(app_modules, monkeypatch, status):
    _, auth, _, _ = app_modules
    forwarded = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get('Content-Length', '0')))
            if self.path == '/token':
                self.send_response(status)
                self.send_header('Location', '/receiver')
                self.end_headers()
            else:
                forwarded.append(bool(body))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({'access_token': 'fixture-access'}).encode())

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    original_post = auth.http_requests.post
    monkeypatch.setattr(auth.http_requests, 'post', lambda url, **kwargs: original_post(f'http://127.0.0.1:{server.server_port}/token', **kwargs))
    try:
        try:
            auth.refresh_google_access_token('fixture-refresh')
        except auth.AuthError:
            pass
        assert forwarded == [], 'credential body followed307/308'
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


def test_successful_refresh_keeps_existing_token_contract(app_modules, monkeypatch):
    _, auth, _, _ = app_modules
    def post(url, **kwargs):
        assert kwargs['allow_redirects'] is False
        return types.SimpleNamespace(status_code=200, ok=True, headers={}, close=lambda:None,
                                     iter_content=lambda **kw:iter([b'{"access_token":"fixture-access"}']))
    monkeypatch.setattr(auth.http_requests, 'post', post)
    assert auth.refresh_google_access_token('fixture-refresh') == 'fixture-access'


@pytest.mark.parametrize('mode', ['google_login', 'kakao_login', 'google', 'github', 'gitlab', 'slack'])
@pytest.mark.parametrize('status', [302, 307, 308])
def test_identity_calls_reject_redirect_payloads_without_following(app_modules, monkeypatch, mode, status):
    _, auth, db, _ = app_modules
    configured(auth, monkeypatch)
    monkeypatch.setenv('SLACK_BOT_TOKEN', 'fixture-bot')
    linked = []
    monkeypatch.setattr(db, 'link_account', lambda *args, **kwargs: linked.append((args, kwargs)))
    token = {'access_token': 'fixture-access', 'refresh_token': 'fixture-refresh',
             'ok': True, 'authed_user': {'access_token': 'fixture-user', 'id': 'fixture-id'}}
    monkeypatch.setattr(auth.http_requests, 'post', lambda *args, **kwargs: types.SimpleNamespace(
        status_code=200, ok=True, headers={}, close=lambda:None,
        json=lambda:token, iter_content=lambda **kw:iter([json.dumps(token).encode()])))
    calls = []

    def get(url, **kwargs):
        calls.append(kwargs)
        assert kwargs.get('allow_redirects') is False
        assert kwargs['timeout'] == 10
        return types.SimpleNamespace(status_code=status, ok=True, headers={}, close=lambda:None,
                                     json=lambda: pytest.fail('identity redirect must not be parsed'))

    monkeypatch.setattr(auth.http_requests, 'get', get)
    result = invoke(auth, db, mode, monkeypatch)
    assert len(calls) == 1
    if mode == 'slack':
        assert result == {'ok': True, 'login': 'fixture-id', 'synced': None}
        assert len(linked) == 1
    else:
        assert result['ok'] is False and linked == []
