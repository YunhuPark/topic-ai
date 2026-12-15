# Bounded Slack permission JSON

Slack conversations.history uses JSON ok/error even for HTTP200, so the
status-only body-closing policy cannot apply. Stream at most1MiB of identity-
encoded JSON, parse it, and require a dictionary with an actual boolean ok. An
error result must have a nonempty string code of at most128 characters. Preserve
existing valid allowed/auth_failed/denied/unavailable classification and cache
behavior. Invalid shape/JSON/nesting/size/encoding is unavailable, never allowed.

Request Accept-Encoding: identity and reject unexpected compression at header
arrival to prevent decoding expansion outside the byte budget. Close non200
responses in the response hook before requests' redirect bookkeeping can read
them. Finally-close every returned response, including early failures.

Large legitimate responses over1MiB, or servers ignoring identity negotiation,
are temporarily unavailable. Do not delete indexed data or cache that failure.
The existing10-second network timeout remains; this is not a hard overall wall
deadline against continuously trickled data or a universal parser sandbox.

Tests use synthetic response bodies and loopback HTTP only, including malformed
truthy ok values, deep JSON, exact/over byte limits, status/error classification,
ignored compression and stalled redirects. Production verification must use
read-only API/permission checks and never search/model/manual-sync operations.
Stored data, tokens, Google paid-indexing hold and automation settings stay intact.
