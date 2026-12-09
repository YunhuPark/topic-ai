"""Keep connector credentials inside their configured API boundary."""
from urllib.parse import unquote,urljoin,urlsplit

import requests


def _checked_url(url,base):
    try:
        if not isinstance(url,str) or '\\' in url or '#' in url or any(ord(c)<=32 or ord(c)==127 for c in url):
            raise ValueError
        target=urlsplit(url);trusted=urlsplit(base)
        def origin(parts):
            if parts.scheme not in ('http','https') or not parts.hostname or parts.username is not None or parts.password is not None:
                raise ValueError
            return parts.scheme,parts.hostname,parts.port if parts.port is not None else (443 if parts.scheme=='https' else 80)
        prefix=trusted.path.rstrip('/')
        decoded_path=unquote(target.path)
        if '\\' in decoded_path or any(segment in ('.','..') for segment in decoded_path.split('/')):
            raise ValueError
        if origin(target)!=origin(trusted) or prefix and target.path!=prefix and not target.path.startswith(prefix+'/'):
            raise ValueError
    except (ValueError,TypeError):
        raise RuntimeError('Unsafe provider API URL; credential forwarding refused') from None
    return url


def request(method,url,*,trusted_base,headers,timeout=30,**kwargs):
    """Follow at most three same-API GET moves; never replay redirected bodies."""
    current=_checked_url(url,trusted_base)
    kwargs.pop('allow_redirects',None)
    for hop in range(4):
        response=requests.request(method,current,headers=headers,timeout=timeout,allow_redirects=False,**kwargs)
        if response.status_code not in (301,302,303,307,308):
            return response
        location=response.headers.get('Location');response.close()
        if method.upper()!='GET' or hop==3 or not isinstance(location,str) or not location or '\\' in location or any(ord(c)<=32 or ord(c)==127 for c in location):
            raise RuntimeError('Provider redirect refused or redirect limit exceeded')
        current=_checked_url(urljoin(current,location),trusted_base)
        kwargs.pop('params',None)  # Location already specifies the next query.
