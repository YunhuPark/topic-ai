import io
from pathlib import Path
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))


def test_stream_stops_before_buffer_exceeds_limit():
    from connectors.document_download import read_bounded_response
    class Response:
        headers = {}
        def iter_content(self, chunk_size):
            assert chunk_size == 65536
            yield b'a' * 4
            yield b'b' * 4
            raise AssertionError('read continued after limit')
    with pytest.raises(ValueError):
        read_bounded_response(Response(), max_bytes=7)


def test_declared_oversize_not_read():
    from connectors.document_download import read_bounded_response
    class Response:
        headers = {'Content-Length': '8'}
        def iter_content(self, **kwargs):
            raise AssertionError('oversize body read')
    with pytest.raises(ValueError):
        read_bounded_response(Response(), max_bytes=7)


def test_unknown_length_valid_response_and_invalid_length():
    from connectors.document_download import read_bounded_response
    class Response:
        headers = {}
        def iter_content(self, **kwargs):
            return iter((b'abc', b'', b'def'))
    assert read_bounded_response(Response(), max_bytes=6).getvalue() == b'abcdef'
    Response.headers = {'Content-Length': 'nonsense'}
    with pytest.raises(ValueError):
        read_bounded_response(Response(), max_bytes=6)


def test_parser_rejects_input_before_launch(monkeypatch):
    from connectors import document_parser as parser
    monkeypatch.setattr(parser, 'MAX_INPUT_BYTES', 3)
    monkeypatch.setattr(parser.subprocess, 'Popen', lambda *a, **k: pytest.fail('launched'))
    with pytest.raises(parser.DocumentResourceError):
        parser.extract_document('docx', b'abcd')


def test_real_child_timeout_and_cleanup(monkeypatch, tmp_path):
    from connectors import document_parser as parser
    worker = tmp_path / 'slow.py'
    worker.write_text('import time; time.sleep(20)')
    monkeypatch.setattr(parser, 'WORKER', worker)
    monkeypatch.setattr(parser, 'WALL_SECONDS', .2)
    start = time.monotonic()
    with pytest.raises(parser.DocumentResourceError):
        parser.extract_document('pdf', b'fixture')
    assert time.monotonic() - start < 5
    # Slot must be released after timeout, so the next real child can run.
    worker.write_text("print('recovered', end='')")
    monkeypatch.setattr(parser, 'WALL_SECONDS', 3)
    assert parser.extract_document('pdf', b'fixture') == 'recovered'


def test_parser_output_cap_and_clean_environment(monkeypatch, tmp_path):
    from connectors import document_parser as parser
    worker = tmp_path / 'worker.py'
    worker.write_text("import os; assert 'TEST_PROVIDER_SECRET' not in os.environ; print('ok', end='')")
    monkeypatch.setenv('TEST_PROVIDER_SECRET', 'synthetic-do-not-inherit')
    monkeypatch.setattr(parser, 'WORKER', worker)
    assert parser.extract_document('pdf', b'x') == 'ok'
    worker.write_text("print('x'*100, end='')")
    monkeypatch.setattr(parser, 'MAX_OUTPUT_BYTES', 20)
    with pytest.raises(parser.DocumentResourceError):
        parser.extract_document('pdf', b'x')


def test_busy_parser_fails_without_spawning(monkeypatch):
    from connectors import document_parser as parser
    assert parser._SLOT.acquire(blocking=False)
    try:
        monkeypatch.setattr(parser.subprocess, 'Popen', lambda *a, **k: pytest.fail('launched'))
        with pytest.raises(parser.DocumentResourceError):
            parser.extract_document('pdf', b'x')
    finally:
        parser._SLOT.release()


def test_drive_stream_transport_keeps_auth_and_refuses_redirect(monkeypatch):
    from connectors import document_download as transport
    monkeypatch.setattr(transport,'_run_download',transport._fetch_google)
    pytest.importorskip('googleapiclient')
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import AuthorizedSession
    from connectors.document_download import DocumentTransportError, download_drive_file
    import types
    credentials = Credentials(token='synthetic-unused-token')
    service = types.SimpleNamespace(_http=types.SimpleNamespace(credentials=credentials, request=lambda:None))
    calls = []; closed = []
    class Response:
        headers = {}; status_code = 200
        def __enter__(self): return self
        def __exit__(self, *a): closed.append(True)
        def iter_content(self, **kwargs): return iter([b'fixture'])
    def get(session, url, **kwargs):
        assert session.credentials is credentials
        calls.append((url, kwargs))
        return Response()
    monkeypatch.setattr(AuthorizedSession, 'get', get)
    assert download_drive_file(service, '../id?secret').getvalue() == b'fixture'
    assert calls[0][0] == 'https://www.googleapis.com/drive/v3/files/..%2Fid%3Fsecret'
    assert calls[0][1]['stream'] and calls[0][1]['allow_redirects'] is False
    assert calls[0][1]['params'] == {'alt':'media'} and closed == [True]
    Response.status_code = 302
    with pytest.raises(DocumentTransportError): download_drive_file(service, 'fixture')
    assert len(calls) == 2 and len(closed) == 2


