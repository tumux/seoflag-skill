"""The full-site scan: crawls up to MAX_PAGES pages of one site, found through its
sitemap and its internal links, and reports the problems that repeat across
pages, the ones a single-page check cannot see: duplicate titles and
descriptions, thin pages, broken pages, redirect chains, temporary redirects, hard-to-read
URLs, missing canonicals,
pages no internal link reaches, sitemap entries that should not be there, pages
missing from the sitemap, pages too many clicks from the home page, links crawlers
cannot follow, and language versions (hreflang) that do not link back.

Every fetch passes the SSRF guard, like a single-page scan, and redirects are
followed hop by hop. Unlike a single-page scan, which analyses the page the
person asked for, the crawl obeys robots.txt for the pages it discovers itself:
disallowed URLs are counted, not fetched. The crawl stops at MAX_PAGES pages or
BUDGET_S seconds, whichever comes first, and says which.
"""
import asyncio
import copy
import re
import time
import zlib
from collections import deque
from dataclasses import dataclass, field
from typing import Optional

import httpx
from bs4 import BeautifulSoup

from app.engine.checks.address import TEMPORARY, url_problems
from app.engine.checks.indexing import has_noindex
from app.engine.checks.international import hreflang_links
from app.engine.fetch_page import MAX_HTML_BYTES, decode_html, fetch_robots
from app.engine.bot_fetcher import BOT_NAME
from app.engine.fetcher import FetchFailed, FetchTimeout, RobotsDisallowed, ScanFetcher, TooLarge
from app.engine.robots import is_path_disallowed
from app.engine.types import ScanError
from app.engine.url_validation import ResolveIps, default_resolver, validate_scan_url
from app.engine.urls import origin, parse_url, raw_path

MAX_PAGES = 100
CONCURRENCY = 4
PAGE_TIMEOUT_S = 6.0
PROBE_TIMEOUT_S = 4.0
DNS_TIMEOUT_S = 5.0
# Cloud Run gives a task 300 s; the crawl must finish and save well inside that.
BUDGET_S = 200.0
MAX_REDIRECTS = 5
MAX_SITEMAPS = 6
MAX_SITEMAP_BYTES = 8 * 1024 * 1024
MAX_SITEMAP_URLS = 5000
THIN_WORDS = 200
MAX_EXAMPLES = 10
MAX_GROUP_URLS = 6
MAX_TITLE_CHARS = 160
# Pages more clicks than this from the home page are reported as deep.
MAX_DEPTH = 3
MAX_UNCRAWLABLE_PER_PAGE = 20

# Links to files, not pages: never fetched as pages.
_FILE_EXT = re.compile(
    r"\.(jpe?g|png|gif|webp|avif|svg|ico|bmp|tiff?|pdf|zip|gz|tgz|rar|7z|mp[34]|m4a|mov|avi|webm|wav|ogg|css|js|mjs|json|xml|"
    r"rss|atom|txt|csv|woff2?|ttf|otf|eot|docx?|xlsx?|pptx?|exe|dmg|apk)$", re.I)
_SKIPPED_HREF = re.compile(r"^(#|mailto:|tel:|javascript:|data:|sms:|whatsapp:)", re.I)
_LOC = re.compile(r"<loc>\s*(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?\s*</loc>", re.I | re.S)
_SITEMAP_LINE = re.compile(r"^\s*sitemap\s*:\s*(\S+)", re.I | re.M)


def _site_key(host: str) -> str:
    host = host.lower()
    return host[4:] if host.startswith("www.") else host


def normalize(value: str, base: Optional[httpx.URL] = None) -> Optional[str]:
    """An absolute http(s) URL without its fragment, or None when it is not a fetchable page link."""
    value = value.strip()
    if not value or _SKIPPED_HREF.match(value):
        return None
    try:
        url = parse_url(value, base)
    except ValueError:
        return None
    if url.scheme not in ("http", "https"):
        return None
    text = str(url).split("#", 1)[0]
    if _FILE_EXT.search(urlpath(text)):
        return None
    return text


def urlpath(url: str) -> str:
    try:
        return raw_path(httpx.URL(url))
    except Exception:  # noqa: BLE001
        return "/"


