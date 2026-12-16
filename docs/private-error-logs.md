# Private exception details in application diagnostics

Seven handled failure paths use fixed operation messages instead of formatting
exception text or untrusted source metadata: keyword rescue, search, unlink
document cleanup, post-link sync, summary generation, metadata update and author
roster update. Provider/DB/model errors can contain private document snippets,
query strings, credentials or embedded newlines. These paths no longer put those
details into application diagnostic output or invoke an exception's __str__.
The search handler also suppresses its original exception display chain.

Existing fallback behavior, public errors, HTTP status, collection writes and
retry semantics are unchanged. No logging destination/configuration, data,
provider credentials, indexing policy or automation setting changes. Tests use
synthetic secret/newline errors and formatting functions that raise, and check
that fallback results still work without provider/model calls.

This is prospective protection for these application-controlled handled errors.
It does not purge old logs, change operator-invoked connector output, silence
third-party library logs or prove historical logs contain no sensitive data.
