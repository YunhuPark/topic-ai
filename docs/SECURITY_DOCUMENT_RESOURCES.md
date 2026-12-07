# Drive transport and parser resource budgets

Drive uploaded PDF/DOCX/XLSX/PPTX/HWPX and native Docs/Slides text exports use
an authorized streaming session,64KiB reads and a20,000,000-byte destination
limit. Declared oversize/invalid lengths are rejected before body iteration;
actual received bytes are checked independently. The fixed Google HTTPS media
endpoint encodes the file ID; redirects/non200 responses fail without consuming
their body. Existing Google user/service credentials and refresh support are
reused, with5s connect/15s read/refresh timeouts. No credentials appear in errors.
The complete transfer now has a60s supervised deadline, including refresh and
slow-progressing bodies. Native Sheets JSON/text is separately budgeted in the
same worker; see SECURITY_NATIVE_SHEETS_DEADLINE.md. Drive listing and operational
sync-cycle deadlines are covered in SECURITY_SYNC_CYCLE.md.
Transport/authentication errors and worker launch failures preserve existing
index data and retry next sync; only deterministic budget rejects become
filename-only entries.

All uploaded binary document parsing, including Slack PDF/DOCX, runs in a
separate Python isolated interpreter, with a20s wall deadline (kill+wait on
timeout). One parser child runs per backend process; contention leaves Drive's
prior index untouched and retries on the next normal sync. The worker receives
only document stdin and a minimal OS environment, without provider tokens or
dotenv loading. Input20MB, output500,000 characters/2MiB bytes; PDF/PPTX200
pages/slides, XLSX50,000 visited cells. Prior ZIP metadata/expansion limits apply
inside the child before Office/HWPX parsers. Over-budget documents keep filename
indexing and Slack message/attachment metadata. Unchanged indexed files are not
retroactively reprocessed.

On Linux (actual Oracle backend), worker limits are384MiB virtual address space,
10s CPU,2MiB regular output file,64 file descriptors and no core dumps. These
limits precede parser imports. Wall time includes imports/parsing. Output is a
private temporary regular file and read with a byte cap; temporary files are
closed/removed after success, failure and timeout. No new package, service,
schedule, systemd configuration or paid resource is needed. Topic restart resets
the existing sync timer; no manual live sync is part of verification.

This is resource containment, not an adversarial-code sandbox: no filesystem,
network, syscall or same-user isolation is claimed. Linux virtual memory is not
the same as an RSS limit; parent download buffers/other application workloads
remain outside the child limit. Multiple backend worker processes each have a
slot. Transfer and binary parser workers now share one admission slot to prevent
overlap within that backend process. Windows retains input/output validation, child separation, wall timeout
and concurrency admission, but no OS memory/CPU/file-size limit is claimed.
Native Sheets/export text runs in the supervised network child; Drive list JSON
and Slack plain-text attachments stay outside the binary parser child. Large legitimate documents
may now be filename-only; these are deliberate compatibility tradeoffs.

Tests use local synthetic files and mocked downloads/authenticated HTTP; no
provider credentials, real documents, model calls or publishing are required.