@dataclass
class PageRecord:
    url: str
    final_url: str
    status: Optional[int] = None
    error: Optional[str] = None  # timeout, unreachable, too_large, blocked_host, redirect_loop, robots_disallowed
    redirects: int = 0
    offsite: bool = False  # redirected to another site
    temporary_redirect: bool = False  # a hop answered 302, 303 or 307
    html: bool = False
    title: Optional[str] = None
    description: Optional[str] = None
    canonical: Optional[str] = None
    noindex: bool = False
    h1_count: int = 0
    words: int = 0
    links: list = field(default_factory=list)
    # hreflang code (lower case) -> absolute URL, as the page declares them.
    hreflang: dict = field(default_factory=dict)
    # Link-like elements crawlers cannot follow (no href, javascript:, "#" with onclick).
    uncrawlable: list = field(default_factory=list)
    # Kept only when the crawl runs with keep_text (the Search Console content-gap check).
    h1: list = field(default_factory=list)
    headings: list = field(default_factory=list)
    text: str = ""


def _visible_words(soup: BeautifulSoup) -> int:
    if soup.body is None:
        return 0
    body = copy.copy(soup.body)
    # Navigation and footers repeat on every page; they are not the page's content.
    for el in body.select("script, style, noscript, template, svg, nav, header, footer"):
        el.decompose()
    return len(body.get_text(" ").split())


TEXT_CHARS = 20000  # body text kept per page with keep_text


def page_text(soup: BeautifulSoup) -> dict:
    """H1s, H2/H3 headings and the visible text without navigation and footers: what the
    content-gap check (app/gsc/gaps.py) matches searches against besides title and URL."""
    clean = lambda el: re.sub(r"\s+", " ", el.get_text(" ")).strip()  # noqa: E731
    body = copy.copy(soup.body) if soup.body else None
    if body is not None:
        for el in body.select("script, style, noscript, template, svg, nav, header, footer"):
            el.decompose()
    return {"h1": [t for t in (clean(h) for h in soup.select("h1")) if t],
            "headings": [t for t in (clean(h) for h in soup.select("h2, h3")) if t][:60],
            "text": re.sub(r"\s+", " ", body.get_text(" ")).strip()[:TEXT_CHARS] if body is not None else ""}


def uncrawlable_links(soup: BeautifulSoup) -> list[str]:
    """Labels of elements that act as links but give crawlers no URL to follow."""
    out: list[str] = []

    def label(el) -> str:
        text = re.sub(r"\s+", " ", el.get_text(" ")).strip()
        return (text or el.get("aria-label") or el.get("title") or el.name)[:60]

    for a in soup.find_all("a"):
        href = (a.get("href") or "").strip()
        clickable = a.get("onclick") or (a.get("role") or "").lower() in ("link", "button") or a.get("data-href") or a.get("data-url")
        if not a.has_attr("href"):
            if clickable:
                out.append(f"“{label(a)}”: <a> without href")
        elif href.lower().startswith("javascript:"):
            out.append(f"“{label(a)}”: javascript: link")
        elif href in ("#", "") and clickable:
            out.append(f"“{label(a)}”: href=\"#\" with a script")
    for el in soup.select("[onclick]"):
        if el.name != "a" and re.search(r"(location|window\.open)", el.get("onclick") or ""):
            out.append(f"“{label(el)}”: <{el.name}> opens a page by script")
    return list(dict.fromkeys(out))[:MAX_UNCRAWLABLE_PER_PAGE]


