# OAuth popup response boundary

Social login and account linking accept a result only from the exact opened
popup, the configured API origin, the expected provider, and a boolean `ok`.
Production no longer trusts an unrelated service at `127.0.0.1:8000`.
Local development keeps localhost/127.0.0.1 aliases using the configured port
and protocol. Social login validates token/email types before session storage.

`npm test` covers unrelated windows, unexpected origins/providers, malformed
payloads, and local development aliases; the frontend CI runs these tests.
Build with `VITE_API_BASE` set to the intended backend URL.

This changes frontend callback admission only. Existing accounts, stored
credentials, indexed data, Google paid-indexing hold, synchronization schedules,
and posting automation are unchanged. Verification must not initiate real OAuth,
save provider tokens, publish content, or call an embedding model.
