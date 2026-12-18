"""The page's address: is the URL readable, and how did the scan get there.

Readable URLs (`/guides/website-searchability`, not `/p?id=4829`) tell searchers
and AI assistants what a page is about before they open it. `url_problems` is
shared with the site crawl, which flags the same problems across pages."""
import re
from urllib.parse import parse_qsl, unquote

import httpx

from app.engine.types import CheckResult, PageContext

# Query parameters that carry a page's identity instead of its path.
ID_PARAMS = {"id", "p", "page_id", "pageid", "pid", "post", "post_id", "cat", "catid", "cat_id", "itemid",
             "item", "product_id", "productid", "article", "articleid", "option", "view", "task", "node",
             "nid", "sid", "action", "page", "content", "doc", "docid"}
# Tracking parameters say nothing about the page; people paste URLs with them.
TRACKING = re.compile(r"^(utm_\w+|gclid|fbclid|msclkid|gbraid|wbraid|mc_cid|mc_eid|_ga|ref|srsltid)$", re.I)
MAX_PATH_CHARS = 100
MAX_DEPTH = 4
TEMPORARY = {302, 303, 307}


def _opaque(segment: str) -> bool:
    """A segment that is an id, not words: 48291, 5f3a9c0e7b21d4aa, a8Kd93LxQ0pZ7tYw."""
    stem = segment.rsplit(".", 1)[0]
    if re.fullmatch(r"\d{5,}", stem):
        return True
    if re.fullmatch(r"[0-9a-f]{12,}", stem, re.I) and re.search(r"\d", stem):
        return True
    return bool(re.fullmatch(r"[A-Za-z0-9]{16,}", stem) and re.search(r"\d", stem) and re.search(r"[A-Za-z]", stem))


def url_problems(url: httpx.URL) -> list[str]:
    """Short descriptions of what makes this URL hard to read; empty when it is fine."""
    problems: list[str] = []
    raw_path = url.raw_path.decode("ascii", "replace").split("?", 1)[0]
    path = unquote(raw_path)
    params = [(k, v) for k, v in parse_qsl(url.query.decode("ascii", "replace"), keep_blank_values=True)
              if not TRACKING.match(k)]
    id_params = [f"{k}={v}" for k, v in params if k.lower() in ID_PARAMS or re.fullmatch(r"\d+", v or "")]
    if id_params:
        problems.append(f"the page is identified by a query parameter (?{id_params[0]}) instead of a readable path")
    segments = [s for s in path.split("/") if s]
    opaque = [s for s in segments if _opaque(s)]
    if opaque:
        problems.append(f"the path contains an id instead of words ({opaque[0]})")
    if len(raw_path) > MAX_PATH_CHARS:
        problems.append(f"the path is {len(raw_path)} characters long (keep it under {MAX_PATH_CHARS})")
    if len(segments) > MAX_DEPTH:
        problems.append(f"the page is {len(segments)} folders deep (keep it at {MAX_DEPTH} or fewer)")
    if re.search(r"[A-Z]", path):
        problems.append("the path has capital letters (URLs are case-sensitive, so variants become duplicates)")
    if "_" in path:
        problems.append("the path uses underscores (search engines read hyphens as word breaks, not underscores)")
    if " " in path or "+" in raw_path:
        problems.append("the path contains spaces")
    return problems


def check_url_readability(ctx: PageContext) -> CheckResult:
    base = {"id": "url-readability", "name": "Readable URL", "tier": "paid", "weight": 1}
    url = ctx.final_url
    problems = url_problems(url)
    shown = str(url)
    if not problems:
        return {**base, "status": "pass", "value": shown,
                "explanation": "The URL is short, lowercase and made of words, so people and AI assistants can tell what the page is about from the address alone.",
                "fix": "No change needed."}
    return {**base, "status": "warn", "value": "; ".join(problems),
            "explanation": "A readable URL like /guides/website-searchability tells searchers and AI assistants what the page covers before they open it, and gets more clicks than /p?id=4829. This URL is harder to read: "
            + "; ".join(problems) + ".",
            "fix": "Serve the page at a short, lowercase, hyphenated path that names its topic, grouped under a folder for its category (e.g. /services/roof-repair). "
            "301-redirect the old URL to the new one, point the canonical tag and internal links at the new URL, and update the sitemap."}


def check_redirects(ctx: PageContext) -> CheckResult:
    base = {"id": "redirects", "name": "Redirects", "tier": "paid", "weight": 1}
    chain = list(ctx.redirect_chain)
    statuses = list(ctx.redirect_statuses)
    if not chain:
        return {**base, "status": "pass", "value": "none",
                "explanation": "The page answered directly, without redirects.", "fix": "No change needed."}
    hops = " → ".join([str(ctx.url)] + [f"{u} ({s})" for u, s in zip(chain, statuses)])
    temporary = [s for s in statuses if s in TEMPORARY]
    if temporary:
        return {**base, "status": "warn", "value": hops,
                "explanation": f"The address you scanned reaches the page through a temporary redirect (HTTP {temporary[0]}). "
                "Search engines may keep the old URL in results and do not fully pass its links and ranking to the new one.",
                "fix": "If the move is permanent, change the redirect to a 301 (or 308) in the server, CDN or CMS redirect settings, "
                "and link to the final URL directly."}
    if len(chain) >= 2:
        return {**base, "status": "warn", "value": hops,
                "explanation": f"The page is reached through {len(chain)} redirects in a row. Every hop slows the visit, and crawlers may stop following long chains.",
                "fix": "Redirect the first URL straight to the final one in a single 301, and update links to point at the final URL."}
    return {**base, "status": "pass", "value": hops,
            "explanation": "The address redirects once, permanently, to the page. That is fine; link to the final URL where you can.",
            "fix": "No change needed."}
