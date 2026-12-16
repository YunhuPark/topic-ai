import json
from pathlib import Path
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

import pytest
import requests

sys.path.insert(0,str(Path(__file__).parents[1]))


@pytest.fixture
def linked(app_modules,monkeypatch):
    fernet=pytest.importorskip('cryptography.fernet');_,auth,db,_=app_modules
    key=fernet.Fernet.generate_key().decode();monkeypatch.setenv('TOKEN_ENCRYPTION_KEY',key)
    db.link_account(1,'github','fixture-user',access_token='old-access',refresh_token='old-refresh')
    auth.OAUTH_PROVIDERS['github'].update(client_id='fixture-client',client_secret='fixture-secret')
    return auth,db,key


def context(db,uid=1,provider='github'):
    import refresh_recovery
    return refresh_recovery.context(db.DB_PATH,uid,provider,db.get_refresh_snapshot(1,'github'))


def test_received_pair_survives_temporary_compare_and_swap_failure_without_second_exchange(linked,monkeypatch):
    auth,db,_=linked;calls=[];save=db.save_refresh_if_unchanged;attempts=[]
    def exchange(*a,**kw):calls.append(1);return 'new-access','new-refresh'
    def busy(*a,**kw):
        attempts.append(1)
        return False if len(attempts)==1 else save(*a,**kw)
    monkeypatch.setattr(auth,'_request_refreshed_tokens',exchange);monkeypatch.setattr(db,'save_refresh_if_unchanged',busy)
    assert auth.refresh_provider_access_token(1,'github') is None
    assert auth.refresh_provider_access_token(1,'github')=='new-access'
    assert len(calls)==1 and db.get_linked_refresh_token(1,'github')=='new-refresh'


def test_ambiguous_read_failure_keeps_data_and_blocks_blind_retry(linked,monkeypatch):
    auth,db,_=linked;calls=[];before=db.get_refresh_snapshot(1,'github')
    def post(*a,**kw):calls.append(1);raise requests.ReadTimeout('synthetic private detail')
    monkeypatch.setattr(auth.http_requests,'post',post)
    assert auth.refresh_provider_access_token(1,'github') is None
    assert auth.refresh_provider_access_token(1,'github') is None
    assert len(calls)==1 and db.get_refresh_snapshot(1,'github')==before


def test_http_worker_received_pair_survives_lost_parent_result(linked,monkeypatch):
    import http_deadline
    auth,db,_=linked;calls=[]
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']));calls.append(1)
            body=b'{"access_token":"new-access","refresh_token":"new-refresh"}'
            self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
        def log_message(self,*a):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    auth.OAUTH_PROVIDERS['github']['token_url']=f'http://127.0.0.1:{server.server_port}/token';run=http_deadline._run_worker
    def lost_result(*a,**kw):run(*a,**kw);raise requests.ConnectionError('synthetic IPC loss')
    monkeypatch.setattr(http_deadline,'_run_worker',lost_result)
    try:
        assert auth.refresh_provider_access_token(1,'github')=='new-access'
        assert len(calls)==1 and db.get_linked_refresh_token(1,'github')=='new-refresh'
    finally:server.shutdown();server.server_close();thread.join(3)


def test_confirmed_connect_timeout_allows_later_attempt(linked,monkeypatch):
    auth,db,_=linked;calls=[]
    def post(*a,**kw):calls.append(1);raise requests.ConnectTimeout('synthetic connect timeout')
    monkeypatch.setattr(auth.http_requests,'post',post)
    assert auth.refresh_provider_access_token(1,'github') is None
    assert auth.refresh_provider_access_token(1,'github') is None
    assert len(calls)==2 and db.get_linked_refresh_token(1,'github')=='old-refresh'


def test_staged_pair_is_encrypted_and_recovers_without_network(linked,monkeypatch):
    import refresh_recovery
    auth,db,key=linked;ctx=context(db);refresh_recovery.started(ctx);refresh_recovery.received(ctx,'new-access','new-refresh')
    path=Path(ctx['path']);cipher=path.read_bytes()
    assert b'new-access' not in cipher and b'new-refresh' not in cipher and b'old-refresh' not in cipher
    assert ctx['key']!=key
    monkeypatch.setattr(auth,'_request_refreshed_tokens',lambda *a,**k:pytest.fail('Use durable received pair'))
    assert auth.refresh_provider_access_token(1,'github')=='new-access'
    assert not path.exists() and db.get_linked_refresh_token(1,'github')=='new-refresh'


