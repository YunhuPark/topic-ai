# Request validation response privacy

FastAPI request-validation errors may include the submitted value, complete body,
query/path values and validator context. The default response reflected synthetic
password/verification/private-document markers in isolated tests. A malformed
Unicode value inside a rejected object also caused a response-encoding 500.

All RequestValidationError responses now use one static generic error item,
without inspecting/stringifying/logging the exception. Status422 and the standard
`detail` array of `loc`/`msg`/`type` items are retained. The location is the generic
`request` root; field-level locations, framework messages, `input` and `ctx` are
not returned. Output size does not grow with submitted values or error count.
Responses are no-store, including unauthenticated query/path validation failures.

Normal successful responses and handled application errors (including specific
400/401 messages) remain unchanged. The default validation-error schema remains
compatible; clients should not depend on field-level validation diagnostics.

Tests use synthetic secrets, temporary SQLite and prohibited provider/model HTTP.
Production probes omit a required signup field, so endpoint/account creation and
login handling cannot execute. No real credentials need to be submitted.

This prevents reflection in future request-validation responses. It does not
erase past client/proxy logs, redact every application exception, or limit total
HTTP body parsing. Current data, token state, Google indexing hold and automation
settings are unchanged.
