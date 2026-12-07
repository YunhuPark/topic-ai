"""Own spawned sync worker descendants; never target unrelated processes."""
import os
import signal


def enter_child_tree():
    if os.name == 'posix':
        os.setsid()


class ProcessTree:
    def __init__(self):
        self.group = None
        self.job = None

    def attach(self, process):
        if os.name == 'posix':
            if os.getpgid(process.pid) != process.pid:
                raise RuntimeError('Worker process group unavailable.')
            self.group = process.pid
        elif os.name == 'nt':
            import ctypes
            from ctypes import wintypes as w
            class Basic(ctypes.Structure):
                _fields_=[('processTime',ctypes.c_longlong),('jobTime',ctypes.c_longlong),('flags',w.DWORD),
                          ('minimum',ctypes.c_size_t),('maximum',ctypes.c_size_t),('active',w.DWORD),
                          ('affinity',ctypes.c_size_t),('priority',w.DWORD),('scheduling',w.DWORD)]
            class IO(ctypes.Structure):
                _fields_=[(name,ctypes.c_ulonglong) for name in ('readOps','writeOps','otherOps','readBytes','writeBytes','otherBytes')]
            class Extended(ctypes.Structure):
                _fields_=[('basic',Basic),('io',IO),('processMemory',ctypes.c_size_t),('jobMemory',ctypes.c_size_t),
                          ('peakProcess',ctypes.c_size_t),('peakJob',ctypes.c_size_t)]
            api=ctypes.WinDLL('kernel32',use_last_error=True)
            api.CreateJobObjectW.argtypes=[ctypes.c_void_p,w.LPCWSTR];api.CreateJobObjectW.restype=w.HANDLE
            api.SetInformationJobObject.argtypes=[w.HANDLE,ctypes.c_int,ctypes.c_void_p,w.DWORD];api.SetInformationJobObject.restype=w.BOOL
            api.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD];api.OpenProcess.restype=w.HANDLE
            api.AssignProcessToJobObject.argtypes=[w.HANDLE,w.HANDLE];api.AssignProcessToJobObject.restype=w.BOOL
            api.CloseHandle.argtypes=[w.HANDLE];api.CloseHandle.restype=w.BOOL
            job=api.CreateJobObjectW(None,None)
            if not job:raise ctypes.WinError(ctypes.get_last_error())
            self.job=(api,job)
            info=Extended();info.basic.flags=0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not api.SetInformationJobObject(job,9,ctypes.byref(info),ctypes.sizeof(info)):
                raise ctypes.WinError(ctypes.get_last_error())
            handle=api.OpenProcess(0x0101,False,process.pid)
            if not handle:raise ctypes.WinError(ctypes.get_last_error())
            try:
                if not api.AssignProcessToJobObject(job,handle):raise ctypes.WinError(ctypes.get_last_error())
            finally:api.CloseHandle(handle)
        else:
            raise RuntimeError('Unsupported worker tree platform.')

    def close(self, process):
        if self.job:
            api,job=self.job;api.CloseHandle(job);self.job=None
        if self.group:
            try:os.killpg(self.group,signal.SIGTERM)
            except ProcessLookupError:pass
        if process.pid is not None:
            if process.is_alive():
                process.terminate();process.join(1)
            if self.group:
                try:os.killpg(self.group,signal.SIGKILL)
                except ProcessLookupError:pass
            if process.is_alive():process.kill();process.join(1)
            process.join(1)
            if process.is_alive():raise RuntimeError('Sync worker could not be stopped.')
            process.close()
