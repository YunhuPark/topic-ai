"""Bounded, short-lived Google OAuth state/candidates. Nothing is persisted.

Instances belong to one process. Restart or another worker fails closed: the
user must validate again. Credential-bearing records deliberately have no repr.
"""
from dataclasses import dataclass
import secrets
import threading
import time


@dataclass(repr=False)
class Attempt:
    owner: int
    verifier: str
    snapshot: dict
    expires: float
    used: bool = False


@dataclass(repr=False)
class Candidate:
    owner: int
    email: str
    refresh_token: str
    snapshot: dict
    expires: float


class GoogleLinkStore:
    def __init__(self, *, capacity=128, state_ttl=300, candidate_ttl=180,
                 clock=time.monotonic, auto_cleanup=True):
        self.capacity=capacity;self.state_ttl=state_ttl;self.candidate_ttl=candidate_ttl
        self.clock=clock;self.auto_cleanup=auto_cleanup
        self._states={};self._pending={};self._lock=threading.Lock();self._timer=None

    def _purge(self):
        now=self.clock()
        for items in (self._states,self._pending):
            for key in list(items):
                if items[key].expires<=now:del items[key]

    def _schedule(self):
        if self._timer:self._timer.cancel();self._timer=None
        deadlines=[v.expires for m in (self._states,self._pending) for v in m.values()]
        if deadlines and self.auto_cleanup:
            self._timer=threading.Timer(max(.01,min(deadlines)-self.clock()),self._expire)
            self._timer.daemon=True;self._timer.start()

    def _expire(self):
        with self._lock:self._purge();self._schedule()

    def begin(self, owner, snapshot):
        with self._lock:
            self._purge()
            for items in (self._states,self._pending):
                for key in list(items):
                    if items[key].owner==owner:del items[key]
            if len(self._states)+len(self._pending)>=self.capacity:
                self._schedule();raise ValueError('Verification capacity reached')
            state=secrets.token_urlsafe(32)
            record=Attempt(owner,secrets.token_urlsafe(48),snapshot,self.clock()+self.state_ttl)
            self._states[state]=record;self._schedule()
            return state,record.verifier

    def consume_state(self,state):
        with self._lock:
            self._purge();record=self._states.get(state)
            if record is None or record.used:self._schedule();raise ValueError('Invalid verification state')
            record.used=True;self._schedule();return record

    def discard_state(self,state):
        with self._lock:self._states.pop(state,None);self._schedule()

    def stage(self,state,attempt,email,refresh_token):
        with self._lock:
            self._purge()
            if self._states.get(state) is not attempt or not attempt.used:
                self._schedule();raise ValueError('Stale verification attempt')
            del self._states[state]
            ticket=secrets.token_urlsafe(32)
            self._pending[ticket]=Candidate(attempt.owner,email,refresh_token,attempt.snapshot,self.clock()+self.candidate_ttl)
            self._schedule();return ticket

    def take(self,ticket,owner):
        with self._lock:
            self._purge();record=self._pending.get(ticket)
            if record is None or record.owner!=owner:
                self._schedule();raise ValueError('Invalid verification request')
            del self._pending[ticket];self._schedule();return record

    def cancel(self,ticket,owner):
        with self._lock:
            self._purge();record=self._pending.get(ticket)
            if record is not None and record.owner==owner:del self._pending[ticket]
            self._schedule()

    def close(self):
        with self._lock:
            self._states.clear();self._pending.clear()
            if self._timer:self._timer.cancel();self._timer=None
