import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

SOURCES = ['gdrive', 'github', 'gitlab', 'slack', 'notion']
OLD = 'synthetic-old-provider-token-unique'
NEW = 'synthetic-new-provider-token-unique'


@pytest.mark.parametrize('source', SOURCES)
def test_removed_credential_cannot_reuse_cached_allow(app_modules, monkeypatch, source):
    main, _, _, _ = app_modules;calls=[]
    def check(s, resource, tokens):
        calls.append(tokens.get(s));return main.ACCESS_ALLOWED
    monkeypatch.setattr(main, '_check_access', check)
    assert main._check_access_cached(1,source,'fixture',{source:OLD})==main.ACCESS_ALLOWED
    assert main._check_access_cached(1,source,'fixture',{})==main.ACCESS_DENIED
    assert main._check_access_cached(1,source,'fixture',{source:None})==main.ACCESS_DENIED
    assert calls==[OLD]


@pytest.mark.parametrize('source', SOURCES)
def test_changed_credential_cannot_reuse_previous_allow(app_modules, monkeypatch, source):
    main, _, _, _ = app_modules;calls=[]
    def check(s, resource, tokens):
        calls.append(tokens.get(s));return main.ACCESS_ALLOWED if tokens[s]==OLD else main.ACCESS_DENIED
    monkeypatch.setattr(main,'_check_access',check)
    assert main._check_access_cached(1,source,'fixture',{source:OLD})==main.ACCESS_ALLOWED
    assert main._check_access_cached(1,source,'fixture',{source:NEW})==main.ACCESS_DENIED
    assert calls==[OLD,NEW]


@pytest.mark.parametrize('source', SOURCES)
def test_changed_credential_can_recover_from_old_deny(app_modules, monkeypatch, source):
    main, _, _, _ = app_modules
    monkeypatch.setattr(main,'_check_access',lambda s,r,t:main.ACCESS_ALLOWED if t[s]==NEW else main.ACCESS_DENIED)
    assert main._check_access_cached(1,source,'fixture',{source:OLD})==main.ACCESS_DENIED
    assert main._check_access_cached(1,source,'fixture',{source:NEW})==main.ACCESS_ALLOWED


def test_matching_credential_reuses_cache_without_plaintext_storage(app_modules, monkeypatch):
    main, _, _, _ = app_modules;calls=[]
    monkeypatch.setattr(main,'_check_access',lambda *args:calls.append(True) or main.ACCESS_ALLOWED)
    for _ in range(2):assert main._check_access_cached(1,'github','fixture',{'github':OLD})==main.ACCESS_ALLOWED
    assert len(calls)==1 and OLD not in repr(main._permission_cache)
    for i in range(12):main._check_access_cached(1,'github','fixture',{'github':f'rotated-synthetic-{i}'})
    assert len(main._permission_cache)==1  # Rotation does not add cache slots.


def test_user_and_resource_isolation_is_preserved(app_modules, monkeypatch):
    main, _, _, _ = app_modules;calls=[]
    monkeypatch.setattr(main,'_check_access',lambda *args:calls.append(True) or main.ACCESS_ALLOWED)
    for uid,resource in [(1,'a'),(2,'a'),(1,'b')]:
        assert main._check_access_cached(uid,'github',resource,{'github':OLD})==main.ACCESS_ALLOWED
    assert len(calls)==3


def test_late_old_probe_cannot_grant_access_to_new_credential(app_modules, monkeypatch):
    main, _, _, _ = app_modules;entered=threading.Event();release=threading.Event()
    def check(s,r,t):
        if t[s]==OLD:
            entered.set();assert release.wait(10);return main.ACCESS_ALLOWED
        return main.ACCESS_DENIED
    monkeypatch.setattr(main,'_check_access',check)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(main._check_access_cached,1,'github','fixture',{'github':OLD})
        try:
            assert entered.wait(10)
            assert main._check_access_cached(1,'github','fixture',{'github':NEW})==main.ACCESS_DENIED
        finally:release.set()
        assert future.result(timeout=10)==main.ACCESS_ALLOWED
    assert main._check_access_cached(1,'github','fixture',{'github':NEW})==main.ACCESS_DENIED


def test_inflight_probe_uses_the_captured_credential(app_modules, monkeypatch):
    main, _, _, _ = app_modules;entered=threading.Event();release=threading.Event();seen=[]
    shared={'github':OLD}
    def check(s,r,t):
        entered.set();assert release.wait(10);seen.append(t[s])
        return main.ACCESS_ALLOWED if t[s]==OLD else main.ACCESS_DENIED
    monkeypatch.setattr(main,'_check_access',check)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(main._check_access_cached,1,'github','fixture',shared)
        try:
            assert entered.wait(10);shared['github']=NEW
        finally:release.set()
        assert future.result(timeout=10)==main.ACCESS_ALLOWED
    assert seen==[OLD]
    assert main._check_access_cached(1,'github','fixture',shared)==main.ACCESS_DENIED


def test_unavailable_new_credential_never_falls_back_to_old_allow(app_modules, monkeypatch):
    main, _, _, _ = app_modules;calls=[]
    def check(s,r,t):
        calls.append(t[s]);return main.ACCESS_ALLOWED if t[s]==OLD else main.ACCESS_UNAVAILABLE
    monkeypatch.setattr(main,'_check_access',check)
    assert main._check_access_cached(1,'github','fixture',{'github':OLD})==main.ACCESS_ALLOWED
    for _ in range(2):assert main._check_access_cached(1,'github','fixture',{'github':NEW})==main.ACCESS_UNAVAILABLE
    assert calls==[OLD,NEW,NEW]


def test_expiration_still_forces_revalidation(app_modules, monkeypatch):
    main, _, _, _ = app_modules;now=[1000];calls=[]
    monkeypatch.setattr(main.time,'monotonic',lambda:now[0])
    monkeypatch.setattr(main,'_check_access',lambda *args:calls.append(True) or main.ACCESS_ALLOWED)
    main._check_access_cached(1,'github','fixture',{'github':OLD})
    now[0]+=main.PERMISSION_CACHE_TTL_SECONDS+1
    main._check_access_cached(1,'github','fixture',{'github':OLD})
    assert len(calls)==2


def test_refresh_retry_uses_new_credential_and_current_cache_format(app_modules, monkeypatch):
    main, auth, _, _ = app_modules;calls=[]
    def check(s,r,t):
        calls.append(t[s]);return main.ACCESS_AUTH_FAILED if t[s]==OLD else main.ACCESS_ALLOWED
    monkeypatch.setattr(main,'_check_access',check)
    monkeypatch.setattr(auth,'refresh_provider_access_token',lambda uid,provider,**kw:NEW)
    tokens={'gitlab':OLD};resources={('gitlab','fixture')}
    assert main._resolve_permissions(1,resources,tokens)=={('gitlab','fixture'):main.ACCESS_ALLOWED}
    assert main._check_access_cached(1,'gitlab','fixture',tokens)==main.ACCESS_ALLOWED
    assert calls==[OLD,NEW]
