"""Callback response protections, with synthetic OAuth completion only."""
import json
import re

import pytest
from fastapi.testclient import TestClient


CALLBACKS = [
    ('/api/v1/auth/google/callback', 'complete_google_login', 'google_login'),
    ('/api/v1/auth/kakao/callback', 'complete_kakao_login', 'kakao_login'),
    ('/api/v1/auth/link/google/callback', 'complete_google_link', 'google'),
    ('/api/v1/auth/link/github/callback', 'complete_oauth_link', 'github'),
    ('/api/v1/auth/link/gitlab/callback', 'complete_oauth_link', 'gitlab'),
    ('/api/v1/auth/link/slack/callback', 'complete_slack_link', 'slack'),
    ('/api/v1/auth/link/notion/callback', 'complete_notion_link', 'notion'),
]


def install_result(auth, monkeypatch, function, result):
    monkeypatch.setattr(auth, function, lambda *args: result)
    monkeypatch.setattr(auth.http_requests.sessions.Session, 'request',
                        lambda *args, **kwargs: pytest.fail('No provider or model HTTP allowed'))


@pytest.mark.parametrize('path,function,provider', CALLBACKS)
@pytest.mark.parametrize('ok', [True, False])
def test_every_callback_protects_success_and_failure(app_modules, monkeypatch, path, function, provider, ok):
    main, auth, db, _ = app_modules
    result = {'ok': ok, 'token': 'synthetic-session-token', 'email': 'fixture@example.invalid'} if ok else {'ok': False, 'error': 'Synthetic denial'}
    install_result(auth, monkeypatch, function, result)
    with db.get_connection() as connection:
        before = '\n'.join(connection.iterdump())
    response = TestClient(main.app).get(path, params={'code': 'fixture-code', 'state': 'fixture-state'})
    assert response.status_code == 200
    assert response.headers.get('cache-control') == 'no-store'
    assert response.headers.get('referrer-policy') == 'no-referrer'
    csp = response.headers.get('content-security-policy', '')
    for directive in ["default-src 'none'", "frame-ancestors 'none'", "base-uri 'none'", "form-action 'none'"]:
        assert directive in csp
    nonce = re.search(r"script-src 'nonce-([A-Za-z0-9_-]{32})'", csp)
    assert nonce and 'unsafe-inline' not in csp.split('script-src ', 1)[1].split(';', 1)[0]
    assert re.findall(r'<script nonce="([^"]+)"', response.text) == [nonce.group(1)]
    assert response.text.count('<script') == 1
    payload = json.loads(re.search(r'window\.opener\.postMessage\((.*), origin\);', response.text).group(1))
    assert payload == {'provider': provider, **result}
    assert 'window.close()' in response.text
    with db.get_connection() as connection:
        assert '\n'.join(connection.iterdump()) == before


def test_callback_nonce_is_fresh_for_each_response(app_modules, monkeypatch):
    main, auth, _, _ = app_modules
    install_result(auth, monkeypatch, 'complete_google_login', {'ok': False, 'error': 'Synthetic denial'})
    client = TestClient(main.app)
    responses = [client.get('/api/v1/auth/google/callback') for _ in range(2)]
    policies = [response.headers.get('content-security-policy') for response in responses]
    assert all(policies) and policies[0] != policies[1]


def test_provider_text_cannot_escape_callback_script_or_message(app_modules, monkeypatch):
    main, auth, _, _ = app_modules
    attack = '</script><img src="https://other.invalid/" onerror="alert(1)">'
    install_result(auth, monkeypatch, 'complete_kakao_login', {'ok': False, 'error': attack})
    response = TestClient(main.app).get('/api/v1/auth/kakao/callback')
    assert attack not in response.text and '<img ' not in response.text
    assert response.text.count('</script>') == 1
    payload = json.loads(re.search(r'window\.opener\.postMessage\((.*), origin\);', response.text).group(1))
    assert payload['error'] == attack
