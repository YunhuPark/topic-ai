"""Whole-request budgets for native stateless authentication/permission HTTP."""
import base64
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import requests
import runtime_locks

HTTP_TOTAL_SECONDS=20
HTTP_WORKER_SLOTS=4
WORKER_PATH=Path(__file__).with_name('http_deadline_worker.py')
_NATIVE={requests.api.get:'get',requests.api.post:'post'}
_SESSION={requests.sessions.Session.get:'get',requests.sessions.Session.post:'post'}


def _native(call):
    if call in _NATIVE:return _NATIVE[call],None
    owner=getattr(call,'__self__',None);function=getattr(call,'__func__',None)
    if isinstance(owner,requests.Session) and function in _SESSION:
        return _SESSION[function],owner
    return None,None


@contextmanager
def _slot(deadline):
    path=os.getenv('DB_PATH') or str(Path(__file__).with_name('app.db'));fd=None
    while time.monotonic()<deadline:
        for index in range(HTTP_WORKER_SLOTS):
            fd=runtime_locks.try_lock(path,'http-slot-'+str(index))
            if fd is not None:break
        if fd is not None:break
        time.sleep(min(.02,max(0,deadline-time.monotonic())))
    if fd is None:raise requests.Timeout('HTTP total budget exceeded')
    try:yield
    finally:runtime_locks.release(fd)


def _run_worker(payload,deadline):
    allowed=('SYSTEMROOT','WINDIR','PATH','TEMP','TMP','LANG','LC_ALL',
             'HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY','http_proxy','https_proxy','all_proxy','no_proxy',
             'REQUESTS_CA_BUNDLE','CURL_CA_BUNDLE','SSL_CERT_FILE','SSL_CERT_DIR')
    env={key:os.environ[key] for key in allowed if key in os.environ}
    raw=json.dumps(payload).encode()
    if len(raw)>262144:raise requests.RequestException('HTTP request rejected')
    remaining=deadline-time.monotonic()
    if remaining<=0:raise requests.Timeout('HTTP total budget exceeded')
    process=subprocess.Popen([sys.executable,'-E','-B',str(WORKER_PATH)],stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,
        creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    tree=None
    try:
        if os.name=='nt':
            from process_tree import ProcessTree
            tree=ProcessTree();tree.attach(process)
        remaining=deadline-time.monotonic()
        if remaining<=0:raise requests.Timeout('HTTP total budget exceeded')
        try:output,_=process.communicate(raw,timeout=remaining)
        except subprocess.TimeoutExpired:
            process.kill()
            try:process.communicate(timeout=2)
            except subprocess.TimeoutExpired:pass
            raise requests.Timeout('HTTP total budget exceeded') from None
        if time.monotonic()>=deadline:raise requests.Timeout('HTTP total budget exceeded')
        if process.returncode or len(output)>1600000:raise requests.RequestException('HTTP request failed')
        value=json.loads(output)
        if value.get('ok') is not True:raise requests.RequestException('HTTP request failed')
        body=base64.b64decode(value['body'],validate=True)
        if len(body)>payload['max_bytes']:raise requests.RequestException('HTTP response rejected')
        response=requests.Response();response.status_code=value['status'];response.headers.update(value['headers'])
        response.url=payload['url'];response._content=False if payload['status_only'] else body
        response._content_consumed=True;response.raw=io.BytesIO();response.raw.close()
        response._deadline_worker_verified=True
        return response
    except (ValueError,KeyError,TypeError):
        raise requests.RequestException('HTTP request failed') from None
    finally:
        if tree is not None and tree.job:
            api,job=tree.job;api.CloseHandle(job);tree.job=None
        if process.poll() is None:process.kill()
        for pipe in (process.stdin,process.stdout):
            if pipe is not None:pipe.close()
        try:process.wait(timeout=2)
        except subprocess.TimeoutExpired:pass


def request(call,url,*,max_bytes,status_only=False,deadline=None,recovery=None,**kwargs):
    started=time.monotonic();limit=started+HTTP_TOTAL_SECONDS
    if deadline is not None:limit=min(limit,deadline)
    if time.monotonic()>=limit:raise requests.Timeout('HTTP total budget exceeded')
    method,session=_native(call)
    # Explicitly injected test transports remain in-process. Google's existing
    # isolated verification worker already owns a hard45s process deadline;
    # avoid spawning descendants that could outlive that supervisor.
    if method is None or os.getenv('TOPIC_HTTP_WITHIN_VERIFY_WORKER')=='1':
        if recovery is not None:
            import refresh_recovery
            refresh_recovery.started(recovery)
        try:return call(url,**kwargs)
        except requests.ConnectTimeout:
            if recovery is not None:refresh_recovery.not_sent(recovery)
            raise
    options={key:value for key,value in kwargs.items() if key not in {'hooks','stream','allow_redirects','timeout'}}
    state=None
    if session is not None:
        state={'headers':dict(session.headers),'cookies':session.cookies.get_dict(),'trust_env':session.trust_env,
               'verify':session.verify,'cert':session.cert,'proxies':session.proxies,'auth':session.auth,'params':session.params}
    payload={'method':method,'url':url,'options':options,'max_bytes':max_bytes,'status_only':status_only,'session':state,'parent_pid':os.getpid(),'recovery':recovery}
    try:
        with _slot(limit):return _run_worker(payload,limit)
    except requests.RequestException:raise
    except (OSError,ValueError,TypeError):
        raise requests.RequestException('HTTP request failed') from None
