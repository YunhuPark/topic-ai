# Recoverable and unknown rotating-refresh outcomes

GitHub and GitLab document that using a refresh token invalidates the old pair
and sends replacements in the response. Neither documented flow retrieves an
unknown replacement after a response is entirely lost. An invalid/consumed
grant may require reauthorization; this change does not claim to eliminate that
provider boundary.

When existing TOKEN_ENCRYPTION_KEY protection is configured, rotating GitHub/
GitLab refresh uses one encrypted recovery record per database/account/provider.
No DB migration or automation/config change is needed. The HTTP worker records
inflight intent before the request and validates/encrypts/fsyncs the complete
received pair before returning it through its RAM pipe. The parent also captures
valid results before the existing atomic encrypted-row compare-and-swap save.

Records use a derived per-account Fernet key, not the master DB encryption key,
in the scoped worker stdin payload. No token or key enters argv, logs or a
plaintext file. Atomic replacement, file fsync and POSIX directory fsync protect
the ciphertext. Existing private0700/0600 runtime storage is reused. JSON size,
record shape and credential format are bounded. Corrupt records fail closed.

On a later attempt, a received pair matching the original linked-row fingerprint
is saved without another provider call. Temporary local save failure preserves
the encrypted pair. Successful save clears it. Unlink/relink or changed token
rows cannot be overwritten; stale bindings are discarded on the next refresh.
The existing OS account lock, compare-and-swap and native HTTP budgets remain.

If the outcome is unknown, the old refresh credential is not automatically
replayed. Existing stored data and tokens stay unchanged; the existing auth
failure/reconnect path applies. This can require reauthorization even when an
ambiguous transport failure happened before remote consumption: it favors
avoiding unsafe replay over guessing. A confirmed Requests ConnectTimeout is
safe to retry and clears only that attempt's inflight marker. Capacity/startup
failure before the worker sends a request creates no inflight marker.

The unavoidable window before a complete replacement is durably received still
exists, including power/kernel failure during journal persistence. Recovery is
not a distributed transaction or a way to reconstruct tokens never received.
Unencrypted development mode keeps its previous behavior; production verification
must confirm the existing encryption key is configured. Pending encrypted
records are bounded to one per account/provider and retained until consumed or
a later refresh observes a changed link. No background cleanup task is added.

Sources:
- https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/authorizing-oauth-apps#refreshing-an-access-token-with-a-refresh-token
- https://docs.gitlab.com/api/oauth2/#authorization-code-flow
- https://requests.readthedocs.io/en/latest/api/#requests.ConnectTimeout
