"""Spawn fixtures deliberately avoid importing the pytest framework in children."""
import io,json,subprocess,sys,time
from pathlib import Path

def slow_task(credentials,file_id,mode,directory):
    time.sleep(15)


def valid_task(credentials,file_id,mode,directory):
    p=Path(directory)
    (p/'data').write_bytes(b'ok')
    (p/'status').write_text('ok')


def credential_task(credentials,file_id,mode,directory):
    assert credentials is not None
    if hasattr(credentials,'sign_bytes'):
        assert len(credentials.sign_bytes(b'synthetic'))>0
    else:assert credentials.token=='synthetic-unused'
    valid_task(credentials,file_id,mode,directory)


def slow_http_task(credentials,file_id,mode,directory):
    import requests
    from connectors.document_download import read_bounded_response
    with requests.get(file_id,stream=True,timeout=(1,2)) as response:
        read_bounded_response(response)
    valid_task(credentials,file_id,mode,directory)


def real_task_with_synthetic_fetch(credentials,file_id,mode,directory):
    import os
    from connectors import document_download as d
    def fetch(*args):
        assert 'SYNTHETIC_UNRELATED_SECRET' not in os.environ
        if sys.platform.startswith('linux'):
            import resource
            assert resource.getrlimit(resource.RLIMIT_CPU)==(10,10)
            assert resource.getrlimit(resource.RLIMIT_AS)==(384*1024*1024,)*2
        if file_id=='budget':raise d.DocumentDownloadError('synthetic')
        if file_id=='transport':raise d.DocumentTransportError('synthetic')
        return io.BytesIO(b'synthetic fixture')
    d._fetch_google=fetch
    d._network_task(credentials,file_id,mode,directory)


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


def google_hold_account(account,directory,ready,start):
    """Real worker + real pipeline entry; fake only remote refresh/startup."""
    import ast
    import types
    from typing import Optional
    import sync_supervisor as s
    rag=types.ModuleType('rag_pipeline');auth=types.ModuleType('auth')
    def forbidden(*args,**kwargs):raise AssertionError('Ingest must not be reached')
    rag._get_user_fetchers=forbidden
    rag.Optional=Optional
    node=next(n for n in ast.parse((Path(__file__).parents[1]/'rag_pipeline.py').read_text(encoding='utf-8')).body if isinstance(n,ast.FunctionDef) and n.name=='_sync_documents_for_user')
    exec(compile(ast.Module(body=[node],type_ignores=[]),'<real-pipeline-entry>','exec'),rag.__dict__)
    def refresh(token):
        if token=='bad-refresh':raise RuntimeError('synthetic invalid_grant')
        return 'synthetic-refreshed'
    auth.refresh_google_access_token=refresh
    sys.modules['rag_pipeline']=rag;sys.modules['auth']=auth
    s._account_worker(account,directory,ready,start)

