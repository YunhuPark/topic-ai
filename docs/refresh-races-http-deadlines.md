# Refresh races and whole HTTP budgets

GitHub/GitLab refresh holds a per-database/account/provider OS file lock, with
a30-second operation budget. A waiting caller reuses an already refreshed pair.
Search/sync retries provide the failed access token so late callers do not
rotate a newer stored pair again. Lock ownership ends on process death; locks
have no expiring lease that another process could steal from a live owner.

Before saving, an atomic SQLite compare-and-swap checks the original linked
row identity, linked timestamp and encrypted token fields. A concurrent unlink,
relink or token writer cannot be overwritten by a late refresh response. No
schema migration; writes still use configured encryption. No SQLite write lock
is held during network I/O. Optional absent refresh tokens retain the stored one.

Native requests for OAuth exchange/identity/refresh and permission probes run
in single-purpose HTTP subprocesses with a20-second total budget including
capacity wait, startup, DNS, headers and body. At most4 native HTTP workers run
across processes sharing a database. Timeout kills the owned worker; exceptional
OS process cleanup has bounded additional waits (up to4 seconds). Existing
10-second connect/read timeouts, disabled redirects, identity encoding, header
closure and byte limits remain. Status-only probes never buffer document bodies.
Linux parent-death signals and Windows kill-on-job-close ownership prevent a
request worker from continuing after its owner exits.

Google's existing isolated verification worker keeps its45-second hard process
budget and performs HTTP directly inside that worker, without spawning children.
The internal supervised-worker environment marker is set only by its launcher.
Explicit injected synthetic transports run inline for unit tests; audited
production call sites use native requests functions or Session methods.

HTTP workers receive only the scoped request via stdin and limited OS/network
environment variables. Tokens do not go in argv, files or logs. Worker results
are bounded and stay in RAM. Locks contain one constant byte; filenames hash
noncredential keys. A private0700 directory and0600 lock files are used on POSIX.

Distributed provider/local storage cannot be one atomic transaction: a crash or
network failure after a provider consumes a rotating refresh token but before
its replacement is saved can still require reauthorization. A machine/kernel
stall is outside application real-time guarantees. No new infrastructure,
models, indexing policy or posting settings are required for these controls.
