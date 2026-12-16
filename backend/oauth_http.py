"""Bounded JSON transport for OAuth exchanges and identity verification."""
import json
import time

import requests
import http_deadline

TOKEN_RESPONSE_MAX_BYTES = 32768
IDENTITY_RESPONSE_MAX_BYTES = 131072


class OAuthResponseError(ValueError):
    pass


def _response_hook(response, *_args, **_kwargs):
    encoding = response.headers.get('Content-Encoding', '').strip().lower()
    if response.status_code != 200 or encoding not in ('', 'identity'):
        response.close()
    return response


def request_json(call, url, *, max_bytes=TOKEN_RESPONSE_MAX_BYTES, deadline=None, **kwargs):
    response = None
    def check_deadline():
        if deadline is not None and time.monotonic() >= deadline:
            raise OAuthResponseError('OAuth response verification failed')
    try:
        check_deadline()
        headers = {**kwargs.pop('headers', {}), 'Accept-Encoding': 'identity'}
        headers.setdefault('Accept', 'application/json')
        response = http_deadline.request(call,url, headers=headers, timeout=10, allow_redirects=False,
                        stream=True, hooks={'response': _response_hook}, max_bytes=max_bytes,deadline=deadline,**kwargs)
        if response.status_code != 200 or response.headers.get('Content-Encoding', '').strip().lower() not in ('', 'identity'):
            raise OAuthResponseError('OAuth response verification failed')
        body = bytearray()
        for chunk in response.iter_content(chunk_size=8192):
            check_deadline()
            if len(body) + len(chunk) > max_bytes:
                raise OAuthResponseError('OAuth response verification failed')
            body.extend(chunk)
        value = json.loads(body)
        check_deadline()
        if not isinstance(value, dict) or 'error' in value:
            raise OAuthResponseError('OAuth response verification failed')
        return value
    except (requests.RequestException, ValueError, RecursionError):
        raise OAuthResponseError('OAuth response verification failed') from None
    finally:
        if response is not None:
            response.close()