def analyse_html(record: PageRecord, html: str, base: httpx.URL, keep_text: bool = False) -> None:
    soup = BeautifulSoup(html, "lxml")
    if keep_text:
        for key, value in page_text(soup).items():
            setattr(record, key, value)
    title_el = soup.select_one("title")
    title = re.sub(r"\s+", " ", title_el.get_text()).strip() if title_el else ""
    record.title = title[:MAX_TITLE_CHARS] or None
    desc = soup.select_one('meta[name="description" i]')
    record.description = re.sub(r"\s+", " ", (desc.get("content") or "")).strip() or None if desc else None
    canonical = soup.select_one('link[rel="canonical" i]')
    if canonical and (canonical.get("href") or "").strip():
        record.canonical = normalize(canonical["href"], base) or canonical["href"].strip()
    robots = " ".join((m.get("content") or "") for m in soup.select('meta[name="robots" i], meta[name="googlebot" i]'))
    record.noindex = "noindex" in robots.lower()
    # An empty H1 tells a reader nothing; it counts as missing.
    record.h1_count = sum(1 for h in soup.select("h1") if h.get_text(strip=True))
    record.words = _visible_words(soup)
    record.hreflang = {code.lower(): url for code, url in hreflang_links(soup, base) if url}
    record.uncrawlable = uncrawlable_links(soup)
    seen: set = set()
    for a in soup.select("a[href]"):
        rel = " ".join(a.get("rel") or []).lower()
        if "nofollow" in rel:
            continue
        link = normalize(a.get("href") or "", base)
        if link and link not in seen:
            seen.add(link)
            record.links.append(link)


async def _fetch_text(fetcher: ScanFetcher, url: str, max_bytes: int, resolve_ips: ResolveIps) -> Optional[str]:
    try:
        checked = await asyncio.wait_for(validate_scan_url(url, resolve_ips), DNS_TIMEOUT_S)
        res = await fetcher.get(str(checked), timeout_s=PROBE_TIMEOUT_S * 2, max_bytes=max_bytes)
    except Exception:  # noqa: BLE001 — a sitemap we cannot read is simply absent
        return None
    if not 200 <= res.status < 300 or not res.body:
        return None
    body = res.body
    if body[:2] == b"\x1f\x8b":
        body = _gunzip_capped(body, max_bytes)
        if body is None:
            return None
    return body.decode("utf-8", errors="replace")


def _gunzip_capped(data: bytes, max_bytes: int) -> Optional[bytes]:
    """A .xml.gz sitemap, decompressed only up to max_bytes: a small file that
    expands to gigabytes (a gzip bomb) is treated as unreadable instead of filling
    memory. None when it is corrupt or larger than the cap."""
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        out = d.decompress(data, max_bytes + 1)
    except zlib.error:
        return None
    if len(out) > max_bytes or d.unconsumed_tail:
        return None
    return out


async def read_sitemaps(fetcher: ScanFetcher, roots: list[str], site: str, resolve_ips: ResolveIps,
                        complete: Optional[list] = None) -> tuple[bool, list[str]]:
    """(any sitemap found, page URLs on this site). Follows sitemap indexes, at most MAX_SITEMAPS files.
    When `complete` is a list, True or False is appended: whether every sitemap file was read in full."""
    queue = deque(dict.fromkeys(roots))
    fetched: set = set()
    found = False
    urls: dict = {}
    while queue and len(fetched) < MAX_SITEMAPS and len(urls) < MAX_SITEMAP_URLS:
        sm = queue.popleft()
        if sm in fetched:
            continue
        fetched.add(sm)
        text = await _fetch_text(fetcher, sm, MAX_SITEMAP_BYTES, resolve_ips)
        if not text or "<loc" not in text.lower():
            continue
        found = True
        locs = [m.group(1).replace("&amp;", "&") for m in _LOC.finditer(text)]
        if re.search(r"<sitemapindex", text, re.I):
            queue.extend(loc for loc in locs if loc not in fetched)
            continue
        for loc in locs:
            url = normalize(loc)
            if url and _site_key(httpx.URL(url).host) == site:
                urls.setdefault(url, None)
                if len(urls) >= MAX_SITEMAP_URLS:
                    break
    if complete is not None:
        complete.append(not queue and len(urls) < MAX_SITEMAP_URLS)
    return found, list(urls)


