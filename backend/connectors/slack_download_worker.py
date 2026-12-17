"""One private attachment download; no application configuration or DB imports."""
from pathlib import Path
import json
import os
import signal
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from connectors import slack_download


def main():
    raw=sys.stdin.buffer.read(32769)
    if len(raw)>32768:raise ValueError('Invalid input')
    payload=json.loads(raw);parent=payload['parent_pid']
    if type(parent) is not int or parent<=0:raise ValueError('Invalid owner')
    if sys.platform.startswith('linux'):
        import ctypes
        if ctypes.CDLL(None).prctl(1,signal.SIGKILL,0,0,0)!=0 or os.getppid()!=parent:
            raise OSError('Request owner unavailable')
        import resource
        for kind,limit in ((resource.RLIMIT_AS,384*1024*1024),(resource.RLIMIT_CPU,10),
                           (resource.RLIMIT_FSIZE,slack_download._MAX_ATTACHMENT_BYTES),
                           (resource.RLIMIT_NOFILE,64),(resource.RLIMIT_CORE,0)):
            resource.setrlimit(kind,(limit,limit))
    elif os.name!='nt':raise OSError('Unsupported worker platform')
    headers=payload['headers']
    if not isinstance(headers,dict) or any(not isinstance(k,str) or not isinstance(v,str) for k,v in headers.items()):
        raise ValueError('Invalid headers')
    os.umask(0o077)
    data=slack_download._download_slack_file(payload['url'],headers)
    if len(data)>slack_download._MAX_ATTACHMENT_BYTES:raise ValueError('Output too large')
    sys.stdout.buffer.write(data)


if __name__=='__main__':
    try:main()
    except BaseException:raise SystemExit(1)
