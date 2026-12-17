"""Bounded Slack attachment transport and its private worker supervisor."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse

import requests
from connectors.document_download import read_bounded_response
from connectors.document_admission import DOCUMENT_WORK_SLOT

_MAX_ATTACHMENT_BYTES = 20_000_000


# Slack 첨부는 files.slack.com 에서만 내려받는다. Slack API가 준 URL 이라 지금은 안전하지만,
# 응답이 조작되거나 앞으로 다른 경로로 URL 을 받게 되면 서버가 임의 주소로 요청을 보내는
# SSRF 통로가 된다 — 그래서 호스트를 고정한다.
_SLACK_FILE_HOSTS = {"files.slack.com"}
_MAX_REDIRECTS = 3


def _check_slack_file_url(url: str) -> None:
    try:
        if (not isinstance(url,str) or not 1<=len(url)<=8192 or '\\' in url
                or any(ord(c)<=32 or ord(c)==127 for c in url)):
            raise ValueError
        parsed=urlparse(url)
        if (parsed.scheme!='https' or parsed.hostname not in _SLACK_FILE_HOSTS
                or parsed.port not in (None,443) or parsed.username is not None
                or parsed.password is not None or parsed.fragment):
            raise ValueError
    except (ValueError,TypeError):
        raise ValueError('Slack attachment URL rejected') from None


def _slack_file_body_allowed(response) -> bool:
    if response.status_code!=200 or response.headers.get('Content-Encoding','').strip().lower() not in ('','identity'):
        return False
    length=response.headers.get('Content-Length')
    return length is None or bool(re.fullmatch(r'[0-9]{1,20}',length) and int(length)<=_MAX_ATTACHMENT_BYTES)


def _close_unsafe_slack_file_body(response,*_args,**_kwargs):
    # requests may consume a redirect body while preparing Response.next even
    # with allow_redirects=False. Close at header arrival, before that happens.
    if not _slack_file_body_allowed(response):response.close()
    return response


def _download_slack_file(url: str, headers: dict) -> bytes:
    """호스트를 검증하며 최대 20MB 까지만 스트리밍으로 내려받는다.

    Slack 의 url_private_download 는 files.slack.com 의 서명 URL 로 리다이렉트되므로
    리다이렉트는 따라가되, 매 이동지의 호스트를 다시 검사한다.
    """
    current = url
    for _ in range(_MAX_REDIRECTS + 1):
        _check_slack_file_url(current)
        resp = requests.get(
            current, headers={**headers,'Accept-Encoding':'identity'}, timeout=30,
            stream=True, allow_redirects=False,hooks={'response':_close_unsafe_slack_file_body}
        )
        if resp.is_redirect:
            location = resp.headers.get("Location", "")
            resp.close()
            if (not isinstance(location,str) or not 1<=len(location)<=8192 or '\\' in location
                    or any(ord(c)<=32 or ord(c)==127 for c in location)):
                raise ValueError("첨부파일 리다이렉트 대상이 없습니다")
            current = requests.compat.urljoin(current, location)
            continue
        with resp:
            if not _slack_file_body_allowed(resp):raise ValueError('Slack attachment response rejected')
            return read_bounded_response(resp,max_bytes=_MAX_ATTACHMENT_BYTES).getvalue()
    raise ValueError("첨부파일 리다이렉트가 너무 많습니다")


DOWNLOAD_WALL_SECONDS=60
WORKER=Path(__file__).with_name('slack_download_worker.py')
_SLOT=DOCUMENT_WORK_SLOT


class SlackDownloadError(ValueError):
    pass


def download_slack_file(url,headers):
    """One budget covers startup, all redirects, streamed body and result read."""
    deadline=time.monotonic()+DOWNLOAD_WALL_SECONDS
    _check_slack_file_url(url)
    try:raw=json.dumps({'url':url,'headers':headers,'parent_pid':os.getpid()}).encode('utf-8')
    except (TypeError,ValueError,UnicodeError):raise SlackDownloadError('Slack attachment input rejected') from None
    if len(raw)>32768:raise SlackDownloadError('Slack attachment input rejected')
    if not _SLOT.acquire(blocking=False):raise SlackDownloadError('Slack attachment download is busy')
    process=None;tree=None
    try:
        allowed=('SYSTEMROOT','WINDIR','PATH','TEMP','TMP','LANG','LC_ALL',
                 'HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY','http_proxy','https_proxy','all_proxy','no_proxy',
                 'REQUESTS_CA_BUNDLE','CURL_CA_BUNDLE','SSL_CERT_FILE','SSL_CERT_DIR')
        environment={key:os.environ[key] for key in allowed if key in os.environ}
        with tempfile.TemporaryFile() as output:
            try:
                if time.monotonic()>=deadline:raise SlackDownloadError('Slack attachment time budget exceeded')
                process=subprocess.Popen([sys.executable,'-E','-B',str(WORKER)],stdin=subprocess.PIPE,
                    stdout=output,stderr=subprocess.DEVNULL,env=environment,close_fds=True,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                if os.name=='nt':
                    from process_tree import ProcessTree
                    tree=ProcessTree();tree.attach(process)
                remaining=deadline-time.monotonic()
                if remaining<=0:raise SlackDownloadError('Slack attachment time budget exceeded')
                try:process.communicate(raw,timeout=remaining)
                except subprocess.TimeoutExpired:raise SlackDownloadError('Slack attachment time budget exceeded') from None
                if time.monotonic()>=deadline:raise SlackDownloadError('Slack attachment time budget exceeded')
                if process.returncode or os.fstat(output.fileno()).st_size>_MAX_ATTACHMENT_BYTES:
                    raise SlackDownloadError('Slack attachment download failed')
                output.seek(0);data=output.read(_MAX_ATTACHMENT_BYTES+1)
                if len(data)>_MAX_ATTACHMENT_BYTES:raise SlackDownloadError('Slack attachment download failed')
                if time.monotonic()>=deadline:raise SlackDownloadError('Slack attachment time budget exceeded')
                return data
            finally:
                try:
                    if tree is not None and tree.job:
                        api,job=tree.job;api.CloseHandle(job);tree.job=None
                finally:
                    if process is not None:
                        try:
                            if process.poll() is None:process.kill()
                            process.wait(timeout=2)
                        finally:
                            if process.stdin is not None:process.stdin.close()
    except SlackDownloadError:raise
    except Exception:raise SlackDownloadError('Slack attachment download failed') from None
    finally:_SLOT.release()


