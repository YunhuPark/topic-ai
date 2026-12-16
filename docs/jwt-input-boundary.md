# Application JWT input and claims

Session JWTs are bounded to 4096 characters and three nonempty base64url segments
before invoking the decoder. The configured HS256 algorithm, signature, expiration
and not-before checks remain enabled. exp, sub and email are required.

After verification the application requires a canonical positive decimal subject
within SQLite's signed64-bit ID range, an email within the existing254-character
boundary without controls/invalid UTF-8, and a finite numeric expiration value
(not bool/string). Finite fractional NumericDate values remain supported.
Parser recursion, type, value and numeric overflow failures return unauthenticated
instead of escaping as server errors. Authenticated endpoints use their existing
401/no-store response. Oversized inputs never reach the JWT decoder.

Existing server-issued tokens already have these fields and compact encoding;
the signing key, token issuance and expiry duration are unchanged. No data,
provider-token, schema, quota, indexing or automation migration is performed.
Previously accepted signed tokens lacking required claims or using invalid IDs
will be rejected and need normal sign-in. Existing tokens are not enumerated or
mass-revoked. This does not add session revocation or recover a compromised key.
