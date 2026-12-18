"""SEOFlag content gaps, run locally and free: which searches Google already shows the
site for, but no page on the site is written for.

It reads the site's own Google Search Console data (queries and the pages Google
showed for them, last --days days) through the free Search Console API, signed in
with the owner's Google account (OAuth on this computer, token cached in
~/.config/seoflag/), crawls the site with the same crawler as the full-site scan,
and keeps the queries that have real impressions but a weak position (default
8-30) or a poor click-through rate, where no page targets them in its title, H1,
headings or URL. Those are grouped into topics, and each topic becomes a new page
or a new section of an existing page in one copy/paste-ready prompt for a coding
agent. The written page briefs are left to the Claude Code session that runs it
(see ../SKILL.md).

    python gaps.py https://example.com [--property sc-domain:example.com] [--days 90]
                   [--min-impressions 10] [--positions 8-30] [--max-pages 200]
                   [--json gaps.json] [--markdown gaps.md]
    python gaps.py https://example.com --list-properties
    python gaps.py - --from-json gaps.json [--briefs briefs.json]   # re-render, no API calls

Setup (once): a Google Cloud OAuth client of type "Desktop app", downloaded as
JSON to ~/.config/seoflag/gsc-client.json (or --client-secret / $SEOFLAG_GSC_CLIENT).
"""
import argparse
import asyncio
import base64
import hashlib
import http.server
import json
import logging
import os
import re
import secrets
import sys
import time
import webbrowser
from datetime import date, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, quote, urlencode, urlparse

import scan as _scan  # same folder: finds the backend checkout and puts it on sys.path

import httpx  # noqa: E402

from app.engine import site_crawl  # noqa: E402
from app.engine.fetcher import ScraplingFetcher  # noqa: E402
from app.gsc.gaps import (  # noqa: E402,F401 — the analysis is shared with the paid report
    _n, aggregate, analyse, brand_filter, crawled_pages, norm_url, opportunity, path_of, pick_property, same_word,
    significant, to_markdown,
)


SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/webmasters/v3"
CONFIG_DIR = Path(os.environ.get("SEOFLAG_CONFIG", "~/.config/seoflag")).expanduser()
DEFAULT_CLIENT = CONFIG_DIR / "gsc-client.json"
TOKEN_FILE = CONFIG_DIR / "gsc-token.json"
ROW_LIMIT = 25000
MAX_ROWS = 200000
LOCAL_MAX_PAGES = 1000

# --- the crawl, keeping each page's text ---

async def crawl_pages(url: str, *, max_pages: int, budget_s: float) -> dict:
    async with ScraplingFetcher(allow_private=_scan._ALLOW_PRIVATE) as fetcher:
        crawl = await site_crawl.crawl_site(url, fetcher, max_pages=max_pages, budget_s=budget_s, keep_text=True)
    return {"pagesCrawled": len(crawl.pages), "stopped": crawl.stopped, "pages": crawled_pages(crawl)}


# --- Google sign-in (OAuth for an installed app, loopback redirect + PKCE) ---

def load_client(path: Path) -> dict:
    if not path.is_file():
        sys.exit(f"No OAuth client at {path}. See SKILL.md section 6 (one-time setup), "
                 "or pass --client-secret /path/to/client_secret.json.")
    data = json.loads(path.read_text())
    client = data.get("installed") or data.get("web")
    if not client or "client_id" not in client:
        sys.exit(f"{path} is not an OAuth client JSON. Create a client of type 'Desktop app' and download its JSON.")
    if "installed" not in data:
        print("Warning: this is a 'Web application' client; a 'Desktop app' client is expected.", file=sys.stderr)
    return client


def _save_token(token: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps(token))
    TOKEN_FILE.chmod(0o600)


def _token_request(client: dict, data: dict) -> dict:
    res = httpx.post(client.get("token_uri", TOKEN_URL), timeout=30,
                     data={**data, "client_id": client["client_id"], "client_secret": client.get("client_secret", "")})
    body = res.json() if res.headers.get("content-type", "").startswith("application/json") else {}
    if res.status_code != 200:
        raise RuntimeError(f"{body.get('error', res.status_code)}: {body.get('error_description', res.text[:200])}")
    return body


