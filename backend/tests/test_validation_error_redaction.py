"""Validation responses must not reflect submitted credentials or private data."""
import json

import pytest
from fastapi.testclient import TestClient

MARKER = 'synthetic_private_input_42_not_a_real_secret'


CASES = [
    ('POST', '/api/v1/auth/login', {'email': 'fixture@example.invalid', 'password': {'private': MARKER}}, None),
    ('POST', '/api/v1/auth/signup', {'password': MARKER}, None),
    ('POST', '/api/v1/auth/login', {'email': MARKER+'@example.invalid'}, None),
    ('POST', '/api/v1/auth/link/google/confirm', {'verificationId': MARKER+'!'}, None),
    ('GET', '/api/v1/search?q=fixture&team_id='+MARKER, None, None),
    ('PATCH', '/api/v1/people/'+MARKER, {'display_name': 'fixture', 'aliases': []}, None),
    ('POST', '/api/v1/auth/login', None, '{"password":"'+MARKER+'","email":'),
    ('POST', '/api/v1/auth/login', {'email': 'fixture@example.invalid', 'password': {'private': '\ud800'}}, None),
    ('POST', '/api/v1/action-items', {'query': MARKER, 'item': {'task': {'private': MARKER}}}, None),
    ('POST', '/api/v1/auth/signup', {'unexpected': {'private': MARKER, 'padding': 'x' * 100_000}}, None),
]


@pytest.mark.parametrize('method,path,body,raw', CASES, ids=[
    'password-object', 'missing-email', 'missing-password', 'verification-id',
    'private-query', 'private-path', 'invalid-json', 'invalid-unicode',
    'nested-private-document', 'bounded-large-invalid-body',
])
def test_validation_response_is_bounded_generic_and_input_free(app_modules, monkeypatch, method, path, body, raw):
    main, auth, db, _ = app_modules
    monkeypatch.setattr(main, '_require_user', lambda *args: pytest.fail('Invalid input reached protected endpoint'))
    monkeypatch.setattr(auth, 'login', lambda *args: pytest.fail('Invalid input reached login'))
    monkeypatch.setattr(auth, 'signup', lambda *args: pytest.fail('Invalid input reached signup'))
    monkeypatch.setattr(auth.http_requests.sessions.Session, 'request', lambda *args, **kwargs: pytest.fail('Remote HTTP is forbidden'))
    with db.get_connection() as connection:
        before = '\n'.join(connection.iterdump())
    content = raw.encode() if raw is not None else json.dumps(body).encode() if body is not None else None
    response = TestClient(main.app, raise_server_exceptions=False).request(method, path,
        content=content, headers={'Content-Type': 'application/json'})
    assert response.status_code == 422
    assert MARKER not in response.text, 'Submitted input was reflected'
    assert len(response.content) < 512, 'Validation output grew with invalid input'
    detail = response.json()['detail']
    assert isinstance(detail, list) and len(detail) == 1
    assert set(detail[0]) == {'loc', 'msg', 'type'}
    assert detail[0]['loc'] == ['request']
    assert isinstance(detail[0]['msg'], str) and detail[0]['msg']
    assert response.headers.get('cache-control') == 'no-store'
    with db.get_connection() as connection:
        assert '\n'.join(connection.iterdump()) == before


@pytest.mark.parametrize('action,status', [('login', 401), ('signup', 400)])
def test_handled_business_errors_keep_existing_message(app_modules, monkeypatch, action, status):
    main, auth, _, _ = app_modules
    def denied(*args):
        raise auth.AuthError('기존 인증 실패 안내')
    monkeypatch.setattr(auth, action, denied)
    response = TestClient(main.app).post('/api/v1/auth/'+action,
        json={'email': 'fixture@example.invalid', 'password': 'fixture-password'})
    assert response.status_code == status and response.json() == {'detail': '기존 인증 실패 안내'}


def test_success_response_and_cors_remain_unchanged(app_modules, monkeypatch):
    main, auth, _, _ = app_modules
    identity = {'id': 1, 'email': 'fixture@example.invalid'}
    monkeypatch.setattr(auth, 'get_current_user', lambda *args: identity)
    origin = main.FRONTEND_ORIGINS[0]
    response = TestClient(main.app).get('/api/v1/auth/me', headers={'Origin': origin})
    assert response.status_code == 200 and response.json() == identity
    assert response.headers['access-control-allow-origin'] == origin
