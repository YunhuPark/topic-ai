Drive listing and whole operational syncs are additionally supervised as
described in SECURITY_SYNC_CYCLE.md; the per-transfer details below still apply.

# Native Sheets and whole-transfer deadlines

Drive media, native Docs/Slides text exports and native Sheets now run in a
supervised multiprocessing **spawn** worker. One authenticated network worker
is admitted per backend process, sharing admission with the binary parser so
the two resource-intensive child jobs cannot overlap. A60-second deadline covers worker startup,
credential refresh, DNS/connection/headers, all body reads, Sheets retry sleeps,
JSON parsing and text shaping for one file/workbook. Expiry terminates the
worker, waits1s, then kills/waits1s if needed. Normal OS termination overhead is
additional to the60s work budget. The admission slot is released afterward;
transient errors/timeouts keep the old indexed body and retry next normal sync.

Google user and service-account credential objects are serialized only by the
trusted parent through Python's internal spawn pipe. There is no remote pickle
endpoint, credential argv, credential temp file or new token/key configuration.
Both supported classes are tested with synthetic credentials/keys on Windows
and actual Linux. The network worker holds the credentials it needs; binary
document parser workers remain separate and credential-free. Refreshed network
worker credentials are not copied back into the parent's credential cache;
service accounts can therefore refresh again on a later file. No manual token
rotation or stored credential modification is performed by this change.

Media remains capped at20,000,000 bytes, in64KiB reads, fixed Google HTTPS origins
and no redirects. Native export text is additionally capped at500,000 characters.
Native Sheets uses the fixed Sheets v4 API with2MiB per JSON body and8MiB across
the workbook, checked before decoding. Text is capped at500,000 characters,
20tabs and50,000 visited cells (empty rows count as one). Tab order, quoted A1
names and ordinary tab/newline output are preserved; budgets reject the whole
body, rather than silently producing a truncated table. Deterministic budgets
retain filename metadata. Malformed JSON/schema and non200 HTTP failures retry.

Sheets requests keep a minimum1.1s interval, including an initial wait to avoid
bursts across worker restarts;429s retry at most5 times with bounded backoff,
all within the same60s deadline. Other failures retry through normal sync.
JSON decode and text work happen in the child with Linux384MiB virtual address
space,10s CPU,20MB regular-file size,64 file descriptors and no core dumps.
These OS limits apply after credential bootstrap and before network/JSON work.
Private temporary directories/files are removed after completion/failure/timeout;
only bounded document output and a fixed status word are written there.

No dependency, service/unit configuration, schema, schedule or paid resource
changes. Deploying source requires a Topic backend restart and resets its
existing900-second sync timer; cardnews automation settings/processes stay intact.

This is resource containment, not filesystem/network/syscall isolation against
arbitrary code. Linux virtual address space differs from RSS. Limits are per
backend process; Windows has wall/concurrency/byte/text controls but no claimed
Linux OS memory/CPU/file-size limits. Drive listing/discovery and other
connectors' network requests are outside this transfer supervisor; end-to-end
sync-wide deadlines are not claimed. Existing unchanged documents are not
retroactively reprocessed; large/slow legitimate files may now defer or retain
filename-only metadata. Test traffic uses only a local synthetic HTTP server
or mocked Google responses; no real provider sync, user documents or paid calls.
