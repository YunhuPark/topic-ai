"""Bounded Google media/export transport; never buffers an SDK-sized chunk."""
import io
import multiprocessing
import os
from pathlib import Path
import tempfile
import time
from urllib.parse import quote
from connectors.document_admission import DOCUMENT_WORK_SLOT

MAX_DOWNLOAD_BYTES = 20_000_000
DOWNLOAD_WALL_SECONDS = 60
_NETWORK_SLOT = DOCUMENT_WORK_SLOT


class DocumentDownloadError(ValueError):
    pass


class DocumentTransportError(RuntimeError):
    """Retry next sync; preserve any previously indexed body."""


def read_bounded_response(response, *, max_bytes=MAX_DOWNLOAD_BYTES):
    length = response.headers.get('Content-Length')
    if length is not None:
        try:
            declared = int(length)
        except (TypeError, ValueError):
            raise DocumentDownloadError('Invalid document length.') from None
        if declared < 0 or declared > max_bytes:
            raise DocumentDownloadError('Document download exceeds its byte budget.')
    buf = io.BytesIO()
    for chunk in response.iter_content(chunk_size=65536):
        if buf.tell() + len(chunk) > max_bytes:
            raise DocumentDownloadError('Document download exceeds its byte budget.')
        buf.write(chunk)
    buf.seek(0)
    return buf


def _fetch_google(credentials, file_id, mode):
    """All auth/network/JSON/text work runs under the supervisor's deadline."""
    from google.auth.transport.requests import AuthorizedSession
    from connectors.native_sheets import SheetBudgetError, collect_sheet_text
    export = mode == 'export'
    url = 'https://www.googleapis.com/drive/v3/files/' + quote(file_id, safe='')
    url += '/export' if export else ''
    params = {'mimeType': 'text/plain'} if export else {'alt': 'media'}
    try:
        with AuthorizedSession(credentials, refresh_timeout=15) as session:
            if mode in ('sheets','listing'):
                import json
                cumulative = 0; last_call = time.monotonic()
                def request_json(url, params):
                    nonlocal cumulative, last_call
                    for attempt in range(5):
                        remaining = 8*1024*1024 - cumulative
                        if remaining <= 0: raise DocumentDownloadError('Sheet response budget exceeded.')
                        time.sleep(max(0, (1.1 if mode=='sheets' else 0) - (time.monotonic() - last_call)))
                        last_call = time.monotonic()
                        with session.get(url, params=params, headers={'Accept-Encoding':'identity'},
                                         stream=True, allow_redirects=False, timeout=(5,15)) as response:
                            if response.status_code == 429 and attempt < 4:
                                time.sleep(min(2**(attempt+1), 16))
                                continue
                            if response.status_code != 200:
                                raise DocumentTransportError('Sheet download failed.')
                            data = read_bounded_response(response, max_bytes=min(2*1024*1024,remaining)).getvalue()
                        cumulative += len(data)
                        if cumulative > 8*1024*1024:
                            raise DocumentDownloadError('Sheet response budget exceeded.')
                        try:
                            result = json.loads(data)
                            if not isinstance(result, dict): raise ValueError()
                            return result
                        except (ValueError, RecursionError):
                            raise DocumentTransportError('Invalid sheet response.') from None
                    raise DocumentTransportError('Sheet download failed.')
                try:
                    if mode=='listing':
                        from connectors.drive_listing import collect_drive_files
                        return io.BytesIO(json.dumps(collect_drive_files(request_json),ensure_ascii=False,separators=(',',':')).encode('utf-8'))
                    text = collect_sheet_text(file_id, request_json)
                except DocumentDownloadError:
                    raise
                except SheetBudgetError:
                    raise DocumentDownloadError('Sheet processing budget exceeded.') from None
                except (ValueError, KeyError, TypeError):
                    raise DocumentTransportError('Invalid sheet response.') from None
                return io.BytesIO(text.encode('utf-8'))
            with session.get(url, params=params, headers={'Accept-Encoding': 'identity'},
                             stream=True, allow_redirects=False, timeout=(5, 15)) as response:
                if response.status_code != 200:
                    raise DocumentTransportError('Document download failed.')
                data = read_bounded_response(response)
                if export:
                    text = data.getvalue().decode('utf-8',errors='replace').lstrip('\ufeff').replace('\r\n','\n')
                    if len(text)>500_000: raise DocumentDownloadError('Export text budget exceeded.')
                    return io.BytesIO(text.encode('utf-8'))
                return data
    except DocumentDownloadError:
        raise
    except Exception:
        raise DocumentTransportError('Document download failed.') from None


