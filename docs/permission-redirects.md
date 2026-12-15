# Permission probe redirect boundary

Google Drive/GitHub/GitLab/Notion/Slack permission checks previously used requests'
automatic redirects. A redirected destination's200 could be classified as access
allowed even though the original provider endpoint returned a redirect. An
isolated real HTTP server demonstrates this cross-origin trust failure.

All five probes now disable automatic redirects. A301/302/303/307/308 result is
classified as temporarily unavailable, never as permission proof. The existing
cache excludes unavailable results, so a subsequent direct provider response can
recover immediately. Direct200 and existing401/403/404/429 behavior are retained.

This deliberately does not follow legitimate same-provider moves either. A stale
renamed-resource reference may remain temporarily unavailable until canonical
metadata is refreshed by existing synchronization. No indexed rows are removed
and no synchronization settings change. Connector redirect policy is unchanged.

Tests cover all five redirect statuses across five providers, direct success,
unavailable/cache recovery, and two loopback HTTP servers proving the destination
is not contacted. Production verification must not call search/AI or trigger sync;
a read-only permission check on an existing canonical GitHub repository is enough
to confirm normal provider access without paid model use.
