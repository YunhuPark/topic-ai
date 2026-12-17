# One wall-clock budget per Slack attachment

The connector calls a supervised downloader with a 60-second monotonic budget
covering input preparation, worker startup, all redirects, response streaming
and result retrieval. Socket inactivity timeouts do not reset this budget. A
timed-out/failed worker is killed and reaped before its shared document slot is
released. Cleanup has a separate bounded two-second wait and no partial bytes
are returned. The existing 300-second full-sync supervisor remains in place.

Only the URL and caller headers are sent through stdin, never command arguments,
environment or named input files. The app-free worker cannot load backend .env,
auth, DB or indexing code. Its environment carries only existing network trust
and proxy/OS settings. Output uses a private temporary file with bounded reads;
Linux also limits address space, CPU, file size, descriptors and core dumps.
Linux parent-death guarding and a pre-input Windows kill-on-close job prevent
orphan downloads when the caller ends. Download and parsing share the existing
document admission slot.

The previous URL/header/redirect/compression checks and actual 20MB byte cap
remain in the transport. Normal return bytes, caller attachment fallback,
stored data, Google indexing hold, schedules and automation settings are
unchanged. No dependency, service or paid request is added. Tests use offline
adapters, local HTTP fixtures and synthetic credentials only.

These process/HTTP budgets do not guarantee bounded kernel operations on a
stalled filesystem or isolate a fully compromised service account/administrator.
