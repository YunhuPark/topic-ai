"""Exercise Google holds without credentials, live HTTP, models or production DBs."""
import ast
import asyncio
from datetime import datetime, timezone
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from typing import Optional

import pytest
from worker_fixtures import google_hold_account

sys.path.insert(0, str(Path(__file__).parents[1]))


def pipeline_functions(*names, **values):
    source = Path(__file__).parents[1] / 'rag_pipeline.py'
    nodes = [n for n in ast.parse(source.read_text(encoding='utf-8')).body
             if isinstance(n, ast.FunctionDef) and n.name in names]
    def forbidden(*args, **kwargs):
        pytest.fail('Google hold touched fetch, model or database')
    namespace = dict(Optional=Optional, datetime=datetime, timezone=timezone, time=time,
                     _get_user_fetchers=forbidden, _known_documents=forbidden,
                     ingest_documents=forbidden, _prune_missing_documents=forbidden,
                     get_vectorstore=forbidden, llm_backend=SimpleNamespace(is_ollama_backend=forbidden))
    namespace.update(values)
    exec(compile(ast.Module(body=nodes, type_ignores=[]),str(source),'exec'),namespace)
    return namespace


@pytest.mark.parametrize('user', [None, 1])
def test_google_stops_before_fetcher_discovery_or_data_access(user, monkeypatch):
    # Accidental environment flags must not turn spending back on.
    monkeypatch.setenv('GOOGLE_INDEXING_ENABLED', 'true')
    functions = pipeline_functions('_sync_documents_for_user')
    with pytest.raises(RuntimeError, match='Google indexing is held'):
        functions['_sync_documents_for_user']('google','synthetic',user)


def test_google_service_account_cli_stops_before_connector_import():
    functions = pipeline_functions('ingest_gdrive_documents')
    with pytest.raises(RuntimeError, match='Google indexing is held'):
        functions['ingest_gdrive_documents']()


def test_direct_google_ingest_stops_even_in_mixed_batch():
    functions = pipeline_functions('ingest_documents')
    with pytest.raises(RuntimeError, match='Google indexing is held'):
        functions['ingest_documents']([{'source':'github'}, {'source':'gdrive'}], 1)


@pytest.mark.parametrize('provider', ['github','gitlab','slack','notion'])
def test_other_providers_keep_fetch_ingest_and_cleanup(provider):
    events=[]
    functions=pipeline_functions('_sync_documents_for_user',
        _get_user_fetchers=lambda:{provider:lambda *a:([],{'present'})},
        _known_documents=lambda *a:{'present':'old','missing':'old'},
        PROVIDER_SOURCES={provider:provider},_set_sync_status=lambda *a,**k:None,
        ingest_documents=lambda *a,**k:events.append('ingest') or 2,
        _prune_missing_documents=lambda *a:events.append('prune') or 1)
    assert functions['_sync_documents_for_user'](provider,'synthetic',1)==2
    assert events==['ingest','prune']


@pytest.mark.parametrize('entry', ['callback','periodic','manual'])
def test_all_operational_entry_points_report_hold(app_modules, monkeypatch, entry):
    import sync_supervisor as s
    main,auth,db,rag=app_modules
    monkeypatch.setattr(s,'ACCOUNT_TARGET',google_hold_account)
    states=[]
    rag._set_sync_status=lambda *a,**k:states.append(k)
    account={'provider':'google','user_id':1,'access_token':'synthetic'}
    if entry=='callback':
        assert auth._sync_after_link('google','synthetic',1) is None
    elif entry=='periodic':
        asyncio.run(main._resync_accounts([account], 'fixture'))
    else:
        monkeypatch.setattr(main,'_require_user',lambda *_:{'id':1})
        monkeypatch.setattr(db,'get_all_accounts_with_tokens',lambda *_:[account])
        async def run_manual():
            real_create=asyncio.create_task
            tasks=[]
            def create(coroutine):
                task=real_create(coroutine);tasks.append(task);return task
            monkeypatch.setattr(asyncio,'create_task',create)
            assert (await main.sync_now('fixture'))['started']
            await asyncio.gather(*tasks)
        asyncio.run(run_manual())
    assert states[-1]['status']=='held'
    assert states[-1]['phase']=='indexing_held'
    assert states[-1]['authentication']=='token_refreshed'
    assert states[-1]['lastCount'] is None
    assert states[-1]['done'] is None and states[-1]['total'] is None
    assert not any(state['status']=='done' for state in states)


def test_refresh_failure_is_error_not_verified_hold(monkeypatch):
    import sync_supervisor as s
    monkeypatch.setattr(s,'ACCOUNT_TARGET',google_hold_account)
    states=[]
    with pytest.raises(s.SyncBudgetError):
        s.sync_user('google','bad-refresh',1,refresh_google=True,status_callback=lambda *a,**k:states.append(k))
    assert states[-1]['status']=='error'
    assert states[-1].get('authentication') is None


def test_access_only_hold_does_not_claim_authentication(monkeypatch):
    import sync_supervisor as s
    monkeypatch.setattr(s,'ACCOUNT_TARGET',google_hold_account)
    states=[]
    assert s.sync_user('google','synthetic',1,status_callback=lambda *a,**k:states.append(k)) is None
    assert states[-1]['status']=='held' and states[-1]['authentication']=='not_checked'


def test_sync_status_api_preserves_hold_and_clears_old_count(app_modules, monkeypatch):
    main,_,_,rag=app_modules
    monkeypatch.setattr(main,'_require_user',lambda *_:{'id':1})
    rag.get_sync_status=lambda *_:{'google':{'status':'held','phase':'indexing_held','authentication':'token_refreshed','lastCount':None}}
    item=main.sync_status('fixture').items[0]
    assert item.status=='held' and item.authentication=='token_refreshed' and item.lastCount is None


def test_real_oauth_callback_thread_reaches_hold_with_only_fixture_tokens(app_modules, monkeypatch):
    import sync_supervisor as s
    main,auth,db,rag=app_modules
    monkeypatch.setattr(s,'ACCOUNT_TARGET',google_hold_account)
    auth.signup('fixture@example.invalid','fixture-password-123')
    state=db.create_oauth_state(1,'google')
    exchange=SimpleNamespace(status_code=200,json=lambda:{'access_token':'synthetic','refresh_token':'synthetic'})
    identity=SimpleNamespace(status_code=200,json=lambda:{'email':'fixture@example.invalid'})
    monkeypatch.setattr(auth.http_requests,'post',lambda *a,**k:exchange)
    monkeypatch.setattr(auth.http_requests,'get',lambda *a,**k:identity)
    states=[];completed=threading.Event()
    def status(*args,**fields):
        states.append(fields)
        if fields['status'] in ('held','done','error'):completed.set()
    rag._set_sync_status=status
    result=auth.complete_google_link('synthetic-code',state)
    assert result['ok']
    assert completed.wait(15)
    assert states[-1]['status']=='held' and states[-1]['authentication']=='token_refreshed'
    assert not any(row['status']=='done' for row in states)
