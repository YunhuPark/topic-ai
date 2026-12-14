"""OAuth admission and replay regression tests; isolated SQLite, no providers."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import threading

import pytest
from fastapi.testclient import TestClient


def limits(db, monkeypatch, *, anonymous=2, linked=4, owner=2):
    monkeypatch.setattr(db, 'OAUTH_ANONYMOUS_STATE_LIMIT', anonymous, raising=False)
    monkeypatch.setattr(db, 'OAUTH_LINKED_STATE_LIMIT', linked, raising=False)
    monkeypatch.setattr(db, 'OAUTH_OWNER_PROVIDER_STATE_LIMIT', owner, raising=False)


def test_anonymous_states_are_bounded_without_evicting_existing_requests(app_modules, monkeypatch):
    _, _, db, _ = app_modules
    limits(db, monkeypatch)
    first = db.create_oauth_state(0, 'google_login')
    second = db.create_oauth_state(0, 'kakao_login')
    with pytest.raises(RuntimeError, match='OAuth'):
        db.create_oauth_state(0, 'google_login')
    assert db.consume_oauth_state(first) == {'user_id': 0, 'provider': 'google_login'}
    fresh = db.create_oauth_state(0, 'google_login')
    assert db.consume_oauth_state(fresh) is not None
    assert db.consume_oauth_state(second) == {'user_id': 0, 'provider': 'kakao_login'}


def test_anonymous_pool_cannot_fill_authenticated_link_pool(app_modules, monkeypatch):
    _, _, db, _ = app_modules
    limits(db, monkeypatch, linked=1)
    db.create_oauth_state(0, 'google_login')
    db.create_oauth_state(0, 'google_login')
    linked = db.create_oauth_state(1, 'github')
    with pytest.raises(RuntimeError, match='OAuth'):
        db.create_oauth_state(2, 'notion')
    assert db.consume_oauth_state(linked)['user_id'] == 1


def test_owner_provider_limit_does_not_block_other_provider_or_owner(app_modules, monkeypatch):
    _, _, db, _ = app_modules
    limits(db, monkeypatch)
    db.create_oauth_state(1, 'github')
    db.create_oauth_state(1, 'github')
    with pytest.raises(RuntimeError, match='OAuth'):
        db.create_oauth_state(1, 'github')
    assert db.create_oauth_state(1, 'slack')
    assert db.create_oauth_state(2, 'github')


def test_expired_rows_release_capacity_without_removing_live_rows(app_modules, monkeypatch):
    _, _, db, _ = app_modules
    limits(db, monkeypatch)
    live = db.create_oauth_state(0, 'google_login')
    expired = (datetime.now(timezone.utc) - timedelta(seconds=db.OAUTH_STATE_TTL_SECONDS + 1)).isoformat()
    with db.get_connection() as conn:
        conn.execute('INSERT INTO oauth_states VALUES(?,?,?,?)', ('expired-fixture', 0, 'google_login', expired))
    assert db.create_oauth_state(0, 'google_login')
    assert db.consume_oauth_state('expired-fixture') is None
    assert db.consume_oauth_state(live) is not None


def test_concurrent_admission_respects_cap(app_modules, monkeypatch):
    _, _, db, _ = app_modules
    limits(db, monkeypatch)
    def issue(_):
        try:
            return db.create_oauth_state(0, 'google_login')
        except RuntimeError:
            return None
    with ThreadPoolExecutor(max_workers=8) as pool:
        issued = list(pool.map(issue, range(8)))
    assert len([state for state in issued if state]) == 2


def test_concurrent_callback_consumes_state_only_once(app_modules, monkeypatch):
    _, _, db, _ = app_modules
    state = db.create_oauth_state(1, 'github')
    original = db.get_connection
    rendezvous = threading.Barrier(2)
    class Cursor:
        def __init__(self, wrapped): self.wrapped = wrapped
        def fetchone(self):
            row = self.wrapped.fetchone()
            try:
                rendezvous.wait(timeout=.25)
            except threading.BrokenBarrierError:
                pass
            return row
    class Connection:
        def __init__(self): self.wrapped = original()
        def execute(self, sql, *args):
            cursor = self.wrapped.execute(sql, *args)
            if sql.lstrip().upper().startswith('SELECT') and 'FROM oauth_states WHERE state' in sql:
                return Cursor(cursor)
            return cursor
        def __getattr__(self, name): return getattr(self.wrapped, name)
    monkeypatch.setattr(db, 'get_connection', Connection)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: db.consume_oauth_state(state), range(2)))
    assert len([item for item in results if item is not None]) == 1


def test_saturated_public_start_returns_retryable_429_without_provider_calls(app_modules, monkeypatch):
    main, auth, db, _ = app_modules
    limits(db, monkeypatch, anonymous=1)
    existing = db.create_oauth_state(0, 'google_login')
    monkeypatch.setattr(auth.http_requests, 'get', lambda *a, **k: pytest.fail('No provider call allowed'))
    monkeypatch.setattr(auth.http_requests, 'post', lambda *a, **k: pytest.fail('No provider call allowed'))
    with TestClient(main.app, raise_server_exceptions=False) as client:
        response = client.get('/api/v1/auth/google/start')
    assert response.status_code == 429
    assert response.headers['Retry-After'] == str(db.OAUTH_STATE_TTL_SECONDS)
    assert response.headers['Cache-Control'] == 'no-store'
    assert 'authorizeUrl' not in response.json()
    assert db.consume_oauth_state(existing) is not None
