import multiprocessing
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

import pytest
from refresh_race_fixtures import refresh_child,hold_lock


@pytest.fixture
def linked(app_modules,monkeypatch):
    _,auth,db,_=app_modules;monkeypatch.delenv('TOKEN_ENCRYPTION_KEY',raising=False)
    db.link_account(1,'github','fixture-user',access_token='old-access',refresh_token='old-refresh')
    auth.OAUTH_PROVIDERS['github'].update(client_id='fixture-client',client_secret='fixture-secret')
    return auth,db


def test_concurrent_process_refresh_uses_rotating_token_only_once(linked):
    auth,db=linked;calls=[];mutex=threading.Lock()
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            with mutex:calls.append(1);number=len(calls)
            time.sleep(.3)
            body=b'{"access_token":"new-access","refresh_token":"new-refresh"}' if number==1 else b'{"error":"bad_refresh_token"}'
            self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    context=multiprocessing.get_context('spawn');barrier=context.Barrier(2);queue=context.Queue();processes=[]
    try:
        for _ in range(2):
            process=context.Process(target=refresh_child,args=(db.DB_PATH,f'http://127.0.0.1:{server.server_port}/token',barrier,queue));process.start();processes.append(process)
        results=[queue.get(timeout=20),queue.get(timeout=20)]
        for process in processes:process.join(5);assert process.exitcode==0
        assert results==['new-access','new-access'] and len(calls)==1
        assert db.get_linked_access_token(1,'github')=='new-access' and db.get_linked_refresh_token(1,'github')=='new-refresh'
    finally:
        for process in processes:
            if process.is_alive():process.kill();process.join(3)
            process.close()
        queue.close();server.shutdown();server.server_close();thread.join(3)


def test_unlink_during_refresh_cannot_return_or_resurrect_credentials(linked,monkeypatch):
    auth,db=linked
    def refresh(*a,**k):db.unlink_account(1,'github');return 'late-access','late-refresh'
    monkeypatch.setattr(auth,'_request_refreshed_tokens',refresh)
    assert auth.refresh_provider_access_token(1,'github') is None
    assert db.get_linked_access_token(1,'github') is None


def test_relink_during_refresh_cannot_be_overwritten(linked,monkeypatch):
    auth,db=linked
    def refresh(*a,**k):
        db.link_account(1,'github','replacement-user',access_token='replacement-access',refresh_token='replacement-refresh')
        return 'late-access','late-refresh'
    monkeypatch.setattr(auth,'_request_refreshed_tokens',refresh)
    assert auth.refresh_provider_access_token(1,'github') is None
    assert db.get_linked_access_token(1,'github')=='replacement-access'


def test_noncooperating_token_writer_wins_over_late_response(linked,monkeypatch):
    auth,db=linked
    def refresh(*a,**k):db.update_tokens(1,'github','winner-access','winner-refresh');return 'late-access','late-refresh'
    monkeypatch.setattr(auth,'_request_refreshed_tokens',refresh)
    assert auth.refresh_provider_access_token(1,'github')=='winner-access'
    assert db.get_linked_refresh_token(1,'github')=='winner-refresh'


def test_caller_with_stale_failed_token_reuses_new_stored_pair(linked,monkeypatch):
    auth,db=linked;db.update_tokens(1,'github','winner-access','winner-refresh')
    monkeypatch.setattr(auth,'_request_refreshed_tokens',lambda *a,**k:pytest.fail('Already refreshed; no second rotation'))
    assert auth.refresh_provider_access_token(1,'github',failed_access_token='old-access')=='winner-access'


def test_refresh_without_replacement_refresh_keeps_existing_token(linked,monkeypatch):
    auth,db=linked;monkeypatch.setattr(auth,'_request_refreshed_tokens',lambda *a,**k:('new-access',None))
    assert auth.refresh_provider_access_token(1,'github')=='new-access'
    assert db.get_linked_refresh_token(1,'github')=='old-refresh'


def test_compare_and_swap_refresh_stays_encrypted(linked,monkeypatch):
    fernet=pytest.importorskip('cryptography.fernet');auth,db=linked
    monkeypatch.setenv('TOKEN_ENCRYPTION_KEY',fernet.Fernet.generate_key().decode())
    db.link_account(1,'github','fixture-user',access_token='old-access',refresh_token='old-refresh')
    monkeypatch.setattr(auth,'_request_refreshed_tokens',lambda *a,**k:('new-access','new-refresh'))
    assert auth.refresh_provider_access_token(1,'github')=='new-access'
    snapshot=db.get_refresh_snapshot(1,'github')
    assert snapshot['access_token'].startswith('enc:v1:') and snapshot['refresh_token'].startswith('enc:v1:')
    assert db.get_linked_refresh_token(1,'github')=='new-refresh'


def test_runtime_lock_files_have_no_credentials_and_private_posix_permissions(tmp_path):
    import runtime_locks,os,stat
    path=str(tmp_path/'app.db');marker='synthetic-private-lock-marker'
    with runtime_locks.acquire(path,marker,deadline=time.monotonic()+1):
        root=runtime_locks.root_for(path);files=list(root.iterdir());assert len(files)==1
        assert marker not in files[0].name
        if os.name=='posix':
            assert stat.S_IMODE(root.stat().st_mode)==0o700
            assert stat.S_IMODE(files[0].stat().st_mode)==0o600
    assert files[0].read_bytes()==b'0'


def test_lock_is_released_by_operating_system_after_owner_crash(tmp_path):
    import runtime_locks
    ctx=multiprocessing.get_context('spawn');ready=ctx.Event();release=ctx.Event();path=str(tmp_path/'app.db')
    process=ctx.Process(target=hold_lock,args=(path,'fixture',ready,release,True));process.start()
    try:
        assert ready.wait(8);process.join(5);assert process.exitcode==0
        with runtime_locks.acquire(path,'fixture',deadline=time.monotonic()+1):pass
    finally:
        if process.is_alive():process.kill();process.join(3)
        process.close()


def test_lock_wait_is_bounded_without_stealing_live_owner(tmp_path):
    import runtime_locks
    ctx=multiprocessing.get_context('spawn');ready=ctx.Event();release=ctx.Event();path=str(tmp_path/'app.db')
    process=ctx.Process(target=hold_lock,args=(path,'fixture',ready,release));process.start()
    try:
        assert ready.wait(8);started=time.monotonic()
        with pytest.raises(TimeoutError):
            with runtime_locks.acquire(path,'fixture',deadline=started+.2):pytest.fail('Live lock stolen')
        assert time.monotonic()-started<1 and process.is_alive()
        with runtime_locks.acquire(path,'other-account',deadline=time.monotonic()+1):pass
    finally:
        release.set();process.join(5)
        if process.is_alive():process.kill();process.join(3)
        process.close()
