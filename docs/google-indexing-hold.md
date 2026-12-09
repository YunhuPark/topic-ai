# Google indexing hold

Google document ingestion is held by default in `backend/sync_policy.py`.
There is deliberately no environment switch to enable it. The OAuth callback,
periodic account sync and manual sync all converge on the guarded pipeline.
The service-account CLI and direct Google document batches are guarded too.
The checks run before connector discovery, vector reads/writes, embedding or
sync pruning. A mixed direct batch containing Google documents is rejected in
full before any document is processed.

Existing-index queries, OAuth token refresh and other providers are unchanged.
The hold does not block an explicit account unlink/delete operation; those
operations are outside synchronization and can remove indexed ownership.

The supervisor treats `held` as a terminal outcome with no document count:

- `status=held`, `phase=indexing_held`, `lastCount=null`.
- `authentication=token_refreshed` means only that the refresh endpoint returned
  an access token; it does not claim identity matching or successful indexing.
- `authentication=not_checked` is used if this execution did not refresh a token.
- Refresh failures stay errors. They never become a verified hold.

The status API and both dashboard/link panels preserve this distinction.
Polling stops on `held`; it is not displayed as “latest” or a successful import.

## Deployment and token boundary

This change is local implementation, not evidence of production deployment or
Google reconnection. The existing OAuth callback still stores tokens when run.
Do not use it to test production reconnection until a separate credential
validation/persistence design has been implemented, reviewed and authorized.
No production credentials are needed for the tests below.

Rolling back this hold after saving a valid Google token could restart paid
ingestion on the next sync cycle. Review that case before removing the guard;
do not use account unlink as a rollback because it can remove indexed data.

## Verification

Run with the repository's Python dependencies available:

```text
python -m pytest backend/tests -q
node --test src/utils/syncStatus.test.js
npm run build
npm run lint
```

Tests use synthetic refresh/token responses and temporary SQLite databases.
They exercise the real supervisor child process and pipeline entry, all three
operational entry points, OAuth callback background scheduling, direct/CLI
guards, API status serialization and unchanged non-Google ingest behavior.
No Google/OpenAI API call is necessary. Generic data integrity fixtures use
GitHub documents so they continue to exercise ingestion while Google is held.
