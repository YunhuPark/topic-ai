"""Credential input boundaries using real bcrypt/SQLite and synthetic accounts."""
import json

import pytest
from fastapi.testclient import TestClient


BAD_PASSWORDS = ['x' * 73, '가' * 25, '😀' * 19, '\ud800' * 8, 'x' * 100_000]
BAD_EMAILS = ['x' * 255 + '@example.invalid', 'fixture\ud800@example.invalid']


def dump(db):
    with db.get_connection() as connection:
        return '\n'.join(connection.iterdump())


@pytest.mark.parametrize('password', BAD_PASSWORDS, ids=['ascii73', 'korean75bytes', 'emoji76bytes', 'invalid-unicode', 'oversized'])
def test_signup_bad_password_returns_controlled_error_without_writes(app_modules, password):
    main, _, db, _ = app_modules
    before = dump(db)
    response = TestClient(main.app, raise_server_exceptions=False).post('/api/v1/auth/signup',
        content=json.dumps({'email': 'fixture@example.invalid', 'password': password}).encode(),
        headers={'Content-Type': 'application/json'})
    assert response.status_code == 400
    assert response.headers['cache-control'] == 'no-store'
    assert 'detail' in response.json() and password not in response.text
    assert dump(db) == before


@pytest.mark.parametrize('email', BAD_EMAILS, ids=['oversized', 'invalid-unicode'])
def test_signup_bad_email_is_rejected_without_inserting_user(app_modules, email):
    main, _, db, _ = app_modules
    before = dump(db)
    response = TestClient(main.app, raise_server_exceptions=False).post('/api/v1/auth/signup',
        content=json.dumps({'email': email, 'password': 'fixture-password'}).encode(),
        headers={'Content-Type': 'application/json'})
    assert response.status_code == 400 and dump(db) == before


@pytest.mark.parametrize('email,password',
    [('fixture@example.invalid', value) for value in BAD_PASSWORDS]
    + [(value, 'fixture-password') for value in BAD_EMAILS],
    ids=['ascii73', 'korean75bytes', 'emoji76bytes', 'invalid-password-unicode', 'oversized-password', 'oversized-email', 'invalid-email-unicode'])
def test_login_invalid_input_stops_before_database_and_bcrypt(app_modules, monkeypatch, email, password):
    _, auth, db, _ = app_modules
    before = dump(db)
    monkeypatch.setattr(auth, 'get_connection', lambda: pytest.fail('Invalid input reached account lookup'))
    monkeypatch.setattr(auth.bcrypt, 'checkpw', lambda *args: pytest.fail('Invalid input reached bcrypt'))
    with pytest.raises(auth.AuthError) as error:
        auth.login(email, password)
    assert str(error.value) == auth.LOGIN_FAILURE_MESSAGE
    assert dump(db) == before


@pytest.mark.parametrize('password', ['x' * 8, 'x' * 72, '가' * 24, '😀' * 18],
                         ids=['existing-minimum', 'ascii72', 'korean72bytes', 'emoji72bytes'])
def test_valid_password_boundaries_keep_real_signup_and_login(app_modules, password):
    _, auth, db, _ = app_modules
    token, email = auth.signup(' Fixture@Example.Invalid ', password)
    assert email == 'fixture@example.invalid'
    issued = auth.verify_token(token)
    again, login_email = auth.login(' FIXTURE@example.invalid ', password)
    assert login_email == email and auth.verify_token(again)['sub'] == issued['sub']
    with db.get_connection() as connection:
        assert connection.execute('select count(*) from users').fetchone()[0] == 1
        assert connection.execute('select count(*) from login_attempts').fetchone()[0] == 0
