"""SEOFlag, run locally: the same 19 checks, score and Markdown brief as the paid
report, plus AI-readiness checks and (optionally) mobile performance.

It imports the production analyzer shipped in this repository (app/engine), so a local
scan and a seoflag.com scan always agree. Nothing here needs an account, a card,
Firestore, Stripe or Gemini: the written fixes are left to the Claude Code
session that runs this script (see ../SKILL.md).

    python scan.py https://example.com [--keyword "..."] [--psi] [--allow-private]
                   [--json out.json] [--markdown out.md]
"""
import argparse
import asyncio
import json
import logging
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path


def _backend_root() -> Path:
    """The folder holding app/engine: $SEOFLAG_BACKEND, else the repository this script sits in."""
    env = os.environ.get("SEOFLAG_BACKEND")
    candidates = [Path(env).expanduser()] if env else []
    here = Path(__file__).resolve()
    candidates += list(here.parents)
    for c in candidates:
        if (c / "app" / "engine" / "run_scan.py").is_file():
            return c
    sys.exit("Could not find app/engine next to this script. Set SEOFLAG_BACKEND to the folder that holds app/.")


sys.path.insert(0, str(_backend_root()))

import httpx  # noqa: E402

from app.engine import fetch_page as _fetch_page, run_scan as _run_scan, share_image as _share_image  # noqa: E402
from app.engine.fetcher import ScraplingFetcher  # noqa: E402
from app.engine.robots import is_path_disallowed  # noqa: E402
from app.engine.types import ScanError  # noqa: E402
from app.engine.urls import origin, parse_url, raw_path  # noqa: E402
from app.psi import fetch_psi_results  # noqa: E402
from app import report as _report  # noqa: E402
from app.report import build_report_markdown  # noqa: E402

# The crawlers behind AI search and assistants.
AI_CRAWLERS = [
    ("GPTBot", "OpenAI", "training data for ChatGPT models"),
    ("OAI-SearchBot", "OpenAI", "ChatGPT search results"),
    ("ChatGPT-User", "OpenAI", "pages ChatGPT opens for a user"),
    ("ClaudeBot", "Anthropic", "training data for Claude"),
    ("Claude-SearchBot", "Anthropic", "Claude search results"),
    ("Claude-User", "Anthropic", "pages Claude opens for a user"),
    ("PerplexityBot", "Perplexity", "Perplexity search index"),
    ("Perplexity-User", "Perplexity", "pages Perplexity opens for a user"),
    ("Google-Extended", "Google", "Gemini and Vertex AI grounding"),
    ("Applebot-Extended", "Apple", "Apple Intelligence"),
    ("CCBot", "Common Crawl", "an open dataset many models train on"),
]
AI_WEIGHT = {"ai-crawlers": 3, "llms-txt": 1, "ai-snippet-directives": 2}


