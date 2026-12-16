"""Real auth/SQLite/routes with synthetic Google traffic only."""
import base64
import concurrent.futures
import hashlib
import json
import time
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest


class Response:
    def __init__(self, body=None, status=200, raw=None):
        self.status_code=status
        self.headers={}
        self.content=raw if raw is not None else json.dumps(body).encode()
        self.closed=False
    def iter_content(self, chunk_size=8192):
        for pos in range(0,len(self.content),chunk_size):yield self.content[pos:pos+chunk_size]
    def close(self):self.closed=True


@pytest.fixture
def flow(app_modules,monkeypatch):
    main,auth,db,rag=app_modules
    with db.get_connection() as c:
        for uid in (1,2):c.execute('insert into users(id,email,password_hash,created_at) values(?,?,?,?)',(uid,f'owner{uid}@example.invalid','synthetic-hash','2026-12-10'))
    db.link_account(1,'google','fixture@example.invalid',access_token='old-synthetic-refresh')
    calls=[]
    data={'code':{'access_token':'synthetic-access','refresh_token':'new-synthetic-refresh','scope':auth.GOOGLE_DRIVE_SCOPE},
          'refresh':{'access_token':'refreshed-synthetic-access','scope':auth.GOOGLE_DRIVE_SCOPE},
          'identity':{'email':'fixture@example.invalid','email_verified':True,'sub':'synthetic-subject'},'drive':{'files':[]}}
    def post(url,**kwargs):
        assert url=='https://oauth2.googleapis.com/token' and kwargs['allow_redirects'] is False
        assert kwargs['timeout']==10 and kwargs.get('stream') is True
        grant=kwargs['data']['grant_type'];calls.append((grant,kwargs))
        return Response(data['code' if grant=='authorization_code' else 'refresh'])
    def get(url,**kwargs):
        assert kwargs['allow_redirects'] is False and kwargs['timeout']==10 and kwargs.get('stream') is True
        assert kwargs['headers']['Authorization']=='Bearer refreshed-synthetic-access'
        calls.append((url,kwargs))
        if url==auth.GOOGLE_USERINFO_URL:return Response(data['identity'])
        assert url=='https://www.googleapis.com/drive/v3/files'
        assert kwargs['params']['fields']=='files(id)' and kwargs['params']['pageSize']==1
        return Response(data['drive'])
    monkeypatch.setattr(auth.http_requests,'post',post)
    monkeypatch.setattr(auth.http_requests,'get',get)
    monkeypatch.setattr(auth,'_sync_after_link_background',lambda *a:pytest.fail('verification must never start sync'))
    monkeypatch.setattr(auth.http_requests.sessions.Session,'request',lambda *a,**k:pytest.fail('unexpected real HTTP'))
    yield SimpleNamespace(main=main,auth=auth,db=db,rag=rag,data=data,calls=calls)
    if hasattr(auth,'_google_link_store'):auth._google_link_store.close()


def dump(db):
    with db.get_connection() as c:return '\n'.join(c.iterdump())


def begin(f):
    return parse_qs(urlsplit(f.auth.get_google_authorize_url(1)).query)


def verify(f):
    return f.auth.complete_google_link('synthetic-code',begin(f)['state'][0])


def test_start_is_ram_only_and_uses_pkce(flow):
    before=dump(flow.db);params=begin(flow)
    assert dump(flow.db)==before
    assert params['access_type']==['offline'] and params['code_challenge_method']==['S256']
    assert len(params['code_challenge'][0])==43


def test_callback_validates_without_saving_or_leaking_tokens(flow):
    before=dump(flow.db);params=begin(flow)
    result=flow.auth.complete_google_link('synthetic-code',params['state'][0])
    assert result['ok'] and result['state']=='verified_pending_save' and result['expiresIn']==180
    assert dump(flow.db)==before and flow.db.get_linked_access_token(1,'google')=='old-synthetic-refresh'
    payload=json.dumps(result)
    assert 'synthetic-refresh' not in payload and 'synthetic-access' not in payload
    assert [entry[0] for entry in flow.calls][:2]==['authorization_code','refresh_token']
    verifier=flow.calls[0][1]['data']['code_verifier']
    assert base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')==params['code_challenge'][0]
    assert len(flow.calls)==4


@pytest.mark.parametrize('case',['no_refresh','scope_missing','scope_write','refresh_scope_write','wrong_email','unverified','no_subject','bad_refresh'])
def test_failed_verification_preserves_connection(flow,case):
    before=dump(flow.db)
    if case=='no_refresh':flow.data['code'].pop('refresh_token')
    elif case=='scope_missing':flow.data['code'].pop('scope')
    elif case=='scope_write':flow.data['code']['scope']+=' https://www.googleapis.com/auth/drive'
    elif case=='refresh_scope_write':flow.data['refresh']['scope']+=' https://www.googleapis.com/auth/drive'
    elif case=='wrong_email':flow.data['identity']['email']='wrong@example.invalid'
    elif case=='unverified':flow.data['identity']['email_verified']=False
    elif case=='no_subject':flow.data['identity'].pop('sub')
    else:flow.data['refresh']={'error':'invalid_grant','error_description':'new-synthetic-refresh'}
    result=verify(flow)
    assert result['ok'] is False and 'synthetic-refresh' not in json.dumps(result)
    assert dump(flow.db)==before


