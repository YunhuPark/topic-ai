# OAuth callback response protection

All seven supported popup callbacks (Google/Kakao login and Google/GitHub/GitLab/
Slack/Notion linking) return `Cache-Control: no-store`, `Referrer-Policy:
no-referrer`, and a restrictive Content Security Policy on success and failure.
Every response has a fresh script nonce. Only the intended popup script runs;
framing, base URL changes, forms, and external resource loads are blocked. The
existing inline presentation is retained, as are postMessage and automatic close.

Previously these headers were applied only to the Google linking callback;
social login callbacks can contain the application session JWT. This prevents
cache storage of future responses and referrer propagation from the callback.
It does not erase prior browser caches/history or remove query parameters from
the address bar or provider/server logs.

Tests use mocked OAuth completion, temporary SQLite and no provider/model HTTP.
They cover all seven success/failure routes, nonce uniqueness, JSON payload
roundtrip, HTML/script escaping and database preservation. Production checks
must use missing/invalid states only, without real OAuth grants or token writes.
Current data, Google paid-indexing hold and automation policies are unchanged.
