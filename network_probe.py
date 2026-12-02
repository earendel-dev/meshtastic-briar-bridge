"""Bounded HTTPS operations with an explicit direct or SOCKS-only route.

HTTPX/httpcore own TLS, HTTP framing and cancellation. SOCKS5h keeps destination
DNS at the proxy. Failed Tor requests never retry directly, and environment
proxy or TLS-keylog settings cannot silently change the selected route.
"""
import asyncio
from dataclasses import dataclass
from functools import lru_cache
import ssl
import time
from urllib.parse import urlsplit

import httpx
from proxy_policy import parse_proxy


@dataclass(frozen=True)
class HTTPSResult:
    """A validated HTTP response and its complete connection/request latency."""
    status: int
    headers: dict
    body: bytes
    milliseconds: float


@lru_cache(maxsize=1)
def _tls_context():
    """Load system trust without inheriting SSLKEYLOGFILE side effects."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    context.set_alpn_protocols(['http/1.1'])
    return context


async def request(url, *, proxy=None, method='GET', limit=2 * 1024 * 1024, timeout=30, progress=None):
    """Stream one HTTPS resource with explicit routing and a strict size bound."""
    if method not in ('GET', 'HEAD') or any(ord(char) < 32 for char in url):
        raise ValueError('Invalid HTTPS request')
    parts = urlsplit(url)
    if parts.scheme != 'https' or not parts.hostname or parts.username or parts.password or parts.fragment:
        raise ValueError('Only HTTPS resource URLs are accepted')
    endpoint = 'socks5h://' + parse_proxy(proxy) if proxy is not None else None
    context = await asyncio.to_thread(_tls_context)
    started = time.monotonic()
    try:
        async with asyncio.timeout(timeout):
            async with httpx.AsyncClient(proxy=endpoint, verify=context, trust_env=False, follow_redirects=False,
                                         timeout=httpx.Timeout(timeout, connect=min(timeout, 25)),
                                         limits=httpx.Limits(max_connections=1, max_keepalive_connections=0),
                                         headers={'Accept-Encoding': 'identity', 'User-Agent': 'MeshBridge/preview'}) as client:
                async with client.stream(method, url) as response:
                    if not 100 <= response.status_code <= 599:
                        raise ValueError('Invalid HTTP response status')
                    headers = dict(response.headers)
                    total = int(headers['content-length']) if 'content-length' in headers else None
                    body = bytearray()
                    if method != 'HEAD':
                        if headers.get('content-encoding', 'identity').lower() != 'identity':
                            raise ValueError('Unexpected HTTP content encoding')
                        if total is not None and (total < 0 or total > limit):
                            raise ValueError('HTTP body exceeds its bound')
                        async for chunk in response.aiter_raw(65536):
                            if len(body) + len(chunk) > limit:
                                raise ValueError('HTTP body exceeds its bound')
                            body.extend(chunk)
                            if progress:
                                progress(len(body), total)
                    return HTTPSResult(response.status_code, headers, bytes(body), (time.monotonic() - started) * 1000)
    except httpx.HTTPError as error:
        raise OSError('HTTPS operation failed on the selected route') from error


async def reachability(proxy=None):
    """Check two independent HTTPS endpoints without retaining their bodies."""
    async def check(name, url):
        """Report TLS/HTTP reachability rather than ICMP or relay availability."""
        try:
            result = await request(url, proxy=proxy, method='HEAD', limit=0, timeout=25)
            return name, dict(ok=True, status=result.status, milliseconds=result.milliseconds)
        except (OSError, ValueError, TimeoutError):
            return name, dict(ok=False)
    return dict(await asyncio.gather(
        check('Google', 'https://www.google.com/generate_204'),
        check('Cloudflare', 'https://www.cloudflare.com/cdn-cgi/trace')))
