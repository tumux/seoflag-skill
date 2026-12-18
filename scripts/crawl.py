"""SEOFlag full-site scan, run locally and free: the same crawler as the paid report
(app/engine/site_crawl.py), without an account, a card or Cloud Tasks.

It follows the site's sitemap and internal links (robots.txt obeyed), up to
--max-pages pages, and reports the problems that repeat across pages: broken pages
with the page that links to them, duplicate titles and descriptions, thin pages,
redirect chains, links to redirects, missing titles, descriptions, canonicals and
H1s, orphan pages and sitemap entries that should not be there. The written fixes
are left to the Claude Code session that runs it (see ../SKILL.md).

    python crawl.py https://example.com [--max-pages 100] [--budget 600] [--psi]
                    [--allow-private] [--json site.json] [--markdown site.md]

It also runs the single-page scan on the start URL and prints one copy/paste-ready
Markdown prompt for a coding agent, in the website's export format.
"""
import argparse
import asyncio
import json
import logging
import sys
import time
from pathlib import Path

import scan as _scan  # same folder: finds the backend checkout and puts it on sys.path

from app.engine import site_crawl  # noqa: E402
from app.engine.fetcher import ScraplingFetcher  # noqa: E402
from app.engine.types import ScanError  # noqa: E402

LOCAL_MAX_PAGES = 1000


def allow_private_hosts() -> None:
    _scan._allow_private_hosts()
    site_crawl.validate_scan_url = _scan._fetch_page.validate_scan_url


async def crawl(url: str, *, max_pages: int, budget_s: float) -> dict:
    async with ScraplingFetcher(allow_private=_scan._ALLOW_PRIVATE) as fetcher:
        try:
            return await site_crawl.run_site_scan(url, fetcher, max_pages=max_pages, budget_s=budget_s)
        except ScanError as e:
            return {"ok": False, "url": url, "errorCode": e.code, "error": e.message}


def to_markdown(page: dict, site: dict, fixes: dict = None) -> str:
    """One prompt for a coding agent: the start page's tasks (the website's export format),
    AI readiness, and the site-wide issues, with the crawled pages that have the most issues."""
    md = _scan.to_markdown(page, fixes, site=site)
    worst = sorted((p for p in site["pages"] if p["issues"]), key=lambda p: len(p["issues"]), reverse=True)[:25]
    if worst:
        rows = ["## Pages with the most issues", "", "| Page | Status | Words | Inlinks | Issues |", "|---|---|---|---|---|"]
        for p in worst:
            status = p["error"] or p["status"] or ""
            rows.append(f"| {p['url']} | {status} | {p['words'] if p['words'] is not None else ''} | "
                        f"{p['inlinks'] if p['inlinks'] is not None else ''} | {', '.join(p['issues'])} |")
        marker = "## Already passing (do not change)"
        md = md.replace(marker, "\n".join(rows) + "\n\n" + marker, 1)
    return md.replace("Re-scan the page after the changes", "Re-run the full-site scan after the changes")


def main():
    logging.getLogger("scrapling").setLevel(logging.WARNING)
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("url")
    p.add_argument("--max-pages", type=int, default=site_crawl.MAX_PAGES,
                   help=f"pages to crawl (default {site_crawl.MAX_PAGES}, at most {LOCAL_MAX_PAGES})")
    p.add_argument("--budget", type=float, default=600, help="stop after this many seconds (default 600)")
    p.add_argument("--psi", action="store_true", help="also measure the start page's mobile performance (Google PageSpeed, free)")
    p.add_argument("--allow-private", action="store_true", help="allow localhost and LAN addresses (a dev server)")
    p.add_argument("--json", help="write the full result ({page, site}) here")
    p.add_argument("--markdown", help="also save the Markdown prompt for a coding agent to this file")
    p.add_argument("--fixes", help="a fixes JSON ({fixes:[{checkId,summary,snippets}]}) to merge; use with --from-json")
    p.add_argument("--from-json", help="re-render from an earlier --json result instead of crawling")
    a = p.parse_args()
    if not 1 <= a.max_pages <= LOCAL_MAX_PAGES:
        p.error(f"--max-pages must be between 1 and {LOCAL_MAX_PAGES}")

    if a.from_json:
        saved = json.loads(Path(a.from_json).read_text())
        page, site, elapsed = saved["page"], saved["site"], None
    else:
        if a.allow_private:
            allow_private_hosts()
        print(f"Crawling {a.url} (up to {a.max_pages} pages, {int(a.budget)} s)…", file=sys.stderr, flush=True)
        started = time.monotonic()
        site = asyncio.run(crawl(a.url, max_pages=a.max_pages, budget_s=a.budget))
        if site.get("ok") is False:
            print(json.dumps(site, ensure_ascii=False, indent=2))
            sys.exit(2)
        site["ok"] = True
        page = asyncio.run(_scan.scan(a.url, psi=a.psi))
        if not page["ok"]:
            print(json.dumps(page, ensure_ascii=False, indent=2))
            sys.exit(2)
        elapsed = time.monotonic() - started
    if a.json:
        Path(a.json).write_text(json.dumps({"page": page, "site": site}, ensure_ascii=False, indent=2))
    fixes = json.loads(Path(a.fixes).read_text()) if a.fixes else None
    md = to_markdown(page, site, fixes)
    if a.markdown:
        Path(a.markdown).write_text(md)

    stopped = {"page_limit": " (page limit reached)", "time_limit": " (time limit reached)"}.get(site["stopped"] or "", "")
    print(f"Site health: {site['score']}/100 · {site['pagesCrawled']} pages crawled{stopped}"
          + (f" in {elapsed:.0f} s" if elapsed is not None else "")
          + f" · {site['healthyPages']}/{site['htmlPages']} pages without issues")
    for i in site["issues"]:
        print(f"  {i['severity'].upper():4}  {i['name']}: {i['count']} pages")
    if not site["issues"]:
        print("  No site-wide issues found.")
    print(f"Start page: SEO {page['score']}/100 · AI readiness {page['aiScore']}/100"
          + (f" · Performance {page['psi']['performanceScore']}/100" if page.get("psi") else ""))
    print("\nPROMPT FOR A CODING AGENT (copy/paste-ready, same format as the website's export):\n")
    print(_scan.fenced(md))


if __name__ == "__main__":
    main()
