# Credential input boundaries

Password signup/login reject passwords over 72 UTF-8 bytes and malformed Unicode
before account lookup, bcrypt, or login-attempt reservation. Character length is
checked before encoding, so a large string is not duplicated just to count bytes.
Passwords are never truncated or prehashed, and existing hashes are not migrated.
Signup retains its eight-character minimum and returns a controlled 400 for bad
input. Login retains the generic failure message and 401 response.

Normalized credential email input is limited to 254 characters and must encode as
UTF-8 before regex/SQLite work. Deployment must confirm no existing account email
exceeds that limit. Email normalization, valid boundary passwords, OAuth account
flows, stored credentials and synchronization policies are otherwise unchanged.

The installed bcrypt 5.0.0 rejects passwords over 72 bytes; the old signup path
returned an unhandled 500. Tests reproduce this and malformed Unicode failures,
verify no DB writes or expensive verification for invalid login inputs, and run
real signup/login for ASCII/Korean/emoji passwords at the 72-byte boundary.

This bounds credential processing after JSON parsing, not total HTTP body parsing
or all public signup traffic. Existing ingress and admission limits still apply.
Production verification must not create accounts or submit login attempts. It may
use a known existing email with an invalid signup password (duplicate signup is
safe even without the new guard), while comparing the full DB before and after.
