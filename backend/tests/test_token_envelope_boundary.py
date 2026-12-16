"""External credentials must not be confused with internal storage envelopes."""
import builtins
import json
import time

import pytest

from test_oauth_exchange_identity import flow as oauth_flow, MODES
from test_refresh_response_boundary import refresh, Response
from test_google_link_verification import flow as google_flow, verify


@pytest.mark.parametrize('mode',MODES)
@pytest.mark.parametrize('kind',['malformed','authenticated'])
def test_external_exchange_rejects_internal_storage_envelopes(oauth_flow,monkeypatch,mode,kind):
    fernet=pytest.importorskip('cryptography.fernet')
    monkeypatch.setenv('TOKEN_ENCRYPTION_KEY',fernet.Fernet.generate_key().decode())
    value='enc:v1:synthetic-invalid' if kind=='malformed' else oauth_flow.db.enc('synthetic-opaque')
    token=json.loads(json.dumps(oauth_flow.tokens[mode]))
    if mode=='slack':token['authed_user']['access_token']=value
    else:token['access_token']=value
    result=oauth_flow.invoke(mode,token=token)
    assert result['ok'] is False and oauth_flow.effects==[]
    assert value not in json.dumps(result) and all(r.closed for r in oauth_flow.responses)


@pytest.mark.parametrize('provider',['google','github','gitlab'])
@pytest.mark.parametrize('field',['access_token','refresh_token'])
def test_refresh_rejects_storage_envelopes_without_writes(refresh,provider,field):
    _,invoke,writes,_=refresh
    payload={'access_token':'synthetic-access','refresh_token':'synthetic-refresh',field:'enc:v1:synthetic-invalid'}
    response=Response(payload)
    assert invoke(provider,response) is None and writes==[] and response.closed


@pytest.mark.parametrize('phase,field',[('code','access_token'),('code','refresh_token'),('refresh','access_token'),('refresh','refresh_token')])
def test_google_verification_rejects_reserved_credentials_without_pending_save(google_flow,phase,field):
    google_flow.data[phase][field]='enc:v1:synthetic-invalid'
    before=google_flow.db.get_google_link_snapshot(1)
    result=verify(google_flow)
    assert result['ok'] is False and 'verificationId' not in result
    assert google_flow.db.get_google_link_snapshot(1)==before
    assert 'enc:v1:' not in json.dumps(result)


@pytest.mark.parametrize('value',['é','synthetic\u2028credential','enc:v1:synthetic-invalid'])
def test_google_worker_rejects_non_header_safe_or_reserved_tokens(value):
    from google_link_worker import _google_token
    with pytest.raises(ValueError):_google_token(value)


@pytest.mark.parametrize('policy',['configured','missing_key','missing_crypto'])
@pytest.mark.parametrize('write',['link','update','cas','google_confirm'])
def test_storage_envelope_validation_preserves_existing_rows(app_modules,monkeypatch,policy,write):
    fernet=pytest.importorskip('cryptography.fernet');_,_,db,_=app_modules
    monkeypatch.setenv('TOKEN_ENCRYPTION_KEY',fernet.Fernet.generate_key().decode())
    provider='google' if write=='google_confirm' else 'github'
    db.link_account(1,provider,'fixture@example.invalid',access_token='stable-access',refresh_token='stable-refresh')
    snapshot=db.get_refresh_snapshot(1,provider)
    google_snapshot=db.get_google_link_snapshot(1)
    with db.get_connection() as c:before=list(c.execute('SELECT * FROM linked_accounts'))
    if policy=='missing_key':monkeypatch.delenv('TOKEN_ENCRYPTION_KEY')
    elif policy=='missing_crypto':
        real_import=builtins.__import__
        def missing(name,*a,**kw):
            if name=='cryptography.fernet':raise ImportError('synthetic missing dependency')
            return real_import(name,*a,**kw)
        monkeypatch.setattr(builtins,'__import__',missing)
    with pytest.raises((RuntimeError,ValueError)) as caught:
        if write=='link':db.link_account(1,provider,'replacement@example.invalid',access_token='enc:v1:synthetic-invalid')
        elif write=='update':db.update_tokens(1,provider,'enc:v1:synthetic-invalid','new-refresh')
        elif write=='cas':db.save_refresh_if_unchanged(1,provider,snapshot,'enc:v1:synthetic-invalid','new-refresh',deadline=time.monotonic()+2)
        else:db.save_verified_google_link(1,'replacement@example.invalid','enc:v1:synthetic-invalid',google_snapshot)
    assert 'synthetic-invalid' not in str(caught.value)
    with db.get_connection() as c:assert list(c.execute('SELECT * FROM linked_accounts'))==before


def test_valid_internal_envelope_remains_idempotent_and_readable(app_modules,monkeypatch):
    fernet=pytest.importorskip('cryptography.fernet');_,_,db,_=app_modules
    monkeypatch.setenv('TOKEN_ENCRYPTION_KEY',fernet.Fernet.generate_key().decode())
    envelope=db.enc('synthetic-private')
    assert db.enc(envelope)==envelope and db.dec(envelope)=='synthetic-private'


@pytest.mark.parametrize('failure',['wrong_key','tampered'])
def test_authenticated_storage_envelope_required(app_modules,monkeypatch,failure):
    fernet=pytest.importorskip('cryptography.fernet');_,_,db,_=app_modules
    monkeypatch.setenv('TOKEN_ENCRYPTION_KEY',fernet.Fernet.generate_key().decode())
    envelope=db.enc('synthetic-private')
    if failure=='wrong_key':monkeypatch.setenv('TOKEN_ENCRYPTION_KEY',fernet.Fernet.generate_key().decode())
    else:envelope=envelope[:-10]+'synthetic!'
    with pytest.raises((RuntimeError,ValueError)) as caught:db.enc(envelope)
    assert envelope not in str(caught.value)
