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


def check_meta_robots(ctx: PageContext) -> CheckResult:
    el = ctx.soup.select_one('head meta[name="robots"]')
    content = ((el.get("content") if el else None) or "").lower()
    noindex = "noindex" in content
    return {"id": "meta-robots", "name": "Meta robots", "tier": "paid", "weight": 3,
            "status": "fail" if noindex else "pass",
            "value": content or "not set (defaults to index, follow)",
            "explanation": "The page carries a noindex directive — search engines are told NOT to index it at all." if noindex
            else "The page is indexable (no noindex directive).",
            "fix": "Remove noindex from the meta robots tag (or the X-Robots-Tag header) if this page should rank." if noindex
            else "No change needed."}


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
