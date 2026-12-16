import json
import threading
import time
import sys
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

import pytest
import requests

sys.path.insert(0,str(Path(__file__).parents[1]))


@pytest.fixture
def server():
    hit=threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hit.set()
            try:
                if self.path=='/headers':time.sleep(3)
                self.send_response(200);self.end_headers()
                if self.path=='/trickle':
                    self.wfile.write(b'{"padding":"');self.wfile.flush()
                    for _ in range(50):self.wfile.write(b'x');self.wfile.flush();time.sleep(.06)
                    self.wfile.write(b'"}')
                else:self.wfile.write(b'{"ok":true}')
            except (BrokenPipeError,ConnectionResetError):pass
        def log_message(self,*args):pass
    instance=ThreadingHTTPServer(('127.0.0.1',0),Handler);instance.daemon_threads=True
    thread=threading.Thread(target=instance.serve_forever,daemon=True);thread.start()
    class Address(str):pass
    address=Address(f'http://127.0.0.1:{instance.server_port}');address.hit=hit
    yield address
    instance.shutdown();instance.server_close();thread.join(3)


@pytest.mark.parametrize('path',['headers','trickle'])
def test_real_http_total_budget_stops_silent_headers_and_trickle_body(server,tmp_path,monkeypatch,path):
    import http_deadline
    from oauth_http import request_json,OAuthResponseError
    monkeypatch.setenv('DB_PATH',str(tmp_path/'app.db'));monkeypatch.setattr(http_deadline,'HTTP_TOTAL_SECONDS',1.5)
    started=time.monotonic()
    with pytest.raises(OAuthResponseError):request_json(requests.get,server+'/'+path)
    assert time.monotonic()-started<3.5 and server.hit.is_set()


def test_normal_real_request_uses_worker_and_closes_body(server,tmp_path,monkeypatch):
    import http_deadline
    monkeypatch.setenv('DB_PATH',str(tmp_path/'app.db'))
    response=http_deadline.request(requests.get,server+'/',max_bytes=32768,timeout=10,stream=True,allow_redirects=False)
    assert response.status_code==200 and response.json()=={'ok':True}
    assert response.raw.closed and response._deadline_worker_verified


def test_expired_budget_does_not_start_network(server,tmp_path,monkeypatch):
    import http_deadline
    monkeypatch.setenv('DB_PATH',str(tmp_path/'app.db'))
    with pytest.raises(requests.Timeout):
        http_deadline.request(requests.get,server+'/',max_bytes=32768,deadline=time.monotonic()-1)


def test_status_only_native_request_does_not_wait_for_trickle_body(server,tmp_path,monkeypatch):
    import http_deadline
    monkeypatch.setenv('DB_PATH',str(tmp_path/'app.db'));started=time.monotonic()
    response=http_deadline.request(requests.get,server+'/trickle',max_bytes=0,status_only=True)
    assert response.status_code==200 and response._content is False and response.raw.closed
    assert time.monotonic()-started<2


def test_global_worker_slot_wait_counts_toward_total_budget(server,tmp_path,monkeypatch):
    from contextlib import ExitStack
    import http_deadline,runtime_locks
    path=str(tmp_path/'app.db');monkeypatch.setenv('DB_PATH',path)
    monkeypatch.setattr(http_deadline,'_run_worker',lambda *a:pytest.fail('All slots are owned'))
    with ExitStack() as stack:
        for index in range(http_deadline.HTTP_WORKER_SLOTS):
            stack.enter_context(runtime_locks.acquire(path,'http-slot-'+str(index),deadline=time.monotonic()+1))
        started=time.monotonic()
        with pytest.raises(requests.Timeout):http_deadline.request(requests.get,server+'/',max_bytes=32768,deadline=started+.2)
        assert time.monotonic()-started<1 and not server.hit.is_set()


def test_native_http_worker_excludes_unrelated_environment_credentials(tmp_path,monkeypatch):
    import http_deadline
    worker=tmp_path/'environment.py'
    worker.write_text('import os,sys,json\nsys.stdin.buffer.read()\nassert "UNRELATED_SECRET_FIXTURE" not in os.environ\nprint(json.dumps({"ok":True,"status":200,"headers":{},"body":"e30="}))\n')
    monkeypatch.setenv('DB_PATH',str(tmp_path/'app.db'));monkeypatch.setenv('UNRELATED_SECRET_FIXTURE','never-export-this')
    monkeypatch.setattr(http_deadline,'WORKER_PATH',worker)
    assert http_deadline.request(requests.get,'https://not-contacted.invalid',max_bytes=32768).json()=={}


def test_http_worker_does_not_survive_request_owner_exit(server,tmp_path):
    from pathlib import Path
    import subprocess,sys,os
    pidfile=tmp_path/'worker-pid';parent_script=tmp_path/'owner.py'
    backend=str(Path(__file__).parents[1])
    parent_script.write_text('import sys,os\nfrom pathlib import Path\nsys.path.insert(0,'+repr(backend)+')\nos.environ["DB_PATH"]='+repr(str(tmp_path/'app.db'))+'\nimport requests,http_deadline\nreal=http_deadline.subprocess.Popen\ndef start(*a,**k):\n p=real(*a,**k)\n Path('+repr(str(pidfile))+').write_text(str(p.pid))\n return p\nhttp_deadline.subprocess.Popen=start\nhttp_deadline.request(requests.get,'+repr(server+'/headers')+',max_bytes=32768)\n')
    owner=subprocess.Popen([sys.executable,'-B',str(parent_script)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    def running(pid):
        if os.name=='nt':
            import ctypes
            api=ctypes.WinDLL('kernel32',use_last_error=True);api.OpenProcess.restype=ctypes.c_void_p
            handle=api.OpenProcess(0x1000,False,pid)
            if not handle:return False
            code=ctypes.c_ulong();api.GetExitCodeProcess(ctypes.c_void_p(handle),ctypes.byref(code));api.CloseHandle(ctypes.c_void_p(handle))
            return code.value==259
        path=Path('/proc')/str(pid)/'stat'
        try:return path.read_text().split(') ',1)[1][0]!='Z'
        except FileNotFoundError:return False
    try:
        assert server.hit.wait(8) and pidfile.exists()
        pid=int(pidfile.read_text());owner.kill();owner.wait(timeout=3)
        until=time.monotonic()+3
        while running(pid) and time.monotonic()<until:time.sleep(.02)
        assert not running(pid)
    finally:
        if owner.poll() is None:owner.kill();owner.wait(timeout=3)


def test_budget_exhausted_during_worker_start_never_sends_request(monkeypatch):
    import io,http_deadline,process_tree
    from types import SimpleNamespace
    clock=iter([0,2]);monkeypatch.setattr(http_deadline,'time',SimpleNamespace(monotonic=lambda:next(clock)))
    class Process:
        stdin=io.BytesIO();stdout=io.BytesIO();returncode=None;pid=123
        def communicate(self,*a,**k):pytest.fail('No request may be sent after startup consumed the budget')
        def poll(self):return self.returncode
        def kill(self):self.returncode=-1
        def wait(self,**kwargs):return self.returncode
    monkeypatch.setattr(http_deadline.subprocess,'Popen',lambda *a,**k:Process())
    monkeypatch.setattr(process_tree.ProcessTree,'attach',lambda *a:None)
    with pytest.raises(requests.Timeout):http_deadline._run_worker({'max_bytes':32768},1)
