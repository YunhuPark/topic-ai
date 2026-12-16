"""No-network subprocess tests for a read which never yields any response."""
from pathlib import Path
import sys,time
import pytest
sys.path.insert(0,str(Path(__file__).parents[1]))


def test_stalled_worker_is_killed_with_a_hard_deadline(tmp_path,monkeypatch):
    import google_link_worker as worker
    blocked=tmp_path/'blocked.py'
    blocked.write_text('import sys,time\nsys.stdin.buffer.read()\ntime.sleep(20)\n',encoding='utf-8')
    monkeypatch.setattr(worker,'WORKER_PATH',blocked)
    monkeypatch.setattr(worker,'VERIFY_TIMEOUT',.2)
    started=time.monotonic()
    with pytest.raises(worker.VerificationError,match='Google verification failed'):
        worker.run_verification({'code':'synthetic-only'})
    assert time.monotonic()-started<3


def test_worker_environment_excludes_unrelated_credentials(tmp_path,monkeypatch):
    import google_link_worker as worker
    check=tmp_path/'environment.py'
    check.write_text('import os,sys,json\nsys.stdin.buffer.read()\nassert "SYNTHETIC_OTHER_SECRET" not in os.environ\nprint(json.dumps({"email":"fixture@example.invalid","refresh_token":"synthetic-refresh"}))\n',encoding='utf-8')
    monkeypatch.setenv('SYNTHETIC_OTHER_SECRET','synthetic-value')
    monkeypatch.setattr(worker,'WORKER_PATH',check)
    assert worker.run_verification({'code':'synthetic-only'})['refresh_token']=='synthetic-refresh'


def test_real_worker_rejects_missing_input_before_any_http():
    import google_link_worker as worker
    with pytest.raises(worker.VerificationError):worker.run_verification({})


def test_worker_capacity_rejects_without_spawning(monkeypatch):
    import google_link_worker as worker
    slots=worker._SLOTS
    assert slots.acquire(blocking=False) and slots.acquire(blocking=False)
    try:
        monkeypatch.setattr(worker.subprocess,'Popen',lambda *a,**k:pytest.fail('capacity must reject before spawning'))
        with pytest.raises(worker.VerificationError):worker.run_verification({})
    finally:slots.release();slots.release()
