"""Fetches the page the way a current Chrome would, plus robots.txt, the sitemap
probe and the og:image probe. Every redirect hop passes the SSRF guard; the body
is bounded by bytes and by a deadline. robots.txt is read and reported, it does
not stop the scan: the person asked for an analysis of that page."""
import asyncio
import re
import time
from typing import Optional

import httpx
from bs4 import BeautifulSoup

from app.engine.blocked import classify_block, describe_block
from app.engine.fetcher import FetchFailed, FetchTimeout, ScanFetcher, TooLarge
from app.engine.types import PageContext, ScanError, ScanErrorCode
from app.engine.url_validation import ResolveIps, default_resolver, validate_scan_url
from app.engine.urls import origin, parse_url

MAX_HTML_BYTES = 3 * 1024 * 1024
MAX_ROBOTS_BYTES = 512 * 1024
MAX_REDIRECTS = 5
_CHARSET = re.compile(r"charset=\"?([\w.:-]+)", re.I)


def decode_html(body: bytes, content_type: str) -> str:
    """Decodes with the charset the server declares, else UTF-8, never raising."""
    m = _CHARSET.search(content_type or "")
    charset = m.group(1) if m else "utf-8"
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


async def fetch_robots(fetcher: ScanFetcher, site_origin: str, timeout_s: float) -> Optional[str]:
    """robots.txt text, or None when missing/unreachable/oversized (a recorded fact, not an error)."""
    try:
        res = await fetcher.get(f"{site_origin}/robots.txt", timeout_s=timeout_s, max_bytes=MAX_ROBOTS_BYTES)
    except Exception:  # noqa: BLE001 — any failure means "no robots.txt we could read"
        return None
    if not 200 <= res.status < 300:
        return None
    return decode_html(res.body, res.headers.get("content-type", ""))


def _error_code_for_status(status: int) -> ScanErrorCode:
    if status in (401, 403, 429):
        return "blocked"
    if status in (404, 410):
        return "not_found"
    if status >= 500:
        return "server_error"
    return "http_error"


async def build_page_context(url: httpx.URL, fetcher: ScanFetcher, *, resolve_ips: ResolveIps = default_resolver,
                             page_timeout_s: float = 6.0, probe_timeout_s: float = 3.0) -> PageContext:
    from app.engine.share_image import probe_share_image  # module cycle: share_image shares the fetcher types

    timeout_msg = f"The page took longer than {page_timeout_s:g}s to respond."
    robots_txt = await fetch_robots(fetcher, origin(url), probe_timeout_s)
    deadline = time.monotonic() + page_timeout_s

    current = url
    chain: list[str] = []
    hops = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ScanError("fetch_timeout", timeout_msg)
        try:
            res = await fetcher.get(str(current), timeout_s=remaining, max_bytes=MAX_HTML_BYTES)
        except FetchTimeout:
            raise ScanError("fetch_timeout", timeout_msg)
        except TooLarge:
            raise ScanError("too_large", "The page is larger than 3 MB, which is more than we scan.")
        except FetchFailed:
            raise ScanError("dns_failure", "The page could not be reached.")
        location = res.headers.get("location")
        if 300 <= res.status < 400 and location:
            hops += 1
            if hops > MAX_REDIRECTS:
                raise ScanError("http_error", "Too many redirects.")
            try:
                nxt = parse_url(location, current)
            except ValueError:
                raise ScanError("http_error", "The page redirected to an invalid location.")
            if nxt.scheme not in ("http", "https"):
                raise ScanError("http_error", "The page redirected to an unfetchable location.")
            try:
                # Every hop passes the SSRF guard, inside the page's time budget.
                current = await asyncio.wait_for(validate_scan_url(str(nxt), resolve_ips), max(deadline - time.monotonic(), 0.001))
            except asyncio.TimeoutError:
                raise ScanError("fetch_timeout", timeout_msg)
            except ScanError as e:
                if e.code == "invalid_url":
                    raise ScanError("http_error", "The page redirected to an unfetchable location.")
                raise
            chain.append(str(current))
            continue
        break

    # The report judges robots.txt against the origin that finally served the page.
    if origin(current) != origin(url):
        robots_txt = await fetch_robots(fetcher, origin(current), probe_timeout_s)

    content_type = res.headers.get("content-type", "")
    if not 200 <= res.status < 300:
        page = decode_html(res.body, content_type) if res.body else ""
        kind = classify_block(res.status, res.headers, page)
        if kind:
            raise ScanError("blocked_challenge", describe_block(kind, res.status))
        raise ScanError(_error_code_for_status(res.status), f"The page responded with HTTP {res.status}.")
    if "text/html" not in content_type and "application/xhtml" not in content_type:
        raise ScanError("not_html", f"Expected an HTML page but got {content_type or 'an unknown content type'}.")
    html = decode_html(res.body, content_type)
    final_url = current
    site_origin = origin(final_url)
    soup = BeautifulSoup(html, "lxml")

    async def probe_sitemap() -> bool:
        # A missing sitemap is an explicit fact (False), not an error.
        if robots_txt and re.search(r"^\s*sitemap\s*:", robots_txt, re.I | re.M):
            return True
        try:
            r = await fetcher.get_prefix(f"{site_origin}/sitemap.xml", timeout_s=probe_timeout_s, max_bytes=1024)
            return 200 <= r.status < 300
        except Exception:  # noqa: BLE001
            return False

    og = soup.select_one('head meta[property="og:image"]')
    og_image = (og.get("content") or "").strip() if og else ""

    async def no_image():
        return None

    sitemap_found, share_image = await asyncio.gather(
        probe_sitemap(),
        probe_share_image(og_image, final_url, fetcher, resolve_ips=resolve_ips) if og_image else no_image(),
    )
    return PageContext(url=url, final_url=final_url, status=res.status, html=html, soup=soup,
                       robots_txt=robots_txt, sitemap_found=sitemap_found, headers=dict(res.headers),
                       share_image=share_image, redirect_chain=chain)
