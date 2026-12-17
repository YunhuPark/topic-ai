"""Hard deadlines for whole operational account syncs, including writer trees."""
import contextlib
from datetime import datetime,timezone
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import threading
import time
import requests
from process_tree import ProcessTree,enter_child_tree
from sync_policy import IndexingHeld,SyncHeld
import security_audit

SYNC_CYCLE_SECONDS=300
_CYCLE_SLOT=threading.BoundedSemaphore(1)
_ACTIVE_KEYS=set()
_RESUME_AFTER=None


class SyncBudgetError(RuntimeError):
    pass


def _atomic_json(path,value):
    temporary=path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value),encoding='utf-8');os.replace(temporary,path)


def _account_worker(account,directory,ready,start):
    enter_child_tree();ready.set();start.wait()
    os.umask(0o077)
    security_audit.sync_started(account.get('provider'))
    target=Path(directory)
    result={'ok':False}
    authentication='not_checked'
    try:
        with open(os.devnull,'w') as sink,contextlib.redirect_stdout(sink),contextlib.redirect_stderr(sink):
            import rag_pipeline
            import auth
            user=account.get('user_id');provider=account['provider'];token=account['access_token']
            def progress(uid,source,**fields):
                record={'status':'running'}
                for key in ('phase','done','total','startedAt'):
                    value=fields.get(key)
                    if value is None or isinstance(value,(int,float)) or isinstance(value,str) and len(value)<100:
                        if key in fields:record[key]=value
                try:_atomic_json(target/'progress',record)
                except OSError:pass  # Progress contention must not fail DB work.
            rag_pipeline._set_sync_status=progress
            if provider=='google' and account.get('refresh_google'):
                token=auth.refresh_google_access_token(token)
                authentication='token_refreshed'
            try:
                count=rag_pipeline._sync_documents_for_user(provider,token,user)
            except requests.HTTPError as error:
                # Only a provider's actual authentication rejection may rotate
                # credentials. URLs, response text and exception messages are
                # untrusted and can contain an unrelated "401".
                if provider not in {'github','gitlab'} or error.response is None or error.response.status_code!=401:raise
                refreshed=auth.refresh_provider_access_token(user,provider,failed_access_token=token)
                if not refreshed:raise
                count=rag_pipeline._sync_documents_for_user(provider,refreshed,user)
            result={'ok':True,'count':int(count)}
    except IndexingHeld:
        if account.get('provider')=='google':
            result={'ok':True,'outcome':'indexing_held','authentication':authentication}
    except BaseException:
        pass
    _atomic_json(target/'result',result)


ACCOUNT_TARGET=_account_worker


def _small_json(path):
    with path.open('rb') as stream:data=stream.read(8193)
    if len(data)>8192:raise SyncBudgetError('Invalid sync worker result.')
    return json.loads(data)


def run_account(account,*,deadline,status_callback=None):
    if time.monotonic()>=deadline:raise SyncBudgetError('Synchronization exceeded its time budget.')
    context=multiprocessing.get_context('spawn');ready=context.Event();start=context.Event()
    with tempfile.TemporaryDirectory(prefix='topic-sync-') as directory:
        tree=ProcessTree();process=context.Process(target=ACCOUNT_TARGET,args=(account,directory,ready,start))
        previous=None
        try:
            process.start()
            while not ready.wait(min(.05,max(0,deadline-time.monotonic()))):
                if not process.is_alive():raise SyncBudgetError('Synchronization worker failed.')
                if time.monotonic()>=deadline:raise SyncBudgetError('Synchronization exceeded its time budget.')
            if time.monotonic()>=deadline:raise SyncBudgetError('Synchronization exceeded its time budget.')
            tree.attach(process)
            if time.monotonic()>=deadline:raise SyncBudgetError('Synchronization exceeded its time budget.')
            start.set()
            while process.is_alive():
                remaining=deadline-time.monotonic()
                if remaining<=0:raise SyncBudgetError('Synchronization exceeded its time budget.')
                path=Path(directory)/'progress'
                if status_callback and path.exists():
                    record=_small_json(path)
                    if record!=previous:
                        status_callback(account.get('user_id'),account['provider'],**record);previous=record
                process.join(min(.05,remaining))
            if time.monotonic()>deadline:raise SyncBudgetError('Synchronization exceeded its time budget.')
            path=Path(directory)/'result'
            if process.exitcode!=0 or not path.exists():raise SyncBudgetError('Synchronization failed; retry later.')
            result=_small_json(path)
            if result.get('ok') is True and result.get('outcome')=='indexing_held':
                expected='token_refreshed' if account.get('refresh_google') else 'not_checked'
                if account.get('provider')!='google' or result.get('authentication')!=expected:
                    raise SyncBudgetError('Invalid sync worker result.')
                return SyncHeld(authentication=expected)
            if not result.get('ok') or not isinstance(result.get('count'),int):raise SyncBudgetError('Synchronization failed; retry later.')
            return result['count']
        finally:
            tree.close(process)


