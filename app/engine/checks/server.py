"""Security and server checks: what an https page loads over plain http (mixed
content), the response headers that protect and shrink it, whether the site
answers on one address only (http and www twins redirect for good), and whether
a page that does not exist really answers 404.

The address and 404 checks read probes fetch_page makes alongside the page
(PageContext.variants, PageContext.not_found_probe); all four are raw-HTTP facts
with no API cost.
"""
from typing import Optional

import httpx

from app.engine.types import CheckResult, PageContext

PERMANENT = (301, 308)
_COMPRESSION = ("gzip", "br", "zstd", "deflate")
# Below this the HTML is too small for compression to matter.
MIN_COMPRESSIBLE_BYTES = 1400

# Tags that load a resource, the attribute that names it, and whether a browser blocks it
# on an https page when it is http (active content) or only flags it (passive content).
_ACTIVE = [("script", "src"), ("iframe", "src"), ("frame", "src"), ("embed", "src"), ("object", "data"),
           ("form", "action")]
_PASSIVE = [("img", "src"), ("source", "src"), ("video", "src"), ("video", "poster"), ("audio", "src"),
            ("track", "src")]
_SRCSETS = [("img", "srcset"), ("source", "srcset")]


def _is_http(value: Optional[str]) -> bool:
    return bool(value) and value.strip().lower().startswith("http://")


def mixed_content(ctx: PageContext) -> tuple[list[str], list[str]]:
    """(active, passive) http:// URLs the page loads."""
    active: list[str] = []
    passive: list[str] = []
    for tag, attr in _ACTIVE:
        active += [el[attr].strip() for el in ctx.soup.find_all(tag) if _is_http(el.get(attr))]
    for el in ctx.soup.find_all("link"):
        rel = " ".join(el.get("rel") or []).lower()
        if ("stylesheet" in rel or "preload" in rel or "modulepreload" in rel) and _is_http(el.get("href")):
            active.append(el["href"].strip())
    for tag, attr in _PASSIVE:
        passive += [el[attr].strip() for el in ctx.soup.find_all(tag) if _is_http(el.get(attr))]
    for tag, attr in _SRCSETS:
        for el in ctx.soup.find_all(tag):
            for part in (el.get(attr) or "").split(","):
                candidate = part.strip().split(" ")[0]
                if _is_http(candidate):
                    passive.append(candidate)
    return list(dict.fromkeys(active)), list(dict.fromkeys(passive))


def check_mixed_content(ctx: PageContext) -> CheckResult:
    base = {"id": "mixed-content", "name": "Mixed content", "tier": "free", "weight": 2}
    if ctx.final_url.scheme != "https":
        return {**base, "status": "pass", "value": "not applicable (page is not on https)",
                "explanation": "Mixed content only exists on https pages; the HTTPS check covers moving this page to https.",
                "fix": "No change needed here."}
    active, passive = mixed_content(ctx)
    if active:
        shown = ", ".join(active[:3]) + (f" and {len(active) - 3} more" if len(active) > 3 else "")
        return {**base, "status": "fail", "value": f"{len(active)} blocked http:// resources" + (f", {len(passive)} insecure images or media" if passive else ""),
                "explanation": f"This https page loads scripts, styles, frames or a form over plain http ({shown}). Browsers block them, "
                               "so parts of the page break, and the page is not fully secure.",
                "fix": "Change every http:// resource URL to https:// (or a relative URL). If a host does not serve https, host the file yourself."}
    if passive:
        shown = ", ".join(passive[:3]) + (f" and {len(passive) - 3} more" if len(passive) > 3 else "")
        return {**base, "status": "warn", "value": f"{len(passive)} images or media over http://",
                "explanation": f"Images or media load over plain http ({shown}). Browsers upgrade or block them and show the page as not fully secure.",
                "fix": "Change these image and media URLs to https:// (often a search-and-replace of http://your-domain in the CMS database)."}
    return {**base, "status": "pass", "value": "none",
            "explanation": "Everything the page loads comes over https.", "fix": "No change needed."}


def check_server_headers(ctx: PageContext) -> CheckResult:
    base = {"id": "server-headers", "name": "Security headers and compression", "tier": "free", "weight": 1}
    headers = {k.lower(): str(v) for k, v in ctx.headers.items()}
    problems: list[str] = []
    fixes: list[str] = []
    notes: list[str] = []
    if ctx.final_url.scheme == "https" and "strict-transport-security" not in headers:
        problems.append("no HSTS")
        fixes.append("send Strict-Transport-Security: max-age=31536000; includeSubDomains, so browsers never try http again")
    encoding = headers.get("content-encoding", "").lower()
    if not any(c in encoding for c in _COMPRESSION) and len(ctx.html.encode("utf-8", errors="ignore")) >= MIN_COMPRESSIBLE_BYTES:
        problems.append("HTML not compressed")
        fixes.append("turn on Brotli or gzip compression for HTML, CSS and JavaScript in the server or CDN (it usually shrinks HTML by 70-80%)")
    if headers.get("x-content-type-options", "").lower() != "nosniff":
        notes.append("no X-Content-Type-Options: nosniff")
    value_parts = []
    if "strict-transport-security" in headers:
        value_parts.append("HSTS")
    if encoding:
        value_parts.append(encoding)
    if problems:
        extra = f" Also missing: {', '.join(notes)}." if notes else ""
        return {**base, "status": "warn", "value": "; ".join(problems),
                "explanation": "The response is missing headers that make the page faster and safer: "
                               + ", ".join(problems) + ". Uncompressed HTML loads slower on mobile; without HSTS "
                               "the first visit can be downgraded to http." + extra,
                "fix": "In the server or CDN settings: " + "; ".join(fixes) + ("; also add X-Content-Type-Options: nosniff" if notes else "") + "."}
    return {**base, "status": "pass", "value": ", ".join(value_parts) or "OK",
            "explanation": "The page is compressed and served with HSTS." + (f" Optional: {notes[0]}." if notes else ""),
            "fix": "No change needed." if not notes else "Optionally add X-Content-Type-Options: nosniff."}


