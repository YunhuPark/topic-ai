"""Exercise failure handling using synthetic secrets and no provider/model I/O."""
import ast
import json
import os
from pathlib import Path
import sys
import types
from typing import List,Optional

import pytest
from fastapi import HTTPException
from test_sync_partial_ingest import pipeline

MARKER='SYNTHETIC_PRIVATE_TOKEN_AND_DOCUMENT'


def summary_function(fail):
    path=Path(__file__).parents[1]/'rag_pipeline.py'
    node=next(n for n in ast.parse(path.read_text(encoding='utf-8')).body if isinstance(n,ast.FunctionDef) and n.name=='generate_ai_summary')
    context={'List':List,'Optional':Optional,'Document':object,'json':json,'os':os,
             'llm_backend':types.SimpleNamespace(is_ollama_backend=lambda:True,ollama_chat_json=fail),
             'prompt_template':types.SimpleNamespace(format=lambda **kw:'synthetic-local-prompt'),
             'Summary':types.SimpleNamespace(model_json_schema=lambda:{})}
    exec(compile(ast.Module(body=[node],type_ignores=[]),str(path),'exec'),context)
    return context['generate_ai_summary']


@pytest.mark.parametrize('operation',['keyword','search','unlink','sync','summary','metadata','authors'])
@pytest.mark.parametrize('poison_str',[False,True])
def test_private_error_details_are_not_formatted_or_logged(app_modules,monkeypatch,capsys,operation,poison_str):
    main,auth,db,rag=app_modules;called=[]
    class PrivateError(Exception):
        formatted=0
        def __str__(self):
            self.formatted+=1
            if poison_str:raise AssertionError('Exception formatting must not run')
            return MARKER+'\r\nFORGED_AUDIT_LINE'
    error=PrivateError()
    def fail(*a,**kw):called.append(True);raise error
    if operation=='keyword':
        store=types.SimpleNamespace(_collection=types.SimpleNamespace(get=fail))
        assert main._title_match_candidates(store,'fixture',set())==[]
    elif operation=='search':
        monkeypatch.setattr(auth,'get_current_user',lambda *a:{'id':1,'email':'fixture@example.invalid'})
        monkeypatch.setattr(main,'_require_team_access',lambda *a:None)
        monkeypatch.setattr(main,'_check_daily_llm_quota',lambda *a:None)
        monkeypatch.setattr(db,'get_linked_access_token',lambda *a:None)
        monkeypatch.setattr(db,'record_search',lambda *a:None)
        monkeypatch.setattr(rag,'get_vectorstore',fail,raising=False)
        with pytest.raises(HTTPException) as caught:main.search_documents('fixture',None,'Bearer synthetic')
        assert caught.value.status_code==500 and MARKER not in caught.value.detail
        assert caught.value.__suppress_context__
    elif operation=='unlink':
        monkeypatch.setattr(main,'_require_user',lambda *a:{'id':1})
        monkeypatch.setattr(rag,'PROVIDER_SOURCES',{'github'},raising=False)
        monkeypatch.setattr(db,'unlink_account',lambda *a:True)
        monkeypatch.setattr(rag,'remove_user_documents',fail,raising=False)
        monkeypatch.setattr(db,'get_linked_accounts',lambda *a:[])
        assert main.unlink_account('github','Bearer synthetic')==[]
    elif operation=='sync':
        monkeypatch.setattr(rag,'_set_sync_status',lambda *a,**kw:None,raising=False)
        monkeypatch.setitem(sys.modules,'sync_supervisor',types.SimpleNamespace(sync_user=fail))
        assert auth._sync_after_link('github','synthetic-token',1) is None
    elif operation=='summary':
        doc=types.SimpleNamespace(page_content='Synthetic context',metadata={'source':'slack','author':'Fixture'})
        assert summary_function(fail)('fixture',[doc]) is None
    else:
        p,rows,state,doc=pipeline()
        rows['doc']={'id':'doc','source':'github','contentHash':doc['title']+doc['content'],'chunkCount':1,'syncComplete':1,'syncedBy':',1,'}
        p['embeddings'].embed_documents=lambda *a:pytest.fail('No embedding work expected')
        if operation=='metadata':
            p['get_vectorstore']()._collection.update=fail
            assert p['ingest_documents']([doc],synced_by_user_id=2)==0
        else:
            doc['source']='fixture-source\n'+MARKER
            p['db'].upsert_workspace_authors=fail
            assert p['ingest_documents']([doc],synced_by_user_id=1)==0
    assert called and error.formatted==0
    captured=capsys.readouterr()
    assert MARKER not in captured.out+captured.err and 'FORGED_AUDIT_LINE' not in captured.out+captured.err
    assert '실패' in captured.out or '에러' in captured.out
