"""Malformed local entries must not stall or corrupt credential coordination."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

sys.path.insert(0,str(Path(__file__).parents[1]))


def lock_path(database):
    import runtime_locks
    fd=runtime_locks.try_lock(database,'fixture');runtime_locks.release(fd)
    return next(runtime_locks.root_for(database).glob('*.lock'))


def test_regular_private_lock_still_excludes_and_releases(tmp_path):
    import runtime_locks as locks
    database=str(tmp_path/'app.db');fd=locks.try_lock(database,'fixture')
    try:
        assert fd is not None and not os.get_inheritable(fd)
        assert locks.try_lock(database,'fixture') is None
    finally:locks.release(fd)
    again=locks.try_lock(database,'fixture');assert again is not None;locks.release(again)


def test_hardlinked_lock_refused_without_modifying_target(tmp_path):
    import runtime_locks as locks
    database=str(tmp_path/'app.db');path=lock_path(database);path.unlink()
    target=tmp_path/'outside';target.write_bytes(b'');target.chmod(0o600)
    os.link(target,path)
    with pytest.raises(OSError):locks.try_lock(database,'fixture')
    assert target.read_bytes()==path.read_bytes()==b''


@pytest.mark.skipif(os.name!='posix',reason='POSIX file permission bits')
def test_shared_lock_refused_before_initial_write(tmp_path):
    import runtime_locks as locks
    database=str(tmp_path/'app.db');path=lock_path(database);path.write_bytes(b'');path.chmod(0o640)
    with pytest.raises(OSError):locks.try_lock(database,'fixture')
    assert path.read_bytes()==b''


@pytest.fixture
def recovery_context(tmp_path,monkeypatch):
    from cryptography.fernet import Fernet
    import refresh_recovery as recovery
    monkeypatch.setenv('TOKEN_ENCRYPTION_KEY',Fernet.generate_key().decode())
    return recovery.context(str(tmp_path/'app.db'),1,'github',{'fixture':'snapshot'})


def test_hardlinked_recovery_refused_without_changing_ciphertext(recovery_context,tmp_path):
    import refresh_recovery as recovery
    recovery.started(recovery_context);path=Path(recovery_context['path']);before=path.read_bytes()
    os.link(path,tmp_path/'other-link')
    with pytest.raises(recovery.RecoveryError):recovery.read(recovery_context)
    assert path.read_bytes()==before


def test_normal_encrypted_recovery_lifecycle(recovery_context):
    import refresh_recovery as recovery
    path=Path(recovery_context['path']);assert recovery.read(recovery_context) is None
    recovery.started(recovery_context);assert recovery.read(recovery_context)['state']=='inflight'
    recovery.received(recovery_context,'synthetic-access','synthetic-refresh')
    assert recovery.read(recovery_context)['state']=='received'
    assert b'synthetic-access' not in path.read_bytes()
    recovery.discard(recovery_context);assert not path.exists()


@pytest.mark.skipif(os.name!='posix',reason='POSIX FIFO and symlink behavior')
@pytest.mark.parametrize('operation',['lock','recovery'])
@pytest.mark.parametrize('kind',['fifo','symlink'])
def test_special_file_rejection_is_bounded_in_real_process(tmp_path,recovery_context,operation,kind):
    import refresh_recovery as recovery
    database=recovery_context['database']
    path=lock_path(database) if operation=='lock' else Path(recovery_context['path'])
    if path.exists():path.unlink()
    if kind=='fifo':os.mkfifo(path,0o600)
    else:
        target=tmp_path/'other-file';target.write_bytes(b'unchanged');target.chmod(0o600);path.symlink_to(target)
    code='''import json,sys
sys.path.insert(0,sys.argv[1])
import runtime_locks,refresh_recovery
try:
 if sys.argv[2]=='lock':
  fd=runtime_locks.try_lock(sys.argv[3],'fixture')
  if fd is not None:runtime_locks.release(fd)
 else:refresh_recovery.read(json.loads(sys.argv[4]))
except (OSError,refresh_recovery.RecoveryError):sys.exit(0)
sys.exit(9)
'''
    started=time.monotonic()
    result=subprocess.run([sys.executable,'-E','-B','-c',code,str(Path(__file__).parents[1]),operation,database,json.dumps(recovery_context)],capture_output=True,timeout=4)
    assert result.returncode==0 and time.monotonic()-started<4
    if kind=='symlink':assert target.read_bytes()==b'unchanged'


@pytest.mark.skipif(os.name!='posix',reason='POSIX owner and permission checks')
def test_recovery_with_shared_permissions_is_rejected(recovery_context):
    import refresh_recovery as recovery
    recovery.started(recovery_context);path=Path(recovery_context['path']);path.chmod(0o644)
    with pytest.raises(recovery.RecoveryError):recovery.read(recovery_context)


@pytest.mark.skipif(os.name!='posix',reason='POSIX owner identity')
def test_wrong_file_owner_is_rejected(tmp_path,monkeypatch):
    import runtime_locks as locks
    path=tmp_path/'file';path.write_bytes(b'');path.chmod(0o600);info=path.stat()
    monkeypatch.setattr(locks.os,'getuid',lambda:info.st_uid+1)
    assert locks.is_private_regular_file(info) is False


def test_refused_recovery_prevents_provider_exchange_and_keeps_credentials(app_modules,monkeypatch,tmp_path):
    from cryptography.fernet import Fernet
    import refresh_recovery as recovery
    _,auth,db,_=app_modules
    monkeypatch.setenv('TOKEN_ENCRYPTION_KEY',Fernet.generate_key().decode())
    db.link_account(1,'github','fixture',access_token='old-access',refresh_token='old-refresh')
    auth.OAUTH_PROVIDERS['github'].update(client_id='fixture',client_secret='fixture')
    before=db.get_refresh_snapshot(1,'github');ctx=recovery.context(db.DB_PATH,1,'github',before)
    recovery.started(ctx);path=Path(ctx['path']);cipher=path.read_bytes();os.link(path,tmp_path/'other-link')
    monkeypatch.setattr(auth,'_request_refreshed_tokens',lambda *a,**k:pytest.fail('Unsafe recovery must not exchange a token'))
    assert auth.refresh_provider_access_token(1,'github') is None
    assert db.get_refresh_snapshot(1,'github')==before and path.read_bytes()==cipher
