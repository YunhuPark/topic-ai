# GitHub issue retention beyond the recent-update window

The recent issue/PR fetch uses GITHUB_LOOKBACK_DAYS to limit content processing. An existing issue omitted by that time window is not evidence of deletion. When a repository has previously indexed numeric issue IDs absent from the recent listing, the connector enumerates the complete, paginated issue/PR list with the existing credential. It retains only matching known IDs; it does not queue those old bodies or comments for embeddings.

If that identity listing fails or contains malformed identities, the existing repository failure path retains its known documents for the current cycle. A complete listing can still remove actually deleted or inaccessible issue IDs. Other repositories and file identities cannot enter the retained issue set. The existing account/cycle hard deadline remains in force.

For recovery, use complete original vector groups from a protected backup only after checking current credential access and exact source updated_at. Insert only wholly absent groups in a transaction; never replace existing IDs, settings, or schema. Compare every preexisting vector byte before/after and restore original vector bytes without embedding calls.

Token field encryption is already supported through TOKEN_ENCRYPTION_KEY. Activation requires a server-generated Fernet key stored only in protected server configuration and a protected recovery copy. Stop backend writers, take an encrypted recoverable application DB backup, migrate fields, verify decrypted values and all non-token data, checkpoint/compact SQLite, and restart. Google indexing hold and automatic-sync policies must remain unchanged. Historical preexisting backups require separate inventory; field encryption does not retroactively encrypt those files.
