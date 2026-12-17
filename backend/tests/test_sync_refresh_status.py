"""Authentication failures, rather than attacker-controlled text, select refresh."""
import json
import os
import types

import pytest
import requests


class UnprintableError(RuntimeError):
    def __str__(self):raise AssertionError('Exception text must never select a credential exchange')


def http_error(status,message='untrusted route/401/private'):
    response=requests.Response();response.status_code=status
    return requests.HTTPError(message,response=response)


@pytest.mark.parametrize('provider,error,should_refresh',[
    ('github',http_error(401),True),
    ('gitlab',http_error(401),True),
    ('github',http_error(403),False),
    ('github',http_error(429),False),
    ('gitlab',http_error(500),False),
    ('github',requests.HTTPError('401 without a response'),False),
    ('github',RuntimeError('401 in file metadata'),False),
    ('github',UnprintableError(),False),
    ('google',http_error(401),False),
    ('notion',http_error(401),False),
])
def test_worker_refreshes_only_confirmed_supported_provider_401(app_modules,monkeypatch,tmp_path,provider,error,should_refresh):
    import sync_supervisor as worker
    _,auth,_,rag=app_modules
    exchanges=[];attempts=[]
    def sync(source,token,user):
        attempts.append(token)
        if len(attempts)==1:raise error
        return 3
    def refresh(user,source,*,failed_access_token):
        exchanges.append((user,source,failed_access_token));return 'replacement-fixture'
    monkeypatch.setattr(worker,'enter_child_tree',lambda:None)
    monkeypatch.setattr(worker.security_audit,'sync_started',lambda *a:None)
    monkeypatch.setattr(rag,'_sync_documents_for_user',sync,raising=False)
    monkeypatch.setattr(auth,'refresh_provider_access_token',refresh)
    signal=types.SimpleNamespace(set=lambda:None,wait=lambda:None)
    previous=os.umask(0o077)
    try:worker._account_worker({'provider':provider,'user_id':1,'access_token':'original-fixture'},str(tmp_path),signal,signal)
    finally:os.umask(previous)
    result=json.loads((tmp_path/'result').read_text())
    assert result==({'ok':True,'count':3} if should_refresh else {'ok':False})
    assert exchanges==([(1,provider,'original-fixture')] if should_refresh else [])
    assert attempts==(['original-fixture','replacement-fixture'] if should_refresh else ['original-fixture'])


def test_second_401_does_not_repeat_exchange(app_modules,monkeypatch,tmp_path):
    import sync_supervisor as worker
    _,auth,_,rag=app_modules;exchanges=[]
    def fail(*args):raise http_error(401)
    monkeypatch.setattr(worker,'enter_child_tree',lambda:None)
    monkeypatch.setattr(worker.security_audit,'sync_started',lambda *a:None)
    monkeypatch.setattr(rag,'_sync_documents_for_user',fail,raising=False)
    monkeypatch.setattr(auth,'refresh_provider_access_token',lambda *a,**k:exchanges.append(True) or 'replacement-fixture')
    signal=types.SimpleNamespace(set=lambda:None,wait=lambda:None)
    previous=os.umask(0o077)
    try:worker._account_worker({'provider':'github','user_id':1,'access_token':'original-fixture'},str(tmp_path),signal,signal)
    finally:os.umask(previous)
    assert exchanges==[True] and json.loads((tmp_path/'result').read_text())=={'ok':False}
