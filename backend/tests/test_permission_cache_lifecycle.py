from concurrent.futures import ThreadPoolExecutor

import pytest

TOKEN = 'synthetic-cache-lifecycle-token'


@pytest.fixture
def cache(app_modules, monkeypatch):
    main, _, _, _ = app_modules;calls=[];clock={'wall':1000.0,'mono':10.0}
    monkeypatch.setattr(main.time,'time',lambda:clock['wall'])
    monkeypatch.setattr(main.time,'monotonic',lambda:clock['mono'])
    monkeypatch.setattr(main,'PERMISSION_CACHE_MAX_ENTRIES',4,raising=False)
    monkeypatch.setattr(main,'_check_access',lambda s,r,t:calls.append(r) or main.ACCESS_ALLOWED)
    def check(resource, token=TOKEN):
        return main._check_access_cached(1,'github',resource,{'github':token})
    return main,calls,clock,check


def test_unique_resources_cannot_exceed_cache_capacity(cache):
    main,calls,clock,check=cache
    for i in range(24):
        assert check(str(i))==main.ACCESS_ALLOWED
        assert len(main._permission_cache)<=4
    assert len(calls)==24


def test_expired_entries_reclaimed_even_when_next_probe_is_unavailable(cache,monkeypatch):
    main,calls,clock,check=cache
    for name in ['a','b','c']:check(name)
    clock['mono']+=main.PERMISSION_CACHE_TTL_SECONDS+1
    monkeypatch.setattr(main,'_check_access',lambda *args:main.ACCESS_UNAVAILABLE)
    assert check('new')==main.ACCESS_UNAVAILABLE
    assert len(main._permission_cache)==0


def test_capacity_evicts_least_recently_used_decision(cache,monkeypatch):
    main,calls,clock,check=cache;monkeypatch.setattr(main,'PERMISSION_CACHE_MAX_ENTRIES',3)
    for name in ['a','b','c']:check(name)
    check('a');check('d');check('a')
    assert calls.count('a')==1
    check('b');assert calls.count('b')==2 and len(main._permission_cache)==3


def test_token_replacement_does_not_evict_unrelated_slot(cache,monkeypatch):
    main,calls,clock,check=cache;monkeypatch.setattr(main,'PERMISSION_CACHE_MAX_ENTRIES',2)
    check('a');check('b');check('a','synthetic-replacement-token');check('b')
    assert calls==['a','b','a'] and len(main._permission_cache)==2


def test_wall_clock_rollback_cannot_extend_permission_lifetime(cache,monkeypatch):
    main,calls,clock,check=cache;check('a')
    clock['mono']+=main.PERMISSION_CACHE_TTL_SECONDS+1;clock['wall']-=10000
    monkeypatch.setattr(main,'_check_access',lambda *args:main.ACCESS_DENIED)
    assert check('a')==main.ACCESS_DENIED


def test_wall_clock_jump_does_not_prematurely_expire_permission(cache,monkeypatch):
    main,calls,clock,check=cache;check('a')
    clock['mono']+=1;clock['wall']+=10000
    monkeypatch.setattr(main,'_check_access',lambda *args:main.ACCESS_DENIED)
    assert check('a')==main.ACCESS_ALLOWED


def test_concurrent_insertions_respect_global_capacity(app_modules,monkeypatch):
    main,_,_,_=app_modules
    monkeypatch.setattr(main,'PERMISSION_CACHE_MAX_ENTRIES',8,raising=False)
    monkeypatch.setattr(main,'_check_access',lambda *args:main.ACCESS_ALLOWED)
    def check(index):
        result=main._check_access_cached(index%3,'github',str(index),{'github':TOKEN})
        with main._permission_cache_lock:size=len(main._permission_cache)
        return result,size
    with ThreadPoolExecutor(max_workers=12) as pool:results=list(pool.map(check,range(96)))
    assert all(result==main.ACCESS_ALLOWED and size<=8 for result,size in results)
    assert len(main._permission_cache)<=8


def test_slow_probe_does_not_insert_an_already_expired_decision(cache,monkeypatch):
    main,calls,clock,check=cache
    def slow(*args):
        clock['mono']+=main.PERMISSION_CACHE_TTL_SECONDS+1;return main.ACCESS_ALLOWED
    monkeypatch.setattr(main,'_check_access',slow)
    assert check('a')==main.ACCESS_ALLOWED
    assert len(main._permission_cache)==0


def test_monotonic_deadline_boundary_revalidates_exactly_at_ttl(cache):
    main,calls,clock,check=cache;check('a')
    clock['mono']+=main.PERMISSION_CACHE_TTL_SECONDS-1;check('a')
    assert len(calls)==1
    clock['mono']+=1;check('a')
    assert len(calls)==2