def test_pdf_success_and_budget_failure_preserve_filename(monkeypatch):
    pytest.importorskip('pypdf')
    pytest.importorskip('googleapiclient')
    from pypdf import PdfWriter
    from connectors import gdrive_connector as drive
    out=io.BytesIO(); writer=PdfWriter(); writer.add_blank_page(width=72,height=72); writer.write(out)
    monkeypatch.setattr(drive, '_download_binary', lambda *a: io.BytesIO(out.getvalue()))
    assert drive._extract_pdf_text(None, 'fixture') == ''
    from connectors.document_parser import DocumentResourceError
    monkeypatch.setattr(drive, 'extract_document', lambda *a: (_ for _ in ()).throw(DocumentResourceError('budget')))
    docs,seen=drive._convert_files(None,None,[{'id':'fixture','name':'fixture.pdf','mimeType':drive.MIME_PDF}])
    assert len(docs)==1 and seen=={'gdrive-fixture'} and docs[0]['title']=='fixture.pdf'


def test_busy_drive_parser_does_not_cache_filename_only(monkeypatch):
    pytest.importorskip('googleapiclient')
    from connectors import gdrive_connector as drive
    from connectors.document_parser import DocumentParserBusyError
    monkeypatch.setattr(drive, '_download_binary', lambda *a: io.BytesIO(b'fixture'))
    monkeypatch.setattr(drive, 'extract_document', lambda *a: (_ for _ in ()).throw(DocumentParserBusyError('busy')))
    for mime,name in [(drive.MIME_PDF,'fixture.pdf'),('application/octet-stream','fixture.docx')]:
        docs,seen=drive._convert_files(None,None,[{'id':'fixture','name':name,'mimeType':mime}])
        assert docs==[] and seen=={'gdrive-fixture'}


@pytest.mark.parametrize('failure',[429,503,'timeout','refresh'])
def test_drive_transient_download_failure_retries_without_index_update(monkeypatch,failure):
    from connectors import document_download as transport
    monkeypatch.setattr(transport,'_run_download',transport._fetch_google)
    pytest.importorskip('googleapiclient')
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import AuthorizedSession
    from connectors import gdrive_connector as drive
    import types
    service=types.SimpleNamespace(_http=types.SimpleNamespace(credentials=Credentials(token='unused'),request=lambda:None))
    class Response:
        headers={};status_code=failure
        def __enter__(self):return self
        def __exit__(self,*a):pass
    def get(*a,**k):
        if isinstance(failure,str):raise RuntimeError('synthetic transport failure')
        return Response()
    monkeypatch.setattr(AuthorizedSession,'get',get)
    for mime,name in [(drive.MIME_PDF,'fixture.pdf'),('application/octet-stream','fixture.docx'),(drive.MIME_DOC,'fixture')]:
        docs,seen=drive._convert_files(service,None,[{'id':'fixture','name':name,'mimeType':mime,'modifiedTime':'2026-12-07T00:00:00Z'}])
        assert docs==[] and seen=={'gdrive-fixture'}


def test_spawn_failure_is_retryable(monkeypatch):
    from connectors import document_parser as parser
    def unavailable(*a,**k):raise OSError('synthetic resource exhaustion')
    monkeypatch.setattr(parser.subprocess,'Popen',unavailable)
    with pytest.raises(parser.DocumentParserBusyError):parser.extract_document('pdf',b'fixture')


@pytest.mark.skipif(not sys.platform.startswith('linux'),reason='Linux resource enforcement')
def test_worker_applies_linux_limits_and_rejects_memory_allocation():
    import importlib.util
    worker=Path(__file__).parents[1]/'connectors/document_worker.py'
    # Execute actual worker limits in a child, with a synthetic allocation only.
    import subprocess
    code="import runpy,resource; m=runpy.run_path("+repr(str(worker))+",run_name='limits_test');m['limits'](); assert resource.getrlimit(resource.RLIMIT_CPU)==(10,10); assert resource.getrlimit(resource.RLIMIT_AS)==(384*1024*1024,)*2;\ntry: data=bytearray(512*1024*1024)\nexcept MemoryError: print('limited')\nelse: raise AssertionError('memory limit missing')"
    result=subprocess.run([sys.executable,'-I','-c',code],capture_output=True,timeout=5)
    assert result.returncode==0 and result.stdout.strip()==b'limited'
