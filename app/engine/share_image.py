"""Fetches the og:image the way a platform's crawler would and records what it
found. Never raises: every failure is a recorded fact."""
import asyncio
import io
import time
from typing import Optional

import httpx
from PIL import Image

from app.engine.fetcher import ScanFetcher
from app.engine.types import ShareImageProbe
from app.engine.url_validation import ResolveIps, default_resolver, validate_scan_url
from app.engine.urls import parse_url

MAX_SHARE_IMAGE_BYTES_READ = 256 * 1024
SHARE_IMAGE_TIMEOUT_S = 5.0
MAX_REDIRECTS = 5


def image_size(data: bytes) -> Optional[tuple[int, int]]:
    try:
        with Image.open(io.BytesIO(data)) as img:
            w, h = img.size
    except Exception:
        return None
    return (w, h) if w and h else None


async def probe_share_image(raw: str, base: httpx.URL, fetcher: ScanFetcher, *,
                            resolve_ips: ResolveIps = default_resolver,
                            timeout_s: float = SHARE_IMAGE_TIMEOUT_S) -> ShareImageProbe:
    try:
        url = str(parse_url(raw, base))
    except ValueError:
        url = raw

    def failed(reason, **extra) -> ShareImageProbe:
        probe: ShareImageProbe = {"url": url, "ok": False, "status": None, "contentType": None,
                                  "bytes": None, "width": None, "height": None, "reason": reason}
        probe.update(extra)
        return probe

    deadline = time.monotonic() + timeout_s

    async def guard(target: str) -> httpx.URL:
        # Same SSRF guard as the page, inside the probe's time budget.
        return await asyncio.wait_for(validate_scan_url(target, resolve_ips), max(deadline - time.monotonic(), 0.001))

    try:
        current = await guard(url)
    except Exception:
        return failed("unreachable")

    hops = 0
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return failed("unreachable")
        try:
            res = await fetcher.get_prefix(str(current), timeout_s=remaining, max_bytes=MAX_SHARE_IMAGE_BYTES_READ)
        except Exception:  # noqa: BLE001 — timeout, DNS, TLS: all "could not load"
            return failed("unreachable")
        location = res.headers.get("location")
        if 300 <= res.status < 400 and location:
            if hops >= MAX_REDIRECTS:
                return failed("unreachable", status=res.status)
            hops += 1
            try:
                nxt = parse_url(location, current)
                if nxt.scheme not in ("http", "https"):
                    raise ValueError("unfetchable scheme")
                current = await guard(str(nxt))
            except Exception:
                return failed("unreachable", status=res.status)
            continue
        break

    content_type = (res.headers.get("content-type") or "").split(";")[0].strip().lower() or None
    try:
        length = int(res.headers.get("content-length", ""))
    except ValueError:
        length = 0
    seen = {"status": res.status, "contentType": content_type, "bytes": length if length > 0 else None}
    if not 200 <= res.status < 300:
        return failed("unreachable", **seen)
    if not content_type or not content_type.startswith("image/"):
        return failed("not_image", **seen)
    size = image_size(res.body)
    if not size:
        return failed("undecodable", **seen)
    return {"url": url, "ok": True, **seen, "width": size[0], "height": size[1], "reason": None}
