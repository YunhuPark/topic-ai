"""Authentication parsing with local signatures; no provider, model or token writes."""
import base64
import time

import jwt
import pytest
from fastapi.testclient import TestClient


def claims():return {'sub':'1','email':'fixture@example.invalid','exp':int(time.time())+600}


def test_oversized_token_rejected_before_decoder(app_modules,monkeypatch):
    _,auth,_,_=app_modules;called=[]
    monkeypatch.setattr(auth.jwt,'decode',lambda *a,**k:called.append(True) or claims())
    assert auth.verify_token('a.'+'b'*4093+'.c') is None and called==[]


@pytest.mark.parametrize('part',['header','payload'])
def test_deep_json_is_an_auth_failure_not_server_error(app_modules,part):
    main,auth,_,_=app_modules
    encode=lambda text:base64.urlsafe_b64encode(text.encode()).rstrip(b'=').decode()
    deep='['*1100+'0'+']'*1100
    header='{"alg":"HS256","extra":'+deep+'}' if part=='header' else '{"alg":"HS256"}'
    payload='{"extra":'+deep+'}' if part=='payload' else '{}'
    token=encode(header)+'.'+encode(payload)+'.AAAA'
    assert len(token)<4096
    assert auth.verify_token(token) is None
    response=TestClient(main.app,raise_server_exceptions=False).get('/api/v1/auth/me',headers={'Authorization':'Bearer '+token})
    assert response.status_code==401 and response.headers['cache-control']=='no-store'


INVALID=[('missing','exp'),('missing','sub'),('missing','email')]
INVALID += [('sub',value) for value in ['0','-1','01','9223372036854775808','x','',1,None]]
INVALID += [('email',value) for value in ['',None,{},'bad','x'*255+'@example.invalid','bad\x00@example.invalid','bad\n@example.invalid']]
INVALID += [('exp',value) for value in ['99999999999',True,None,float('inf'),float('nan')]]


@pytest.mark.parametrize('field,value',INVALID)
def test_signed_invalid_required_claims_cannot_authenticate(app_modules,field,value):
    _,auth,_,_=app_modules;payload=claims()
    if field=='missing':payload.pop(value)
    else:payload[field]=value
    token=jwt.encode(payload,auth.JWT_SECRET,algorithm=auth.JWT_ALGORITHM)
    assert auth.verify_token(token) is None
    assert auth.get_current_user('Bearer '+token) is None


@pytest.mark.parametrize('subject',['1','9223372036854775807'])
def test_existing_issued_tokens_remain_valid(app_modules,subject):
    _,auth,_,_=app_modules;token=auth._issue_token(int(subject),'fixture@example.invalid')
    assert auth.verify_token(token)['sub']==subject
    assert auth.get_current_user('Bearer '+token)=={'id':int(subject),'email':'fixture@example.invalid'}


def test_finite_fractional_numeric_date_remains_valid(app_modules):
    _,auth,_,_=app_modules;payload=claims();payload['exp']=time.time()+600.5
    assert auth.verify_token(jwt.encode(payload,auth.JWT_SECRET,algorithm=auth.JWT_ALGORITHM))==payload


@pytest.mark.parametrize('invalid',['expired','future_nbf','wrong_algorithm'])
def test_existing_signature_time_checks_remain_enabled(app_modules,invalid):
    _,auth,_,_=app_modules;payload=claims();algorithm=auth.JWT_ALGORITHM
    if invalid=='expired':payload['exp']=int(time.time())-60
    elif invalid=='future_nbf':payload['nbf']=int(time.time())+600
    else:algorithm='HS384'
    assert auth.verify_token(jwt.encode(payload,auth.JWT_SECRET,algorithm=algorithm)) is None
