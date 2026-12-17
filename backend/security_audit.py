"""Best-effort, nonblocking local journal events with no credential/document data."""
import json
import os
import socket

_JOURNAL_SOCKET='/run/systemd/journal/socket'
_PROVIDERS={'google','github','gitlab','slack','notion'}


def _deliver(payload):
    if os.name!='posix':return False
    frame=b'MESSAGE='+payload+b'\nPRIORITY=6\nSYSLOG_IDENTIFIER=topic-security\n'
    with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as channel:
        channel.setblocking(False)
        return channel.sendto(frame,_JOURNAL_SOCKET)==len(frame)


def _count(value):return type(value) is int and 0<=value<=9223372036854775807


def _emit(event,*,provider=None,recovered=None,inserted_rows=None,updated_rows=None,deleted_rows=None):
    try:
        fields={}
        if event=='audit_ready':pass
        elif event=='sync_account_started':
            if type(provider) is not str or provider not in _PROVIDERS:return False
            fields={'provider':provider}
        elif event=='token_refresh_committed':
            if type(provider) is not str or provider not in {'github','gitlab'} or type(recovered) is not bool:return False
            fields={'provider':provider,'recovered':recovered}
        elif event=='vector_upsert_committed':
            if not all(_count(v) for v in (inserted_rows,updated_rows)) or inserted_rows+updated_rows==0:return False
            fields={'inserted_rows':inserted_rows,'updated_rows':updated_rows}
        elif event=='vector_metadata_committed':
            if not all(_count(v) for v in (updated_rows,deleted_rows)) or updated_rows+deleted_rows==0:return False
            fields={'updated_rows':updated_rows,'deleted_rows':deleted_rows}
        elif event=='vector_delete_committed':
            if not _count(deleted_rows) or deleted_rows==0:return False
            fields={'deleted_rows':deleted_rows}
        else:return False
        payload={'schema':'topic.security.v1','event':event,'pid':os.getpid(),**fields}
        return _deliver(json.dumps(payload,separators=(',',':'),allow_nan=False).encode('ascii'))
    except Exception:
        return False  # Logging failure must not undo or misreport a committed operation.


def ready():return _emit('audit_ready')
def sync_started(provider):return _emit('sync_account_started',provider=provider)
def refresh_committed(provider,*,recovered=False):return _emit('token_refresh_committed',provider=provider,recovered=recovered)
def vectors_upserted(inserted,updated):return _emit('vector_upsert_committed',inserted_rows=inserted,updated_rows=updated)
def vectors_updated(updated,deleted):return _emit('vector_metadata_committed',updated_rows=updated,deleted_rows=deleted)
def vectors_deleted(deleted):return _emit('vector_delete_committed',deleted_rows=deleted)