def _set_network_limits():
    if os.name == 'posix' and __import__('sys').platform.startswith('linux'):
        import resource
        for key,value in ((resource.RLIMIT_AS,384*1024*1024),(resource.RLIMIT_CPU,10),
                          (resource.RLIMIT_FSIZE,MAX_DOWNLOAD_BYTES),(resource.RLIMIT_NOFILE,64),(resource.RLIMIT_CORE,0)):
            resource.setrlimit(key,(value,value))


def _network_task(credentials, file_id, mode, directory):
    """Trusted credentials arrive only through the internal spawn pipe."""
    import contextlib
    target = Path(directory)
    status = 'transport'
    try:
        allowed = {k:os.environ[k] for k in ('PATH','SystemRoot','WINDIR','TEMP','TMP','SSL_CERT_FILE','REQUESTS_CA_BUNDLE','HTTP_PROXY','HTTPS_PROXY','NO_PROXY') if k in os.environ}
        os.environ.clear(); os.environ.update(allowed)
        os.umask(0o077)
        _set_network_limits()
        with open(os.devnull,'w') as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            data = _fetch_google(credentials,file_id,mode).getvalue()
        if len(data)>MAX_DOWNLOAD_BYTES: raise DocumentDownloadError('Document byte budget exceeded.')
        (target/'data').write_bytes(data)
        status = 'ok'
    except DocumentDownloadError:
        status = 'budget'
    except BaseException:
        pass
    (target/'status').write_text(status,encoding='ascii')


def _run_download(credentials, file_id, mode):
    if not _NETWORK_SLOT.acquire(blocking=False):
        raise DocumentTransportError('Document download is busy.')
    process = None
    try:
        deadline = time.monotonic() + DOWNLOAD_WALL_SECONDS
        with tempfile.TemporaryDirectory(prefix='topic-download-') as directory:
            try:
                process = multiprocessing.get_context('spawn').Process(target=_network_task,args=(credentials,file_id,mode,directory))
                process.start()
                process.join(max(0,deadline-time.monotonic()))
                if process.is_alive():
                    raise DocumentTransportError('Document download exceeded its time budget.')
                target = Path(directory)
                status = 'transport'
                if (target/'status').exists():
                    with (target/'status').open('r',encoding='ascii') as stream: status = stream.read(33)
                if status == 'budget': raise DocumentDownloadError('Document download or processing budget exceeded.')
                if process.exitcode != 0 or status != 'ok': raise DocumentTransportError('Document download failed.')
                with (target/'data').open('rb') as stream:
                    data = stream.read(MAX_DOWNLOAD_BYTES+1)
                if len(data)>MAX_DOWNLOAD_BYTES: raise DocumentDownloadError('Document byte budget exceeded.')
                return io.BytesIO(data)
            finally:
                if process is not None and process.pid is not None:
                    if process.is_alive():
                        process.terminate();process.join(1)
                        if process.is_alive():process.kill();process.join(1)
                    process.close()
    except (DocumentDownloadError,DocumentTransportError):
        raise
    except Exception:
        raise DocumentTransportError('Document download failed.') from None
    finally:
        _NETWORK_SLOT.release()


def download_drive_file(service, file_id, *, export=False):
    return _download_for_service(service,file_id,'export' if export else 'media')


def download_native_sheet(service,file_id):
    return _download_for_service(service,file_id,'sheets').getvalue().decode('utf-8')


def download_drive_listing(service):
    import json
    try:return json.loads(_download_for_service(service,'','listing').getvalue())
    except Exception:raise DocumentTransportError('Drive listing incomplete; retry later.') from None


def _download_for_service(service,file_id,mode):
    from googleapiclient._auth import get_credentials_from_http
    credentials = get_credentials_from_http(service._http)
    if credentials is None: raise DocumentTransportError('Document credentials unavailable.')
    return _run_download(credentials,file_id,mode)