async def fetch_record(url: str, fetcher: ScanFetcher, site: str, resolve_ips: ResolveIps,
                       keep_text: bool = False) -> PageRecord:
    record = PageRecord(url=url, final_url=url)
    current = url
    for hop in range(MAX_REDIRECTS + 1):
        try:
            checked = await asyncio.wait_for(validate_scan_url(current, resolve_ips), DNS_TIMEOUT_S)
        except asyncio.TimeoutError:
            record.error = "timeout"
            return record
        except ScanError as e:
            record.error = "blocked_host" if e.code == "blocked_host" else "unreachable"
            return record
        try:
            res = await fetcher.get(str(checked), timeout_s=PAGE_TIMEOUT_S, max_bytes=MAX_HTML_BYTES)
        except FetchTimeout:
            record.error = "timeout"
            return record
        except TooLarge:
            record.error = "too_large"
            return record
        except RobotsDisallowed:
            # A redirect into a path robots.txt keeps SEOFlagBot out of.
            record.error = "robots_disallowed"
            return record
        except FetchFailed:
            record.error = "unreachable"
            return record
        record.status = res.status
        location = res.headers.get("location")
        if 300 <= res.status < 400 and location:
            nxt = normalize(location, checked)
            if nxt is None:
                record.error = "unreachable"
                return record
            record.redirects = hop + 1
            if res.status in TEMPORARY:
                record.temporary_redirect = True
            record.final_url = nxt
            if _site_key(httpx.URL(nxt).host) != site:
                record.offsite = True
                return record
            current = nxt
            continue
        content_type = res.headers.get("content-type", "")
        if 200 <= res.status < 300 and ("text/html" in content_type or "application/xhtml" in content_type):
            record.html = True
            analyse_html(record, decode_html(res.body, content_type), checked, keep_text)
            if has_noindex(res.headers.get("x-robots-tag") or ""):
                record.noindex = True
        return record
    record.error = "redirect_loop"
    return record


@dataclass
class CrawlResult:
    start_url: str
    pages: list  # PageRecord, in crawl order
    sitemap_found: bool
    sitemap_urls: set
    robots_blocked: list
    discovered: int
    stopped: Optional[str]  # "page_limit", "time_limit" or None when every discovered page was crawled
    sources: dict  # url -> first page that linked to it
    max_pages: int = MAX_PAGES
    # False when the sitemap was too big to read in full: "not in sitemap" is then not reported.
    sitemap_complete: bool = True


async def crawl_site(start: str, fetcher: ScanFetcher, *, resolve_ips: ResolveIps = default_resolver,
                     max_pages: int = MAX_PAGES, budget_s: float = BUDGET_S, keep_text: bool = False) -> CrawlResult:
    started = time.monotonic()
    start_url = parse_url(start)
    home = f"{origin(start_url)}/"
    site = _site_key(start_url.host)

    robots_txt = await fetch_robots(fetcher, origin(start_url), PROBE_TIMEOUT_S)
    roots = _SITEMAP_LINE.findall(robots_txt or "") or [f"{origin(start_url)}/sitemap.xml"]
    sitemap_complete: list = []
    sitemap_found, sitemap_list = await read_sitemaps(fetcher, roots, site, resolve_ips, sitemap_complete)
    sitemap_urls = set(sitemap_list)

    seen: set = set()
    robots_blocked: list = []
    link_queue: deque = deque()
    sitemap_queue: deque = deque(sitemap_list)
    sources: dict = {}

    def allowed(url: str) -> bool:
        if robots_txt and is_path_disallowed(robots_txt, urlpath(url), BOT_NAME):
            if url not in robots_blocked:
                robots_blocked.append(url)
            return False
        return True

    def offer(url: str, queue: deque) -> None:
        if url not in seen and _site_key(httpx.URL(url).host) == site:
            seen.add(url)
            if allowed(url):
                queue.append(url)

    # The home page and the page the person scanned always come first.
    for first in dict.fromkeys([home, normalize(start) or home]):
        offer(first, link_queue)
    for url in sitemap_list:
        seen.add(url)
    sitemap_queue = deque(u for u in sitemap_queue if u not in link_queue and allowed(u))

    pages: list = []
    in_flight = 0
    turn = 0
    stopped: Optional[str] = None

    def next_url() -> Optional[str]:
        nonlocal turn
        # Alternate between link discovery and the sitemap, so neither starves the other.
        turn += 1
        order = (link_queue, sitemap_queue) if turn % 2 else (sitemap_queue, link_queue)
        for q in order:
            if q:
                return q.popleft()
        return None

    async def worker() -> None:
        nonlocal in_flight, stopped
        while True:
            if len(pages) + in_flight >= max_pages:
                if link_queue or sitemap_queue:
                    stopped = stopped or "page_limit"
                return
            if time.monotonic() - started > budget_s:
                stopped = "time_limit"
                return
            url = next_url()
            if url is None:
                if in_flight == 0:
                    return
                await asyncio.sleep(0.05)
                continue
            in_flight += 1
            try:
                record = await fetch_record(url, fetcher, site, resolve_ips, keep_text)
            finally:
                in_flight -= 1
            if record.error == "robots_disallowed":
                if url not in robots_blocked:
                    robots_blocked.append(url)
                continue
            pages.append(record)
            if record.final_url != record.url and not record.offsite:
                seen.add(record.final_url)
            for link in record.links:
                sources.setdefault(link, record.final_url)
                offer(link, link_queue)

    await asyncio.gather(*(worker() for _ in range(CONCURRENCY)))
    discovered = len(seen) - len([u for u in robots_blocked if u in seen])
    return CrawlResult(start_url=home, pages=pages, sitemap_found=sitemap_found, sitemap_urls=sitemap_urls,
                       robots_blocked=robots_blocked, discovered=discovered, stopped=stopped, sources=sources,
                       max_pages=max_pages, sitemap_complete=bool(sitemap_complete and sitemap_complete[0]))


