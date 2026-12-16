# Bounded token refresh responses

Google, GitHub and GitLab refresh paths now stream at most 32 KiB of JSON.
Requests still use the existing 10-second connect/read timeout and disable
redirects. Request identity encoding and reject unexpected compression at
headers, before requests can decode it. Close error/redirect bodies at headers
and always close the returned response after parsing or failure.

Accept only an object without an OAuth error field and a nonempty visible ASCII
access token of at most 4,096 characters. An optional returned refresh token
must meet the same rule; absent/null keeps the existing refresh token as before.
Reject invalid JSON, deep nesting, wrong token types, oversized credentials,
control characters and non-ASCII token values before any token storage.

Google failures keep the existing generic AuthError contract. GitHub/GitLab
failures return None and log a fixed local message, without reflecting provider
error descriptions or transport exception text. Normal provider rotation still
saves both token fields through the existing encrypted DB write path; Google
access-token refresh remains in RAM and does not persist or start indexing.

No schema/data/automation changes. This bounds refresh response memory, not
the whole wall time of an HTTP request: a slow peer can still keep a read alive
within each read timeout. Existing supervised sync worker deadlines continue
to apply. Other OAuth code-exchange/identity paths are outside this change.