def test_relink_does_not_restore_old_staged_pair(linked,monkeypatch):
    import refresh_recovery
    auth,db,_=linked;ctx=context(db);refresh_recovery.received(ctx,'stale-access','stale-refresh')
    db.link_account(1,'github','replacement-user',access_token='replacement-access',refresh_token='replacement-refresh')
    monkeypatch.setattr(auth,'_request_refreshed_tokens',lambda *a,**k:('fresh-access','fresh-refresh'))
    assert auth.refresh_provider_access_token(1,'github')=='fresh-access'
    assert db.get_linked_refresh_token(1,'github')=='fresh-refresh'


def test_unlink_cannot_be_resurrected_by_staged_pair(linked):
    import refresh_recovery
    auth,db,_=linked;ctx=context(db);refresh_recovery.received(ctx,'stale-access','stale-refresh')
    db.unlink_account(1,'github')
    assert auth.refresh_provider_access_token(1,'github') is None and db.get_refresh_snapshot(1,'github') is None


def test_corrupt_recovery_record_fails_closed_without_network(linked,monkeypatch):
    import refresh_recovery
    auth,db,_=linked;ctx=context(db);refresh_recovery.started(ctx);before=db.get_refresh_snapshot(1,'github')
    Path(ctx['path']).write_bytes(b'synthetic-corrupt-record')
    monkeypatch.setattr(auth,'_request_refreshed_tokens',lambda *a,**k:pytest.fail('Corrupt record must block retry'))
    assert auth.refresh_provider_access_token(1,'github') is None and db.get_refresh_snapshot(1,'github')==before


def test_scoped_keys_and_paths_do_not_mix_accounts_or_providers(linked):
    _,db,key=linked;first=context(db);second=context(db,2);third=context(db,1,'gitlab')
    assert len({x['key'] for x in [first,second,third]})==3
    assert len({x['path'] for x in [first,second,third]})==3
    assert all(x['key']!=key and 'old-refresh' not in x['path'] for x in [first,second,third])


@pytest.mark.parametrize('access,refresh',[(True,'new'),('ok',{}),('bad\r\ntoken','new'),('enc:v1:fake','new')])
def test_invalid_recovery_credentials_are_never_journaled(linked,access,refresh):
    import refresh_recovery
    _,db,_=linked;ctx=context(db)
    with pytest.raises(ValueError):refresh_recovery.received(ctx,access,refresh)
    assert not Path(ctx['path']).exists()


def test_committed_pair_leftover_record_does_not_restore_older_binding(linked,monkeypatch):
    import refresh_recovery
    auth,db,_=linked;ctx=context(db);refresh_recovery.received(ctx,'new-access','new-refresh')
    db.update_tokens(1,'github','new-access','new-refresh')
    monkeypatch.setattr(auth,'_request_refreshed_tokens',lambda *a,**k:('newer-access','newer-refresh'))
    assert auth.refresh_provider_access_token(1,'github',failed_access_token='new-access')=='newer-access'
    assert db.get_linked_refresh_token(1,'github')=='newer-refresh'


def test_provider_consumes_then_closes_socket_without_response_is_not_retried(linked):
    auth,db,_=linked;calls=[];before=db.get_refresh_snapshot(1,'github')
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']));calls.append(1);self.close_connection=True
        def log_message(self,*a):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    auth.OAUTH_PROVIDERS['github']['token_url']=f'http://127.0.0.1:{server.server_port}/token'
    try:
        assert auth.refresh_provider_access_token(1,'github') is None
        assert auth.refresh_provider_access_token(1,'github') is None
        assert len(calls)==1 and db.get_refresh_snapshot(1,'github')==before
    finally:server.shutdown();server.server_close();thread.join(3)


def test_encrypted_received_record_survives_writer_process_exit(linked,monkeypatch,tmp_path):
    import os,subprocess,refresh_recovery
    auth,db,_=linked;ctx=context(db);script=tmp_path/'record.py'
    script.write_text('import sys,json,os\nsys.path.insert(0,'+repr(str(Path(__file__).parents[1]))+')\nimport refresh_recovery\nctx=json.loads(sys.stdin.buffer.read())\nrefresh_recovery.started(ctx)\nrefresh_recovery.received(ctx,"new-access","new-refresh")\nos._exit(0)\n')
    env={k:v for k,v in os.environ.items() if k!='TOKEN_ENCRYPTION_KEY'}
    subprocess.run([sys.executable,'-E','-B',str(script)],input=json.dumps(ctx).encode(),stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,env=env,timeout=8,check=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    monkeypatch.setattr(auth,'_request_refreshed_tokens',lambda *a,**k:pytest.fail('Recovery must not issue another refresh'))
    assert auth.refresh_provider_access_token(1,'github')=='new-access'
    assert db.get_linked_refresh_token(1,'github')=='new-refresh' and not Path(ctx['path']).exists()
