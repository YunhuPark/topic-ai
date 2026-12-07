# Drive listing and whole operational sync deadlines

Drive enumeration uses the supervised Google transport with a60s whole-work
deadline:100 files/page,100pages/10,000files,2MiB JSON/page and8MiB total. Repeated
page tokens,duplicate IDs,incompleteSearch,oversize or malformed metadata fail
the entire enumeration; no partial seen-ID set reaches ingestion/deletion.
Credential-only service wrappers remove discovery HTTP before the supervisor.
Unchanged junk-file filters and filename indexing still apply after a complete
list. Large or changing Drives may defer the sync instead of dropping entries.

Manual/automatic account cycles share a300s monotonic deadline across selected
accounts. Link-triggered/direct user syncs receive300s individually. Startup,
Google token refresh/provider retry,known-index lookup,fetching (including Drive
listing/downloads),embedding and SQLite writes run in owned spawned workers.
Only one such job/cycle is admitted per backend process; no unbounded thread
queue is used. On timeout Linux worker process groups or Windows kill-on-close
Job Objects terminate the worker and descendants,including nested document
workers. A start gate prevents work before tree ownership is established;
ownership failure fails closed. Up to1s termination and1s kill wait plus normal
OS scheduling/cleanup overhead is additional. No claim arbitrary uninterruptible
kernel/filesystem operations can always return at an exact wall-clock instant.

Parent status uses bounded atomic progress/result files without credentials or
documents. Terminal done/error is published after worker cleanup; statuses and
progress remain available through the existing dashboard. Timeout/busy errors
are fixed generic messages and next normal sync can retry. Existing selected
accounts' refresh/provider401 retry semantics remain inside the deadline.

SQLite writes already committed by earlier accounts or embedding batches remain
valid; timeout is not a multi-database/all-or-nothing rollback. SQLite rolls back
an interrupted uncommitted transaction. Complete collection precedes ingestion
and missing-document pruning; failed/incomplete enumeration never starts either.
Only a successful complete source result can prune missing entries. No promise
of a provider-wide consistent snapshot during concurrent remote edits is made.

New/changed chunks carry syncComplete=0 until every embedding batch and stale
sibling cleanup succeeds,then one existing SQLite metadata-update transaction
marks them complete. A worker-local pending-chunk count cache derived from the
existing metadata scan forces incomplete documents to refetch/re-ingest while
keeping their IDs eligible for legitimate missing-document pruning. Pending
old chunk counts survive interruption,including a missing base chunk or a
shorter retry. Metadata lookup/finalization failures defer instead of treating
unknown state as a new/complete document. Legacy metadata without this marker
retains its prior complete behavior; historical partial ingests are not audited.
Recovery also preserves the union of actual sibling owners. Missing-document
pruning queries actual sibling rows (even without a base),keeps each row's
pending marker,and commits owner updates/deletions in one existing SQLite
transaction so interrupted pruning cannot leave a half-removed owner set.
No table/schema change is needed. Retrying incomplete documents may repeat the
application's normally configured embedding calls; tests/deployment never invoke
live providers or enable/change any paid configuration.

The parent API and worker share the existing persistent databases. No new token
storage,encryption key,dependency,configuration,schedule or paid infrastructure
is added. Existing900-second polling interval remains; source deployment needs
one Topic restart and resets that timer. Cardnews automation is separate and
unchanged. The sync worker needs the normal application's existing environment
and DB permissions; this is not a hostile-code/filesystem/network sandbox.

Cycle admission is per backend process,not distributed across multiple servers.
The selected-account DB lookup before admission and offline ingest CLI tools are
outside this cycle supervisor. Account lookup retains existing SQLite timeouts;
listing and individual document helpers retain their own byte/time limits. A
large account cycle can exhaust300s before later accounts run; those accounts
are marked deferred/error. The next cycle rotates past the last attempted
account to avoid permanent starvation (cursor is per process,reset on restart).
Committed writes and provider-side credential refresh are not a distributed
transaction or rolled back on timeout. No real provider
sync,paid embedding/model call,document or posting is used by the test suite.
