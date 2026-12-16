import json
import pytest
import requests


class Response:
    def __init__(self, value=None, *, raw=None, status=200, encoding=''):
        self.body=json.dumps(value).encode() if raw is None else raw
        self.status_code=status;self.headers={'Content-Encoding':encoding};self.closed=False;self.reads=0
    def json(self):return json.loads(self.body)
    def iter_content(self,chunk_size=8192):
        for i in range(0,len(self.body),chunk_size):
            self.reads+=1;yield self.body[i:i+chunk_size]
    def close(self):self.closed=True


@pytest.fixture
def refresh(app_modules,monkeypatch):
    _,auth,db,_=app_modules;writes=[];calls=[]
    for config in auth.OAUTH_PROVIDERS.values():config.update(client_id='fixture-client',client_secret='fixture-secret')
    monkeypatch.setattr(db,'get_refresh_snapshot',lambda *a:{'id':1,'provider_email':'fixture','linked_at':'fixture',
        'access_token':'fixture-old-access','refresh_token':'fixture-old-refresh'})
    monkeypatch.setattr(db,'save_refresh_if_unchanged',lambda uid,provider,snapshot,access,refresh,**kw:
        writes.append((uid,provider,access,refresh)) or True)
    def invoke(provider,response):
        def post(url,**kwargs):
            calls.append(kwargs)
            hook=kwargs.get('hooks',{}).get('response')
            if hook:hook(response)
            return response
        monkeypatch.setattr(auth.http_requests,'post',post)
        if provider=='google':
            try:return auth.refresh_google_access_token('fixture-old-refresh')
            except auth.AuthError:return None
        return auth.refresh_provider_access_token(1,provider)
    return auth,invoke,writes,calls


@pytest.mark.parametrize('provider',['google','github','gitlab'])
def test_valid_refresh_streams_closes_and_preserves_storage_contract(refresh,provider):
    auth,invoke,writes,calls=refresh;r=Response({'access_token':'fixture-access','refresh_token':'fixture-new-refresh'})
    assert invoke(provider,r)=='fixture-access'
    assert r.closed and calls[0]['stream'] is True and calls[0]['allow_redirects'] is False
    assert calls[0]['headers']['Accept-Encoding']=='identity'
    assert writes==([] if provider=='google' else [(1,provider,'fixture-access','fixture-new-refresh')])


@pytest.mark.parametrize('provider',['google','github','gitlab'])
@pytest.mark.parametrize('payload',[[],None,{'access_token':True},{'access_token':123},{'access_token':['bad']},{'access_token':'a\r\nb'},{'access_token':'é'},{'access_token':'x'*4097},{'access_token':'ok','refresh_token':{}},{'access_token':'ok','refresh_token':''},{'access_token':'ok','error':'synthetic_error'}])
def test_invalid_refresh_schema_never_returns_or_stores_credentials(refresh,provider,payload):
    auth,invoke,writes,calls=refresh;r=Response(payload)
    assert invoke(provider,r) is None and writes==[] and r.closed


@pytest.mark.parametrize('provider',['google','github','gitlab'])
def test_oversized_refresh_stops_stream_without_token_write(refresh,provider):
    auth,invoke,writes,calls=refresh;r=Response(raw=b'{"padding":"'+b'x'*100000+b'","access_token":"fixture-access"}')
    assert invoke(provider,r) is None and writes==[] and r.closed
    assert r.reads<=5


@pytest.mark.parametrize('provider',['google','github','gitlab'])
@pytest.mark.parametrize('encoding',['gzip','br'])
def test_unexpected_compression_is_closed_before_body_decode(refresh,provider,encoding):
    auth,invoke,writes,calls=refresh;r=Response({'access_token':'fixture-access'},encoding=encoding)
    assert invoke(provider,r) is None and r.closed and r.reads==0 and writes==[]


@pytest.mark.parametrize('status',[302,401,429,500])
def test_non_success_response_closed_without_reading(refresh,status):
    auth,invoke,writes,calls=refresh;r=Response({'access_token':'fixture-access'},status=status)
    assert invoke('github',r) is None and r.closed and r.reads==0 and writes==[]


@pytest.mark.parametrize('raw',[b'{invalid',b'\xff',b'['*2000+b']'*2000])
def test_malformed_refresh_json_is_safe_failure(refresh,raw):
    auth,invoke,writes,calls=refresh;r=Response(raw=raw)
    assert invoke('github',r) is None and r.closed and writes==[]


def test_provider_error_description_and_transport_exception_are_not_logged(refresh,monkeypatch,capsys):
    auth,invoke,writes,calls=refresh;secret='synthetic-secret-marker-never-log'
    assert invoke('github',Response({'error_description':secret})) is None
    assert secret not in capsys.readouterr().out
    def post(*a,**k):raise requests.ConnectionError(secret)
    monkeypatch.setattr(auth.http_requests,'post',post)
    assert auth.refresh_provider_access_token(1,'github') is None
    assert secret not in capsys.readouterr().out and writes==[]


def test_optional_absent_refresh_token_keeps_existing_storage_contract(refresh):
    auth,invoke,writes,calls=refresh;r=Response({'access_token':'fixture-access'})
    assert invoke('github',r)=='fixture-access' and writes==[(1,'github','fixture-access',None)] and r.closed


def test_stream_failure_closes_response_without_token_write(refresh):
    auth,invoke,writes,calls=refresh;r=Response({'access_token':'fixture-access'})
    def broken(**kwargs):raise requests.ConnectionError('synthetic transport detail')
    r.iter_content=broken
    assert invoke('gitlab',r) is None and r.closed and writes==[]


@pytest.mark.parametrize('size,accepted',[(32768,True),(32769,False)])
def test_exact_refresh_body_budget_boundary(refresh,size,accepted):
    auth,invoke,writes,calls=refresh
    body=b'{"access_token":"fixture-access","padding":""}'
    raw=body[:-2]+b'x'*(size-len(body))+body[-2:]
    assert len(raw)==size
    response=Response(raw=raw)
    assert invoke('google',response)==('fixture-access' if accepted else None)
    assert response.closed and writes==[]