def test_callback_replay_does_not_exchange_again(flow):
    state=begin(flow)['state'][0]
    assert flow.auth.complete_google_link('synthetic-code',state)['ok']
    calls=len(flow.calls)
    assert not flow.auth.complete_google_link('synthetic-code',state)['ok'] and len(flow.calls)==calls


def test_only_separate_owner_confirmation_can_save_once(flow):
    result=verify(flow);ticket=result['verificationId']
    with pytest.raises(flow.auth.AuthError):flow.auth.confirm_google_link(2,ticket)
    assert flow.db.get_linked_access_token(1,'google')=='old-synthetic-refresh'
    saved=flow.auth.confirm_google_link(1,ticket)
    assert saved['ok'] and saved['state']=='saved' and saved['indexingHeld']
    assert flow.db.get_linked_access_token(1,'google')=='new-synthetic-refresh'
    with pytest.raises(flow.auth.AuthError):flow.auth.confirm_google_link(1,ticket)


@pytest.mark.parametrize('change',['unlink','replace','hold_removed'])
def test_changed_connection_or_missing_hold_rejects_confirmation(flow,monkeypatch,change):
    import sync_policy
    ticket=verify(flow)['verificationId']
    if change=='unlink':flow.db.unlink_account(1,'google')
    elif change=='replace':flow.db.link_account(1,'google','fixture@example.invalid',access_token='replacement-synthetic')
    else:monkeypatch.setattr(sync_policy,'is_indexing_held',lambda *_:False)
    before=dump(flow.db)
    with pytest.raises(flow.auth.AuthError):flow.auth.confirm_google_link(1,ticket)
    assert dump(flow.db)==before


def test_cancel_and_new_attempt_discard_old_candidate(flow):
    ticket=verify(flow)['verificationId']
    flow.auth.cancel_google_link(2,ticket)  # wrong owner cannot discard
    assert flow.auth.confirm_google_link(1,ticket)['ok']
    ticket=verify(flow)['verificationId'];flow.auth.cancel_google_link(1,ticket)
    with pytest.raises(flow.auth.AuthError):flow.auth.confirm_google_link(1,ticket)
    ticket=verify(flow)['verificationId'];begin(flow)
    with pytest.raises(flow.auth.AuthError):flow.auth.confirm_google_link(1,ticket)


def test_confirmation_is_one_use_under_concurrency(flow):
    ticket=verify(flow)['verificationId']
    def confirm(_):
        try:return flow.auth.confirm_google_link(1,ticket)['ok']
        except flow.auth.AuthError:return False
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(confirm,range(4))).count(True)==1


def test_store_failure_does_not_retain_candidate_or_change_db(flow,monkeypatch):
    ticket=verify(flow)['verificationId'];before=dump(flow.db)
    monkeypatch.setattr(flow.db,'save_verified_google_link',lambda *a:(_ for _ in ()).throw(RuntimeError('new-synthetic-refresh')))
    with pytest.raises(flow.auth.AuthError) as error:flow.auth.confirm_google_link(1,ticket)
    assert 'synthetic' not in str(error.value) and dump(flow.db)==before
    with pytest.raises(flow.auth.AuthError):flow.auth.confirm_google_link(1,ticket)


@pytest.mark.parametrize('status,raw',[(307,None),(200,b'x'*32769),(200,b'not-json')])
def test_bad_http_response_is_closed_and_generic(flow,monkeypatch,status,raw):
    response=Response(flow.data['code'],status=status,raw=raw)
    monkeypatch.setattr(flow.auth.http_requests,'post',lambda *a,**k:response)
    before=dump(flow.db);result=verify(flow)
    assert not result['ok'] and response.closed and dump(flow.db)==before


def test_confirmation_and_cancel_routes_require_login(flow):
    from fastapi.testclient import TestClient
    with TestClient(flow.main.app) as client:
        for path in ('confirm','cancel'):
            assert client.post('/api/v1/auth/link/google/'+path,json={'verificationId':'x'*43}).status_code==401


def test_no_store_callback_headers_and_no_tokens_in_html(flow):
    state=begin(flow)['state'][0]
    response=flow.main.link_google_callback('synthetic-code',state)
    assert response.headers['cache-control']=='no-store'
    assert response.headers['referrer-policy']=='no-referrer'
    assert "script-src 'nonce-" in response.headers['content-security-policy']
    assert b'verified_pending_save' in response.body and b'new-synthetic-refresh' not in response.body