# --- the findings ---
ISSUES = {
    "broken-pages": ("Broken pages", "fail",
                     "Internal links or sitemap entries lead to pages that answer with an error or cannot be reached. Visitors hit a dead end, and search engines waste crawl budget and drop the pages.",
                     "Restore each page, or 301-redirect it to the closest live page, and update the links that point to it."),
    "duplicate-titles": ("Duplicate titles", "fail",
                         "Several indexable pages share one title. Search engines cannot tell them apart, pick one to rank and may ignore the rest; AI assistants see them as the same page.",
                         "Give every page a unique title that names what that page is about. When it comes from a template, build it from the page's own name (product, article, city)."),
    "missing-titles": ("Missing titles", "fail",
                       "Pages without a <title> get a title invented by the search engine, usually a poor one.",
                       "Add a unique <title> of 30–60 characters to each page, from the page template."),
    "sitemap-errors": ("Sitemap lists pages it should not", "fail",
                       "The sitemap includes URLs that redirect, fail, are blocked by robots.txt or are marked noindex. Search engines trust a sitemap less when it lists pages they should not index.",
                       "List only final, live, indexable URLs in the sitemap; regenerate it from the published pages."),
    "redirect-chains": ("Redirect chains", "warn",
                        "These URLs pass through two or more redirects before the page. Every hop slows the visit and loses some of the link value.",
                        "Point the first URL straight at the final one, and update internal links to the final URL."),
    "links-to-redirects": ("Internal links to redirects", "warn",
                           "Your own pages link to URLs that redirect. It costs an extra request on every click and dilutes the link.",
                           "Update these internal links to the final URL (often a trailing slash, http→https or www difference)."),
    "temporary-redirects": ("Temporary redirects", "warn",
                            "These URLs redirect with HTTP 302, 303 or 307, which tells search engines the move is temporary: they may keep the old URL in results and not pass its links to the new one.",
                            "If the move is permanent, change each redirect to a 301 (or 308) in the server, CDN or CMS redirect settings, and link to the final URL."),
    "duplicate-descriptions": ("Duplicate meta descriptions", "warn",
                               "Several pages share one meta description, so their search snippets look identical and none of them stands out.",
                               "Write a specific description for each page, or build it in the template from the page's own content."),
    "missing-descriptions": ("Missing meta descriptions", "warn",
                             "Without a meta description, search engines and AI assistants pick a random sentence for the snippet.",
                             "Add a 70–160 character description that summarises each page and invites the click."),
    "thin-pages": ("Thin pages", "warn",
                   f"These indexable pages have fewer than {THIN_WORDS} words of their own content (navigation and footer excluded). Thin pages rarely rank and AI assistants have little to quote.",
                   "Expand each page with useful, specific content, merge near-empty pages into stronger ones, or mark them noindex."),
    "missing-canonicals": ("Missing canonical tags", "warn",
                           "These pages have no canonical tag, so URL variants (parameters, trailing slashes, www) can be indexed as duplicates.",
                           "Add <link rel=\"canonical\" href=\"…\"> with the page's preferred absolute URL, from the page template."),
    "missing-h1": ("Missing H1 headings", "warn",
                   "These pages have no H1, the heading that tells search engines and AI assistants what the page is about.",
                   "Give each page exactly one H1 that states its topic."),
    "unreadable-urls": ("Hard-to-read URLs", "warn",
                        "These pages have URLs that do not say what the page is about: query ids (?p=4829), numeric or random ids, capital letters, underscores, very long or deeply nested paths. Readable URLs get more clicks and tell search engines and AI assistants the topic.",
                        "Use short, lowercase, hyphenated paths that name the topic, grouped by category (/services/roof-repair). 301-redirect old URLs to the new ones and update internal links, canonicals and the sitemap."),
    "orphan-pages": ("Orphan pages", "warn",
                     "These pages are in the sitemap, but none of the crawled pages links to them. Pages without internal links get little authority and are crawled rarely.",
                     "Link to each page from a relevant page, a category page or the navigation."),
    "hreflang-errors": ("Language versions that do not link back", "warn",
                        "These pages declare language versions (hreflang), but the other version does not link back, or points to a page that redirects, fails or is noindex. Google ignores hreflang pairs that are not confirmed both ways, so visitors may get the wrong language.",
                        "On every language version, list all versions (itself included) with the same hreflang codes, using the final, indexable URL of each."),
    "uncrawlable-links": ("Links crawlers cannot follow", "warn",
                          "These pages have links or buttons that open pages by JavaScript, with no real URL in href. Search engines and AI crawlers only follow <a href=\"…\"> links, so the pages behind them are found late or never.",
                          "Use real links: <a href=\"/page\">text</a>. Keep scripts for behaviour, not for navigation."),
    "deep-pages": ("Pages too many clicks deep", "warn",
                   f"These pages are more than {MAX_DEPTH} clicks from the home page. Search engines crawl deep pages less often and treat them as less important; visitors rarely reach them.",
                   "Link important pages from the navigation, the home page or category hubs, so every page is within three clicks."),
    "not-in-sitemap": ("Pages missing from the sitemap", "warn",
                       "These indexable pages were found through links but are not in the XML sitemap, so search engines learn about them later and may treat them as less important.",
                       "Add every indexable page to the sitemap; most CMS sitemap plugins do this when the page type is included."),
    "no-sitemap": ("No sitemap", "warn",
                   "No XML sitemap was found in robots.txt or at /sitemap.xml, so search engines find pages only by following links.",
                   "Publish /sitemap.xml listing every indexable page and reference it in robots.txt with a Sitemap: line."),
}
# Shown in this order: errors first, then the most common template problems.
ISSUE_ORDER = list(ISSUES)
ERROR_LABELS = {"timeout": "timed out", "unreachable": "could not be reached", "too_large": "larger than 3 MB",
                "blocked_host": "blocked address", "redirect_loop": "too many redirects"}


