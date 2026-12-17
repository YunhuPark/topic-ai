# Slack attachment response boundary

Attachment requests explicitly ask for identity encoding and close redirects,
non-200 responses, unexpected HTTP compression and invalid/oversized declared
lengths at the response-header hook. Closing redirects in the hook is necessary:
requests can read their bodies while constructing Response.next even when
automatic redirects are disabled. The application then validates the response
again before reading it, with the existing actual-byte 20MB limit enforced by
the shared bounded document reader.

Every initial and redirected URL must use HTTPS, files.slack.com and the default
HTTPS port, without userinfo, fragments, backslashes or control/space characters.
Relative same-origin redirects remain supported; at most four requests are made.
Headers supplied by callers are copied, preserving the original configuration.
Normal uncompressed attachment bytes, parser behavior and caller return types
are unchanged. This introduces no new network requests, dependencies or costs.

Tests use real requests Sessions with a fake adapter, ensuring the actual
redirect bookkeeping runs. They verify no rejected-body reads, no foreign-origin
credential forwarding, normal redirects, lying/missing lengths and stream caps.
The existing account-sync process deadline still bounds the full sync. Each
attachment now also runs under the separate 60-second supervisor described in
[the download deadline notes](slack-download-deadline.md).