def _status(callback,account,**fields):
    if callback and account.get('user_id') is not None:
        callback(account['user_id'],account['provider'],**fields)


def _execute(account,deadline,callback):
    _status(callback,account,status='running',phase='queued',authentication=None,lastCount=None,error=None,done=None,total=None,startedAt=datetime.now(timezone.utc).isoformat())
    try:
        count=run_account(account,deadline=deadline,status_callback=callback)
    except Exception:
        _status(callback,account,status='error',phase=None,authentication=None,lastCount=None,error='Synchronization deferred or failed; retry later.',finishedAt=datetime.now(timezone.utc).isoformat())
        raise SyncBudgetError('Synchronization deferred or failed; retry later.') from None
    if isinstance(count,SyncHeld):
        _status(callback,account,status='held',phase='indexing_held',authentication=count.authentication,lastCount=None,done=None,total=None,error=None,finishedAt=datetime.now(timezone.utc).isoformat())
        return None
    _status(callback,account,status='done',phase=None,lastCount=count,error=None,finishedAt=datetime.now(timezone.utc).isoformat())
    return count


def resync_accounts(accounts,*,status_callback=None):
    global _RESUME_AFTER
    if not _CYCLE_SLOT.acquire(blocking=False):
        for account in accounts:
            if (account.get('user_id'),account['provider']) not in _ACTIVE_KEYS:
                _status(status_callback,account,status='error',phase=None,error='Another synchronization is running; retry later.')
        return
    try:
        _ACTIVE_KEYS.update((a.get('user_id'),a['provider']) for a in accounts)
        deadline=time.monotonic()+SYNC_CYCLE_SECONDS
        ordered=list(accounts)
        keys=[(a.get('user_id'),a['provider']) for a in ordered]
        if _RESUME_AFTER in keys:
            offset=keys.index(_RESUME_AFTER)+1
            ordered=ordered[offset:]+ordered[:offset]
        for source in ordered:
            account={**source,'refresh_google':source['provider']=='google'}
            if time.monotonic()>=deadline:
                _status(status_callback,account,status='error',phase=None,error='Synchronization cycle time budget exceeded.',finishedAt=datetime.now(timezone.utc).isoformat())
                continue
            try:_execute(account,deadline,status_callback)
            except SyncBudgetError:pass
            finally:_RESUME_AFTER=(source.get('user_id'),source['provider'])
    finally:_ACTIVE_KEYS.clear();_CYCLE_SLOT.release()


def sync_user(provider,access_token,user_id=None,*,status_callback=None,refresh_google=False):
    if not _CYCLE_SLOT.acquire(blocking=False):raise SyncBudgetError('Synchronization already running; retry later.')
    try:
        _ACTIVE_KEYS.add((user_id,provider))
        return _execute({'provider':provider,'access_token':access_token,'user_id':user_id,'refresh_google':refresh_google},time.monotonic()+SYNC_CYCLE_SECONDS,status_callback)
    finally:_ACTIVE_KEYS.clear();_CYCLE_SLOT.release()
