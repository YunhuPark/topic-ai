"""Process-owned locks: no credentials, leases, schema changes or stale owners."""
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import stat
import time


def root_for(database_path):
    root=Path(database_path).resolve().parent/'.topic-runtime-locks'
    root.mkdir(mode=0o700,parents=True,exist_ok=True)
    info=root.lstat()
    if not stat.S_ISDIR(info.st_mode) or root.is_symlink():raise OSError('Unsafe runtime lock directory')
    if os.name=='posix' and (info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)&0o077):
        raise OSError('Unsafe runtime lock permissions')
    return root


def is_private_regular_file(info):
    """Reject shared links and special files before any reads/writes/locking."""
    return (stat.S_ISREG(info.st_mode) and info.st_nlink==1 and
            (os.name!='posix' or info.st_uid==os.getuid() and not stat.S_IMODE(info.st_mode)&0o077))


def try_lock(database_path,key):
    root=root_for(database_path);name=hashlib.sha256((str(Path(database_path).resolve())+':'+str(key)).encode()).hexdigest()+'.lock'
    flags=os.O_CREAT|os.O_RDWR|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0)
    fd=os.open(root/name,flags,0o600)
    try:
        info=os.fstat(fd)
        if not is_private_regular_file(info):raise OSError('Unsafe runtime lock file')
        if info.st_size==0:os.write(fd,b'0')
        os.lseek(fd,0,os.SEEK_SET)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(fd,msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except (BlockingIOError,PermissionError,OSError):
            os.close(fd);return None
        return fd
    except BaseException:
        os.close(fd);raise


def release(fd):
    try:
        if os.name=='nt':
            import msvcrt
            os.lseek(fd,0,os.SEEK_SET);msvcrt.locking(fd,msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            fcntl.flock(fd,fcntl.LOCK_UN)
    finally:os.close(fd)


@contextmanager
def acquire(database_path,key,*,deadline):
    fd=None
    while time.monotonic()<deadline:
        fd=try_lock(database_path,key)
        if fd is not None:break
        time.sleep(min(.02,max(0,deadline-time.monotonic())))
    if fd is None:raise TimeoutError('Runtime lock budget exceeded')
    try:yield
    finally:release(fd)