def _allow_private_hosts():
    """For scanning a dev server (localhost, LAN). Replaces the SSRF guard, which
    exists to protect the hosted service, with a plain scheme check."""
    async def permissive(value, resolve_ips=None):
        trimmed = value.strip()
        url = parse_url(trimmed if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", trimmed) else f"http://{trimmed}")
        if url.scheme not in ("http", "https"):
            raise ScanError("invalid_url", "Only http and https URLs can be scanned.")
        return url
    for mod in (_fetch_page, _run_scan, _share_image):
        mod.validate_scan_url = permissive


async def _get_text(fetcher, url: str):
    try:
        res = await fetcher.get(url, timeout_s=5.0, max_bytes=512 * 1024)
    except Exception:  # noqa: BLE001 — unreachable means "not there" for these probes
        return None, None
    return res.status, res


def _ai_checks(final_url: httpx.URL, robots_txt, headers: dict, html_meta: str, llms) -> list[dict]:
    path = raw_path(final_url)
    blocked = [name for name, _, _ in AI_CRAWLERS if robots_txt and is_path_disallowed(robots_txt, path, name)]
    named = [name for name, _, _ in AI_CRAWLERS
             if robots_txt and re.search(rf"^\s*user-agent\s*:\s*{re.escape(name)}\s*$", robots_txt, re.I | re.M)]
    base = {"id": "ai-crawlers", "name": "AI crawler access", "tier": "ai", "weight": AI_WEIGHT["ai-crawlers"]}
    if blocked:
        detail = "; ".join(f"{n} ({o}: {w})" for n, o, w in AI_CRAWLERS if n in blocked)
        crawlers = {"status": "fail" if len(blocked) >= 4 else "warn",
                    "value": f"{len(blocked)}/{len(AI_CRAWLERS)} blocked: {', '.join(blocked)}",
                    "explanation": f"robots.txt stops these AI crawlers from reading this page: {detail}. "
                                   "A page the assistants cannot read is a page they cannot quote or recommend.",
                    "fix": "In robots.txt add a group per crawler you want, e.g. \"User-agent: OAI-SearchBot\" + \"Allow: /\", "
                           "and remove the Disallow rules that cover this path. Keep training bots blocked only if that is a deliberate choice."}
    else:
        crawlers = {"status": "pass", "value": f"all {len(AI_CRAWLERS)} allowed" + (f" ({len(named)} named explicitly)" if named else ""),
                    "explanation": "No AI search or assistant crawler is blocked from this page by robots.txt.",
                    "fix": "No change needed." if named else
                    "Optional: name the AI crawlers in robots.txt with explicit Allow groups so the welcome is not only implied by '*'."}
    out = [{**base, **crawlers}]

    status, res = llms
    base = {"id": "llms-txt", "name": "llms.txt", "tier": "ai", "weight": AI_WEIGHT["llms-txt"]}
    text = res.body.decode("utf-8", errors="replace") if res is not None and status and 200 <= status < 300 else ""
    ctype = res.headers.get("content-type", "") if res is not None else ""
    if text and "html" not in ctype and text.lstrip().startswith("#"):
        out.append({**base, "status": "pass", "value": f"present ({len(text)} chars)",
                    "explanation": "/llms.txt gives AI assistants a plain-Markdown brief of the site (https://llmstxt.org).",
                    "fix": "No change needed. Keep it in step with pricing and product facts."})
    else:
        why = "not found" if not text else "not a Markdown file"
        out.append({**base, "status": "warn", "value": why,
                    "explanation": "No usable /llms.txt. It is a cheap way to tell assistants, in your own words, what the site is, who it is for and which pages matter.",
                    "fix": "Serve /llms.txt as text/plain Markdown: '# Site name', a '> one-line summary', then sections with links to key pages, pricing and FAQ."})

    xrt = str(headers.get("x-robots-tag", "")).lower()
    directives = f"{html_meta.lower()} {xrt}"
    restrictive = [d for d in ("noindex", "nosnippet", "noai", "noimageai", "max-snippet:0") if d in directives]
    base = {"id": "ai-snippet-directives", "name": "AI snippet directives", "tier": "ai", "weight": AI_WEIGHT["ai-snippet-directives"]}
    if restrictive:
        out.append({**base, "status": "fail", "value": ", ".join(restrictive),
                    "explanation": "Meta robots or the X-Robots-Tag header tell search and AI systems not to show or reuse this page's text, so it cannot appear in AI answers.",
                    "fix": "Remove " + ", ".join(restrictive) + " from the meta robots tag and the X-Robots-Tag header unless the page must stay out of results."})
    else:
        out.append({**base, "status": "pass", "value": "none restrictive",
                    "explanation": "Nothing in meta robots or X-Robots-Tag stops search or AI systems from quoting this page.",
                    "fix": "No change needed."})
    return out


async def scan(url: str, *, psi: bool) -> dict:
    created = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    async with ScraplingFetcher() as fetcher:
        captured = {}
        real_build = _fetch_page.build_page_context

        async def build_and_keep(*a, **kw):
            ctx = await real_build(*a, **kw)
            captured["ctx"] = ctx
            return ctx
        _run_scan.build_page_context = build_and_keep
        try:
            outcome = await _run_scan.run_scan(url, fetcher)
        except ScanError as e:
            return {"ok": False, "url": url, "errorCode": e.code, "error": e.message}
        ctx = captured["ctx"]
        llms = await _get_text(fetcher, f"{origin(ctx.final_url)}/llms.txt")

    meta = ctx.soup.select_one('head meta[name="robots"]')
    ai = _ai_checks(ctx.final_url, ctx.robots_txt, {k.lower(): v for k, v in ctx.headers.items()},
                    (meta.get("content") or "") if meta else "", llms)
    ai_total = sum(c["weight"] for c in ai)
    ai_score = round(sum(c["weight"] * {"pass": 1, "warn": 0.5, "fail": 0}[c["status"]] for c in ai) / ai_total * 100)

    report = {"ok": True, "url": url, "finalUrl": outcome.final_url, "createdAt": created,
              "score": outcome.score, "checks": outcome.results, "aiScore": ai_score, "aiChecks": ai,
              "extract": outcome.extract, "psi": None, "psiError": None}
    if psi:
        key = os.environ.get("PSI_API_KEY", "")
        try:
            # A key is free from Google Cloud and only raises the quota; without one the API still answers, slower to throttle.
            report["psi"] = await asyncio.to_thread(_psi_call, outcome.final_url, key)
        except Exception as e:  # noqa: BLE001
            report["psiError"] = f"{e}. Without PSI_API_KEY Google allows only a few runs; add a free key or retry later."
    return report


def _psi_call(url: str, key: str) -> dict:
    if key:
        return fetch_psi_results(url, key)
    # app.psi always sends key=; a keyless call must leave it out entirely.
    from app.psi import PSI_ENDPOINT, parse_psi_response
    res = httpx.get(PSI_ENDPOINT, params={"url": url, "strategy": "mobile", "category": "PERFORMANCE"}, timeout=120)
    if not res.is_success:
        raise RuntimeError(f"PageSpeed API returned {res.status_code}")
    return parse_psi_response(res.json())


SITE_INTRO = ("This report also covers the whole site: the tasks under \"Site-wide issues\" repeat across the pages listed "
              "with them and usually come from a shared template or layout, so fix them there, then check each listed page.")


def _site_with_fixes(site: dict, fixes) -> list[str]:
    """The paid report's site-wide section, with the fixes written for a site issue (checkId = issue id) under it."""
    written = {f["checkId"]: f for f in (fixes or {}).get("fixes", [])}
    names = {f"### {i['name']} — ": i["id"] for i in site["issues"]}
    out, pending = [], None
    for line in _report._site(site):
        heading = next((iid for prefix, iid in names.items() if line.startswith(prefix)), None)
        if heading is not None or line.startswith("## "):
            pending = heading
        elif line == "" and pending and out and out[-1].startswith("- "):
            out += _written(written.get(pending))
            pending = None
        out.append(line)
    return out


def _written(fix) -> list[str]:
    if not fix:
        return []
    lines = [f"**Use this:** {fix['summary']}"]
    for sn in fix.get("snippets") or []:
        fence = _report._fence(sn["code"])
        lines += ["", f"{sn['label']}:", "", fence + sn["language"], sn["code"], fence]
    return lines


def to_markdown(report: dict, fixes: dict = None, site: dict = None) -> str:
    """The same Markdown prompt for a coding agent as the website's export (app/report.py),
    with the AI-readiness checks and, after a full-site scan, the site-wide issues added."""
    view = {"url": report["finalUrl"], "createdAt": report["createdAt"], "score": report["score"],
            "checks": report["checks"], "psi": report["psi"], "fixes": fixes,
            "fixesStatus": "complete" if fixes else "local"}
    md = build_report_markdown(view)
    md = md.replace("Generated by SEOFlag (https://seoflag.com).", "Generated by SEOFlag local scan.")
    if site:
        md = md.replace("\n## Tasks\n", f"\n{SITE_INTRO}\n\n## Tasks\n", 1)
    ai = [f"## AI readiness — {report['aiScore']}/100", "",
          "Whether AI search and assistants (ChatGPT, Claude, Perplexity, Gemini) can read, quote and recommend this page.", ""]
    written = {f["checkId"]: f for f in (fixes or {}).get("fixes", [])}
    for c in report["aiChecks"]:
        ai += [f"- **{c['name']} — {c['status'].upper()}**: {c['value']}. {c['explanation']}"
               + ("" if c["status"] == "pass" else f" **Fix:** {c['fix']}")]
        if c["status"] != "pass" and c["id"] in written:
            ai += [""] + _written(written[c["id"]]) + [""]
    ai.append("")
    if report.get("psiError"):
        ai += [f"Performance was not measured: {report['psiError']}", ""]
    if site:
        ai += _site_with_fixes(site, fixes)
    marker = "## Already passing (do not change)"
    return md.replace(marker, "\n".join(ai) + "\n" + marker, 1)


def fenced(md: str) -> str:
    """The prompt as one copy/paste-ready block: a fence longer than any backtick run inside it."""
    fence = _report._fence(md)
    fence = fence if len(fence) > 3 else "````"
    return f"{fence}markdown\n{md.rstrip()}\n{fence}"


def main():
    logging.getLogger("scrapling").setLevel(logging.WARNING)  # one INFO line per request otherwise
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("url")
    p.add_argument("--psi", action="store_true", help="also measure mobile performance and Core Web Vitals (Google PageSpeed, free)")
    p.add_argument("--allow-private", action="store_true", help="allow localhost and LAN addresses (a dev server)")
    p.add_argument("--json", help="write the full result (checks, AI checks, page extract, performance) here")
    p.add_argument("--markdown", help="also save the Markdown prompt for a coding agent to this file")
    p.add_argument("--fixes", help="a fixes JSON ({fixes:[{checkId,summary,snippets}]}) to merge into the Markdown; use with --from-json")
    p.add_argument("--from-json", help="re-render the Markdown from an earlier --json result instead of scanning")
    p.add_argument("--keyword", help="target keyword, recorded for the written fixes")
    a = p.parse_args()

    if a.from_json:
        report = json.loads(Path(a.from_json).read_text())
    else:
        if a.allow_private:
            _allow_private_hosts()
        report = asyncio.run(scan(a.url, psi=a.psi))
        report["keyword"] = a.keyword
    if not report["ok"]:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        sys.exit(2)
    fixes = json.loads(Path(a.fixes).read_text()) if a.fixes else None
    if fixes is not None and report.get("keyword") and "keyword" not in fixes:
        fixes["keyword"] = report["keyword"]
    if a.json:
        Path(a.json).write_text(json.dumps(report, ensure_ascii=False, indent=2))
    md = to_markdown(report, fixes)
    if a.markdown:
        Path(a.markdown).write_text(md)

    print(f"SEO score: {report['score']}/100 · AI readiness: {report['aiScore']}/100"
          + (f" · Performance: {report['psi']['performanceScore']}/100" if report.get("psi") else ""))
    for c in report["checks"] + report["aiChecks"]:
        mark = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}[c["status"]]
        print(f"  {mark}  {c['name']}: {c['value']}")
    if report.get("psiError"):
        print(f"  Performance not measured: {report['psiError']}")
    print("\nPROMPT FOR A CODING AGENT (copy/paste-ready, same format as the website's export):\n")
    print(fenced(md))


if __name__ == "__main__":
    main()
