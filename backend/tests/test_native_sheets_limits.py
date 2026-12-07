import io
import json
from pathlib import Path
import sys
import time
import types

import pytest

sys.path.insert(0,str(Path(__file__).parents[1]))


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


@pytest.mark.parametrize('result',['ok','budget','transport'])
def test_real_worker_protocol_cleanup_and_environment(monkeypatch,result):
    from connectors import document_download as d
    created=[];factory=d.tempfile.TemporaryDirectory
    def temporary(*args,**kwargs):
        value=factory(*args,**kwargs);created.append(Path(value.name));return value
    monkeypatch.setattr(d.tempfile,'TemporaryDirectory',temporary)
    monkeypatch.setattr(d,'_network_task',real_task_with_synthetic_fetch)
    monkeypatch.setenv('SYNTHETIC_UNRELATED_SECRET','fixture-not-a-real-secret')
    if result=='ok':assert d._run_download(None,result,'media').getvalue()==b'synthetic fixture'
    else:
        exception=d.DocumentDownloadError if result=='budget' else d.DocumentTransportError
        with pytest.raises(exception):d._run_download(None,result,'media')
    assert created and all(not p.exists() for p in created)


def test_real_progressing_http_stream_cannot_extend_deadline(monkeypatch):
    import http.server
    import threading
    from connectors import document_download as d
    requested=threading.Event(); stop=threading.Event()
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self,*a):pass
        def do_GET(self):
            requested.set();self.send_response(200);self.send_header('Content-Length','1000');self.end_headers()
            for _ in range(1000):
                try:self.wfile.write(b'x');self.wfile.flush()
                except (OSError,ConnectionError):break
                if stop.wait(.05):break
    server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    monkeypatch.setattr(d,'_network_task',slow_http_task)
    monkeypatch.setattr(d,'DOWNLOAD_WALL_SECONDS',5)
    start=time.monotonic()
    try:
        with pytest.raises(d.DocumentTransportError):d._run_download(None,f'http://127.0.0.1:{server.server_port}/fixture','media')
        assert requested.is_set() and time.monotonic()-start<8
    finally:
        stop.set();server.shutdown();server.server_close();thread.join(2)


def test_spawned_whole_work_deadline_cleanup_and_recovery(monkeypatch,tmp_path):
    from connectors import document_download as d
    monkeypatch.setattr(d,'DOWNLOAD_WALL_SECONDS',.3)
    monkeypatch.setattr(d,'_network_task',slow_task)
    start=time.monotonic()
    with pytest.raises(d.DocumentTransportError):d._run_download(None,'fixture','media')
    assert time.monotonic()-start<5
    monkeypatch.setattr(d,'DOWNLOAD_WALL_SECONDS',5)
    monkeypatch.setattr(d,'_network_task',valid_task)
    assert d._run_download(None,'fixture','media').getvalue()==b'ok'


def test_spawned_transfer_from_background_sync_thread(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from connectors import document_download as d
    monkeypatch.setattr(d,'_network_task',valid_task)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(d._run_download,None,'fixture','media')
        assert future.result(timeout=10).getvalue()==b'ok'


def test_native_sheet_normal_text_and_quoted_tab():
    from connectors.native_sheets import collect_sheet_text
    calls=[]
    def request(path,params):
        calls.append((path,params))
        if len(calls)==1:return {'sheets':[{'properties':{'title':"team's notes"}}]}
        return {'values':[['name','count'],['synthetic',2]]}
    assert collect_sheet_text('id/?',request)=="[시트: team's notes]\nname\tcount\nsynthetic\t2"
    assert calls[1][0].endswith("/values/%27team%27%27s%20notes%27")
    assert calls[0][0].startswith('https://sheets.googleapis.com/v4/spreadsheets/id%2F%3F')


@pytest.mark.parametrize('budget',['tabs','cells','text'])
def test_native_sheet_budget_rejection(budget,monkeypatch):
    from connectors import native_sheets as s
    monkeypatch.setattr(s,'MAX_TABS',1)
    monkeypatch.setattr(s,'MAX_CELLS',2)
    monkeypatch.setattr(s,'MAX_TEXT_CHARS',50)
    def request(path,params):
        if '/values/' not in path:
            return {'sheets':[{'properties':{'title':str(i)}} for i in range(2 if budget=='tabs' else 1)]}
        return {'values':[['a','b','c']] if budget=='cells' else [['x'*100]]}
    with pytest.raises(ValueError):s.collect_sheet_text('fixture',request)


def test_both_google_credential_types_spawn_roundtrip(monkeypatch):
    pytest.importorskip('googleapiclient')
    from google.oauth2.credentials import Credentials
    from google.oauth2 import service_account
    from google.auth.crypt import RSASigner
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives import serialization
    from connectors import document_download as d
    key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
    pem=key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption())
    service=service_account.Credentials(RSASigner.from_string(pem),service_account_email='synthetic@example.invalid',token_uri='https://oauth2.googleapis.com/token',scopes=['https://www.googleapis.com/auth/drive.readonly'])
    monkeypatch.setattr(d,'_network_task',credential_task)
    for credentials in (Credentials(token='synthetic-unused'),service):
        assert d._run_download(credentials,'fixture','media').getvalue()==b'ok'


