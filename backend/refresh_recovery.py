"""Encrypted per-account recovery records for rotating OAuth refresh results."""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import tempfile

import runtime_locks


class RecoveryError(ValueError):
    pass


def _error():return RecoveryError('Token refresh recovery requires verification')


def context(database,user_id,provider,snapshot):
    master=os.getenv('TOKEN_ENCRYPTION_KEY')
    if not master:return None  # Preserve explicitly unencrypted development mode.
    try:
        from cryptography.fernet import Fernet
        master=master.strip();Fernet(master.encode())
        database=str(Path(database).resolve());identity=f'{database}:{user_id}:{provider}'
        scoped=base64.urlsafe_b64encode(hmac.new(base64.urlsafe_b64decode(master),
            b'topic-refresh-recovery-v1:'+identity.encode(),hashlib.sha256).digest()).decode()
        root=runtime_locks.root_for(database)
        name='refresh-'+hashlib.sha256(identity.encode()).hexdigest()+'.fernet'
        return {'database':database,'path':str(root/name),'key':scoped,
                'snapshot':hashlib.sha256(json.dumps(snapshot,sort_keys=True,separators=(',',':')).encode()).hexdigest(),
                'attempt':secrets.token_hex(16)}
    except Exception:raise _error() from None


def _path(ctx):
    path=Path(ctx['path']);root=runtime_locks.root_for(ctx['database'])
    if path.parent!=root or not re.fullmatch(r'refresh-[0-9a-f]{64}\.fernet',path.name):raise _error()
    return path


def _cipher(ctx):
    from cryptography.fernet import Fernet
    return Fernet(ctx['key'].encode())


def _token(value):
    return (isinstance(value,str) and 1<=len(value)<=4096 and not value.startswith('enc:v1:')
            and all(33<=ord(c)<=126 for c in value))


def read(ctx):
    if ctx is None:return None
    path=_path(ctx)
    try:fd=os.open(path,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0))
    except FileNotFoundError:return None
    try:
        info=os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size>32768:raise _error()
        if os.name=='posix' and (info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)&0o077):raise _error()
        with os.fdopen(fd,'rb') as stream:
            fd=None;raw=stream.read(32769)
        value=json.loads(_cipher(ctx).decrypt(raw))
        if not isinstance(value,dict) or value.get('version')!=1 or value.get('state') not in {'inflight','received'}:
            raise _error()
        if not re.fullmatch(r'[0-9a-f]{64}',value.get('snapshot','')) or not re.fullmatch(r'[0-9a-f]{32}',value.get('attempt','')):
            raise _error()
        if value['state']=='received' and (not _token(value.get('access_token')) or
                value.get('refresh_token') is not None and not _token(value['refresh_token'])):raise _error()
        return value
    except Exception:raise _error() from None
    finally:
        if fd is not None:os.close(fd)


def _sync_directory(path):
    if os.name=='posix':
        fd=os.open(path,os.O_RDONLY|getattr(os,'O_DIRECTORY',0))
        try:os.fsync(fd)
        finally:os.close(fd)


def _write(ctx,value):
    path=_path(ctx);cipher=_cipher(ctx).encrypt(json.dumps(value,separators=(',',':')).encode())
    if len(cipher)>32768:raise _error()
    fd,name=tempfile.mkstemp(prefix='.refresh-',suffix='.tmp',dir=path.parent)
    try:
        with os.fdopen(fd,'wb') as stream:
            stream.write(cipher);stream.flush();os.fsync(stream.fileno())
        os.replace(name,path);_sync_directory(path.parent)
    finally:
        try:os.unlink(name)
        except FileNotFoundError:pass


def started(ctx):
    if ctx is None:return
    if read(ctx) is not None:raise _error()  # Never blindly reuse an uncertain grant.
    _write(ctx,{'version':1,'state':'inflight','snapshot':ctx['snapshot'],'attempt':ctx['attempt']})


def received(ctx,access_token,refresh_token):
    if ctx is None:return
    if not _token(access_token) or refresh_token is not None and not _token(refresh_token):raise _error()
    value=read(ctx)
    if value and (value['snapshot']!=ctx['snapshot'] or value['attempt']!=ctx['attempt']):raise _error()
    if value and value['state']=='received':
        if value['access_token']==access_token and value.get('refresh_token')==refresh_token:return
        raise _error()
    _write(ctx,{'version':1,'state':'received','snapshot':ctx['snapshot'],'attempt':ctx['attempt'],
                'access_token':access_token,'refresh_token':refresh_token})


def discard(ctx,*,stale=False):
    if ctx is None:return
    value=read(ctx)
    if value is None or not stale and value['snapshot']!=ctx['snapshot']:return
    path=_path(ctx)
    try:os.unlink(path)
    except FileNotFoundError:return
    _sync_directory(path.parent)


def not_sent(ctx):
    if ctx is None:return
    value=read(ctx)
    if value and value['snapshot']==ctx['snapshot'] and value['attempt']==ctx['attempt'] and value['state']=='inflight':
        discard(ctx)
