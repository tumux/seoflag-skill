import re

from app.engine.robots import is_path_disallowed
from app.engine.types import CheckResult, PageContext
from app.engine.urls import parse_url, raw_path


def check_canonical(ctx: PageContext) -> CheckResult:
    el = ctx.soup.select_one('head link[rel="canonical"]')
    href = (el.get("href") or "").strip() if el else ""
    base = {"id": "canonical", "name": "Canonical URL", "tier": "paid", "weight": 2}
    if not href:
        return {**base, "status": "warn", "value": "missing",
                "explanation": "No canonical link. Without it, URL variants (tracking params, http/https, trailing slash) can split ranking signals across duplicates.",
                "fix": 'Add <link rel="canonical" href="https://your-domain.com/this-page/"> with the absolute preferred URL.'}
    try:
        absolute = parse_url(href).scheme.startswith("http")
    except ValueError:
        absolute = False
    if not absolute:
        try:
            resolved = str(parse_url(href, ctx.final_url))
        except ValueError:
            resolved = href
        return {**base, "status": "fail", "value": href,
                "explanation": "The canonical href is relative. Canonicals should be absolute URLs so crawlers cannot misresolve them.",
                "fix": f'Change the canonical to the absolute form, e.g. href="{resolved}".'}
    return {**base, "status": "pass", "value": href, "explanation": "An absolute canonical URL is declared.", "fix": "No change needed."}


def has_noindex(value: str) -> bool:
    """True when a robots directive list ("noindex, nofollow", "googlebot: noindex",
    "none") tells crawlers not to index the page."""
    return any(t in ("noindex", "none") for t in re.split(r"[\s,:;]+", value.lower()))


def check_meta_robots(ctx: PageContext) -> CheckResult:
    metas = ctx.soup.select('head meta[name="robots" i], head meta[name="googlebot" i]')
    content = " ".join((m.get("content") or "") for m in metas).lower().strip()
    meta_noindex = has_noindex(content)
    header = (ctx.headers.get("x-robots-tag") or "").strip()
    header_noindex = has_noindex(header)
    base = {"id": "meta-robots", "name": "Meta robots", "tier": "paid", "weight": 3}
    if header_noindex:
        return {**base, "status": "fail", "value": f"X-Robots-Tag: {header}",
                "explanation": "The server sends an X-Robots-Tag header with noindex. Search engines will not index this page, even though nothing in the HTML says so.",
                "fix": "Remove noindex from the X-Robots-Tag header in the server, CDN or plugin config (look for it in .htaccess, nginx add_header, Cloudflare rules or an SEO plugin) if this page should rank."}
    if meta_noindex:
        return {**base, "status": "fail", "value": content,
                "explanation": "The page carries a noindex directive — search engines are told NOT to index it at all.",
                "fix": "Remove noindex from the meta robots tag if this page should rank."}
    value = content or "not set (defaults to index, follow)"
    if header:
        value += f"; X-Robots-Tag: {header}"
    return {**base, "status": "pass", "value": value,
            "explanation": "The page is indexable: no noindex in a meta robots tag or the X-Robots-Tag header.",
            "fix": "No change needed."}


def check_robots_txt(ctx: PageContext) -> CheckResult:
    base = {"id": "robots-txt", "name": "robots.txt", "tier": "paid", "weight": 2}
    if ctx.robots_txt is None:
        return {**base, "status": "warn", "value": "not found",
                "explanation": "No robots.txt was found. Crawling still works, but you lose control over what bots crawl and where your sitemap is advertised.",
                "fix": 'Create /robots.txt with at least "User-agent: *" and a "Sitemap:" line pointing at your sitemap.'}
    if is_path_disallowed(ctx.robots_txt, raw_path(ctx.final_url)):
        return {**base, "status": "fail", "value": "page disallowed",
                "explanation": "robots.txt disallows crawling of this page for all user agents — search engines cannot read its content.",
                "fix": "Remove or narrow the Disallow rule covering this path if the page should be crawled and ranked."}
    return {**base, "status": "pass", "value": "present, page allowed",
            "explanation": "robots.txt exists and does not block this page.", "fix": "No change needed."}


def check_sitemap(ctx: PageContext) -> CheckResult:
    found = ctx.sitemap_found
    return {"id": "sitemap", "name": "XML sitemap", "tier": "paid", "weight": 1,
            "status": "pass" if found else "warn", "value": "found" if found else "not found",
            "explanation": "A sitemap is advertised in robots.txt or present at /sitemap.xml." if found
            else "No sitemap found in robots.txt or at /sitemap.xml. Sitemaps help search engines discover and prioritize your pages.",
            "fix": "No change needed." if found
            else 'Generate an XML sitemap and reference it from robots.txt with a "Sitemap: https://…/sitemap.xml" line.'}
