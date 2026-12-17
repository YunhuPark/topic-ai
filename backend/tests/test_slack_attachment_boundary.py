"""Exercise real requests redirect bookkeeping without sockets or real tokens."""
import importlib
from pathlib import Path
import sys
import types

import pytest
import requests


@pytest.fixture
def slack(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[1]))
    monkeypatch.setitem(sys.modules,'dotenv',types.SimpleNamespace(load_dotenv=lambda *a,**k:False))
    return importlib.import_module('connectors.slack_connector')


class Raw:
    def __init__(self,chunks):self.chunks=chunks;self.closed=False;self.body_reads=0
    def stream(self,*args,**kwargs):
        if not self.closed:
            self.body_reads+=1
            yield from self.chunks
            self.closed=True  # urllib3 closes its response stream at EOF.
    def close(self):self.closed=True
    def release_conn(self):pass


class Adapter(requests.adapters.BaseAdapter):
    def __init__(self,responses):self.responses=list(responses);self.calls=[];self.raw=[]
    def send(self,request,**kwargs):
        self.calls.append(request)
        assert kwargs['stream'] is True
        status,headers,chunks=self.responses.pop(0)
        response=requests.Response();response.status_code=status;response.headers.update(headers)
        response.url=request.url;response.request=request;response.raw=Raw(chunks);self.raw.append(response.raw)
        return response
    def close(self):pass


def transport(slack,monkeypatch,responses):
    session=requests.Session();session.trust_env=False;adapter=Adapter(responses)
    session.mount('https://',adapter);monkeypatch.setattr(slack.requests,'get',session.get)
    return session,adapter


@pytest.mark.parametrize('url',[
    'http://files.slack.com/x','https://files.slack.com.evil.test/x',
    'https://files.slack.com:444/x','https://user:pass@files.slack.com/x',
    'https://files.slack.com/x#fragment','https://files.slack.com/\\x',
    ' https://files.slack.com/x','https://files.slack.com/x\nprivate',
    'https://files.slack.com:bad/x',None,
])
def test_bad_url_rejected_before_credentials_are_sent(slack,monkeypatch,url):
    monkeypatch.setattr(slack.requests,'get',lambda *a,**k:pytest.fail('No request for an unsafe URL'))
    with pytest.raises(ValueError,match='URL rejected'):slack._download_slack_file(url,{'Authorization':'Bearer fixture'})


@pytest.mark.parametrize('status,headers',[
    (302,{'Location':'https://evil.test/x'}),
    (503,{}),
    (200,{'Content-Encoding':'gzip'}),
    (200,{'Content-Encoding':'br'}),
    (200,{'Content-Length':'20000001'}),
    (200,{'Content-Length':'-1'}),
    (200,{'Content-Length':'not-a-number'}),
])
def test_rejected_response_closed_before_any_body_read(slack,monkeypatch,status,headers):
    session,adapter=transport(slack,monkeypatch,[(status,headers,[b'synthetic body must not be read'])])
    with session,pytest.raises(ValueError):slack._download_slack_file('https://files.slack.com/x',{'Authorization':'Bearer fixture'})
    assert len(adapter.calls)==1 and adapter.raw[0].closed and adapter.raw[0].body_reads==0


def test_valid_relative_redirect_keeps_token_inside_origin_and_skips_redirect_body(slack,monkeypatch):
    session,adapter=transport(slack,monkeypatch,[(302,{'Location':'/download'},[b'ignored redirect body']),(200,{'Content-Length':'5'},[b'hello'])])
    original={'Authorization':'Bearer fixture'}
    with session:assert slack._download_slack_file('https://files.slack.com/private',original)==b'hello'
    assert [r.url for r in adapter.calls]==['https://files.slack.com/private','https://files.slack.com/download']
    assert all(r.headers['Authorization']=='Bearer fixture' and r.headers['Accept-Encoding']=='identity' for r in adapter.calls)
    assert adapter.raw[0].body_reads==0 and adapter.raw[1].body_reads==1 and all(r.closed for r in adapter.raw)
    assert original=={'Authorization':'Bearer fixture'}


@pytest.mark.parametrize('headers',[{}, {'Content-Length':'1'}])
def test_stream_limit_uses_received_bytes_even_when_length_missing_or_false(slack,monkeypatch,headers):
    monkeypatch.setattr(slack,'_MAX_ATTACHMENT_BYTES',6)
    session,adapter=transport(slack,monkeypatch,[(200,headers,[b'aaaa',b'bbbb',b'never-consumed'])])
    with session,pytest.raises(ValueError):slack._download_slack_file('https://files.slack.com/x',{})
    assert adapter.raw[0].closed


def test_redirect_loop_remains_limited_and_bodies_are_unread(slack,monkeypatch):
    session,adapter=transport(slack,monkeypatch,[(302,{'Location':'/loop'},[b'ignored'])]*4)
    with session,pytest.raises(ValueError):slack._download_slack_file('https://files.slack.com/x',{})
    assert len(adapter.calls)==4 and all(r.closed and r.body_reads==0 for r in adapter.raw)