def test_native_sheet_transport_json_cap_and_no_redirects(monkeypatch):
    pytest.importorskip('googleapiclient')
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import AuthorizedSession
    from connectors import document_download as d
    calls=[]; sleeps=[]
    class Response:
        status_code=200;headers={}
        def __init__(self,data):self.data=data
        def __enter__(self):return self
        def __exit__(self,*a):pass
        def iter_content(self,**kwargs):return iter([json.dumps(self.data).encode()])
    def get(session,url,**kwargs):
        calls.append((url,kwargs))
        assert kwargs['stream'] and not kwargs['allow_redirects']
        return Response({'values':[['synthetic',2]]} if '/values/' in url else {'sheets':[{'properties':{'title':'notes'}}]})
    monkeypatch.setattr(AuthorizedSession,'get',get)
    monkeypatch.setattr(d.time,'sleep',lambda value:sleeps.append(value))
    creds=Credentials(token='unused')
    assert d._fetch_google(creds,'fixture','sheets').getvalue().decode()=='[시트: notes]\nsynthetic\t2'
    assert len(calls)==2 and len(sleeps)==2 and all(v>1 for v in sleeps)
    Response.headers={'Content-Length':str(2*1024*1024+1)}
    with pytest.raises(d.DocumentDownloadError):d._fetch_google(creds,'fixture','sheets')


def test_sheet_failure_classification_and_network_busy_retry(monkeypatch):
    pytest.importorskip('googleapiclient')
    from connectors import gdrive_connector as drive,document_download as d
    for exception in (d.DocumentTransportError,d.DocumentDownloadError):
        def failure(*a):raise exception('synthetic')
        monkeypatch.setattr(drive,'download_native_sheet',failure)
        docs,seen=drive._convert_files(None,None,[{'id':'fixture','name':'fixture','mimeType':drive.MIME_SHEET}])
        assert seen=={'gdrive-fixture'}
        assert len(docs)==(1 if exception is d.DocumentDownloadError else 0)
    assert d._NETWORK_SLOT.acquire(blocking=False)
    try:
        with pytest.raises(d.DocumentTransportError):d._run_download(None,'fixture','sheets')
    finally:d._NETWORK_SLOT.release()


def test_network_and_parser_share_one_expensive_job_slot():
    from connectors import document_download as d,document_parser as p
    assert p._SLOT.acquire(blocking=False)
    try:
        with pytest.raises(d.DocumentTransportError):d._run_download(None,'fixture','media')
    finally:p._SLOT.release()
    assert d._NETWORK_SLOT.acquire(blocking=False)
    try:
        with pytest.raises(p.DocumentParserBusyError):p.extract_document('pdf',b'fixture')
    finally:d._NETWORK_SLOT.release()


@pytest.mark.skipif(not sys.platform.startswith('linux'),reason='Linux network worker resource limits')
def test_network_worker_linux_memory_enforcement():
    import subprocess
    backend=Path(__file__).parents[1]
    code="import sys;sys.path.insert(0,"+repr(str(backend))+");from connectors.document_download import _set_network_limits;_set_network_limits();\ntry: data=bytearray(512*1024*1024)\nexcept MemoryError: print('limited')\nelse: raise AssertionError('missing limit')"
    result=subprocess.run([sys.executable,'-I','-c',code],capture_output=True,timeout=5)
    assert result.returncode==0 and result.stdout.strip()==b'limited'
