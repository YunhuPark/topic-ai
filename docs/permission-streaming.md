# Status-only permission response streaming

Google Drive/GitHub/GitLab/Notion permission checks classify HTTP status and
headers; they do not need the response document. Previously requests eagerly
downloaded the complete body, including GitLab raw-file responses, before that
classification. They now request `stream=True`, classify headers, then close the
response at header arrival using a response hook, and again in `finally`,
including classifier failure. This also prevents requests from consuming a
non-followed redirect body during its internal Response.next bookkeeping.
No document body is downloaded or decoded by the probes.
Existing timeout10, redirect refusal, classification and cache policy remain.

Tests forbid body access across success/auth/denial/rate-limit/redirect statuses
and verify closure. A real loopback server advertises a1GiB file while sending
zero body bytes; 200/302/403 return from headers without waiting for the body.
Existing response doubles now implement the actual close interface.

Slack requires a JSON body and is unchanged by this patch. This is not a hard
overall header/request deadline or a universal provider-response size limit.
Existing data, tokens, Google paid-indexing hold and synchronization/posting
settings are unchanged. Production checks must use read-only permission/API
requests, never search/AI or manually triggered synchronization.
