# ZIP-based document parsing budget

Slack DOCX and Drive DOCX/XLSX/PPTX/HWPX pass a shared stdlib ZIP validator
before their document parser. Limits are20,000,000 compressed bytes,512 members,
2MiB central directory,16MiB per expanded member and64MiB total expanded bytes.
The bounded end-record preflight precedes ZipFile metadata construction; member
counts/sizes are checked again, then actual streamed data and CRC are verified.

Only stored/deflated, nonencrypted, uniquely named members are accepted. Multi-
disk and ZIP64 end metadata are unsupported. No archive paths are extracted to
the filesystem. Malformed/budget errors omit document contents. Python's existing
ZIP reader limitations, including some signatures embedded in ZIP comments,
remain fail-closed.

Slack retains the attachment filename/message without extracted text when the
archive fails. Drive retains filename metadata for rejected archive budgets;
ordinary supported files keep their existing parser and extraction behavior.
Large otherwise legitimate packages may therefore be indexed by filename only.
No settings, schedules, provider keys/tokens, DB schema or dependencies change.

This bounds archive input/expansion, not whole-process RAM/CPU/concurrency or
text output. Drive's upstream binary download is still buffered before this
validator, and native Google exports/Sheets, PDF internals and other document
parsers have separate resource risks. This is not a complete parser sandbox.
Tests use synthetic archives and local document libraries; no live provider
fetch, LLM, embedding or real user document is needed.
