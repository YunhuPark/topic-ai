# OAuth exchange and identity response boundaries

Google/Kakao login and GitHub/GitLab/Slack/Notion linking use bounded streaming
JSON for authorization-code exchange (32 KiB) and identity reads (128 KiB).
Google's separate verification worker shares the transport, preserving its
existing 32 KiB per-response limit, read deadline and 45-second process budget.

Request identity encoding. Close rejected/compressed responses at headers,
disable redirects and close every returned response after parsing/failure.
Keep the existing 10-second connect/read timeout. A read-only call outside the
supervised worker still has no hard overall wall-time deadline.

Validate object/nested-object shapes, exchanged access/optional refresh tokens,
required identifiers and bounded UTF-8 display fields before creating users,
issuing JWTs, storing credentials or starting the existing after-link sync.
Tokens follow the existing refresh rule: visible ASCII, nonempty, at most4,096
characters. Slack requires `ok is True`; its optional display-name lookup may
fall back to the verified user ID on transport/schema/profile errors. Google
still requires verified email, Kakao still supports users without email, and
Notion still supports workspace/default display names.

Provider error descriptions, JSON decoder details and transport exceptions do
not enter callback results. OAuth states remain single-use; a failed callback
requires a new authorization attempt. Existing Google verify/confirm separation
and paid-indexing hold are preserved. No schema/config migration is required.
Operational verification does not run real authorization-code callbacks or
persist token changes: use deployed isolated callback tests and free read-only
provider requests with existing credentials. No model/indexing calls or posts.
