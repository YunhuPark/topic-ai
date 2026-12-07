"""Bounded Google media/export transport; never buffers an SDK-sized chunk."""
import io
from urllib.parse import quote

MAX_DOWNLOAD_BYTES = 20_000_000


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


def download_drive_file(service, file_id, *, export=False):
    from google.auth.transport.requests import AuthorizedSession
    from googleapiclient._auth import get_credentials_from_http
    credentials = get_credentials_from_http(service._http)
    if credentials is None:
        raise DocumentTransportError('Document transport credentials unavailable.')
    url = 'https://www.googleapis.com/drive/v3/files/' + quote(file_id, safe='')
    url += '/export' if export else ''
    params = {'mimeType': 'text/plain'} if export else {'alt': 'media'}
    try:
        with AuthorizedSession(credentials, refresh_timeout=15) as session:
            with session.get(url, params=params, headers={'Accept-Encoding': 'identity'},
                             stream=True, allow_redirects=False, timeout=(5, 15)) as response:
                if response.status_code != 200:
                    raise DocumentTransportError('Document download failed.')
                return read_bounded_response(response)
    except DocumentDownloadError:
        raise
    except Exception:
        raise DocumentTransportError('Document download failed.') from None
