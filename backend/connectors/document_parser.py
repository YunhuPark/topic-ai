"""One bounded parser child at a time; no provider credentials in its environment."""
import io
import os
from functools import lru_cache
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from connectors.document_admission import DOCUMENT_WORK_SLOT

MAX_INPUT_BYTES = 20_000_000
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
WALL_SECONDS = 20
WORKER = Path(__file__).with_name('document_worker.py')
HWP_WORKER = Path(__file__).with_name('hwp_worker.py')
HWP_DIR = Path(__file__).resolve().parents[1] / 'hwp'
HWP_MIN_NODE = (22, 13)  # 파일·프로세스 접근을 막는 --permission 옵션이 정식으로 들어간 버전
_SLOT = DOCUMENT_WORK_SLOT


class DocumentResourceError(ValueError):
    pass


class DocumentParserBusyError(DocumentResourceError):
    pass


@lru_cache(maxsize=1)
def _node():
    bundled = HWP_DIR / '.node' / 'nodejs_wheel' / 'bin' / 'node'  # 서버에서는 install-hwp.sh가 여기에 설치한다
    path = str(bundled) if bundled.is_file() else shutil.which('node')
    if not path:
        return None
    try:
        version = subprocess.run([path, '--version'], capture_output=True, text=True, timeout=10).stdout
        numbers = tuple(int(n) for n in version.strip().lstrip('v').split('.')[:2])
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return path if numbers >= HWP_MIN_NODE else None


def hwp_supported():
    """구형 .hwp 본문 추출은 선택 설치다(deploy/oracle/install-hwp.sh). 없으면 파일명으로만 색인한다."""
    return (HWP_DIR / 'node_modules' / 'kordoc').is_dir() and _node() is not None


def _command(kind):
    if kind != 'hwp':
        return [sys.executable, '-I', str(WORKER), kind]
    if not hwp_supported():
        raise DocumentResourceError('Document format is unsupported.')
    # 문서 하나를 읽는 데 필요한 것만 허용한다: 이 폴더 읽기. 쓰기·하위 프로세스는 막힌다.
    node = [_node(), '--permission', f'--allow-fs-read={HWP_DIR}', '--max-old-space-size=256', str(HWP_DIR / 'convert.mjs')]
    return [sys.executable, '-I', str(HWP_WORKER), *node] if sys.platform.startswith('linux') else node


def extract_document(kind, data):
    if isinstance(data, io.BytesIO):
        data = data.getvalue()
    if kind not in {'pdf', 'docx', 'xlsx', 'pptx', 'hwpx', 'hwp', 'slack-docx', 'slack-pdf'} or len(data) > MAX_INPUT_BYTES:
        raise DocumentResourceError('Document input exceeds its budget or format is unsupported.')
    command = _command(kind)
    if not _SLOT.acquire(blocking=False):
        raise DocumentParserBusyError('Document parser is busy.')
    try:
        # TemporaryDirectory/TemporaryFile create private paths on POSIX. The
        # child only receives document bytes, never the service's environment.
        with tempfile.TemporaryDirectory(prefix='topic-parser-') as directory:
            with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as result:
                source.write(data); source.seek(0)
                environment = {k: os.environ[k] for k in ('SystemRoot', 'WINDIR', 'PATH', 'TEMP', 'TMP') if k in os.environ}
                environment.update(OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', MKL_NUM_THREADS='1', KORDOC_OFFLINE='1')
                process = subprocess.Popen(command,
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
