"""The HTTP client a scan uses.

ScraplingFetcher looks like a current Chrome visit: Scrapling's FetcherSession
rides on curl_cffi, which impersonates Chrome's TLS and HTTP/2 fingerprint and
sends the headers Chrome would. Since 2026-12-14 only the free local skill uses
it; the hosted scanner fetches as the identified, signed SEOFlagBot
(`bot_fetcher.py`).

Redirects are never followed here: every hop goes back through the SSRF guard
in the caller. There are no retries. A body larger than max_bytes is rejected.

ConnectionGuard, used by both fetchers, enforces the SSRF guard at the
connection too. Each host is resolved once per
scan, refused if any address is private, and curl is pinned to the address that
was checked (CURLOPT_RESOLVE), so a DNS answer that changes between the caller's
check and the connection (DNS rebinding) cannot point a request inward. curl also
stops any download past MAX_FETCH_BYTES (decoded, so a gzip bomb stops too); the
exact per-call max_bytes is checked on the result.
"""
import asyncio
import ipaddress
from dataclasses import dataclass
from typing import Optional, Protocol

from curl_cffi import CurlOpt
from curl_cffi.curl import CurlError
from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import ConnectTimeout, Timeout
from scrapling.fetchers import FetcherSession

from app.engine.url_validation import ResolveIps, default_resolver, is_private_ip
from app.engine.urls import parse_url

IMPERSONATE = "chrome"
# The largest body any caller accepts (a sitemap); curl aborts past it.
MAX_FETCH_BYTES = 8 * 1024 * 1024
_CURLE_FILESIZE_EXCEEDED = 63


class FetchTimeout(Exception):
    pass


class TooLarge(Exception):
    pass


class FetchFailed(Exception):
    """DNS, connection or TLS failure, or a host that resolves to a private address:
    the page could not be reached."""