def _describe(probe: dict, final_url: httpx.URL, label: str) -> tuple[str, Optional[str]]:
    """(status, finding) for one variant: status pass / warn / fail."""
    status = probe.get("status")
    if probe.get("error") or status is None:
        return "pass", None  # not served at all: nothing to duplicate
    if 300 <= status < 400:
        if status in PERMANENT:
            return "pass", None
        return "warn", f"{label} uses a temporary {status} redirect"
    if 200 <= status < 300:
        return "fail", f"{label} ({probe['url']}) shows the page without redirecting"
    return "pass", None


def check_url_variants(ctx: PageContext) -> CheckResult:
    base = {"id": "url-variants", "name": "One address per site", "tier": "free", "weight": 2}
    variants = ctx.variants or {}
    labels = {"http": "The http:// address", "host": "The " + ("non-www" if ctx.final_url.host.startswith("www.") else "www") + " address"}
    results = [(_describe(probe, ctx.final_url, labels[key]), key) for key, probe in variants.items()]
    findings = [f for (_, f), _ in results if f]
    worst = "fail" if any(s == "fail" for (s, _), _ in results) else "warn" if any(s == "warn" for (s, _), _ in results) else "pass"
    if not variants:
        return {**base, "status": "pass", "value": "not tested",
                "explanation": "This page has no http or www twin to test.", "fix": "No change needed."}
    if worst == "fail":
        return {**base, "status": "fail", "value": "; ".join(findings),
                "explanation": "The same site answers on more than one address. Search engines see two copies of every page, "
                               "split links and rankings between them, and may show the wrong one.",
                "fix": f"Add a permanent 301 redirect from every other address to {ctx.final_url.scheme}://{ctx.final_url.host}/ "
                       "(same path), in the server, CDN or hosting panel. Keep canonical tags on the preferred address."}
    if worst == "warn":
        return {**base, "status": "warn", "value": "; ".join(findings),
                "explanation": "Another address of the site redirects here, but with a temporary redirect, which tells search "
                               "engines the old address may come back, so they may keep it in results.",
                "fix": "Change these redirects to permanent 301 (or 308) redirects."}
    tested = [labels[k].replace("The ", "") for k in variants]
    return {**base, "status": "pass", "value": f"{', '.join(tested)}: redirect or not served",
            "explanation": "Other addresses of the site redirect permanently to this one (or are not served), so every page has one address.",
            "fix": "No change needed."}


def check_soft_404(ctx: PageContext) -> CheckResult:
    base = {"id": "soft-404", "name": "Missing pages answer 404", "tier": "free", "weight": 1}
    probe = ctx.not_found_probe
    if not probe or probe.get("error") or probe.get("status") is None:
        return {**base, "status": "pass", "value": "not tested",
                "explanation": "A made-up URL on this site could not be requested, so this was not tested.",
                "fix": "No change needed."}
    status, location = probe["status"], probe.get("location")
    if status in (404, 410):
        return {**base, "status": "pass", "value": f"HTTP {status}",
                "explanation": "A page that does not exist answers with a real 404, so search engines drop dead URLs cleanly.",
                "fix": "No change needed."}
    if 200 <= status < 300:
        return {**base, "status": "warn", "value": f"made-up URL answers HTTP {status}",
                "explanation": f"A URL that does not exist ({probe['url']}) answers 200 OK. Search engines call this a soft 404: "
                               "they waste crawl time on endless fake pages and may index error pages as content.",
                "fix": "Make the server or CMS answer HTTP 404 (with a helpful page) for URLs that do not exist, instead of 200 or the home page."}
    if 300 <= status < 400:
        where = f" to {location}" if location else ""
        return {**base, "status": "warn", "value": f"made-up URL redirects ({status}){where}",
                "explanation": "URLs that do not exist redirect instead of answering 404. Google treats mass redirects to the home page as "
                               "soft 404s, and visitors land somewhere they did not ask for.",
                "fix": "Answer HTTP 404 for URLs that do not exist; keep redirects for pages that really moved."}
    return {**base, "status": "pass", "value": f"HTTP {status}",
            "explanation": "A page that does not exist answers with an error status, not 200.", "fix": "No change needed."}
