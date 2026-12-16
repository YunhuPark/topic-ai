# Google verification worker lifetime

Google authentication verification runs in an isolated process with a 45-second
total budget. The budget starts before serialization and process startup;
startup time reduces the remaining communication time. A late result is rejected.
Cleanup closes both pipes and kills/reaps a live child on timeout, cancellation,
validation failure or process-guard setup failure. Cleanup has a separate bounded
two-second wait; OS process-start/kernel stalls remain outside Python's deadline.

Linux workers set parent-death SIGKILL before any verification HTTP and confirm
the expected parent is still alive after setting it. Windows parents attach the
child to a kill-on-close Job Object before sending any input. Guard setup fails
closed. The parent injects its own process identity without mutating caller input.
The two local admission slots are supplemented by two nonblocking OS file locks
shared by request owners using the same resolved DB path and private runtime
directory. A third owner is rejected before child creation or credential dispatch.
The lock remains held through child cleanup and result validation, and is released
on completion, failure, cancellation or OS owner-process exit. No lease timestamp,
credential, database row or new service is used. The lock files contain only a
fixed sentinel byte and can remain on disk without retaining ownership.

This is a same-host/shared-lock-filesystem limit, not a distributed quota across
independent hosts or isolated volumes. Different DB paths have separate quotas.
Lock storage failure rejects verification; it never falls back to unbounded work.
The existing 45-second budget also covers admission; a busy quota does not queue.

No endpoint, permission scope, credential persistence, DB schema, indexing policy
or automation setting changes. Production checks use synthetic subprocesses and
temporary files only; no actual Google authorization or token exchange is needed.
