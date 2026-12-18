"""Measures the page's external scripts: each <script src> is fetched (through
the same SSRF guard as the page) and its size recorded. Never raises: a script
that could not be loaded in time is a recorded fact (ok False, bytes None).

Sizes are what a browser has to parse: the decoded body, read up to
MAX_SCRIPT_BYTES. Content-Length, when the server sends it, is kept as the
transfer size (often gzip or brotli compressed)."""
import asyncio
import re
import time
from typing import Optional

import httpx
from bs4 import BeautifulSoup

from app.engine.fetcher import ScanFetcher
from app.engine.types import ScriptProbe
from app.engine.url_validation import ResolveIps, default_resolver, validate_scan_url
from app.engine.urls import parse_url

MAX_SCRIPTS = 40
MAX_SCRIPT_BYTES = 1024 * 1024
SCRIPT_PROBE_TIMEOUT_S = 5.0
CONCURRENCY = 8
MAX_REDIRECTS = 3

# <script type> values that are data or templates, not code a browser runs.
_NOT_JS = re.compile(r"json|importmap|speculationrules|template|text/html|text/x-|handlebars|mustache", re.I)


def is_js_script(tag) -> bool:
    return not _NOT_JS.search((tag.get("type") or "").strip())


def external_script_urls(soup: BeautifulSoup, base: httpx.URL) -> list[str]:
    """Absolute http(s) URLs of the page's executable external scripts, in page order, deduplicated."""
    out: list[str] = []
    for tag in soup.select("script[src]"):
        if not is_js_script(tag):
            continue
        try:
            url = parse_url((tag.get("src") or "").strip(), base)
        except ValueError:
            continue
        if url.scheme in ("http", "https") and str(url) not in out:
            out.append(str(url))
    return out


async def _probe_one(url: str, fetcher: ScanFetcher, resolve_ips: ResolveIps, deadline: float) -> ScriptProbe:
    def result(ok=False, status=None, size=None, transfer=None, truncated=False) -> ScriptProbe:
        return {"url": url, "ok": ok, "status": status, "bytes": size, "transferBytes": transfer, "truncated": truncated}

    def remaining() -> float:
        return max(deadline - time.monotonic(), 0.001)

    try:
        current = await asyncio.wait_for(validate_scan_url(url, resolve_ips), remaining())
        hops = 0
        while True:
            if deadline - time.monotonic() <= 0:
                return result()
            res = await fetcher.get_prefix(str(current), timeout_s=remaining(), max_bytes=MAX_SCRIPT_BYTES)
            location = res.headers.get("location")
            if 300 <= res.status < 400 and location:
                if hops >= MAX_REDIRECTS:
                    return result(status=res.status)
                hops += 1
                nxt = parse_url(location, current)
                if nxt.scheme not in ("http", "https"):
                    return result(status=res.status)
                current = await asyncio.wait_for(validate_scan_url(str(nxt), resolve_ips), remaining())
                continue
            break
    except Exception:  # noqa: BLE001 — timeout, DNS, TLS, blocked host: all "could not load"
        return result()
    if not 200 <= res.status < 300:
        return result(status=res.status)
    try:
        transfer = int(res.headers.get("content-length", "")) or None
    except ValueError:
        transfer = None
    size = len(res.body)
    return result(ok=True, status=res.status, size=size, transfer=transfer, truncated=size >= MAX_SCRIPT_BYTES)


async def probe_scripts(urls: list[str], fetcher: ScanFetcher, *, resolve_ips: ResolveIps = default_resolver,
                        timeout_s: float = SCRIPT_PROBE_TIMEOUT_S, limit: int = MAX_SCRIPTS) -> list[ScriptProbe]:
    """Probes the first `limit` URLs, CONCURRENCY at a time, all within timeout_s.
    URLs past the limit are returned unmeasured so the check can still count them."""
    deadline = time.monotonic() + timeout_s
    sem = asyncio.Semaphore(CONCURRENCY)

    async def guarded(url: str) -> ScriptProbe:
        async with sem:
            return await _probe_one(url, fetcher, resolve_ips, deadline)

    measured = urls[:limit]
    tasks = [asyncio.create_task(guarded(u)) for u in measured]
    if tasks:
        await asyncio.wait(tasks, timeout=timeout_s + 0.5)
    out: list[ScriptProbe] = []
    for url, task in zip(measured, tasks):
        if task.done() and not task.cancelled() and task.exception() is None:
            out.append(task.result())
        else:
            task.cancel()
            out.append({"url": url, "ok": False, "status": None, "bytes": None, "transferBytes": None, "truncated": False})
    out += [{"url": u, "ok": False, "status": None, "bytes": None, "transferBytes": None, "truncated": False} for u in urls[limit:]]
    return out
