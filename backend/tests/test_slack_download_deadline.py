"""Real worker lifecycle and local HTTP only; no live Slack/index/model calls."""
import importlib
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer

import pytest

BACKEND=Path(__file__).parents[1];sys.path.insert(0,str(BACKEND))
from connectors import slack_download as download
from test_google_worker_lifetime import running


@pytest.fixture
def local_worker(tmp_path,monkeypatch):
    paths=[];stop=threading.Event()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            paths.append(self.path)
            try:
                if self.path.startswith('/redirect'):
                    time.sleep(.45);self.send_response(302);self.send_header('Location','/redirect-next');self.send_header('Content-Length','0');self.end_headers()
                elif self.path=='/headers':
                    stop.wait(8);self.send_response(200);self.end_headers()
                elif self.path=='/trickle':
                    self.send_response(200);self.send_header('Content-Length','1000');self.end_headers()
                    for _ in range(1000):
                        if stop.is_set():break
                        self.wfile.write(b'x');self.wfile.flush();time.sleep(.04)
                else:
                    self.send_response(200);self.send_header('Content-Length','5');self.end_headers();self.wfile.write(b'hello')
            except (OSError,ConnectionError):pass
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);server.daemon_threads=True
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    fixture=tmp_path/'local-worker.py'
    fixture.write_text(
        'import sys,runpy\nfrom urllib.parse import urlsplit\n'
        f'sys.path.insert(0,{str(BACKEND)!r})\n'
        'from connectors import slack_download as download\n'
        'session=download.requests.Session();session.trust_env=False;original=session.get\n'
        'def local(url,**kwargs):\n'
        f' return original("http://127.0.0.1:{server.server_port}"+urlsplit(url).path,**kwargs)\n'
        'download.requests.get=local\n'
        f'runpy.run_path({str(download.WORKER)!r},run_name="__main__")\n',encoding='utf-8')
    monkeypatch.setattr(download,'WORKER',fixture)
    try:yield paths
    finally:stop.set();server.shutdown();server.server_close();thread.join(2)


@pytest.mark.parametrize('path',['/headers','/trickle','/redirect'])
def test_one_budget_stops_headers_trickle_and_cumulative_redirects_and_recovers(local_worker,monkeypatch,path):
    monkeypatch.setattr(download,'DOWNLOAD_WALL_SECONDS',1.8)
    started=time.monotonic()
    with pytest.raises(download.SlackDownloadError,match='time budget'):
        download.download_slack_file('https://files.slack.com'+path,{'Authorization':'Bearer synthetic-fixture'})
    assert time.monotonic()-started<5
    assert local_worker and (not path.startswith('/redirect') or len(local_worker)>=2)
    # A timeout must free the shared slot and return no partial/truncated body.
    monkeypatch.setattr(download,'DOWNLOAD_WALL_SECONDS',5)
    assert download.download_slack_file('https://files.slack.com/valid',{})==b'hello'


def test_busy_shared_document_slot_does_not_start_worker(monkeypatch):
    assert download._SLOT.acquire(blocking=False)
    try:
        monkeypatch.setattr(download.subprocess,'Popen',lambda *a,**k:pytest.fail('Busy downloader spawned'))
        with pytest.raises(download.SlackDownloadError,match='busy'):download.download_slack_file('https://files.slack.com/x',{})
    finally:download._SLOT.release()


@pytest.mark.parametrize('url,headers',[('https://evil.test/x',{}),('https://files.slack.com/x',{'Authorization':'x'*33000})])
def test_invalid_or_oversized_input_is_refused_before_spawning(monkeypatch,url,headers):
    monkeypatch.setattr(download.subprocess,'Popen',lambda *a,**k:pytest.fail('Invalid input spawned'))
    with pytest.raises(ValueError):download.download_slack_file(url,headers)


def test_startup_time_is_not_given_a_fresh_budget(tmp_path,monkeypatch):
    worker=tmp_path/'waiting.py';worker.write_text('import sys,time;sys.stdin.buffer.read();time.sleep(10)')
    monkeypatch.setattr(download,'WORKER',worker);monkeypatch.setattr(download,'DOWNLOAD_WALL_SECONDS',.1)
    original=subprocess.Popen;processes=[]
    def delayed(*a,**k):
        process=original(*a,**k);processes.append(process);time.sleep(.15);return process
    monkeypatch.setattr(download.subprocess,'Popen',delayed)
    with pytest.raises(download.SlackDownloadError,match='time budget'):download.download_slack_file('https://files.slack.com/x',{})
    assert len(processes)==1 and processes[0].poll() is not None


