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
There are still two in-process admission slots, not a cross-service global quota.

No endpoint, permission scope, credential persistence, DB schema, indexing policy
or automation setting changes. Production checks use synthetic subprocesses and
temporary files only; no actual Google authorization or token exchange is needed.
