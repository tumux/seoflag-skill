"""SEOFlagBot: how the hosted scanner fetches pages.

Owner decision 2026-12-14, for Cloudflare's verified-bot programme (it replaces
the Chrome impersonation of 2026-10-03 on the hosted service): every request
says who it is (the SEOFlagBot user agent), is signed with Web Bot Auth (HTTP
Message Signatures against the key directory at
https://seoflag.com/.well-known/http-message-signatures-directory), and obeys
robots.txt for the SEOFlagBot group, falling back to `*`.

Two layers, so the robots.txt rules can be tested with any ScanFetcher:
SignedFetcher does the identified, signed HTTP; RobotsGate refuses a URL its
site's robots.txt disallows. `bot_fetcher` puts them together.

robots.txt handling follows RFC 9309 where it matters for one-off scans:
2xx is parsed; 3xx (not followed: redirects pass the SSRF guard in the caller)
and 4xx mean no rules; 5xx means the whole site is off limits. A robots.txt
that cannot be reached at all is treated as no rules, so the page request
itself reports why the site is unreachable.

The free local skill (`.claude/skills/seoflag/`) runs on the user's own machine
and keeps using ScraplingFetcher.
"""
import asyncio
from dataclasses import dataclass
from typing import Optional

from curl_cffi.curl import CurlError
from curl_cffi.requests import AsyncSession
from curl_cffi.requests.exceptions import ConnectTimeout, Timeout

from app.engine.bot_signature import BotSigner, sign_request
from app.engine.fetcher import (ConnectionGuard, FetchResult, FetchTimeout, RobotsDisallowed, ScanFetcher, TooLarge,
                                _curl_failure, _headers, stream_prefix)
from app.engine.robots import is_path_disallowed
from app.engine.url_validation import ResolveIps, default_resolver
from app.engine.urls import authority, origin, parse_url, raw_path

BOT_NAME = "SEOFlagBot"
BOT_USER_AGENT = "Mozilla/5.0 (compatible; SEOFlagBot/1.0; +https://seoflag.com/bot)"
ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
ROBOTS_TIMEOUT_S = 3.0
MAX_ROBOTS_BYTES = 512 * 1024


@dataclass(frozen=True)
class BotIdentity:
    signer: BotSigner
    signature_agent: str  # the site's origin; the key directory lives under it


def bot_headers(identity: BotIdentity, url: str) -> dict:
    """User agent, Accept and the Web Bot Auth headers for one request to url."""
    headers = {"User-Agent": BOT_USER_AGENT, "Accept": ACCEPT}
    headers.update(sign_request(identity.signer, authority(parse_url(url)), identity.signature_agent))
    return headers


class SignedFetcher:
    """Identified, signed HTTP over curl_cffi with no browser impersonation.
    Redirects are never followed and there are no retries, as in ScraplingFetcher;
    the same ConnectionGuard pins each host to its checked address and caps downloads."""

    def __init__(self, identity: BotIdentity, *, resolve_ips: ResolveIps = default_resolver,
                 allow_private: bool = False):  # allow_private: tests against a local server only
        self._identity = identity
        self._session: Optional[AsyncSession] = None
        self._guard = ConnectionGuard(resolve_ips=resolve_ips, allow_private=allow_private)

    async def __aenter__(self):
        self._session = AsyncSession(allow_redirects=False, max_redirects=0)
        return self

    async def __aexit__(self, *exc):
        if self._session is not None:
            await self._session.close()
            self._session = None

    def _require_session(self) -> AsyncSession:
        if self._session is None:
            raise RuntimeError("SignedFetcher must be entered with `async with` before use")
        return self._session

    async def get(self, url: str, *, timeout_s: float, max_bytes: int) -> FetchResult:
        session = self._require_session()
        url = await self._guard.prepare(session, url)
        try:
            res = await asyncio.wait_for(
                session.get(url, headers=bot_headers(self._identity, url), allow_redirects=False, timeout=timeout_s),
                timeout_s + 1)
        except (Timeout, ConnectTimeout, asyncio.TimeoutError) as e:
            raise FetchTimeout() from e
        except CurlError as e:
            raise _curl_failure(e) from e
        self._guard.verify(url, res.primary_ip)
        body = res.content or b""
        if len(body) > max_bytes:
            raise TooLarge()
        return FetchResult(status=res.status_code, headers=_headers(res.headers), url=str(res.url), body=body)

    async def get_prefix(self, url: str, *, timeout_s: float, max_bytes: int) -> FetchResult:
        session = self._require_session()
        url = await self._guard.prepare(session, url)
        return await stream_prefix(session, url, timeout_s=timeout_s, max_bytes=max_bytes, guard=self._guard,
                                   headers=bot_headers(self._identity, url))


