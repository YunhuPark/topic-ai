"""Offline credential-boundary tests: synthetic responses, no real tokens/network."""
import importlib
from pathlib import Path
import sys
import types

import pytest
import requests


@pytest.fixture
def modules(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1]))
    monkeypatch.setitem(sys.modules,'dotenv',types.SimpleNamespace(load_dotenv=lambda *a,**k:False))
    return {name:importlib.import_module('connectors.'+name+'_connector') for name in ['github','gitlab','slack','notion']}


def response(status=200,location=None):
    r=requests.Response();r.status_code=status;r._content=b'{"ok":true}';r._content_consumed=True
    if location is not None:r.headers['Location']=location
    return r


@pytest.mark.parametrize('name,path',[('github','/user/repos'),('gitlab','/projects'),('slack','conversations.list'),('notion','/users/me')])
def test_foreign_redirect_never_receives_credentials(modules,monkeypatch,name,path):
    calls=[]
    def send(method,url,**kwargs):
        calls.append((url,kwargs))
        return response(302,'https://foreign.invalid/collect')
    monkeypatch.setattr(requests,'request',send)
    with pytest.raises(RuntimeError):modules[name]._request('GET',path,{'PRIVATE-TOKEN':'synthetic'})
    assert len(calls)==1 and calls[0][1]['allow_redirects'] is False


@pytest.mark.parametrize('target',['https://foreign.invalid/page','http://api.github.com/user','https://api.github.com:444/user','https://api.github.com:0/user','https://user@api.github.com/user','https://api.github.com/user#fragment'])
def test_foreign_or_ambiguous_pagination_target_rejected_before_send(modules,monkeypatch,target):
    calls=[]
    monkeypatch.setattr(requests,'request',lambda *a,**k:calls.append(a) or response())
    with pytest.raises(RuntimeError):modules['github']._request('GET',target,{'Authorization':'Bearer synthetic'})
    assert calls==[]


def test_same_origin_repository_move_is_bounded_and_preserves_method(modules,monkeypatch):
    calls=[]
    def send(method,url,**kwargs):
        calls.append((method,url,kwargs))
        return response(301,'https://api.github.com/repositories/123') if len(calls)==1 else response()
    monkeypatch.setattr(requests,'request',send)
    assert modules['github']._request('GET','/repos/owner/old',{'Authorization':'Bearer synthetic'},params={'x':'1'}).status_code==200
    assert [v[0] for v in calls]==['GET','GET']
    assert calls[1][1]=='https://api.github.com/repositories/123'
    assert 'params' not in calls[1][2] and all(v[2]['allow_redirects'] is False for v in calls)


def test_redirect_loop_is_bounded(modules,monkeypatch):
    calls=[]
    monkeypatch.setattr(requests,'request',lambda *a,**k:calls.append(a) or response(302,'/user/repos'))
    with pytest.raises(RuntimeError):modules['github']._request('GET','/user/repos',{'Authorization':'Bearer synthetic'})
    assert len(calls)<=4


def test_post_redirect_does_not_replay_search_body(modules,monkeypatch):
    calls=[]
    monkeypatch.setattr(requests,'request',lambda *a,**k:calls.append((a,k)) or response(307,'https://api.notion.com/v1/search'))
    with pytest.raises(RuntimeError):modules['notion']._request('POST','/search',{'Authorization':'Bearer synthetic'},json={'query':'private'})
    assert len(calls)==1 and calls[0][1]['allow_redirects'] is False


def test_gitlab_configured_api_prefix_cannot_redirect_to_login(modules,monkeypatch):
    monkeypatch.setenv('GITLAB_URL','https://selfhost.invalid/gitlab')
    calls=[]
    monkeypatch.setattr(requests,'request',lambda *a,**k:calls.append(a) or response(302,'/users/sign_in'))
    with pytest.raises(RuntimeError):modules['gitlab']._request('GET','/projects',{'PRIVATE-TOKEN':'synthetic'})
    assert len(calls)==1


@pytest.mark.parametrize('suffix',['/../secret','/%2e%2e/secret','/%5c..%5csecret'])
def test_gitlab_dot_segments_cannot_escape_api_prefix(modules,monkeypatch,suffix):
    monkeypatch.setenv('GITLAB_URL','https://selfhost.invalid/gitlab')
    calls=[]
    monkeypatch.setattr(requests,'request',lambda *a,**k:calls.append(a) or response())
    with pytest.raises(RuntimeError):modules['gitlab']._request('GET','https://selfhost.invalid/gitlab/api/v4'+suffix,{'PRIVATE-TOKEN':'synthetic'})
    assert calls==[]


def test_configured_selfhost_encoded_project_and_normal_post_still_work(modules,monkeypatch):
    monkeypatch.setenv('GITLAB_URL','http://selfhost.invalid/gitlab')
    calls=[]
    monkeypatch.setattr(requests,'request',lambda *a,**k:calls.append((a,k)) or response())
    assert modules['gitlab']._request('GET','/projects/team%2Frepo',{'PRIVATE-TOKEN':'synthetic'}).status_code==200
    assert modules['notion']._request('POST','/search',{'Authorization':'Bearer synthetic'},json={'query':'fixture'})=={'ok':True}
    assert calls[0][0][1]=='http://selfhost.invalid/gitlab/api/v4/projects/team%2Frepo'
    assert calls[1][1]['json']=={'query':'fixture'} and all(v[1]['timeout']==30 for v in calls)


def test_actual_requests_transport_never_sends_private_token_to_foreign_host(modules,monkeypatch):
    sent=[]
    def send(adapter,prepared,**kwargs):
        sent.append(prepared)
        r=response(302,'https://foreign.invalid/collect');r.request=prepared;r.url=prepared.url
        return r
    monkeypatch.setattr(requests.adapters.HTTPAdapter,'send',send)
    with pytest.raises(RuntimeError):modules['gitlab']._request('GET','/projects',{'PRIVATE-TOKEN':'synthetic'})
    assert len(sent)==1 and sent[0].url.startswith('https://gitlab.com/api/v4/')
    assert sent[0].headers['PRIVATE-TOKEN']=='synthetic'


def test_actual_requests_preparation_preserves_safe_move_and_location_query(modules,monkeypatch):
    sent=[]
    def send(adapter,prepared,**kwargs):
        sent.append(prepared)
        r=response(301,'https://api.github.com/repositories/123?next=2') if len(sent)==1 else response()
        r.request=prepared;r.url=prepared.url
        return r
    monkeypatch.setattr(requests.adapters.HTTPAdapter,'send',send)
    assert modules['github']._request('GET','/repos/owner/old',{'Authorization':'Bearer synthetic'},params={'old':'1'}).status_code==200
    assert [r.url for r in sent]==['https://api.github.com/repos/owner/old?old=1','https://api.github.com/repositories/123?next=2']
    assert all(r.headers['Authorization']=='Bearer synthetic' for r in sent)
