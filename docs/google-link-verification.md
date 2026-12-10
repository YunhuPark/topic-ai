# Google verification before storage

Google linking has two distinct phases. The callback never stores a token or
starts synchronization. It verifies a fresh refresh token, allowed scopes,
verified identity (matching the existing Google email on reconnect) and one
metadata-only Drive request. It returns `verified_pending_save` and an opaque
verification ID, not OAuth credentials. Missing refresh tokens fail; there is
no fallback to the old stored token.

`GET /api/v1/auth/link/google/start` requires login and creates process-memory
state plus S256 PKCE. State expires after 300 seconds. A validated candidate
expires 180 seconds after validation, is owner-bound and single-use. The store
has 128 slots across attempts/candidates, one active attempt per owner, and a
daemon cleanup timer. Records are not written to the app DB, files, browser
storage or logs. Restart or routing to a different worker loses them safely;
this in-process design requires repeating validation in that case.

All Google verification calls run in a separate process, use fixed HTTPS
endpoints, refuse redirects, close streamed responses, limit JSON bodies to
32 KiB and use ten-second socket timeouts. The parent kills and reaps that
process after 45 seconds even if reading headers/body never yields. Credentials
travel through anonymous pipes, never command arguments or temporary files;
unrelated environment credentials are excluded. At most two verification
processes run per app process; capacity exhaustion fails without spawning.
No document body or
embedding/model API is requested.

Only a separate authenticated request can store a validated credential:

```text
POST /api/v1/auth/link/google/confirm
Authorization: Bearer <current app session>
Content-Type: application/json

{"verificationId":"<opaque verification ID>"}
```

The owner is taken from the session, never the payload. Confirmation consumes
the candidate once, requires the Google ingestion hold to remain active, and
transactionally compares the current link with the snapshot at authorization
start. An unlink or replacement in the meantime prevents storage. A failed
write consumes the candidate, leaves the transaction rolled back and requires
new validation. The raw refresh token is passed only to the existing encryption
function and the Google connection column used by the current app contract.
Saving does not schedule sync; status becomes “token refreshed / indexing held”.

`POST /api/v1/auth/link/google/cancel` accepts the same JSON body and removes
only the current owner's pending candidate. Expiry also removes it without a
request. These endpoints do not remove document data or unlink the old account.

The link panel accepts messages only from both a trusted callback origin and
the exact opened popup window. A verified result renders a pending display
with separate save/cancel buttons. It does not call `onLinked` or the save API.
The verification ID stays in component memory and expires there. Closing a
panel leaves any server candidate to expire automatically; it does not save it.

The callback has no-store/no-referrer headers and a nonce-based CSP. The start
and successful save/cancel responses are also marked no-store.

## Release boundary

This implementation is local until separately deployed. Tests use synthetic
Google responses and temporary databases. No production OAuth flow, live token
issuance, production save, provider ingestion or paid model call is needed to
verify it. Deployment/reconnection is a separate operation; after deployment,
the explicit confirm endpoint is the actual storage boundary. The Google
indexing hold remains in force after confirmation.

## Checks

```text
python -m pytest backend/tests -q
node --test src/utils/googleLinkVerification.test.js src/utils/syncStatus.test.js
npm run build
npm run lint
```
