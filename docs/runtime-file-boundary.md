# Private runtime coordination files

Lock and refresh-recovery entries must be regular files with a single hard link.
On POSIX they must also belong to the current service user and deny all group
and other access, matching newly created 0600 entries in the existing 0700 root.
Descriptors are checked before initial lock-byte writes, locking, or recovery
reads. Unsafe entries fail closed without exchanging credentials or modifying
the entry. Existing valid locks and encrypted recovery records keep their format.

Recovery reads previously opened the path before inspecting its descriptor, so
a FIFO at that path could block before the safety or size checks. The open now
adds O_NONBLOCK where supported, then rejects special files. Lock opens use the
same nonblocking flag and descriptor checks. The existing O_NOFOLLOW behavior
is retained on platforms supporting it. Nothing chmods or deletes an invalid
entry automatically; operators must investigate the cause.

Tests use private temporary paths and real bounded subprocesses for Linux FIFOs
and symlinks, as well as hard links, shared permissions, wrong ownership, normal
lock/recovery behavior, and fail-closed refresh integration. No production
special files, refresh grants, or paid calls are needed for validation.

This does not isolate a fully compromised service user or administrator, make
filesystem operations atomic against same-user directory replacement, provide
new Windows ACL enforcement, or bound delays caused by a stalled filesystem.
Schedules, indexing holds, stored credentials and application data are unchanged.
