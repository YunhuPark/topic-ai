import io
import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

sys.path.insert(0,str(Path(__file__).parents[1]))


def test_drive_list_only_returns_complete_paginated_result():
    from connectors.drive_listing import collect_drive_files
    calls=[]
    def request(url,params):
        calls.append((url,params))
        return {'files':[{'id':'a','name':'one'}],'nextPageToken':'next'} if len(calls)==1 else {'files':[{'id':'b','name':'two'}]}
    assert [f['id'] for f in collect_drive_files(request)]==['a','b']
    assert calls[1][1]['pageToken']=='next' and all(p['pageSize']==100 for _,p in calls)


@pytest.mark.parametrize('case',['repeat','incomplete','count','duplicate'])
def test_partial_or_unbounded_drive_listing_rejected(case,monkeypatch):
    from connectors import drive_listing as l
    monkeypatch.setattr(l,'MAX_FILES',2)
    def request(*args):
        if case=='repeat':return {'files':[{'id':'a'}],'nextPageToken':'same'}
        if case=='incomplete':return {'files':[{'id':'a'}],'incompleteSearch':True}
        if case=='count':return {'files':[{'id':str(i)} for i in range(3)]}
        return {'files':[{'id':'a'},{'id':'a'}]}
    with pytest.raises(l.DriveListingError):l.collect_drive_files(request)


@pytest.mark.parametrize('token',[False,0,[],{},None])
def test_malformed_falsy_next_page_token_is_not_completion(token):
    from connectors.drive_listing import collect_drive_files,DriveListingError
    with pytest.raises(DriveListingError):
        collect_drive_files(lambda *a:{'files':[{'id':'present'}],'nextPageToken':token})


def sleeping_account(account,directory,ready,start):
    from process_tree import enter_child_tree
    enter_child_tree();ready.set();start.wait()
    time.sleep(20)


def successful_account(account,directory,ready,start):
    from process_tree import enter_child_tree
    enter_child_tree();ready.set();start.wait()
    (Path(directory)/'result').write_text(json.dumps({'ok':True,'count':2}))


def heartbeat_account(account,directory,ready,start):
    from process_tree import enter_child_tree
    enter_child_tree();ready.set();start.wait()
    code="from pathlib import Path;import time;p=Path("+repr(account['access_token'])+");\nwhile True:\n with p.open('a') as f:f.write('x');f.flush()\n time.sleep(.02)"
    if account.get('nested'):
        import multiprocessing
        multiprocessing.get_context('spawn').Process(target=heartbeat_writer,args=(account['access_token'],)).start()
    else:
        subprocess.Popen([sys.executable,'-c',code],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
    time.sleep(20)


def heartbeat_writer(path):
    path=Path(path)
    for _ in range(1000):
        with path.open('a') as stream:stream.write('x');stream.flush()
        time.sleep(.02)


@pytest.mark.parametrize('nested',[False,True])
def test_real_cycle_deadline_stops_descendant_writes_and_recovers(monkeypatch,tmp_path,nested):
    import sync_supervisor as s
    heartbeat=tmp_path/'heartbeat'
    monkeypatch.setattr(s,'ACCOUNT_TARGET',heartbeat_account)
    account={'user_id':1,'provider':'google','access_token':str(heartbeat),'nested':nested}
    with pytest.raises(s.SyncBudgetError):s.run_account(account,deadline=time.monotonic()+6)
    assert heartbeat.exists()
    content=heartbeat.read_bytes();time.sleep(.15)
    assert heartbeat.read_bytes()==content
    monkeypatch.setattr(s,'ACCOUNT_TARGET',successful_account)
    assert s.run_account(account,deadline=time.monotonic()+6)==2


def test_one_deadline_covers_all_cycle_accounts(monkeypatch):
    import sync_supervisor as s
    calls=[];statuses=[]
    clock=[0.0]
    monkeypatch.setattr(s.time,'monotonic',lambda:clock[0])
    monkeypatch.setattr(s,'SYNC_CYCLE_SECONDS',.1)
    monkeypatch.setattr(s,'_RESUME_AFTER',None)
    def run(account,deadline,status_callback=None):
        calls.append(deadline);clock[0]+=.2;return 1
    monkeypatch.setattr(s,'run_account',run)
    s.resync_accounts([{'user_id':i,'provider':'google','access_token':'unused'} for i in (1,2)],status_callback=lambda *a,**k:statuses.append(k))
    assert len(calls)==1 and any(v.get('status')=='error' for v in statuses)


def test_slow_first_account_does_not_starve_later_cycles(monkeypatch):
    import sync_supervisor as s
    monkeypatch.setattr(s,'SYNC_CYCLE_SECONDS',.05)
    monkeypatch.setattr(s,'_RESUME_AFTER',None)
    clock=[0.0]
    monkeypatch.setattr(s.time,'monotonic',lambda:clock[0])
    called=[]
    def run(account,**kwargs):called.append(account['user_id']);clock[0]+=.1;return 0
    monkeypatch.setattr(s,'run_account',run)
    accounts=[{'user_id':i,'provider':'google','access_token':'unused'} for i in (1,2)]
    s.resync_accounts(accounts);s.resync_accounts(accounts)
    assert called==[1,2]


@pytest.mark.parametrize('complete',[False,True])
def test_real_sync_pipeline_prunes_only_after_complete_fetch(complete):
    import ast
    import datetime
    from connectors.drive_listing import DriveListingError
    source=Path(__file__).parents[1]/'rag_pipeline.py'
    node=next(n for n in ast.parse(source.read_text(encoding='utf-8')).body if isinstance(n,ast.FunctionDef) and n.name=='_sync_documents_for_user')
    calls=[]
    def fetch(*args):
        if not complete:raise DriveListingError('incomplete')
        return [],{'gdrive-present'}
    namespace={'Optional':__import__('typing').Optional,'datetime':datetime.datetime,'timezone':datetime.timezone,'time':time,
        '_get_user_fetchers':lambda:{'google':fetch},'PROVIDER_SOURCES':{'google':'gdrive'},'_set_sync_status':lambda *a,**k:None,
        '_known_documents':lambda *a:{'gdrive-present':'old','gdrive-missing':'old'},
        'ingest_documents':lambda *a,**k:calls.append('ingest') or 0,'_prune_missing_documents':lambda ids,uid:calls.append(ids) or 1}
    exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),'exec'),namespace)
    if complete:
        assert namespace['_sync_documents_for_user']('google','unused',1)==0
        assert calls==['ingest',['gdrive-missing']]
    else:
        with pytest.raises(DriveListingError):namespace['_sync_documents_for_user']('google','unused',1)
        assert calls==[]


