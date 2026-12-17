# Refresh only after an actual HTTP authentication rejection

The sync worker previously looked for `401` in any exception's string. A file
path, rate-limit message or arbitrary exception could therefore select an
unnecessary rotating credential exchange. It now retries only a requests
HTTPError carrying an actual 401 response for GitHub or GitLab. Missing
responses, other statuses and other exception types fail without exchanging
credentials. Exception strings are never inspected. The retry remains limited
to one exchange and one sync attempt, using the existing lock, CAS and recovery
journal. Data, indexing holds, schedules and automation configuration are unchanged.

Synthetic worker tests cover successful GitHub/GitLab authentication recovery,
misleading messages, rate limits, missing responses, hostile exception formatting,
unsupported providers and repeated 401 rejection. Tests never contact a provider
or invoke paid indexing.
