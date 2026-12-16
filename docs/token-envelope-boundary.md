# Provider credentials and storage envelopes

Provider-issued tokens must not be interpreted as the application's `enc:v1:`
storage envelopes. OAuth exchange/login/link, rotating refresh and Google
verification reject that reserved prefix before identity calls, pending-save
creation or token writes. Google verification also uses visible ASCII token
validation, matching the other OAuth/refresh response paths.

The storage encryptor still accepts a valid internal envelope idempotently, but
first requires the configured crypto dependency/key and authenticates/decrypts
its contents as UTF-8. Malformed, tampered, wrong-key and keyless envelopes are
rejected with fixed errors that omit the token. Raw nonempty tokens keep their
existing encrypted-production/plaintext-development behavior. None/empty values
retain their existing optional-field behavior.

This performs no migration or data rewrite. Existing rows, key, DB schema,
Google paid-index hold, quotas and automation settings remain unchanged. Existing
transaction cleanup preserves old rows when a candidate is rejected. Operational
checks authenticate existing envelopes read-only and inject bad candidates only
in RAM or temporary databases, without real OAuth, token writes or paid indexing.

This boundary cannot recover previously lost tokens or detect historical use of
exposed credentials. Disk/key loss and independent-provider limitations remain.
