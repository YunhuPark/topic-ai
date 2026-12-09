"""Exercise real pipeline functions without provider/model imports or calls."""
import ast
from pathlib import Path
import types
import sys
from typing import Optional

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))


def pipeline():
    rows={};state={'fail':True}
    class Collection:
        def get(self,**kwargs):
            selected={key:meta for key,meta in rows.items() if (not kwargs.get('ids') or key in kwargs['ids']) and all(meta.get(k)==v for k,v in kwargs.get('where',{}).items())}
            return {'ids':list(selected),'metadatas':list(selected.values())}
        def update(self,ids,metadatas,delete_ids=None):
            if state.get('cleanup_fail') and delete_ids:raise RuntimeError('synthetic cleanup failure')
            if state.get('completion_fail') and any(m.get('syncComplete')==1 for m in metadatas):raise RuntimeError('synthetic completion failure')
            for key,meta in zip(ids,metadatas):rows[key]=dict(meta)
            for key in delete_ids or []:rows.pop(key,None)
        def upsert(self,ids,metadatas,**kwargs):self.update(ids,metadatas)
    collection=Collection()
    def delete(ids):
        if state.get('cleanup_fail'):raise RuntimeError('synthetic cleanup failure')
        for key in ids:rows.pop(key,None)
    store=types.SimpleNamespace(_collection=collection,delete=delete)
    class Future:
        def __init__(self,fn,args):self.fn=fn;self.args=args
        def result(self):return self.fn(*self.args)
    class Pool:
        def __init__(self,**kwargs):pass
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def submit(self,fn,*args):return Future(fn,args)
    def embed(texts):
        if state['fail'] and 'second' in texts[0]:raise RuntimeError('synthetic interrupted embedding')
        return [[1.0] for _ in texts]
    namespace={'Optional':Optional,'get_vectorstore':lambda:store,'_load_existing_metadata':lambda store,ids:{i:rows[i] for i in ids if i in rows},
        'synced_by_set':lambda value:set((value or '').strip(',').split(','))-{''},'synced_by_str':lambda values:','+','.join(sorted(values))+',' if values else '',
        'content_hash':lambda title,content:title+content,'llm_backend':types.SimpleNamespace(is_ollama_backend=lambda:True),
        '_chunk_text':lambda content:['first','second'],'META_CONTENT_MAX_CHARS':20000,'EMBED_BATCH_SIZE':1,'EMBED_WORKERS':1,
        'Document':lambda **kwargs:types.SimpleNamespace(**kwargs),'ThreadPoolExecutor':Pool,'as_completed':lambda futures:list(futures),
        'embeddings':types.SimpleNamespace(embed_documents=embed),'db':types.SimpleNamespace(upsert_workspace_authors=lambda *a,**k:None),
        '_pending_chunk_counts':{},'_pending_chunk_owners':{}}
    source=Path(__file__).parents[1]/'rag_pipeline.py'
    nodes=[n for n in ast.parse(source.read_text(encoding='utf-8')).body if isinstance(n,ast.FunctionDef) and n.name in ('ingest_documents','_known_documents','_prune_missing_documents')]
    exec(compile(ast.Module(body=nodes,type_ignores=[]),str(source),'exec'),namespace)
    doc={'id':'doc','title':'fixture','content':'synthetic','source':'github','author':'fixture','date':'2026-12-07','sourceUpdatedAt':'now'}
    return namespace,rows,state,doc


def test_partial_batch_retries_instead_of_becoming_unchanged():
    p,rows,state,doc=pipeline()
    with pytest.raises(RuntimeError):p['ingest_documents']([doc],synced_by_user_id=1)
    assert p['_known_documents']('github',1)=={'doc':''}
    assert rows['doc']['syncComplete']==0
    state['fail']=False
    assert p['ingest_documents']([doc],synced_by_user_id=1)==1
    assert all(meta['syncComplete']==1 for meta in rows.values())
    assert p['_known_documents']('github',1)=={'doc':'now'}


def test_missing_base_partial_siblings_are_cleaned_on_shorter_retry():
    p,rows,state,doc=pipeline()
    rows['doc::chunk-1']={'id':'doc::chunk-1','baseId':'doc','chunkCount':3,'source':'github','syncedBy':',1,','sourceUpdatedAt':'old','syncComplete':0}
    assert p['_known_documents']('github',1)=={'doc':''}
    state['fail']=False;p['_chunk_text']=lambda content:['first']
    assert p['ingest_documents']([doc],synced_by_user_id=1)==1
    assert set(rows)=={'doc'} and rows['doc']['syncComplete']==1


@pytest.mark.parametrize('failure',['completion','cleanup'])
def test_failed_finalization_remains_retryable(failure):
    p,rows,state,doc=pipeline();state['fail']=False;state[failure+'_fail']=True
    if failure=='cleanup':
        rows['doc::chunk-2']={'id':'doc::chunk-2','baseId':'doc','chunkCount':3,'source':'github','syncedBy':',1,','sourceUpdatedAt':'old','syncComplete':0}
        p['_known_documents']('github',1)
    with pytest.raises(RuntimeError):p['ingest_documents']([doc],synced_by_user_id=1)
    assert p['_known_documents']('github',1)=={'doc':''}
    state[failure+'_fail']=False
    assert p['ingest_documents']([doc],synced_by_user_id=1)==1
    assert all(m['syncComplete']==1 for m in rows.values())


def test_known_metadata_read_failure_stops_sync():
    p,rows,state,doc=pipeline()
    def unavailable():raise RuntimeError('synthetic database unavailable')
    p['get_vectorstore']=unavailable
    with pytest.raises(RuntimeError):p['_known_documents']('github',1)


def test_recovery_keeps_other_owner_when_base_chunk_missing():
    p,rows,state,doc=pipeline();state['fail']=False
    rows['doc::chunk-1']={'id':'doc::chunk-1','baseId':'doc','chunkCount':2,'source':'github','syncedBy':',1,','sourceUpdatedAt':'old','syncComplete':0}
    p['_known_documents']('github',2)
    assert p['ingest_documents']([doc],synced_by_user_id=2)==1
    assert all(p['synced_by_set'](meta['syncedBy'])=={'1','2'} for meta in rows.values())


@pytest.mark.parametrize('shared',[False,True])
def test_prune_actual_pending_siblings_without_base(shared):
    p,rows,state,doc=pipeline()
    rows['doc::chunk-2']={'id':'doc::chunk-2','baseId':'doc','chunkCount':3,'source':'github','syncedBy':',1,2,' if shared else ',1,','sourceUpdatedAt':'old','syncComplete':0}
    assert p['_prune_missing_documents'](['doc'],1)==1
    if shared:
        assert rows['doc::chunk-2']['syncedBy']==',2,' and rows['doc::chunk-2']['syncComplete']==0
    else:assert rows=={}
