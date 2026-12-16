import json
from types import SimpleNamespace

import pytest
import requests

MODES=['google_login','kakao_login','github','gitlab','slack','notion']
UNSET=object()


class Response:
    def __init__(self,value=None,*,raw=None,status=200,encoding=''):
        self.body=json.dumps(value).encode() if raw is None else raw
        self.status_code=status;self.headers={'Content-Encoding':encoding};self.closed=False;self.reads=0
    def json(self):return json.loads(self.body)
    def iter_content(self,chunk_size=8192):
        for i in range(0,len(self.body),chunk_size):self.reads+=1;yield self.body[i:i+chunk_size]
    def close(self):self.closed=True


@pytest.fixture
def flow(app_modules,monkeypatch):
    _,auth,db,_=app_modules;effects=[];calls=[];responses=[]
    for name in ['_google_oauth_config','_kakao_oauth_config','_slack_oauth_config','_notion_oauth_config']:
        monkeypatch.setattr(auth,name,lambda:('fixture-client','fixture-secret'))
    for config in auth.OAUTH_PROVIDERS.values():config.update(client_id='fixture-client',client_secret='fixture-secret')
    monkeypatch.setenv('SLACK_BOT_TOKEN','fixture-bot')
    monkeypatch.setattr(db,'link_account',lambda *a,**k:effects.append(('link',a,k)))
    monkeypatch.setattr(auth,'_sync_after_link_background',lambda *a:effects.append(('sync',a)))
    monkeypatch.setattr(auth,'_get_or_create_google_user',lambda *a:effects.append(('create',a)) or 1)
    monkeypatch.setattr(auth,'_get_or_create_kakao_user',lambda *a:effects.append(('create',a)) or 1)
    monkeypatch.setattr(auth,'_account_email',lambda *a:'fixture@example.invalid')
    monkeypatch.setattr(auth,'_issue_token',lambda *a:effects.append(('jwt',a)) or 'fixture-jwt')
    tokens={m:{'access_token':'fixture-access','refresh_token':'fixture-refresh'} for m in MODES}
    tokens['slack']={'ok':True,'authed_user':{'id':'Ufixture','access_token':'fixture-user'}}
    tokens['notion']={'access_token':'fixture-access','owner':{'user':{'name':'Fixture person','person':{'email':'fixture@example.invalid'}}}}
    identities={'google_login':{'email':'fixture@example.invalid','email_verified':True,'sub':'fixture-subject'},'kakao_login':{'id':123,'kakao_account':{}},'github':{'login':'fixture-user'},'gitlab':{'username':'fixture-user'},'slack':{'ok':True,'user':{'id':'Ufixture','real_name':'Fixture person'}}}
    def invoke(mode,token=UNSET,identity=UNSET):
        token=tokens[mode] if token is UNSET else token
        identity=identities.get(mode,{}) if identity is UNSET else identity
        def request(phase,value,**kwargs):
            calls.append((phase,kwargs))
            if isinstance(value,Exception):raise value
            response=value if isinstance(value,Response) else Response(value);responses.append(response)
            hook=kwargs.get('hooks',{}).get('response')
            if hook:hook(response)
            return response
        monkeypatch.setattr(auth.http_requests,'post',lambda *a,**kw:request('token',token,**kw))
        monkeypatch.setattr(auth.http_requests,'get',lambda *a,**kw:request('identity',identity,**kw))
        state=db.create_oauth_state(1,mode)
        if mode=='google_login':return auth.complete_google_login('fixture-code',state)
        if mode=='kakao_login':return auth.complete_kakao_login('fixture-code',state)
        if mode=='slack':return auth.complete_slack_link('fixture-code',state)
        if mode=='notion':return auth.complete_notion_link('fixture-code',state)
        return auth.complete_oauth_link(mode,'fixture-code',state)
    return SimpleNamespace(auth=auth,db=db,invoke=invoke,effects=effects,calls=calls,responses=responses,tokens=tokens,identities=identities)


@pytest.mark.parametrize('mode',MODES)
def test_normal_exchange_identity_and_existing_success_contract(flow,mode):
    result=flow.invoke(mode);assert result['ok'] is True
    assert all(r.closed for r in flow.responses)
    for _,kwargs in flow.calls:
        assert kwargs['stream'] is True and kwargs['allow_redirects'] is False and kwargs['timeout']==10
        assert kwargs['headers']['Accept-Encoding']=='identity'
    if mode.endswith('_login'):assert result['token']=='fixture-jwt'
    else:assert any(x[0]=='sync' for x in flow.effects) and any(x[0]=='link' for x in flow.effects)


@pytest.mark.parametrize('mode',MODES)
@pytest.mark.parametrize('bad',[123,[],True,'bad\r\ncredential','é','x'*4097])
def test_invalid_exchanged_token_cannot_create_link_login_or_sync(flow,mode,bad):
    token=json.loads(json.dumps(flow.tokens[mode]))
    if mode=='slack':token['authed_user']['access_token']=bad
    else:token['access_token']=bad
    assert flow.invoke(mode,token=token)['ok'] is False and flow.effects==[]
    assert all(r.closed for r in flow.responses)


