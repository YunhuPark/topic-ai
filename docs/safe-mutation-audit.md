# Safe local mutation audit

Fixed-schema JSON audit events describe sync account start, successful rotating
credential save (provider/recovery only), vector upsert inserted/updated counts,
metadata update/delete counts and deletion counts. Process ID is included; the
local journal provides timestamp, trusted process identity and systemd unit.
There are no user IDs, token hashes/values, document IDs, names, paths, queries,
exception details or arbitrary metadata fields. Provider tags and counts are
strictly allowlisted. Metadata update counts are matched SQL operations, not
unique documents or net new rows.

Commit events run after the existing DB transaction succeeds. Rollbacks, failed
CAS and stale results produce no success event. A service-start audit_ready event
allows delivery verification without triggering a token refresh or indexing.

Delivery uses a fixed local systemd journal Unix datagram socket in nonblocking
mode, so suppressed sync-worker stdout/stderr do not hide it. No new collector,
service, package, setting or remote destination is introduced. Missing/full
socket, unsupported platforms or encoding/I/O errors drop the event without
changing business results. This is best-effort diagnostic evidence, not an atomic
DB/log transaction, tamper-proof audit, complete forensic history or Windows sink.
Filter SYSLOG_IDENTIFIER=topic-security and the production systemd unit to exclude
isolated test/CLI operations. No historical cause can be retroactively proven by
this new logging. Data, credentials, schema, keys, paid-index holds and scheduling
are unchanged; tests do not run real OAuth, models or production mutations.
