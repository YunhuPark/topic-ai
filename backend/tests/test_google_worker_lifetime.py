"""Synthetic workers only: no OAuth, credentials, app database or paid calls."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

BACKEND = Path(__file__).parents[1]
sys.path.insert(0, str(BACKEND))


def running(pid):
    if os.name == 'nt':
        import ctypes
        api = ctypes.WinDLL('kernel32', use_last_error=True)
        api.OpenProcess.restype = ctypes.c_void_p
        handle = api.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            api.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
            return code.value == 259
        finally:
            api.CloseHandle(ctypes.c_void_p(handle))
    try:
        return (Path('/proc') / str(pid) / 'stat').read_text().split(') ', 1)[1][0] != 'Z'
    except FileNotFoundError:
        return False


def test_real_google_entrypoint_worker_dies_with_owner(tmp_path):
    # Trace the real entrypoint immediately before verify's first instruction.
    # Replace only its network work with a heartbeat; keep lifetime guards real.
    marker = tmp_path / 'heartbeat'
    fixture = tmp_path / 'fixture.py'
    fixture.write_text(
        'import os,sys,time,runpy\nfrom pathlib import Path\n'
        f'sys.path.insert(0,{str(BACKEND)!r})\n'
        'def trace(frame,event,arg):\n'
        ' if event=="call" and frame.f_code.co_name=="verify":\n'
        f'  marker=Path({str(marker)!r})\n'
        '  while True:\n'
        '   marker.write_text(str(os.getpid()))\n   time.sleep(.05)\n'
        ' return trace\n'
        'sys.settrace(trace)\n'
        f'runpy.run_path({str(BACKEND / "google_link_worker.py")!r},run_name="__main__")\n'
    )
    owner_script = tmp_path / 'owner.py'
    owner_script.write_text(
        'import sys\nfrom pathlib import Path\n'
        f'sys.path.insert(0,{str(BACKEND)!r})\n'
        'import google_link_worker as worker\n'
        f'worker.WORKER_PATH=Path({str(fixture)!r})\n'
        'worker.run_verification({"code":"synthetic"})\n'
    )
    owner = subprocess.Popen([sys.executable, '-B', str(owner_script)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    pid = None
    try:
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            assert owner.poll() is None
            time.sleep(.02)
        assert marker.exists()
        pid = int(marker.read_text())
        owner.kill()
        owner.wait(timeout=3)
        deadline = time.monotonic() + 3
        while running(pid) and time.monotonic() < deadline:
            time.sleep(.02)
        assert not running(pid), 'Google verification survived its request owner'
    finally:
        if owner.poll() is None:
            owner.kill()
            owner.wait(timeout=3)
        if pid and running(pid):
            os.kill(pid, signal.SIGTERM)


def test_parent_identity_is_internal_not_caller_controlled(tmp_path, monkeypatch):
    import google_link_worker as worker
    fixture = tmp_path / 'identity.py'
    fixture.write_text(
        'import os,sys,json\np=json.loads(sys.stdin.buffer.read())\n'
        f'assert p["_parent_pid"]=={os.getpid()}\n'
        'print(json.dumps({"email":"fixture@example.invalid","refresh_token":"synthetic"}))\n'
    )
    monkeypatch.setattr(worker, 'WORKER_PATH', fixture)
    payload = {'_parent_pid': -1}
    assert worker.run_verification(payload)['email'] == 'fixture@example.invalid'
    assert payload == {'_parent_pid': -1}


@pytest.mark.parametrize('late_at', ['startup', 'response'])
def test_startup_and_response_processing_share_total_budget(monkeypatch, late_at):
    import google_link_worker as worker
    import process_tree
    clock = [0]
    sent = []
    valid = json.dumps({'email':'fixture@example.invalid', 'refresh_token':'synthetic'}).encode()
    class Process:
        returncode = 0
        stdin = stdout = None
        def communicate(self, *a, **k):
            sent.append(True)
            clock[0] = 2
            return valid, None
        def poll(self): return 0
        def wait(self, **k): return 0
    def launch(*a, **k):
        if late_at == 'startup': clock[0] = 2
        return Process()
    def old_run(*a, **k):
        clock[0] = 2
        return SimpleNamespace(returncode=0, stdout=valid)
    monkeypatch.setattr(worker, 'VERIFY_TIMEOUT', 1)
    monkeypatch.setattr(worker, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(worker.subprocess, 'Popen', launch)
    monkeypatch.setattr(worker.subprocess, 'run', old_run)
    monkeypatch.setattr(process_tree.ProcessTree, 'attach', lambda *a: None)
    with pytest.raises(worker.VerificationError): worker.run_verification({})
    assert bool(sent) == (late_at == 'response')


def test_windows_job_failure_never_dispatches_and_reaps_child(monkeypatch):
    import google_link_worker as worker
    import process_tree
    closed = []
    class Pipe:
        def close(self): closed.append(True)
    class Process:
        stdin = Pipe(); stdout = Pipe(); returncode = None
        def communicate(self, *a, **k): pytest.fail('Unprotected worker must not receive credentials')
        def poll(self): return self.returncode
        def kill(self): self.returncode = -1
        def wait(self, **k): return self.returncode
    process = Process()
    monkeypatch.setattr(worker, 'os', SimpleNamespace(name='nt', environ=os.environ, getpid=os.getpid))
    monkeypatch.setattr(worker.subprocess, 'Popen', lambda *a, **k: process)
    monkeypatch.setattr(worker.subprocess, 'run', lambda *a, **k: pytest.fail('Requires guarded Popen'))
    def attach(tree, process):
        class Api:
            def CloseHandle(self, handle): closed.append(handle)
        tree.job = (Api(), 'job')
        raise OSError('synthetic attachment failure')
    monkeypatch.setattr(process_tree.ProcessTree, 'attach', attach)
    with pytest.raises(worker.VerificationError): worker.run_verification({})
    assert process.poll() == -1 and closed.count(True) == 2 and 'job' in closed


def test_cancellation_reaps_child_closes_pipes_and_releases_capacity(monkeypatch):
    import google_link_worker as worker
    import process_tree
    closed = []
    class Pipe:
        def close(self): closed.append(True)
    class Process:
        stdin = Pipe(); stdout = Pipe(); returncode = None
        def communicate(self, *a, **k): raise KeyboardInterrupt()
        def poll(self): return self.returncode
        def kill(self): self.returncode = -1
        def wait(self, **k): return self.returncode
    process = Process()
    monkeypatch.setattr(worker.subprocess, 'Popen', lambda *a, **k: process)
    monkeypatch.setattr(worker.subprocess, 'run', lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt()))
    monkeypatch.setattr(process_tree.ProcessTree, 'attach', lambda *a: None)
    with pytest.raises(KeyboardInterrupt): worker.run_verification({})
    assert process.poll() == -1 and len(closed) == 2
    assert worker._SLOTS.acquire(False) and worker._SLOTS.acquire(False)
    worker._SLOTS.release(); worker._SLOTS.release()
