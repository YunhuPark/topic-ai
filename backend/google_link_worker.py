"""Google-only verification worker: fixed endpoints, no persistence or app imports."""
from pathlib import Path
import json,os,re,subprocess,sys,time,threading
import requests

WORKER_PATH=Path(__file__).resolve()
VERIFY_TIMEOUT=45
_SLOTS=threading.BoundedSemaphore(2)
EMAIL_RE=re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class VerificationError(RuntimeError):
    pass


def _google_json(call,url,*,deadline,**kwargs):
    if time.monotonic()>=deadline:raise ValueError('Verification deadline exceeded')
    response=call(url,timeout=10,allow_redirects=False,stream=True,**kwargs)
    try:
        if response.status_code!=200:raise ValueError('Google request rejected')
        body=bytearray()
        for chunk in response.iter_content(chunk_size=8192):
            if time.monotonic()>=deadline:raise ValueError('Verification deadline exceeded')
            if len(body)+len(chunk)>32768:raise ValueError('Google response too large')
            body.extend(chunk)
        value=json.loads(body)
        if time.monotonic()>=deadline:raise ValueError('Verification deadline exceeded')
        if not isinstance(value,dict):raise ValueError('Invalid Google response')
        return value
    finally:response.close()


def _google_scopes(value):
    allowed={'https://www.googleapis.com/auth/drive.readonly','openid','email','profile',
             'https://www.googleapis.com/auth/userinfo.email','https://www.googleapis.com/auth/userinfo.profile'}
    if not isinstance(value,str) or len(value)>4096:raise ValueError('Missing scopes')
    scopes=set(value.split())
    if 'https://www.googleapis.com/auth/drive.readonly' not in scopes or not scopes<=allowed:
        raise ValueError('Unexpected Google scopes')


def _google_token(value):
    if not isinstance(value,str) or not 1<=len(value)<=4096 or any(ord(c)<=32 or ord(c)==127 for c in value):
        raise ValueError('Invalid Google credential')
    return value



def verify(payload, http=None):
    if http is None:
        with requests.Session() as session:
            session.trust_env=False
            return verify(payload,session)
    for key,limit in [('client_id',512),('client_secret',4096),('code',4096),('code_verifier',128),('redirect_uri',2048)]:
        value=payload.get(key)
        if not isinstance(value,str) or not 1<=len(value)<=limit:raise ValueError('Invalid verification input')
    client_id=payload['client_id'];client_secret=payload['client_secret'];code=payload['code']
    deadline=time.monotonic()+VERIFY_TIMEOUT
    data=_google_json(http.post,'https://oauth2.googleapis.com/token',deadline=deadline,data={
        'client_id':client_id,'client_secret':client_secret,'code':code,
        'code_verifier':payload['code_verifier'],'redirect_uri':payload['redirect_uri'],'grant_type':'authorization_code'})
    _google_token(data.get('access_token'));refresh=_google_token(data.get('refresh_token'))
    _google_scopes(data.get('scope'))
    refreshed=_google_json(http.post,'https://oauth2.googleapis.com/token',deadline=deadline,data={
        'client_id':client_id,'client_secret':client_secret,'refresh_token':refresh,'grant_type':'refresh_token'})
    access=_google_token(refreshed.get('access_token'));_google_scopes(refreshed.get('scope'))
    if 'refresh_token' in refreshed:refresh=_google_token(refreshed['refresh_token'])
    headers={'Authorization':f'Bearer {access}'}
    identity=_google_json(http.get,'https://www.googleapis.com/oauth2/v3/userinfo',deadline=deadline,headers=headers)
    email=identity.get('email');subject=identity.get('sub')
    if identity.get('email_verified') is not True or not isinstance(email,str) or len(email)>254 or not EMAIL_RE.fullmatch(email):
        raise ValueError('Unverified Google identity')
    if not isinstance(subject,str) or not 1<=len(subject)<=255:raise ValueError('Invalid Google identity')
    expected=payload.get('expected_email')
    if expected is not None and email.casefold()!=expected.casefold():raise ValueError('Different Google account')
    metadata=_google_json(http.get,'https://www.googleapis.com/drive/v3/files',deadline=deadline,headers=headers,
                         params={'fields':'files(id)','pageSize':1,'spaces':'drive','q':'trashed = false'})
    if not isinstance(metadata.get('files'),list) or len(metadata['files'])>1:raise ValueError('Invalid Drive metadata response')
    return {'email':email,'refresh_token':refresh}


def run_verification(payload):
    raw=json.dumps(payload).encode()
    if len(raw)>32768:raise VerificationError('Google verification failed')
    if not _SLOTS.acquire(blocking=False):raise VerificationError('Google verification failed')
    allowed=('SYSTEMROOT','WINDIR','PATH','TEMP','TMP','LANG','LC_ALL')
    env={key:os.environ[key] for key in allowed if key in os.environ}
    try:
        result=subprocess.run([sys.executable,'-E','-B',str(WORKER_PATH)],input=raw,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,timeout=VERIFY_TIMEOUT)
        if result.returncode or len(result.stdout)>16384:raise ValueError('Verification worker rejected')
        value=json.loads(result.stdout)
        if not isinstance(value,dict) or set(value)!={'email','refresh_token'}:raise ValueError('Invalid verification result')
        _google_token(value['refresh_token'])
        if not isinstance(value['email'],str) or len(value['email'])>254 or not EMAIL_RE.fullmatch(value['email']):raise ValueError('Invalid verification result')
        return value
    except Exception:
        raise VerificationError('Google verification failed') from None
    finally:_SLOTS.release()


if __name__=='__main__':
    try:
        raw=sys.stdin.buffer.read(32769)
        if len(raw)>32768:raise ValueError('Invalid input')
        result=verify(json.loads(raw))
        sys.stdout.write(json.dumps(result))
    except Exception:
        sys.stdout.write('{"ok":false}')
        raise SystemExit(1)