class RobotsDisallowed(FetchFailed):
    """robots.txt does not let SEOFlagBot fetch this URL (bot_fetcher.RobotsGate).
    `message` is shown to the person."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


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


def _curl_failure(e: CurlError) -> Exception:
    if getattr(e, "code", None) == _CURLE_FILESIZE_EXCEEDED:
        return TooLarge()
    return FetchFailed(str(e))


class ConnectionGuard:
    """One scan's DNS pins and download cap, applied to a curl_cffi session before
    each request. allow_private is only for the local Claude Code skill scanning a
    dev server; the hosted service never sets it."""

    def __init__(self, *, resolve_ips: ResolveIps = default_resolver, allow_private: bool = False):
        self._resolve_ips = resolve_ips
        self._allow_private = allow_private
        self._pins: dict[str, str] = {}  # "host:port" as curl sees it -> the checked address
        self._keys: dict[str, str] = {}  # the URL handed to curl -> its pin key

    async def prepare(self, session: AsyncSession, url: str) -> str:
        """Pin url's host (resolving it the first time), hand the session the pins and
        the cap, and return the URL to give curl. Raises FetchFailed for a host that
        is private or unresolvable.

        The pin key is the host exactly as curl will see it: the returned URL is
        rebuilt from the same parse (punycode, trailing dot kept), because curl
        ignores a pin whose name differs in any way and would resolve on its own."""
        u = parse_url(url)
        key = await self._pin(u)
        # Pins are only ever added, so options read by a request still waiting for a
        # pooled connection always include its own pin.
        session.curl_options = {CurlOpt.RESOLVE: [f"{k}:{_bracket(ip)}" for k, ip in self._pins.items()],
                                CurlOpt.MAXFILESIZE_LARGE: MAX_FETCH_BYTES}
        self._keys[str(u)] = key
        return str(u)

    def verify(self, url: str, connected_ip: Optional[str]) -> None:
        """After a response: the connection must have gone to the pinned address.
        Refuses the response if curl connected anywhere else."""
        key = self._keys.get(url)
        expected = self._pins.get(key) if key else None
        if expected is None or not connected_ip or \
                ipaddress.ip_address(connected_ip.split("%", 1)[0]) != ipaddress.ip_address(expected):
            raise FetchFailed(f"connected to {connected_ip or 'an unknown address'}, not the checked address")

    async def _pin(self, u) -> str:
        host = u.raw_host.decode("ascii").lower().strip("[]")
        port = u.port or (443 if u.scheme == "https" else 80)
        key = f"{host}:{port}"
        if key in self._pins:
            return key  # a host keeps its first, checked address for the whole scan
        try:
            ips = [host] if _is_ip(host) else await self._resolve_ips(host)
        except Exception as e:  # noqa: BLE001 — any resolver failure means "cannot be reached"
            raise FetchFailed(f"{host} could not be resolved") from e
        if not ips:
            raise FetchFailed(f"{host} could not be resolved")
        if not self._allow_private and any(is_private_ip(ip) for ip in ips):
            raise FetchFailed(f"{host} resolves to a private address")
        self._pins[key] = ips[0]
        return key


class ScraplingFetcher:
    """One scan's client. Use as `async with ScraplingFetcher() as f`."""

    def __init__(self, *, resolve_ips: ResolveIps = default_resolver, allow_private: bool = False):
        self._session = FetcherSession(impersonate=IMPERSONATE, stealthy_headers=True, retries=0,
                                       follow_redirects=False, max_redirects=0, timeout=30)
        self._client = None  # the configured client FetcherSession hands out on enter
        self._stream: Optional[AsyncSession] = None
        self._guard = ConnectionGuard(resolve_ips=resolve_ips, allow_private=allow_private)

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
        """The whole response. curl's timeout and MAX_FETCH_BYTES bound the download;
        max_bytes is checked after."""
        if self._client is None:
            raise RuntimeError("ScraplingFetcher must be entered with `async with` before use")
        url = await self._guard.prepare(self._client._async_curl_session, url)
        try:
            res = await asyncio.wait_for(self._client.get(url, timeout=timeout_s), timeout_s + 1)
        except (Timeout, ConnectTimeout, asyncio.TimeoutError) as e:
            raise FetchTimeout() from e
        except CurlError as e:
            raise _curl_failure(e) from e
        body = res.body or b""
        if len(body) > max_bytes:
            raise TooLarge()
        return FetchResult(status=res.status, headers=_headers(res.headers), url=str(res.url), body=body)

    async def get_prefix(self, url: str, *, timeout_s: float, max_bytes: int) -> FetchResult:
        """At most max_bytes of the body, streamed and then closed: for probes that only
        need the status or an image's first bytes. Same Chrome impersonation."""
        if self._stream is None:
            self._stream = AsyncSession(impersonate=IMPERSONATE)
        url = await self._guard.prepare(self._stream, url)
        return await stream_prefix(self._stream, url, timeout_s=timeout_s, max_bytes=max_bytes, guard=self._guard)


async def stream_prefix(session: AsyncSession, url: str, *, timeout_s: float, max_bytes: int,
                        guard: ConnectionGuard, headers: Optional[dict] = None) -> FetchResult:
    """GET url on session without following redirects and read at most max_bytes of the body.
    url is what guard.prepare returned; the body is not read unless the connection
    went to the pinned address."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_s
    try:
        resp = await asyncio.wait_for(
            session.get(url, headers=headers, stream=True, allow_redirects=False, timeout=timeout_s), timeout_s + 1)
    except (Timeout, ConnectTimeout, asyncio.TimeoutError) as e:
        raise FetchTimeout() from e
    except CurlError as e:
        raise _curl_failure(e) from e
    chunks: list[bytes] = []
    received = 0
    try:
        guard.verify(url, getattr(resp, "primary_ip", None))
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


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


def _bracket(ip: str) -> str:
    return f"[{ip}]" if ":" in ip else ip