@dataclass(frozen=True)
class _Robots:
    result: Optional[FetchResult]  # what robots.txt answered; None when it could not be reached
    error: Optional[Exception]


class RobotsGate:
    """Wraps a ScanFetcher: reads each site's robots.txt once and refuses the URLs it
    disallows for `agent`. A request for robots.txt itself is answered from that read."""

    def __init__(self, inner: ScanFetcher, agent: str = BOT_NAME):
        self._inner = inner
        self._agent = agent
        self._robots: dict[str, asyncio.Future] = {}

    async def __aenter__(self):
        if hasattr(self._inner, "__aenter__"):
            await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc):
        if hasattr(self._inner, "__aexit__"):
            await self._inner.__aexit__(*exc)

    async def _load(self, site_origin: str) -> _Robots:
        try:
            res = await self._inner.get(f"{site_origin}/robots.txt", timeout_s=ROBOTS_TIMEOUT_S, max_bytes=MAX_ROBOTS_BYTES)
        except Exception as e:  # noqa: BLE001 — unreachable robots.txt: no rules (see module docstring)
            return _Robots(None, e)
        return _Robots(res, None)

    async def _robots_for(self, site_origin: str) -> _Robots:
        task = self._robots.get(site_origin)
        if task is None:
            task = asyncio.ensure_future(self._load(site_origin))
            self._robots[site_origin] = task
        return await task

    async def _check(self, url: str) -> None:
        parsed = parse_url(url)
        robots = await self._robots_for(origin(parsed))
        res = robots.result
        if res is None:
            return
        if res.status >= 500:
            raise RobotsDisallowed(
                f"robots.txt on {parsed.host} answered HTTP {res.status}, so {BOT_NAME} does not crawl the site for now.")
        if 200 <= res.status < 300:
            text = res.body.decode("utf-8", errors="replace")
            path = raw_path(parsed)
            if is_path_disallowed(text, path, self._agent):
                raise RobotsDisallowed(f"robots.txt on {parsed.host} does not allow {BOT_NAME} to crawl {path}.")

    async def _robots_txt(self, url: str, max_bytes: int) -> Optional[FetchResult]:
        """The cached answer when url is a site's robots.txt, else None."""
        parsed = parse_url(url)
        if parsed.path != "/robots.txt" or parsed.query:
            return None
        robots = await self._robots_for(origin(parsed))
        if robots.error is not None:
            raise robots.error
        res = robots.result
        if len(res.body) > max_bytes:
            raise TooLarge()
        return res

    async def get(self, url: str, *, timeout_s: float, max_bytes: int) -> FetchResult:
        cached = await self._robots_txt(url, max_bytes)
        if cached is not None:
            return cached
        await self._check(url)
        return await self._inner.get(url, timeout_s=timeout_s, max_bytes=max_bytes)

    async def get_prefix(self, url: str, *, timeout_s: float, max_bytes: int) -> FetchResult:
        await self._check(url)
        return await self._inner.get_prefix(url, timeout_s=timeout_s, max_bytes=max_bytes)


def bot_fetcher(identity: BotIdentity, *, resolve_ips: ResolveIps = default_resolver,
                allow_private: bool = False) -> RobotsGate:
    """The hosted scanner's fetcher. Use as `async with bot_fetcher(identity) as f`.
    The hosted service passes only identity; the other arguments are for tests."""
    return RobotsGate(SignedFetcher(identity, resolve_ips=resolve_ips, allow_private=allow_private))
