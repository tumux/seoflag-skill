"""The HTTP client a scan uses.

Requests look like a current Chrome visit: Scrapling's FetcherSession rides on
curl_cffi, which impersonates Chrome's TLS and HTTP/2 fingerprint and sends the
headers Chrome would. This is a product decision (2026-10-03): the identified
SEOFlagBot was refused by about a fifth of sites, and Cloudflare's verified-bot
programme is out of reach for a new scanner.

Redirects are never followed here: every hop goes back through the SSRF guard
in the caller. There are no retries. A body larger than max_bytes is rejected.
"""
import asyncio
from dataclasses import dataclass
from typing import Optional, Protocol

from curl_cffi.curl import CurlError
from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import ConnectTimeout, Timeout
from scrapling.fetchers import FetcherSession

IMPERSONATE = "chrome"


class FetchTimeout(Exception):
    pass


class TooLarge(Exception):
    pass


class FetchFailed(Exception):
    """DNS, connection or TLS failure: the page could not be reached."""


@dataclass
class FetchResult:
    status: int
    headers: dict  # lower-case keys, Set-Cookie dropped
    url: str
    body: bytes


class ScanFetcher(Protocol):
    async def get(self, url: str, *, timeout_s: float, max_bytes: int) -> FetchResult: ...

    async def get_prefix(self, url: str, *, timeout_s: float, max_bytes: int) -> FetchResult: ...


def _headers(raw) -> dict:
    out = {}
    for k, v in raw.items():
        key = k.lower()
        if key != "set-cookie":
            out[key] = v
    return out


class ScraplingFetcher:
    """One scan's client. Use as `async with ScraplingFetcher() as f`."""

    def __init__(self):
        self._session = FetcherSession(impersonate=IMPERSONATE, stealthy_headers=True, retries=0,
                                       follow_redirects=False, max_redirects=0, timeout=30)
        self._client = None  # the configured client FetcherSession hands out on enter
        self._stream: Optional[AsyncSession] = None

    async def __aenter__(self):
        self._client = await self._session.__aenter__()
        return self

    async def __aexit__(self, *exc):
        await self._session.__aexit__(*exc)
        self._client = None
        if self._stream is not None:
            await self._stream.close()
            self._stream = None

    async def get(self, url: str, *, timeout_s: float, max_bytes: int) -> FetchResult:
        """The whole response. curl's timeout bounds the download; the size is checked after."""
        if self._client is None:
            raise RuntimeError("ScraplingFetcher must be entered with `async with` before use")
        try:
            res = await asyncio.wait_for(self._client.get(url, timeout=timeout_s), timeout_s + 1)
        except (Timeout, ConnectTimeout, asyncio.TimeoutError) as e:
            raise FetchTimeout() from e
        except CurlError as e:
            raise FetchFailed(str(e)) from e
        body = res.body or b""
        if len(body) > max_bytes:
            raise TooLarge()
        return FetchResult(status=res.status, headers=_headers(res.headers), url=str(res.url), body=body)

    async def get_prefix(self, url: str, *, timeout_s: float, max_bytes: int) -> FetchResult:
        """At most max_bytes of the body, streamed and then closed: for probes that only
        need the status or an image's first bytes. Same Chrome impersonation."""
        if self._stream is None:
            self._stream = AsyncSession(impersonate=IMPERSONATE)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        try:
            resp = await asyncio.wait_for(
                self._stream.get(url, stream=True, allow_redirects=False, timeout=timeout_s), timeout_s + 1)
        except (Timeout, ConnectTimeout, asyncio.TimeoutError) as e:
            raise FetchTimeout() from e
        except CurlError as e:
            raise FetchFailed(str(e)) from e
        chunks: list[bytes] = []
        received = 0
        try:
            it = resp.aiter_content().__aiter__()
            while received < max_bytes:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise FetchTimeout()
                try:
                    chunk = await asyncio.wait_for(it.__anext__(), remaining)
                except StopAsyncIteration:
                    break
                except asyncio.TimeoutError as e:
                    raise FetchTimeout() from e
                chunks.append(chunk)
                received += len(chunk)
        finally:
            await resp.aclose()
        return FetchResult(status=resp.status_code, headers=_headers(resp.headers), url=url, body=b"".join(chunks)[:max_bytes])