def _browser_sign_in(client: dict) -> dict:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    got: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = parse_qs(urlparse(self.path).query)
            if "code" in q or "error" in q:
                got.update({k: v[0] for k, v in q.items()})
            ok = "code" in got and got.get("state") == state
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(("Signed in. You can close this tab and go back to Claude Code." if ok
                              else "Sign-in did not finish. Go back to Claude Code.").encode())

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    server.timeout = 1
    redirect = f"http://127.0.0.1:{server.server_port}/"
    url = AUTH_URL + "?" + urlencode({
        "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    print(f"Opening Google sign-in (read-only Search Console access). If no browser opens, visit:\n{url}\n",
          file=sys.stderr, flush=True)
    webbrowser.open(url)
    deadline = time.monotonic() + 300
    while not got and time.monotonic() < deadline:
        server.handle_request()
    server.server_close()
    if "error" in got:
        sys.exit(f"Google sign-in failed: {got['error']}")
    if not got:
        sys.exit("Google sign-in timed out after 5 minutes.")
    if got.get("state") != state:
        sys.exit("Google sign-in answered with the wrong state; try again.")
    token = _token_request(client, {"grant_type": "authorization_code", "code": got["code"],
                                    "redirect_uri": redirect, "code_verifier": verifier})
    return token


def access_token(client_path: Path) -> str:
    client = load_client(client_path)
    cached = json.loads(TOKEN_FILE.read_text()) if TOKEN_FILE.is_file() else {}
    if cached.get("client_id") == client["client_id"]:
        if cached.get("access_token") and cached.get("expires_at", 0) > time.time() + 60:
            return cached["access_token"]
        if cached.get("refresh_token"):
            try:
                fresh = _token_request(client, {"grant_type": "refresh_token", "refresh_token": cached["refresh_token"]})
                cached.update(access_token=fresh["access_token"], expires_at=time.time() + fresh.get("expires_in", 3600))
                _save_token(cached)
                return cached["access_token"]
            except RuntimeError as e:
                print(f"Saved Google sign-in no longer works ({e}); signing in again.", file=sys.stderr)
    token = _browser_sign_in(client)
    _save_token({"client_id": client["client_id"], "refresh_token": token.get("refresh_token"),
                 "access_token": token["access_token"], "expires_at": time.time() + token.get("expires_in", 3600)})
    return token["access_token"]


# --- Search Console ---

def _api(token: str, method: str, path: str, body: Optional[dict] = None) -> dict:
    res = httpx.request(method, API + path, json=body, timeout=60, headers={"Authorization": f"Bearer {token}"})
    if res.status_code != 200:
        try:
            msg = res.json()["error"]["message"]
        except Exception:  # noqa: BLE001
            msg = res.text[:300]
        if res.status_code == 403 and "has not been used" in msg:
            msg += "\nEnable the 'Google Search Console API' in the same Google Cloud project as the OAuth client."
        sys.exit(f"Search Console API error {res.status_code}: {msg}")
    return res.json()


def list_properties(token: str) -> list[dict]:
    return [s for s in _api(token, "GET", "/sites").get("siteEntry", [])
            if s.get("permissionLevel") != "siteUnverifiedUser"]



def fetch_rows(token: str, prop: str, start: str, end: str) -> list[dict]:
    rows: list = []
    while len(rows) < MAX_ROWS:
        page = _api(token, "POST", f"/sites/{quote(prop, safe='')}/searchAnalytics/query", {
            "startDate": start, "endDate": end, "dimensions": ["query", "page"], "type": "web",
            "rowLimit": ROW_LIMIT, "startRow": len(rows)}).get("rows", [])
        rows += page
        if len(page) < ROW_LIMIT:
            break
    return rows


# --- main ---

def _positions(value: str) -> tuple:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*", value)
    if not m or float(m[1]) > float(m[2]):
        raise argparse.ArgumentTypeError("use FROM-TO, e.g. 8-30")
    return (float(m[1]), float(m[2]))


def main():
    logging.getLogger("scrapling").setLevel(logging.WARNING)
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("url", help="the site, e.g. https://example.com (or - with --from-json)")
    p.add_argument("--property", help="Search Console property (sc-domain:example.com or https://example.com/); "
                                      "default: the one that covers the URL")
    p.add_argument("--list-properties", action="store_true", help="list the properties this Google account can read")
    p.add_argument("--days", type=int, default=90, help="days of data (default 90, at most 480)")
    p.add_argument("--min-impressions", type=int, help="ignore queries with fewer (default 10)")
    p.add_argument("--positions", type=_positions, help="weak position range (default 8-30)")
    p.add_argument("--exclude", help="regex of queries to ignore (brand names); the domain name is always ignored")
    p.add_argument("--max-topics", type=int, default=15, help="topics in the prompt (default 15)")
    p.add_argument("--max-pages", type=int, default=200, help=f"pages to crawl (default 200, at most {LOCAL_MAX_PAGES})")
    p.add_argument("--budget", type=float, default=600, help="crawl time limit in seconds (default 600)")
    p.add_argument("--client-secret", default=os.environ.get("SEOFLAG_GSC_CLIENT", str(DEFAULT_CLIENT)),
                   help=f"OAuth client JSON (default {DEFAULT_CLIENT})")
    p.add_argument("--allow-private", action="store_true", help="crawl a dev server on localhost or the LAN")
    p.add_argument("--json", help="save everything (Search Console rows, crawled pages, topics) here")
    p.add_argument("--markdown", help="also save the prompt to this file")
    p.add_argument("--from-json", help="re-analyse an earlier --json result (no sign-in, no crawl)")
    p.add_argument("--briefs", help="page briefs JSON ({briefs:[{topic,url,title,metaDescription,h1,outline,...}]}) to merge")
    a = p.parse_args()
    if not 1 <= a.max_pages <= LOCAL_MAX_PAGES:
        p.error(f"--max-pages must be between 1 and {LOCAL_MAX_PAGES}")
    if not 7 <= a.days <= 480:
        p.error("--days must be between 7 and 480")

    if a.from_json:
        saved = json.loads(Path(a.from_json).read_text())
        if a.positions:
            saved["positions"] = list(a.positions)
        if a.min_impressions is not None:
            saved["minImpressions"] = a.min_impressions
    else:
        url = a.url if re.match(r"^https?://", a.url) else f"https://{a.url}"
        token = access_token(Path(a.client_secret).expanduser())
        props = list_properties(token)
        if a.list_properties:
            for s in props:
                print(f"{s['siteUrl']}  ({s['permissionLevel']})")
            return
        prop = a.property or pick_property(props, url)
        if not prop:
            listed = "\n".join(f"  {s['siteUrl']}" for s in props) or "  (none)"
            sys.exit(f"No Search Console property of this Google account covers {url}. Properties:\n{listed}\n"
                     "Pass one with --property, or add the site in Search Console.")
        end = date.today() - timedelta(days=3)  # the last days are not final yet
        start = end - timedelta(days=a.days - 1)
        print(f"Reading Search Console ({prop}, {start} to {end})…", file=sys.stderr, flush=True)
        rows = fetch_rows(token, prop, start.isoformat(), end.isoformat())
        if not rows:
            sys.exit(f"Search Console has no search data for {prop} in these {a.days} days.")
        if a.allow_private:
            _scan._allow_private_hosts()
            site_crawl.validate_scan_url = _scan._fetch_page.validate_scan_url
        print(f"{len(rows)} query/page rows. Crawling {url} (up to {a.max_pages} pages)…", file=sys.stderr, flush=True)
        crawl = asyncio.run(crawl_pages(url, max_pages=a.max_pages, budget_s=a.budget))
        if not crawl["pages"]:
            print(json.dumps({"ok": False, "url": url, "error": "No page of the site could be fetched."}, indent=2))
            sys.exit(2)
        saved = {"version": 1, "url": url, "property": prop, "startDate": start.isoformat(), "endDate": end.isoformat(),
                 "positions": list(a.positions or (8, 30)),
                 "minImpressions": 10 if a.min_impressions is None else a.min_impressions, "rows": rows, "crawl": crawl}

    exclude = brand_filter(saved["url"], a.exclude)
    result = analyse(aggregate(saved["rows"]), saved["crawl"]["pages"], min_impressions=saved["minImpressions"],
                     positions=tuple(saved["positions"]), exclude=exclude, max_topics=a.max_topics)
    if a.json:
        Path(a.json).write_text(json.dumps({**saved, "result": result}, ensure_ascii=False, indent=2))
    briefs = json.loads(Path(a.briefs).read_text()) if a.briefs else None
    md = to_markdown(saved, result, briefs)
    if a.markdown:
        Path(a.markdown).write_text(md)

    stopped = " (page limit reached)" if saved["crawl"].get("stopped") else ""
    print(f"Content gaps: {result['gapQueries']} queries in {result['topicsTotal']} topics · "
          f"{result['coveredTotal']} weak queries already have a page · {len(saved['rows'])} Search Console rows · "
          f"{saved['crawl']['pagesCrawled']} pages crawled{stopped}")
    for t in result["topics"]:
        kind = "new page" if t["action"] == "new-page" else f"section on {path_of(t['host'])}"
        print(f"  {t['id']:>2}. {t['head']} — {_n(t['impressions'])} impr., pos {t['position']}, {kind}")
    print("\nPROMPT FOR A CODING AGENT (copy/paste-ready):\n")
    print(_scan.fenced(md))


if __name__ == "__main__":
    main()
