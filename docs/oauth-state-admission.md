# OAuth state admission and single use

The persisted OAuth state store previously had a ten-minute TTL but no admission bound. Public Google/Kakao login starts can create entries before a user exists. Link starts also share the store.

The anonymous pool now admits at most128 live states, independently of a128-state authenticated link pool. An authenticated owner/provider pair admits at most4 live states. Existing unexpired requests are never evicted to admit a new one. Expired entries are reclaimed on successful admission. Full pools return a generic429 response with Retry-After600 and Cache-Control:no-store; no provider request or paid model work is started by rejection. These constants do not alter automatic-sync configuration or Google indexing hold. This bounds storage, not every form of traffic denial of service.

SQLite BEGIN IMMEDIATE makes cleanup/count/insert one serialized admission transaction. State lookup and deletion also occur in a single writer transaction, so concurrent callbacks can consume a state only once. Existing schema, token fields and user data are unchanged. Oversized/empty state strings fail before opening SQLite.

Verification uses isolated SQLite and synthetic provider configuration, including deterministic concurrent callback scheduling, saturation, separate pools, owner/provider isolation, expiry, and HTTP429. Do not fill the live production state pool to test saturation. Production release checks should compare database/configuration hashes, run the fault tests against an isolated database using deployed files, and verify healthy API readiness without initiating OAuth or model calls.
