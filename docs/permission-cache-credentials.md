# Credential-bound permission cache

Permission entries were keyed only by user/source/resource, so cached permission
could be reused after a provider token changed or was removed. Check for a valid
current token before lookup and bind cached values to its SHA-256 fingerprint.
The probe receives a captured one-source token map so concurrent caller mutation
cannot stamp a result with a different credential's identity.

The existing three-part cache key, 300-second TTL and unavailable-not-cached
behavior remain. Each resource retains one slot across token rotation; plaintext
tokens are not stored in cache keys or values. A late older-token result can cause
a cache miss for a newer token, but cannot authorize it. Refresh retry/eviction
continues to use the existing key format. No DB or token migration is required.

Google access-token rotation may cause additional free permission API checks.
This does not eliminate the existing TTL for remote permission changes using the
same token, or cancel every request already authorized before an unlink. The
policy binds permission reuse to the request's captured credential, not a global
transaction with provider/account changes.

Tests use synthetic tokens and temporary DBs, including changed/missing
credentials, user/resource isolation, expiry, refresh and deterministic in-flight
races. Production verification must not unlink/rotate real credentials or invoke
search/model/sync; read-only checks with a local missing-token map are sufficient.
Stored data, Google paid-indexing hold and automation settings stay unchanged.
