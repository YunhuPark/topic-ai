import asyncio
import contextlib
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import types

import pytest
from test_refresh_outcome_recovery import linked


@pytest.fixture
def events(monkeypatch):
    import security_audit
    records=[]
    def capture(payload):records.append(json.loads(payload));return True
    monkeypatch.setattr(security_audit,'_deliver',capture)
    return records


def vector_store(tmp_path):
    from local_vectors import SQLiteVectorStore
    return SQLiteVectorStore(tmp_path/'vectors',object())


def upsert(store,ids,dimension=2):
    store.upsert(ids=ids,embeddings=[[1.0]*dimension for _ in ids],documents=['SYNTHETIC_PRIVATE_DOCUMENT']*len(ids),
                 metadatas=[{'id':i,'source':'SYNTHETIC_PRIVATE_SOURCE'} for i in ids])


def test_upsert_counts_are_observed_after_commit_without_private_fields(tmp_path,monkeypatch):
    import security_audit
    store=vector_store(tmp_path);seen=[]
    def capture(payload):
        with sqlite3.connect('file:'+str(store.path)+'?mode=ro',uri=True) as c:count=c.execute('select count(*) from vectors').fetchone()[0]
        seen.append((json.loads(payload),count));return True
    monkeypatch.setattr(security_audit,'_deliver',capture)
    upsert(store,['private-a','private-b']);upsert(store,['private-b','private-c'])
    assert [(r['inserted_rows'],r['updated_rows'],count) for r,count in seen]==[(2,0,2),(1,1,3)]
    assert all(r['event']=='vector_upsert_committed' and r['pid']==os.getpid() for r,count in seen)
    assert 'private' not in json.dumps(seen).lower()


def test_metadata_delete_and_duplicate_delete_counts(tmp_path,events):
    store=vector_store(tmp_path);upsert(store,['a','b','c']);events.clear()
    store.update(ids=['a'],metadatas=[{'private':'SYNTHETIC_PRIVATE'}],delete_ids=['b','missing'])
    store.delete(ids=['c','c','missing'])
    assert [(r['event'],r.get('updated_rows'),r['deleted_rows']) for r in events]==[
        ('vector_metadata_committed',1,1),('vector_delete_committed',None,1)]
    assert store.get()['ids']==['a'] and 'SYNTHETIC_PRIVATE' not in json.dumps(events)
    events.clear();store.update(ids=['missing'],metadatas=[{}]);store.delete(ids=['missing'])
    assert events==[]


@pytest.mark.parametrize('operation',['upsert','metadata','delete'])
def test_failed_transaction_has_no_commit_event_or_partial_change(tmp_path,events,operation):
    store=vector_store(tmp_path);upsert(store,['a','b']);events.clear();before=store.get()
    with pytest.raises((ValueError,sqlite3.Error)):
        if operation=='upsert':upsert(store,['a','new'],dimension=3)
        elif operation=='metadata':store.update(ids=['a','b'],metadatas=[{'first':'would-change'},{'bad':float('nan')}],delete_ids=['b'])
        else:store.delete(ids=['a',object()])
    assert store.get()==before and events==[]


def test_audit_transport_failure_does_not_undo_vector_commit(tmp_path,monkeypatch,capsys):
    import security_audit
    def broken(payload):raise OSError('SYNTHETIC_PRIVATE_ERROR')
    monkeypatch.setattr(security_audit,'_deliver',broken)
    store=vector_store(tmp_path);upsert(store,['a'])
    assert store.count()==1
    store.delete(ids=['a']);assert store.count()==0
    assert 'SYNTHETIC_PRIVATE' not in ''.join(capsys.readouterr())


@pytest.mark.parametrize('recovered',[False,True])
def test_only_successful_credential_commit_emits_safe_event(linked,events,monkeypatch,recovered):
    auth,db,_=linked
    if recovered:
        import refresh_recovery
        ctx=refresh_recovery.context(db.DB_PATH,1,'github',db.get_refresh_snapshot(1,'github'))
        refresh_recovery.started(ctx);refresh_recovery.received(ctx,'new-access','new-refresh')
        monkeypatch.setattr(auth,'_request_refreshed_tokens',lambda *a,**k:pytest.fail('No second exchange'))
    else:monkeypatch.setattr(auth,'_request_refreshed_tokens',lambda *a,**k:('new-access','new-refresh'))
    assert auth.refresh_provider_access_token(1,'github')=='new-access'
    assert len(events)==1 and events[0]['event']=='token_refresh_committed' and events[0]['recovered'] is recovered
    assert set(events[0])=={'schema','event','pid','provider','recovered'}
    assert db.get_linked_refresh_token(1,'github')=='new-refresh'


