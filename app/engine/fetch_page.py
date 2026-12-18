"""Fetches the page, plus robots.txt, the sitemap probe, the og:image probe and
the external-script size probe. Every redirect hop passes the SSRF guard; the
body is bounded by bytes and by a deadline. Whether robots.txt stops a fetch is
the fetcher's business: the hosted SEOFlagBot (bot_fetcher.RobotsGate) obeys it
and a refusal becomes `robots_disallowed`; the local skill's fetcher only
reports it."""
import asyncio
import re
import secrets
import time
from typing import Optional

import httpx
from bs4 import BeautifulSoup

from app.engine.blocked import classify_block, describe_block
from app.engine.fetcher import FetchFailed, FetchTimeout, RobotsDisallowed, ScanFetcher, TooLarge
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


def alternate_host(host: str) -> Optional[str]:
    """The www / non-www twin of host, or None when there is no obvious one (a subdomain
    such as shop.example.com, or a two-label public suffix we cannot tell apart)."""
    host = host.lower()
    if host.startswith("www."):
        return host[4:]
    if host.count(".") == 1:
        return f"www.{host}"
    return None


async def probe_address(url: str, fetcher: ScanFetcher, resolve_ips: ResolveIps, timeout_s: float) -> dict:
    """Status and Location of one GET to url, without following redirects. error is
    "unreachable" (no DNS, refused, TLS), "timeout", "blocked_host" or "robots" instead."""
    out = {"url": url, "status": None, "location": None, "error": None}
    try:
        checked = await asyncio.wait_for(validate_scan_url(url, resolve_ips), timeout_s)
        res = await fetcher.get_prefix(str(checked), timeout_s=timeout_s, max_bytes=2048)
    except asyncio.TimeoutError:
        out["error"] = "timeout"
        return out
    except ScanError as e:
        out["error"] = "blocked_host" if e.code == "blocked_host" else "unreachable"
        return out
    except RobotsDisallowed:
        out["error"] = "robots"
        return out
    except FetchTimeout:
        out["error"] = "timeout"
        return out
    except Exception:  # noqa: BLE001 — DNS, connection and TLS failures all mean "not served"
        out["error"] = "unreachable"
        return out
    out["status"] = res.status
    location = res.headers.get("location")
    if location:
        try:
            out["location"] = str(parse_url(location, httpx.URL(url)))
        except ValueError:
            out["location"] = location
    return out


async def probe_variants(final_url: httpx.URL, fetcher: ScanFetcher, resolve_ips: ResolveIps, timeout_s: float) -> dict:
    """The http:// form of an https page and the www / non-www twin, as probe_address reports them."""
    jobs = {}
    if final_url.scheme == "https":
        jobs["http"] = str(final_url.copy_with(scheme="http", port=None))
    twin = alternate_host(final_url.host)
    if twin:
        jobs["host"] = str(final_url.copy_with(host=twin))
    results = await asyncio.gather(*(probe_address(u, fetcher, resolve_ips, timeout_s) for u in jobs.values()))
    return dict(zip(jobs, results))


def not_found_url(final_url: httpx.URL) -> str:
    return f"{origin(final_url)}/seoflag-missing-page-{secrets.token_hex(6)}"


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
    from app.engine.script_probe import external_script_urls, probe_scripts

    timeout_msg = f"The page took longer than {page_timeout_s:g}s to respond."
    robots_txt = await fetch_robots(fetcher, origin(url), probe_timeout_s)
    deadline = time.monotonic() + page_timeout_s

    current = url
    chain: list[str] = []
    statuses: list[int] = []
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
        except RobotsDisallowed as e:
            raise ScanError("robots_disallowed", e.message)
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
            statuses.append(res.status)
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

    async def fetch_llms_txt() -> Optional[str]:
        # Missing is a recorded fact. An HTML answer is a soft 404 or a catch-all route, not an llms.txt.
        try:
            r = await fetcher.get(f"{site_origin}/llms.txt", timeout_s=probe_timeout_s, max_bytes=MAX_ROBOTS_BYTES)
        except Exception:  # noqa: BLE001
            return None
        ctype = r.headers.get("content-type", "")
        if not 200 <= r.status < 300 or "html" in ctype:
            return None
        return decode_html(r.body, ctype)

    async def no_image():
        return None

    sitemap_found, llms_txt, share_image, scripts, variants, not_found_probe = await asyncio.gather(
        probe_sitemap(), fetch_llms_txt(),
        probe_share_image(og_image, final_url, fetcher, resolve_ips=resolve_ips) if og_image else no_image(),
        probe_scripts(external_script_urls(soup, final_url), fetcher, resolve_ips=resolve_ips),
        probe_variants(final_url, fetcher, resolve_ips, probe_timeout_s),
        probe_address(not_found_url(final_url), fetcher, resolve_ips, probe_timeout_s),
    )
    return PageContext(url=url, final_url=final_url, status=res.status, html=html, soup=soup,
                       robots_txt=robots_txt, sitemap_found=sitemap_found, headers=dict(res.headers),
                       share_image=share_image, redirect_chain=chain, redirect_statuses=statuses,
                       llms_txt=llms_txt, scripts=scripts, variants=variants, not_found_probe=not_found_probe)
