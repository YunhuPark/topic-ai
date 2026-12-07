"""One bounded parser child at a time; no provider credentials in its environment."""
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from connectors.document_admission import DOCUMENT_WORK_SLOT

MAX_INPUT_BYTES = 20_000_000
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
WALL_SECONDS = 20
WORKER = Path(__file__).with_name('document_worker.py')
_SLOT = DOCUMENT_WORK_SLOT


class DocumentResourceError(ValueError):
    pass


class DocumentParserBusyError(DocumentResourceError):
    pass


def extract_document(kind, data):
    if isinstance(data, io.BytesIO):
        data = data.getvalue()
    if kind not in {'pdf', 'docx', 'xlsx', 'pptx', 'hwpx', 'slack-docx', 'slack-pdf'} or len(data) > MAX_INPUT_BYTES:
        raise DocumentResourceError('Document input exceeds its budget or format is unsupported.')
    if not _SLOT.acquire(blocking=False):
        raise DocumentParserBusyError('Document parser is busy.')
    try:
        # TemporaryDirectory/TemporaryFile create private paths on POSIX. The
        # child only receives document bytes, never the service's environment.
        with tempfile.TemporaryDirectory(prefix='topic-parser-') as directory:
            with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as result:
                source.write(data); source.seek(0)
                environment = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR', 'PATH', 'TEMP', 'TMP') if k in os.environ}
                environment.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1')
                process = subprocess.Popen([sys.executable, '-I', str(WORKER), kind],
                    stdin=source, stdout=result, stderr=subprocess.DEVNULL,
                    cwd=directory, env=environment, close_fds=True)
                try:
                    process.wait(timeout=WALL_SECONDS)
                except subprocess.TimeoutExpired:
                    process.kill(); process.wait()
                    raise DocumentResourceError('Document parser exceeded its time budget.') from None
                result.seek(0)
                output = result.read(MAX_OUTPUT_BYTES + 1)
                if process.returncode != 0 or len(output) > MAX_OUTPUT_BYTES:
                    raise DocumentResourceError('Document parsing failed or exceeded its resource budget.')
                return output.decode('utf-8')
    except DocumentResourceError:
        raise
    except OSError:
        raise DocumentParserBusyError('Document parser unavailable.') from None
    except UnicodeError:
        raise DocumentResourceError('Document parsing failed.') from None
    finally:
        _SLOT.release()