def real_account_fixture(account,directory,ready,start):
    import types
    import sync_supervisor as s
    calls=[]
    rag=types.ModuleType('rag_pipeline');auth=types.ModuleType('auth')
    def sync(provider,token,uid):
        assert token=='refreshed'
        rag._set_sync_status(uid,provider,phase='embedding',done=1,total=2)
        return 2
    rag._sync_documents_for_user=sync
    auth.refresh_google_access_token=lambda token:'refreshed'
    sys.modules['rag_pipeline']=rag;sys.modules['auth']=auth
    s._account_worker(account,directory,ready,start)


def test_real_worker_refresh_sync_and_terminal_status(monkeypatch):
    import sync_supervisor as s
    monkeypatch.setattr(s,'ACCOUNT_TARGET',real_account_fixture)
    records=[]
    assert s.sync_user('google','synthetic',1,refresh_google=True,status_callback=lambda *a,**k:records.append(k))==2
    assert records[0]['status']=='running' and records[-1]['status']=='done' and records[-1]['lastCount']==2


def test_manual_auto_and_link_paths_delegate_to_supervisor(app_modules,monkeypatch):
    import asyncio
    import sync_supervisor as s
    main,auth,db,rag=app_modules
    rag._set_sync_status=lambda *a,**k:None
    calls=[]
    monkeypatch.setattr(s,'resync_accounts',lambda accounts,**kwargs:calls.append(('cycle',accounts)))
    monkeypatch.setattr(s,'sync_user',lambda *args,**kwargs:calls.append(('link',kwargs['refresh_google'])) or 2)
    monkeypatch.setattr(auth,'refresh_google_access_token',lambda *a:pytest.fail('unbounded refresh in parent'))
    accounts=[{'user_id':1,'provider':'google','access_token':'unused'}]
    asyncio.run(main._resync_accounts(accounts,'fixture'))
    assert auth._sync_after_link('google','unused',1)==2
    assert calls==[('cycle',accounts),('link',True)]


def test_listing_transport_and_no_discovery(monkeypatch):
    pytest.importorskip('googleapiclient')
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.credentials import Credentials
    from connectors import document_download as d,gdrive_connector as drive
    pages=[]
    class Response:
        status_code=200;headers={}
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def iter_content(self,**kwargs):return iter([json.dumps({'files':[{'id':'a','name':'fixture.txt'}]}).encode()])
    def get(session,url,**kwargs):
        assert url=='https://www.googleapis.com/drive/v3/files' and not kwargs['allow_redirects'] and kwargs['stream']
        pages.append(kwargs['params']);return Response()
    monkeypatch.setattr(AuthorizedSession,'get',get)
    assert json.loads(d._fetch_google(Credentials(token='unused'),'','listing').getvalue())[0]['id']=='a'
    service,_=drive._build_services_for_user('unused')
    assert service._http.credentials.token=='unused' and len(pages)==1


def test_busy_cycle_has_no_permanent_running_status(monkeypatch):
    import sync_supervisor as s
    statuses=[]
    assert s._CYCLE_SLOT.acquire(blocking=False)
    try:
        s.resync_accounts([{'user_id':1,'provider':'google'}],status_callback=lambda *a,**k:statuses.append(k))
        with pytest.raises(s.SyncBudgetError):s.sync_user('google','unused',1)
    finally:s._CYCLE_SLOT.release()
    assert statuses[0]['status']=='error'


def test_expired_cycle_never_launches_account_worker(monkeypatch):
    import sync_supervisor as s
    monkeypatch.setattr(s.multiprocessing,'get_context',lambda *a:pytest.fail('worker launched after deadline'))
    with pytest.raises(s.SyncBudgetError):s.run_account({'provider':'google'},deadline=time.monotonic()-1)