@pytest.mark.parametrize('kind',['oversize','failed','cancelled'])
def test_output_or_cancellation_failure_cleans_worker_and_releases_slot(tmp_path,monkeypatch,kind):
    worker=tmp_path/'fixture.py'
    worker.write_text("import sys,time;sys.stdin.buffer.read();sys.stdout.buffer.write(b'x'*11);sys.stdout.buffer.flush();"+('raise SystemExit(1)' if kind=='failed' else ''))
    monkeypatch.setattr(download,'WORKER',worker);monkeypatch.setattr(download,'_MAX_ATTACHMENT_BYTES',10)
    original=subprocess.Popen;processes=[]
    def launch(*a,**k):
        process=original(*a,**k);processes.append(process)
        if kind=='cancelled':
            def cancel(*a,**k):raise KeyboardInterrupt
            process.communicate=cancel
        return process
    monkeypatch.setattr(download.subprocess,'Popen',launch)
    with pytest.raises(KeyboardInterrupt if kind=='cancelled' else download.SlackDownloadError):
        download.download_slack_file('https://files.slack.com/x',{})
    assert processes[0].poll() is not None
    assert download._SLOT.acquire(blocking=False);download._SLOT.release()


def test_real_worker_uses_private_pipes_clean_environment_and_no_app_imports(tmp_path,monkeypatch):
    fixture=tmp_path/'inspect-worker.py'
    fixture.write_text(
        'import os,sys,stat,runpy\n'
        f'sys.path.insert(0,{str(BACKEND)!r})\n'
        'from connectors import slack_download as download\n'
        'def inspect(url,headers):\n'
        ' assert headers["Authorization"]=="Bearer synthetic-fixture"\n'
        ' assert os.getenv("TEST_PROVIDER_SECRET") is None and len(sys.argv)==1\n'
        ' assert not {"auth","db","dotenv","rag_pipeline"}&set(sys.modules)\n'
        ' if os.name=="posix":\n'
        '  assert stat.S_IMODE(os.fstat(1).st_mode)==0o600\n'
        ' return b"ok"\n'
        'download._download_slack_file=inspect\n'
        f'runpy.run_path({str(download.WORKER)!r},run_name="__main__")\n',encoding='utf-8')
    monkeypatch.setenv('TEST_PROVIDER_SECRET','synthetic-must-not-inherit');monkeypatch.setattr(download,'WORKER',fixture)
    assert download.download_slack_file('https://files.slack.com/fixture',{'Authorization':'Bearer synthetic-fixture'})==b'ok'


def test_real_entrypoint_worker_dies_with_owner(tmp_path):
    marker=tmp_path/'heartbeat';fixture=tmp_path/'heartbeat-worker.py'
    fixture.write_text(
        'import os,sys,time,runpy\nfrom pathlib import Path\n'
        f'sys.path.insert(0,{str(BACKEND)!r})\n'
        'from connectors import slack_download as download\n'
        'def heartbeat(url,headers):\n'
        f' marker=Path({str(marker)!r})\n'
        ' while True:\n'
        '  marker.write_text(str(os.getpid()));time.sleep(.04)\n'
        'download._download_slack_file=heartbeat\n'
        f'runpy.run_path({str(download.WORKER)!r},run_name="__main__")\n',encoding='utf-8')
    owner_code=(f'import sys\nsys.path.insert(0,{str(BACKEND)!r})\nfrom connectors import slack_download as d\n'
                f'd.WORKER=__import__("pathlib").Path({str(fixture)!r})\n'
                'd.download_slack_file("https://files.slack.com/fixture",{})\n')
    owner=subprocess.Popen([sys.executable,'-E','-B','-c',owner_code],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                           creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    child=None
    try:
        deadline=time.monotonic()+8
        while not marker.exists() and time.monotonic()<deadline:time.sleep(.04)
        assert marker.exists();child=int(marker.read_text());assert running(child)
        owner.kill();owner.wait(3)
        deadline=time.monotonic()+4
        while running(child) and time.monotonic()<deadline:time.sleep(.04)
        assert not running(child)
        before=marker.read_bytes();time.sleep(.1);assert marker.read_bytes()==before
    finally:
        if owner.poll() is None:owner.kill();owner.wait(3)
        if child is not None and running(child):
            try:os.kill(child,9)
            except ProcessLookupError:pass


def test_connector_delegates_to_bounded_entrypoint(monkeypatch):
    monkeypatch.setitem(sys.modules,'dotenv',types.SimpleNamespace(load_dotenv=lambda *a,**k:False))
    connector=importlib.import_module('connectors.slack_connector')
    assert connector._download_slack_file is download.download_slack_file
