import os
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).parents[1]))


def refresh_child(path,url,barrier,queue):
    import types
    sys.modules['dotenv']=types.SimpleNamespace(load_dotenv=lambda *a,**k:False)
    os.environ.update(DB_PATH=path,JWT_SECRET='fixture-secret-'*4)
    os.environ.pop('TOKEN_ENCRYPTION_KEY',None)
    import auth
    auth.OAUTH_PROVIDERS['github'].update(client_id='fixture-client',client_secret='fixture-secret',token_url=url)
    try:
        barrier.wait(15)
        queue.put(auth.refresh_provider_access_token(1,'github'))
    finally:auth._google_link_store.close()


def hold_lock(path,key,ready,release,crash=False):
    import runtime_locks,time
    with runtime_locks.acquire(path,key,deadline=time.monotonic()+5):
        ready.set()
        if crash:os._exit(0)
        release.wait(10)
