"""Share one expensive document job across network and parser subprocesses."""
import threading

DOCUMENT_WORK_SLOT = threading.BoundedSemaphore(1)
