"""One HTTP operation; stdin/stdout pipes only, no app/DB imports or writes."""
import base64
import json
import os
import signal
import sys

import requests


def execute(payload):
    if sys.platform.startswith('linux'):
        import ctypes
        if ctypes.CDLL(None).prctl(1,signal.SIGKILL,0,0,0)!=0:raise OSError('Parent lifetime guard unavailable')
        if os.getppid()!=payload['parent_pid']:raise OSError('Request owner ended')
    elif os.name!='nt':raise OSError('Unsupported worker lifetime guard')
    cap=payload['max_bytes']
    if type(cap) is not int or not 0<=cap<=1048576:raise ValueError('Invalid request')
    if payload['method'] not in {'get','post'}:raise ValueError('Invalid request')
    status_only=payload['status_only']
    def close_headers(response,*a,**k):
        if status_only or response.status_code!=200 or response.headers.get('Content-Encoding','').strip().lower() not in ('','identity'):
            response.close()
        return response
    with requests.Session() as session:
        state=payload.get('session')
        if state:
            for key in ('headers','cookies'):
                getattr(session,key).update(state[key])
            for key in ('trust_env','verify','cert','proxies','params'):setattr(session,key,state[key])
            if state.get('auth') is not None:session.auth=tuple(state['auth'])
        options=payload['options'];headers={**options.pop('headers',{}),'Accept-Encoding':'identity'}
        recovery=payload.get('recovery')
        if recovery is not None:
            import refresh_recovery
            refresh_recovery.started(recovery)
        try:
            response=session.request(payload['method'],payload['url'],headers=headers,timeout=10,
                allow_redirects=False,stream=True,hooks={'response':close_headers},**options)
        except requests.ConnectTimeout:
            if recovery is not None:refresh_recovery.not_sent(recovery)
            raise
        try:
            body=bytearray()
            if not status_only and response.status_code==200 and response.headers.get('Content-Encoding','').strip().lower() in ('','identity'):
                for chunk in response.iter_content(chunk_size=8192):
                    if len(body)+len(chunk)>cap:raise ValueError('Response too large')
                    body.extend(chunk)
            if recovery is not None:
                value=json.loads(body)
                if not isinstance(value,dict) or 'error' in value:raise ValueError('Invalid refresh response')
                refresh_recovery.received(recovery,value.get('access_token'),value.get('refresh_token'))
            headers={key:value for key,value in response.headers.items() if key.lower() in {'content-encoding','content-type','x-ratelimit-remaining'}}
            return {'ok':True,'status':response.status_code,'headers':headers,'body':base64.b64encode(body).decode()}
        finally:response.close()


if __name__=='__main__':
    try:
        raw=sys.stdin.buffer.read(262145)
        if len(raw)>262144:raise ValueError('Invalid request')
        result=execute(json.loads(raw));sys.stdout.write(json.dumps(result))
    except Exception:
        sys.stdout.write('{"ok":false}');raise SystemExit(1)
