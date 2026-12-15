"""HTTP cache policy tests with synthetic credentials and no remote calls."""
import pytest
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse, StreamingResponse


@pytest.fixture
def cache_app(app_modules, monkeypatch):
    main, auth, db, _ = app_modules
    monkeypatch.setattr(auth.http_requests.sessions.Session, 'request',
                        lambda *args, **kwargs: pytest.fail('No provider/model HTTP allowed'))
    monkeypatch.setattr(auth, 'get_current_user', lambda _: {'id': 1, 'email': 'fixture@example.invalid'})
    return main, auth, db


@pytest.mark.parametrize('action', ['login', 'signup'])
def test_session_json_is_not_stored(cache_app, monkeypatch, action):
    main, auth, db = cache_app
    monkeypatch.setattr(auth, action, lambda *args: ('fixture-session-token', 'fixture@example.invalid'))
    with db.get_connection() as connection:
        before = '\n'.join(connection.iterdump())
    response = TestClient(main.app).post('/api/v1/auth/'+action, json={'email': 'fixture@example.invalid', 'password': 'fixture-password'})
    assert response.status_code == 200
    assert response.json()['token'] == 'fixture-session-token'
    assert response.headers.get('cache-control') == 'no-store'
    with db.get_connection() as connection:
        assert '\n'.join(connection.iterdump()) == before


@pytest.mark.parametrize('path,function', [
    ('google/start', 'get_google_login_authorize_url'),
    ('kakao/start', 'get_kakao_login_authorize_url'),
    ('link/google/start', 'get_google_authorize_url'),
    ('link/github/start', 'get_oauth_authorize_url'),
    ('link/gitlab/start', 'get_oauth_authorize_url'),
    ('link/slack/start', 'get_slack_authorize_url'),
    ('link/notion/start', 'get_notion_authorize_url'),
])
def test_oauth_authorization_urls_are_not_stored(cache_app, monkeypatch, path, function):
    main, auth, _ = cache_app
    url = 'https://provider.example.invalid/authorize?state=fixture-only'
    monkeypatch.setattr(auth, function, lambda *args: url)
    response = TestClient(main.app).get('/api/v1/auth/'+path)
    assert response.status_code == 200 and response.json() == {'authorizeUrl': url}
    assert response.headers.get('cache-control') == 'no-store'


@pytest.mark.parametrize('path', ['me', 'linked'])
def test_identity_and_linked_accounts_are_not_stored(cache_app, monkeypatch, path):
    main, _, db = cache_app
    monkeypatch.setattr(db, 'get_linked_accounts', lambda *args: [])
    response = TestClient(main.app).get('/api/v1/auth/'+path)
    assert response.status_code == 200
    assert response.headers.get('cache-control') == 'no-store'


@pytest.mark.parametrize('case', ['login-denied', 'signup-denied', 'unauthorized', 'validation', 'not-found'])
def test_auth_error_responses_are_not_stored(cache_app, monkeypatch, case):
    main, auth, _ = cache_app
    def denied(*args):
        raise auth.AuthError('Fixture denial')
    client = TestClient(main.app)
    if case in ('login-denied', 'signup-denied'):
        action = case.split('-')[0]
        monkeypatch.setattr(auth, action, denied)
        response = client.post('/api/v1/auth/'+action, json={'email': 'fixture@example.invalid', 'password': 'fixture-password'})
        expected = 401 if action == 'login' else 400
    elif case == 'unauthorized':
        monkeypatch.setattr(auth, 'get_current_user', lambda _: None)
        response = client.get('/api/v1/auth/me');expected = 401
    elif case == 'validation':
        response = client.post('/api/v1/auth/login', json={});expected = 422
    else:
        response = client.get('/api/v1/auth/not-a-route');expected = 404
    assert response.status_code == expected
    assert response.headers.get('cache-control') == 'no-store'


def test_bearer_response_overrides_public_policy_and_preserves_stream(cache_app):
    main, _, _ = cache_app
    @main.app.get('/cache-fixture')
    def fixture():
        return StreamingResponse(iter([b'private-', b'fixture']), headers={'Cache-Control': 'public, max-age=3600', 'X-Fixture': 'retained'})
    client = TestClient(main.app)
    response = client.get('/cache-fixture', headers={'Authorization': 'Bearer fixture-only'})
    assert response.content == b'private-fixture' and response.headers['x-fixture'] == 'retained'
    assert response.headers.get('cache-control') == 'no-store'
    assert client.get('/cache-fixture').headers['cache-control'] == 'public, max-age=3600'


def test_auth_namespace_boundary_does_not_disable_unrelated_public_cache(cache_app):
    main, _, _ = cache_app
    @main.app.get('/api/v1/authors')
    def fixture():
        return JSONResponse({'fixture': True}, headers={'Cache-Control': 'public, max-age=60'})
    response = TestClient(main.app).get('/api/v1/authors')
    assert response.status_code == 200 and response.headers['cache-control'] == 'public, max-age=60'


def test_existing_callback_csp_and_cors_are_preserved(cache_app, monkeypatch):
    main, auth, _ = cache_app
    monkeypatch.setattr(auth, 'complete_google_login', lambda *args: {'ok': False, 'error': 'Fixture denial'})
    origin = main.FRONTEND_ORIGINS[0]
    response = TestClient(main.app).get('/api/v1/auth/google/callback', headers={'Origin': origin})
    assert response.headers['cache-control'] == 'no-store'
    assert response.headers['referrer-policy'] == 'no-referrer'
    assert "script-src 'nonce-" in response.headers['content-security-policy']
    assert response.headers['access-control-allow-origin'] == origin


def test_auth_preflight_keeps_cors_and_receives_cache_policy(cache_app):
    main, _, _ = cache_app
    origin = main.FRONTEND_ORIGINS[0]
    response = TestClient(main.app).options('/api/v1/auth/me', headers={
        'Origin': origin, 'Access-Control-Request-Method': 'GET',
        'Access-Control-Request-Headers': 'authorization',
    })
    assert response.status_code == 200 and response.text == 'OK'
    assert response.headers['access-control-allow-origin'] == origin
    assert response.headers.get('cache-control') == 'no-store'
