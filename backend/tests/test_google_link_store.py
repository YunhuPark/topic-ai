import time
import sys
from pathlib import Path
import pytest
sys.path.insert(0,str(Path(__file__).parents[1]))
from google_link_flow import GoogleLinkStore


def test_expiry_capacity_restart_and_no_secret_repr():
    clock=[0.0]
    store=GoogleLinkStore(capacity=1,state_ttl=5,candidate_ttl=3,clock=lambda:clock[0],auto_cleanup=False)
    state,_=store.begin(1,{'version':None,'email':None})
    with pytest.raises(ValueError):store.begin(2,{})
    attempt=store.consume_state(state)
    assert 'verifier' not in repr(attempt)
    ticket=store.stage(state,attempt,'fixture@example.invalid','synthetic-secret')
    assert 'synthetic-secret' not in repr(store._pending[ticket])
    clock[0]=4
    with pytest.raises(ValueError):store.take(ticket,1)
    state,_=store.begin(2,{})
    clock[0]=10
    with pytest.raises(ValueError):store.consume_state(state)
    fresh=GoogleLinkStore(auto_cleanup=False)
    with pytest.raises(ValueError):fresh.take(ticket,1)
    store.close();fresh.close()


def test_inflight_old_attempt_cannot_replace_new_attempt():
    store=GoogleLinkStore(auto_cleanup=False)
    state,_=store.begin(1,{})
    attempt=store.consume_state(state)
    newer,_=store.begin(1,{})
    with pytest.raises(ValueError):store.stage(state,attempt,'fixture@example.invalid','synthetic')
    assert store.consume_state(newer).owner==1
    store.close()


def test_idle_store_automatically_discards_expired_candidate():
    store=GoogleLinkStore(candidate_ttl=.03)
    state,_=store.begin(1,{})
    attempt=store.consume_state(state)
    store.stage(state,attempt,'fixture@example.invalid','synthetic')
    # No store method is invoked to trigger lazy cleanup.
    deadline=time.monotonic()+2
    while store._pending and time.monotonic()<deadline:time.sleep(.01)
    assert not store._pending
    store.close()
