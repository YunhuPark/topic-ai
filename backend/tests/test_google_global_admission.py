"""Real process contention with synthetic workers; no provider or app DB calls."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

BACKEND=Path(__file__).parents[1]
sys.path.insert(0,str(BACKEND))
import google_link_worker as worker
import runtime_locks


@pytest.fixture(autouse=True)
def isolated_database_path(tmp_path,monkeypatch):
    monkeypatch.setenv('DB_PATH',str(tmp_path/'app.db'))


def available(database):
    fds=[]
    try:
        for index in range(2):
            fd=runtime_locks.try_lock(database,'google-verify-slot-'+str(index))
            if fd is not None:fds.append(fd)
        return len(fds)
    finally:
        for fd in fds:runtime_locks.release(fd)


def wait_for(path,process,seconds=10):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        try:return path.read_text()
        except FileNotFoundError:pass
        assert process.poll() is None,'fixture owner exited before result'
        time.sleep(.02)
    pytest.fail('fixture did not reach expected state')


@pytest.mark.parametrize('release_mode',['normal','crash'])
def test_independent_owners_share_two_slots_and_recover_after_exit(tmp_path,release_mode):
    gate=tmp_path/'release';fixture=tmp_path/'synthetic.py';owner=tmp_path/'owner.py'
    fixture.write_text('import json,sys,time\nfrom pathlib import Path\np=json.loads(sys.stdin.buffer.read())\n'
        'marker=Path(p["marker"]);temporary=marker.with_suffix(".tmp")\n'
        'temporary.write_text("started");temporary.replace(marker)\n'
        'while not Path(p["gate"]).exists():time.sleep(.02)\n'
        'print(json.dumps({"email":"fixture@example.invalid","refresh_token":"synthetic"}))\n')
    owner.write_text('import json,sys\nfrom pathlib import Path\n'
        f'sys.path.insert(0,{str(BACKEND)!r})\nimport google_link_worker as worker\n'
        f'worker.WORKER_PATH=Path({str(fixture)!r})\n'
        'try:\n worker.run_verification({"marker":sys.argv[1],"gate":sys.argv[2]});result="success"\n'
        'except worker.VerificationError:result="rejected"\n'
        'p=Path(sys.argv[3]);temporary=p.with_suffix(".tmp");temporary.write_text(result);temporary.replace(p)\n')
    processes=[]
    def launch(index):
        marker=tmp_path/f'marker-{index}';result=tmp_path/f'result-{index}'
        p=subprocess.Popen([sys.executable,'-B',str(owner),str(marker),str(gate),str(result)],
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        processes.append(p);return p,marker,result
    try:
        first,m1,r1=launch(1);assert wait_for(m1,first)=='started'
        second,m2,r2=launch(2);assert wait_for(m2,second)=='started'
        third,m3,r3=launch(3)
        assert wait_for(r3,third,3)=='rejected' and not m3.exists()
        third.wait(timeout=3)
        if release_mode=='crash':
            first.kill();first.wait(timeout=3)
        else:
            gate.touch();first.wait(timeout=5);second.wait(timeout=5)
            assert r1.read_text()==r2.read_text()=='success'
        # Re-admission after normal completion or a killed lock owner.
        gate.touch()
        fourth,m4,r4=launch(4)
        assert wait_for(r4,fourth)=='success' and m4.exists()
        fourth.wait(timeout=3)
    finally:
        gate.touch()
        for p in processes:
            try:p.wait(timeout=5)
            except subprocess.TimeoutExpired:p.kill();p.wait(timeout=3)


def test_occupied_first_slot_uses_second(tmp_path,monkeypatch):
    database=os.environ['DB_PATH']
    def run(*a):
        assert available(database)==0
        return b'{"email":"fixture@example.invalid","refresh_token":"synthetic"}'
    monkeypatch.setattr(worker,'_run_worker',run)
    with runtime_locks.acquire(database,'google-verify-slot-0',deadline=time.monotonic()+1):
        assert worker.run_verification({})['refresh_token']=='synthetic'
    assert available(database)==2


def test_both_slots_busy_reject_before_process_creation(monkeypatch):
    database=os.environ['DB_PATH']
    monkeypatch.setattr(worker.subprocess,'Popen',lambda *a,**k:pytest.fail('Busy admission must not spawn'))
    with ExitStack() as stack:
        for index in range(2):
            stack.enter_context(runtime_locks.acquire(database,'google-verify-slot-'+str(index),deadline=time.monotonic()+1))
        started=time.monotonic()
        with pytest.raises(worker.VerificationError,match='^Google verification failed$'):worker.run_verification({})
        assert time.monotonic()-started<1


@pytest.mark.parametrize('outcome',['success','invalid','cancel'])
def test_slot_owned_through_worker_cleanup_then_released(monkeypatch,outcome):
    database=os.environ['DB_PATH'];observed=[]
    def run(*a):
        try:
            if outcome=='cancel':raise KeyboardInterrupt()
            return b'{}' if outcome=='invalid' else b'{"email":"fixture@example.invalid","refresh_token":"synthetic"}'
        finally:observed.append(available(database))
    monkeypatch.setattr(worker,'_run_worker',run)
    if outcome=='success':assert worker.run_verification({})['refresh_token']=='synthetic'
    else:
        with pytest.raises(KeyboardInterrupt if outcome=='cancel' else worker.VerificationError):worker.run_verification({})
    assert observed==[1] and available(database)==2
    assert worker._SLOTS.acquire(False) and worker._SLOTS.acquire(False)
    worker._SLOTS.release();worker._SLOTS.release()


def test_unavailable_private_lock_storage_fails_before_spawn(monkeypatch):
    def denied(*a):raise OSError('synthetic lock storage failure')
    monkeypatch.setattr(runtime_locks,'try_lock',denied)
    monkeypatch.setattr(worker,'_run_worker',lambda *a:pytest.fail('Unprotected verification must not start'))
    with pytest.raises(worker.VerificationError,match='^Google verification failed$'):worker.run_verification({})
    assert worker._SLOTS.acquire(False) and worker._SLOTS.acquire(False)
    worker._SLOTS.release();worker._SLOTS.release()


def test_database_boundaries_are_independent(tmp_path,monkeypatch):
    other=str(tmp_path/'other.db')
    monkeypatch.setattr(worker,'_run_worker',lambda *a:b'{"email":"fixture@example.invalid","refresh_token":"synthetic"}')
    with ExitStack() as stack:
        for index in range(2):stack.enter_context(runtime_locks.acquire(other,'google-verify-slot-'+str(index),deadline=time.monotonic()+1))
        assert worker.run_verification({})['refresh_token']=='synthetic'


def test_http_slots_have_a_separate_namespace(monkeypatch):
    database=os.environ['DB_PATH']
    def run(*a):
        assert available(database)==1
        return b'{"email":"fixture@example.invalid","refresh_token":"synthetic"}'
    monkeypatch.setattr(worker,'_run_worker',run)
    with ExitStack() as stack:
        for index in range(4):stack.enter_context(runtime_locks.acquire(database,'http-slot-'+str(index),deadline=time.monotonic()+1))
        assert worker.run_verification({})['refresh_token']=='synthetic'
