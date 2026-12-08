import importlib
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest


def reject(auth, email, password='fixture-wrong'):
    with pytest.raises(auth.AuthError) as error:
        auth.login(email, password)
    return str(error.value)


def rows(db):
    conn = db.get_connection()
    try:
        return [dict(r) for r in conn.execute('SELECT * FROM login_attempts ORDER BY bucket')]
    finally:
        conn.close()


def user(auth, db):
    auth.signup('known@example.com', 'fixture-password')
    conn = db.get_connection()
    try:
        return conn.execute('SELECT id FROM users WHERE email=?', ('known@example.com',)).fetchone()['id']
    finally:
        conn.close()


def test_unknown_spray_keeps_one_non_email_state(app_modules):
    _, auth, db, _ = app_modules
    for n in range(128):
        reject(auth, f'unknown-{n}@example.com')
    assert len(getattr(auth, '_login_attempts', {})) <= 1
    saved = rows(db)
    assert len(saved) == 1 and saved[0]['bucket'] == 0
    assert 'unknown-' not in repr(saved)


def test_unknown_spray_cannot_block_successful_registered_user(app_modules):
    _, auth, db, _ = app_modules
    expected = user(auth, db)
    for n in range(12):
        reject(auth, f'unknown-{n}@example.com')
    token, email = auth.login(' KNOWN@example.com ', 'fixture-password')
    assert email == 'known@example.com' and auth.verify_token(token)['sub'] == str(expected)
    assert all(r['bucket'] == 0 for r in rows(db))


def test_concurrent_requests_reserve_before_hashing(app_modules, monkeypatch):
    _, auth, db, _ = app_modules
    user(auth, db)
    calls = []; lock = threading.Lock(); five = threading.Event(); release = threading.Event()
    def verify(*args):
        with lock:
            calls.append(1)
            if len(calls) >= 5:
                five.set()
        assert release.wait(15)
        return False
    monkeypatch.setattr(auth.bcrypt, 'checkpw', verify)
    with ThreadPoolExecutor(max_workers=20) as pool:
        futures = [pool.submit(reject, auth, 'known@example.com') for _ in range(20)]
        try:
            assert five.wait(15)
            time.sleep(0.15)
            assert len(calls) == 5
        finally:
            release.set()
        for future in futures:
            future.result()
    assert len(calls) == 5 and rows(db)[0]['attempts'] == 5


def test_lock_survives_auth_reload_and_unknown_flood(app_modules):
    _, auth, db, _ = app_modules
    user(auth, db)
    for _ in range(5):
        reject(auth, 'known@example.com')
    importlib.reload(auth)
    for n in range(10):
        reject(auth, f'unknown-{n}@example.com')
    reject(auth, 'known@example.com', 'fixture-password')
    assert len(rows(db)) == 2


def test_expiry_recovers_and_success_clears_only_own_counter(app_modules, monkeypatch):
    _, auth, db, _ = app_modules
    user(auth, db)
    clock = [1000.0]
    monkeypatch.setattr(time, 'time', lambda: clock[0])
    for _ in range(5):
        reject(auth, 'known@example.com')
    reject(auth, 'known@example.com', 'fixture-password')
    clock[0] += 301
    reject(auth, 'unknown@example.com')
    assert [r['bucket'] for r in rows(db)] == [0]
    reject(auth, 'known@example.com')
    auth.login('known@example.com', 'fixture-password')
    assert [r['bucket'] for r in rows(db)] == [0]


def test_locked_and_unregistered_failures_share_public_message(app_modules):
    _, auth, db, _ = app_modules
    user(auth, db)
    unknown = reject(auth, 'unknown@example.com')
    for _ in range(5):
        assert reject(auth, 'known@example.com') == unknown
    assert reject(auth, 'known@example.com') == reject(auth, 'fresh-unknown@example.com') == unknown


def test_invalid_bcrypt_input_is_an_auth_failure(app_modules, monkeypatch):
    _, auth, db, _ = app_modules
    user(auth, db)
    def invalid(*args):
        raise ValueError('synthetic invalid bcrypt input')
    monkeypatch.setattr(auth.bcrypt, 'checkpw', invalid)
    reject(auth, 'known@example.com')
    assert rows(db)[0]['attempts'] == 1


def test_migration_idempotent_and_orphans_or_expired_entries_pruned(app_modules, monkeypatch):
    _, auth, db, _ = app_modules
    ident = user(auth, db)
    reject(auth, 'known@example.com')
    saved = rows(db)
    db.init_db(); db.init_db()
    assert rows(db) == saved
    conn = db.get_connection()
    try:
        conn.execute('DELETE FROM users WHERE id=?', (ident,));conn.commit()
    finally:
        conn.close()
    reject(auth, 'unknown@example.com')
    assert [r['bucket'] for r in rows(db)] == [0]


def test_separate_interpreters_share_admission_and_persist_lock(app_modules, tmp_path):
    _, auth, db, _ = app_modules
    ident = user(auth, db)
    backend = str(Path(__file__).parents[1])
    common = f'import sys,types;sys.path.insert(0,{backend!r});import db;assert db.DB_PATH=={db.DB_PATH!r};'
    script = common + f'print("admitted" if db.reserve_login_attempt({ident},5,300) is None else "blocked")'
    def attempt(_):
        result = subprocess.run([sys.executable, '-B', '-c', script], cwd=tmp_path, capture_output=True, text=True, timeout=45)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()
    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(attempt, range(8)))
    assert outcomes.count('admitted') == 5 and outcomes.count('blocked') == 3
    # No real .env/provider setup is needed in the independent login process.
    script = common + '''
sys.modules['dotenv']=types.SimpleNamespace(load_dotenv=lambda *a,**k:False)
import auth
try:
    auth.login('known@example.com','fixture-password')
except auth.AuthError:
    print('blocked')
else:
    raise AssertionError('restart lost active login admission state')
'''
    result = subprocess.run([sys.executable, '-B', '-c', script], cwd=tmp_path, capture_output=True, text=True, timeout=45)
    assert result.returncode == 0 and result.stdout.strip() == 'blocked', result.stderr
