# Private HTTP response cache policy

Responses in the `/api/v1/auth` namespace and requests carrying an Authorization
header receive `Cache-Control: no-store`, including handled authentication and
validation errors. This covers session JSON, OAuth authorization URLs containing
state, identity/linked-account responses and authenticated APIs outside that
namespace. Authentication/token issuance and database behavior are unchanged.

The ASGI wrapper changes response-start headers only. It does not consume or
buffer request/response bodies, alter streaming chunks, remove existing CSP/CORS
headers or disable an unrelated public route's explicit cache policy. In-process
permission/vector caches and background synchronization remain unchanged.

Tests use synthetic authentication, temporary databases and no provider/model
HTTP. Production validation uses read-only endpoints and invalid bearer tokens;
it must not create users, start real OAuth, save tokens, trigger sync or call AI.
This policy governs future responses and does not purge previously stored copies.