def test_start_response_is_not_cacheable_and_does_not_write_db(flow):
    from fastapi.testclient import TestClient
    before=dump(flow.db)
    with TestClient(flow.main.app) as client:
        response=client.get('/api/v1/auth/link/google/start',headers={'Authorization':'Bearer '+flow.auth._issue_token(1,'owner1@example.invalid')})
        assert response.status_code==200 and response.headers['cache-control']=='no-store'
    assert dump(flow.db)==before


def test_slow_stream_cannot_extend_overall_verification_deadline(flow,monkeypatch):
    import google_link_worker
    clock=[0.0]
    monkeypatch.setattr(google_link_worker.time,'monotonic',lambda:clock[0])
    response=Response(flow.data['code'])
    def chunks(**kwargs):
        clock[0]=100.0
        yield response.content
    response.iter_content=chunks
    monkeypatch.setattr(flow.auth.http_requests,'post',lambda *a,**k:response)
    assert not verify(flow)['ok'] and response.closed


@pytest.mark.parametrize('encoding',['gzip','br'])
def test_google_verification_refuses_unrequested_compression_before_decode(flow,monkeypatch,encoding):
    response=Response(flow.data['code']);response.headers['Content-Encoding']=encoding
    response.iter_content=lambda **kw:pytest.fail('Compressed verification body must not be decoded')
    monkeypatch.setattr(flow.auth.http_requests,'post',lambda *a,**k:response)
    before=dump(flow.db)
    assert not verify(flow)['ok'] and response.closed and dump(flow.db)==before


def test_authenticated_api_save_is_explicit_and_does_not_sync(flow):
    from fastapi.testclient import TestClient
    result=verify(flow);ticket=result['verificationId'];statuses=[]
    flow.rag._set_sync_status=lambda *a,**k:statuses.append(k)
    with TestClient(flow.main.app) as client:
        wrong={'Authorization':'Bearer '+flow.auth._issue_token(2,'owner2@example.invalid')}
        owner={'Authorization':'Bearer '+flow.auth._issue_token(1,'owner1@example.invalid')}
        route='/api/v1/auth/link/google/confirm'
        assert client.post(route,json={'verificationId':ticket},headers=wrong).status_code==400
        response=client.post(route,json={'verificationId':ticket},headers=owner)
        assert response.status_code==200 and response.json()['state']=='saved'
        assert response.headers['cache-control']=='no-store'
        assert statuses[-1]['status']=='held' and statuses[-1]['authentication']=='token_refreshed'
        assert client.post(route,json={'verificationId':ticket},headers=owner).status_code==400
        for value in ('short','x'*129,'!'*43):
            assert client.post(route,json={'verificationId':value},headers=owner).status_code==422


def test_first_link_validates_without_inserting_until_confirmation(flow):
    flow.db.unlink_account(1,'google')
    before=dump(flow.db);result=verify(flow)
    assert result['ok'] and dump(flow.db)==before
    assert flow.auth.confirm_google_link(1,result['verificationId'])['ok']


def test_refresh_rotation_keeps_only_validated_latest_candidate(flow):
    flow.data['refresh']['refresh_token']='rotated-synthetic-refresh'
    ticket=verify(flow)['verificationId']
    flow.auth.confirm_google_link(1,ticket)
    assert flow.db.get_linked_access_token(1,'google')=='rotated-synthetic-refresh'


def test_drive_access_denial_cannot_be_staged(flow,monkeypatch):
    original=flow.auth.http_requests.get
    def get(url,**kwargs):
        return Response({'error':'synthetic-private-error'},status=403) if url.endswith('/drive/v3/files') else original(url,**kwargs)
    monkeypatch.setattr(flow.auth.http_requests,'get',get)
    before=dump(flow.db);result=verify(flow)
    assert not result['ok'] and 'synthetic-private-error' not in json.dumps(result) and dump(flow.db)==before


def test_expired_candidate_cannot_be_saved(flow,monkeypatch):
    from google_link_flow import GoogleLinkStore
    clock=[0.0]
    flow.auth._google_link_store.close()
    store=GoogleLinkStore(clock=lambda:clock[0],auto_cleanup=False)
    monkeypatch.setattr(flow.auth,'_google_link_store',store)
    ticket=verify(flow)['verificationId'];before=dump(flow.db);clock[0]=181
    with pytest.raises(flow.auth.AuthError):flow.auth.confirm_google_link(1,ticket)
    assert dump(flow.db)==before


def test_parallel_verifications_cannot_both_commit_same_snapshot(flow):
    snapshot=flow.db.get_google_link_snapshot(1)
    assert flow.db.save_verified_google_link(1,'fixture@example.invalid','first-synthetic',snapshot)
    before=dump(flow.db)
    assert not flow.db.save_verified_google_link(1,'fixture@example.invalid','stale-synthetic',snapshot)
    assert dump(flow.db)==before