def test_failed_cas_does_not_claim_credential_commit(linked,events,monkeypatch):
    auth,db,_=linked
    monkeypatch.setattr(auth,'_request_refreshed_tokens',lambda *a,**k:('new-access','new-refresh'))
    monkeypatch.setattr(db,'save_refresh_if_unchanged',lambda *a,**k:False)
    assert auth.refresh_provider_access_token(1,'github') is None and events==[]


def test_audit_failure_does_not_change_successful_credential_result(linked,monkeypatch):
    import security_audit
    auth,db,_=linked
    def broken(payload):raise RuntimeError('SYNTHETIC_PRIVATE')
    monkeypatch.setattr(security_audit,'_deliver',broken)
    monkeypatch.setattr(auth,'_request_refreshed_tokens',lambda *a,**k:('new-access','new-refresh'))
    assert auth.refresh_provider_access_token(1,'github')=='new-access'
    assert db.get_linked_refresh_token(1,'github')=='new-refresh'


def test_untrusted_fields_are_not_serialized(events):
    import security_audit as audit
    class Poison:
        def __str__(self):raise AssertionError('No arbitrary formatting')
    for provider in ['github\nSYNTHETIC_PRIVATE',{},Poison()]:
        assert audit.sync_started(provider) is False
        assert audit.refresh_committed(provider) is False
    for count in [True,-1,1.5,'SYNTHETIC_PRIVATE',2**64]:
        assert audit.vectors_upserted(count,0) is False
        assert audit.vectors_deleted(count) is False
    assert events==[]


def test_startup_readiness_preserves_scheduler_creation(app_modules,events,monkeypatch):
    main,_,_,_=app_modules;created=[]
    def create(coro):created.append(True);coro.close()
    monkeypatch.setattr(main,'asyncio',types.SimpleNamespace(create_task=create))
    asyncio.run(main._start_auto_resync())
    assert created==[True] and [r['event'] for r in events]==['audit_ready']


def test_sync_worker_emits_provider_tag_without_tokens(app_modules,events,monkeypatch,tmp_path):
    import sync_supervisor
    _,_,_,rag=app_modules
    monkeypatch.setattr(sync_supervisor,'enter_child_tree',lambda:None)
    monkeypatch.setattr(rag,'_sync_documents_for_user',lambda *a:0,raising=False)
    signal=types.SimpleNamespace(set=lambda:None,wait=lambda:None)
    previous_umask=os.umask(0o077)
    try:sync_supervisor._account_worker({'provider':'github','user_id':1,'access_token':'SYNTHETIC_PRIVATE'},str(tmp_path),signal,signal)
    finally:os.umask(previous_umask)
    assert json.loads((tmp_path/'result').read_text())=={'ok':True,'count':0}
    assert [r['event'] for r in events]==['sync_account_started'] and events[0]['provider']=='github'
    assert 'SYNTHETIC_PRIVATE' not in json.dumps(events)


@pytest.mark.skipif(os.name!='posix',reason='Production sink is the existing Linux local journal')
def test_nonblocking_local_datagram_works_despite_stdio_suppression(tmp_path,monkeypatch):
    import security_audit
    path=str(tmp_path/'audit.sock')
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as receiver:
        receiver.bind(path);receiver.settimeout(2)
        monkeypatch.setattr(security_audit,'_JOURNAL_SOCKET',path)
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            assert security_audit.ready()
        frame=receiver.recv(2048)
        assert b'SYSLOG_IDENTIFIER=topic-security' in frame
        record=json.loads(frame.split(b'\n',1)[0][len(b'MESSAGE='):])
        assert record['event']=='audit_ready' and record['pid']==os.getpid()
    assert security_audit.ready() is False  # Refused socket is a safe drop, never a business error.