def _path(url: str, home: str) -> str:
    return url[len(home) - 1:] if url.startswith(home) else url


def _canonical_is_elsewhere(r: PageRecord) -> bool:
    return bool(r.canonical) and r.canonical.rstrip("/") != r.final_url.rstrip("/")


def summarise(crawl: CrawlResult) -> dict:
    home = crawl.start_url
    records = crawl.pages
    by_final = {}
    for r in records:
        by_final.setdefault(r.final_url, r)
    html_pages = [r for r in by_final.values() if r.html]
    indexable = [r for r in html_pages if not r.noindex and not _canonical_is_elsewhere(r)]
    inlinks: dict = {}
    redirected_to = {r.url: r.final_url for r in records if r.redirects}
    for r in html_pages:
        for link in set(r.links):
            target = redirected_to.get(link, link)
            if target != r.final_url:
                inlinks[target] = inlinks.get(target, 0) + 1

    found: dict = {k: [] for k in ISSUES}
    page_issues: dict = {}

    def flag(issue: str, url: str, label: str, urls: Optional[list] = None) -> None:
        found[issue].append({"label": label, "urls": urls or [url]})
        for u in urls or [url]:
            page_issues.setdefault(u, set()).add(issue)

    def via(url: str) -> str:
        src = crawl.sources.get(url)
        if src:
            return f" · linked from {_path(src, home)}"
        return " · listed in the sitemap" if url in crawl.sitemap_urls else ""

    for r in records:
        if r.error:
            flag("broken-pages", r.url, f"{ERROR_LABELS.get(r.error, r.error)}{via(r.url)}")
        elif r.status is not None and r.status >= 400 and not r.redirects:
            flag("broken-pages", r.url, f"HTTP {r.status}{via(r.url)}")
        elif r.redirects and r.status is not None and not r.offsite:
            target = by_final.get(r.final_url)
            if target is not None and target is not r and target.status and target.status >= 400:
                flag("broken-pages", r.url, f"redirects to a page that answers HTTP {target.status}{via(r.url)}")
        if r.redirects >= 2:
            flag("redirect-chains", r.url, f"{r.redirects} redirects before {_path(r.final_url, home)}")
        elif r.redirects == 1 and r.url in crawl.sources:
            flag("links-to-redirects", r.url, f"redirects to {_path(r.final_url, home)}{via(r.url)}")
        if r.temporary_redirect and not r.offsite:
            flag("temporary-redirects", r.url, f"temporary redirect to {_path(r.final_url, home)}{via(r.url)}")

    def duplicates(issue: str, attr: str) -> None:
        groups: dict = {}
        for r in indexable:
            value = getattr(r, attr)
            if value:
                groups.setdefault(value.strip().lower(), []).append(r)
        for pages in sorted(groups.values(), key=len, reverse=True):
            if len(pages) > 1:
                flag(issue, pages[0].final_url, f"{len(pages)} pages: “{getattr(pages[0], attr)[:120]}”",
                     [p.final_url for p in pages])

    duplicates("duplicate-titles", "title")
    duplicates("duplicate-descriptions", "description")
    for r in indexable:
        if not r.title:
            flag("missing-titles", r.final_url, "no <title>")
        if not r.description:
            flag("missing-descriptions", r.final_url, "no meta description")
        if r.words < THIN_WORDS:
            flag("thin-pages", r.final_url, f"{r.words} words")
        if r.h1_count == 0:
            flag("missing-h1", r.final_url, "no H1")
        problems = url_problems(httpx.URL(r.final_url))
        if problems:
            flag("unreadable-urls", r.final_url, problems[0])
    for r in html_pages:
        if not r.canonical:
            flag("missing-canonicals", r.final_url, "no canonical tag")
        if r.uncrawlable:
            flag("uncrawlable-links", r.final_url, f"{len(r.uncrawlable)} · " + "; ".join(r.uncrawlable[:3]))

    # Click depth: breadth-first from the home page over the crawled pages' links.
    home_record = by_final.get(home) or by_final.get(home.rstrip("/"))
    depth: dict = {}
    if home_record is not None and home_record.html:
        depth[home_record.final_url] = 0
        frontier = [home_record]
        while frontier:
            nxt = []
            for page in frontier:
                for link in page.links:
                    target = by_final.get(redirected_to.get(link, link))
                    if target is not None and target.html and target.final_url not in depth:
                        depth[target.final_url] = depth[page.final_url] + 1
                        nxt.append(target)
            frontier = nxt
    for r in indexable:
        d = depth.get(r.final_url)
        if d is not None and d > MAX_DEPTH:
            flag("deep-pages", r.final_url, f"{d} clicks from the home page")

    if crawl.sitemap_found and crawl.sitemap_complete:
        listed = {u.rstrip("/") for u in crawl.sitemap_urls}
        for r in indexable:
            if r.url.rstrip("/") not in listed and r.final_url.rstrip("/") not in listed:
                flag("not-in-sitemap", r.final_url, f"not in the sitemap{via(r.url)}")

    # hreflang: every version a page names must name it back.
    # A URL that was requested answers as its record says (redirect or not); a URL only
    # reached as a redirect target is the final page itself.
    by_start = {r.url.rstrip("/"): r for r in records}
    by_end = {r.final_url.rstrip("/"): r for r in records if r.html}
    for r in html_pages:
        mine = r.final_url.rstrip("/")
        for code, url in r.hreflang.items():
            key = url.rstrip("/")
            other = by_start.get(key) or by_end.get(key)
            if other is None or key == mine:
                continue
            redirects = other.redirects and other.url.rstrip("/") == key and other.final_url.rstrip("/") != key
            if other.error or (other.status and other.status >= 400 and not other.redirects):
                flag("hreflang-errors", r.final_url, f"“{code}” points to a broken page {_path(url, home)}")
            elif redirects:
                flag("hreflang-errors", r.final_url, f"“{code}” points to a redirect {_path(url, home)}")
            elif other.noindex:
                flag("hreflang-errors", r.final_url, f"“{code}” points to a noindex page {_path(url, home)}")
            elif other.html and mine not in {u.rstrip("/") for u in other.hreflang.values()}:
                flag("hreflang-errors", r.final_url, f"“{code}” version {_path(url, home)} does not link back")

    record_for = {r.url: r for r in records}
    for url in sorted(crawl.sitemap_urls):
        r = record_for.get(url)
        if url in crawl.robots_blocked:
            flag("sitemap-errors", url, "blocked by robots.txt")
        elif r is None:
            continue
        elif r.error or (r.status and r.status >= 400 and not r.redirects):
            flag("sitemap-errors", url, f"answers {f'HTTP {r.status}' if r.status else ERROR_LABELS.get(r.error or '', 'with an error')}")
        elif r.redirects:
            flag("sitemap-errors", url, f"redirects to {_path(r.final_url, home)}")
        elif r.noindex:
            flag("sitemap-errors", url, "marked noindex")
        elif r.html and url.rstrip("/") != home.rstrip("/") and inlinks.get(url, 0) == 0:
            flag("orphan-pages", url, "no internal links found")
    if not crawl.sitemap_found:
        found["no-sitemap"].append({"label": "not in robots.txt or at /sitemap.xml", "urls": [f"{home}sitemap.xml"]})

    issues = []
    for issue_id in ISSUE_ORDER:
        items = found[issue_id]
        if not items:
            continue
        name, severity, explanation, fix = ISSUES[issue_id]
        affected = len({u for item in items for u in item["urls"]})
        issues.append({"id": issue_id, "name": name, "severity": severity, "count": affected,
                       "explanation": explanation, "fix": fix,
                       "examples": [{"label": i["label"], "urls": i["urls"][:MAX_GROUP_URLS]} for i in items[:MAX_EXAMPLES]]})

    page_rows = []
    for r in records:
        url = r.final_url if r.html else r.url
        page_rows.append({"url": r.url, "status": r.status, "error": r.error, "redirects": r.redirects,
                          "title": r.title, "words": r.words if r.html else None,
                          "inlinks": inlinks.get(url, 0) if r.html else None, "inSitemap": r.url in crawl.sitemap_urls,
                          "issues": sorted(page_issues.get(r.url, set()) | page_issues.get(r.final_url, set()))})
    healthy = sum(1 for r in html_pages if not page_issues.get(r.final_url) and not page_issues.get(r.url))
    score = round(healthy / len(html_pages) * 100) if html_pages else 0
    return {
        "version": 1, "startUrl": home, "pagesCrawled": len(records), "htmlPages": len(html_pages),
        "pagesDiscovered": crawl.discovered, "maxPages": crawl.max_pages, "stopped": crawl.stopped,
        "sitemapFound": crawl.sitemap_found, "sitemapUrls": len(crawl.sitemap_urls),
        "robotsBlocked": len(crawl.robots_blocked), "healthyPages": healthy, "score": score,
        "issues": issues, "pages": page_rows,
    }


async def run_site_scan(start: str, fetcher: ScanFetcher, *, resolve_ips: ResolveIps = default_resolver, **kwargs) -> dict:
    crawl = await crawl_site(start, fetcher, resolve_ips=resolve_ips, **kwargs)
    if not any(r.html for r in crawl.pages):
        # Not even the home page answered: that is a failed scan, not a site full of broken pages.
        raise ScanError("dns_failure", "No page of the site could be fetched.")
    result = summarise(crawl)
    result["finishedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return result