@pytest.mark.parametrize('mode',MODES)
@pytest.mark.parametrize('bad',[[],None])
def test_non_object_exchange_is_safe_failure(flow,mode,bad):
    assert flow.invoke(mode,token=bad)['ok'] is False and flow.effects==[]
    assert all(r.closed for r in flow.responses)


@pytest.mark.parametrize('mode',MODES)
def test_oversized_exchange_stops_before_any_side_effect(flow,mode):
    token={**flow.tokens[mode],'padding':'x'*100000};response=Response(token)
    assert flow.invoke(mode,token=response)['ok'] is False and flow.effects==[]
    assert response.closed and response.reads<=5


@pytest.mark.parametrize('mode',MODES)
def test_provider_errors_are_not_returned_or_logged(flow,mode,capsys):
    marker='synthetic-private-provider-error-marker'
    response=Response({'ok':False,'error':marker,'error_description':marker,'message':marker})
    result=flow.invoke(mode,token=response)
    assert result['ok'] is False and marker not in repr(result) and marker not in capsys.readouterr().out
    assert flow.effects==[] and response.closed


@pytest.mark.parametrize('mode',MODES)
def test_exchange_transport_failure_is_generic_and_has_no_side_effect(flow,mode):
    marker='synthetic-private-transport-detail'
    result=flow.invoke(mode,token=requests.ConnectionError(marker))
    assert result['ok'] is False and marker not in repr(result) and flow.effects==[]


@pytest.mark.parametrize('mode',['google_login','kakao_login','github','gitlab'])
@pytest.mark.parametrize('bad',[[],None])
def test_required_identity_must_be_an_object_before_side_effect(flow,mode,bad):
    assert flow.invoke(mode,identity=bad)['ok'] is False and flow.effects==[]
    assert all(r.closed for r in flow.responses)


@pytest.mark.parametrize('mode,bad',[
    ('google_login',{'email':'fixture@example.invalid','email_verified':True,'sub':'x'*256}),
    ('google_login',{'email':'fixture@example.invalid','email_verified':True,'sub':'bad\x00subject'}),
    ('kakao_login',{'id':123,'kakao_account':[]}),('kakao_login',{'id':True}),
    ('github',{'login':['bad']}),('gitlab',{'username':'x'*256}),
    ('notion',{'access_token':'fixture-access','owner':[]}),
    ('notion',{'access_token':'fixture-access','owner':{'user':{'person':[]}}}),
    ('slack',{'ok':'true','authed_user':{'id':'Ufixture','access_token':'fixture-user'}}),
    ('slack',{'ok':True,'authed_user':[]}),
])
def test_malformed_provider_identity_cannot_reach_storage(flow,mode,bad):
    kwargs={'token':bad} if mode in {'slack','notion'} else {'identity':bad}
    assert flow.invoke(mode,**kwargs)['ok'] is False and flow.effects==[]


@pytest.mark.parametrize('response',[
    Response([]),Response(None),Response({'ok':True,'user':[]}),
    Response({'ok':True,'user':{'id':'different-user','real_name':'Wrong person'}}),
    Response({'ok':True,'user':{'real_name':['bad']}}),
    Response({'ok':True,'user':{'real_name':'x'*256}}),
    Response({'ok':True},encoding='gzip'),Response({'padding':'x'*140000}),
    requests.ConnectionError('synthetic-private-detail'),
])
def test_optional_slack_profile_failure_keeps_verified_user_id(flow,response):
    result=flow.invoke('slack',identity=response)
    assert result=={'ok':True,'login':'Ufixture','synced':None}
    if isinstance(response,Response):assert response.closed


@pytest.mark.parametrize('phase,limit',[('token',32768),('identity',131072)])
@pytest.mark.parametrize('extra',[0,1])
def test_exact_response_byte_budget_boundary(flow,phase,limit,extra):
    body=json.dumps({**(flow.tokens['github'] if phase=='token' else flow.identities['github']),'padding':''}).encode()
    raw=body[:-2]+b'x'*(limit+extra-len(body))+body[-2:];assert len(raw)==limit+extra
    response=Response(raw=raw);result=flow.invoke('github',**{phase:response})
    assert result['ok'] is (extra==0) and response.closed
    if extra:assert flow.effects==[]


@pytest.mark.parametrize('phase',['token','identity'])
@pytest.mark.parametrize('encoding',['gzip','br'])
def test_compression_is_rejected_before_decode(flow,phase,encoding):
    response=Response({'access_token':'fixture-access','login':'fixture-user'},encoding=encoding)
    assert flow.invoke('github',**{phase:response})['ok'] is False
    assert response.closed and response.reads==0 and flow.effects==[]


@pytest.mark.parametrize('phase',['token','identity'])
@pytest.mark.parametrize('status',[302,401,429,500])
def test_non_success_bodies_are_closed_without_reading(flow,phase,status):
    response=Response({'access_token':'fixture-access','login':'fixture-user'},status=status)
    assert flow.invoke('github',**{phase:response})['ok'] is False
    assert response.closed and response.reads==0 and flow.effects==[]
