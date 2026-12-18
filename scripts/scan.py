"""SEOFlag, run locally: the same 40 checks (35 SEO + 5 AI readiness), score and
Markdown brief as the paid report, plus (optionally) mobile performance.

It imports the production analyzer from this repository (app/engine), so a local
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

from app.engine import fetch_page as _fetch_page, run_scan as _run_scan, script_probe as _script_probe, share_image as _share_image  # noqa: E402
from app.engine.fetcher import ScraplingFetcher  # noqa: E402
from app.engine.score import compute_score  # noqa: E402
from app.engine.types import ScanError  # noqa: E402
from app.engine.urls import parse_url  # noqa: E402
from app.psi import fetch_psi_results  # noqa: E402
from app import report as _report  # noqa: E402
from app.report import build_report_markdown  # noqa: E402


_ALLOW_PRIVATE = False  # set by --allow-private; the fetcher's connection guard follows it


def _allow_private_hosts():
    """For scanning a dev server (localhost, LAN). Replaces the SSRF guard, which
    exists to protect the hosted service, with a plain scheme check."""
    global _ALLOW_PRIVATE
    _ALLOW_PRIVATE = True
    async def permissive(value, resolve_ips=None):
        trimmed = value.strip()
        url = parse_url(trimmed if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", trimmed) else f"http://{trimmed}")
        if url.scheme not in ("http", "https"):
            raise ScanError("invalid_url", "Only http and https URLs can be scanned.")
        return url
    for mod in (_fetch_page, _run_scan, _share_image, _script_probe):
        mod.validate_scan_url = permissive


async def scan(url: str, *, psi: bool) -> dict:
    created = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    async with ScraplingFetcher(allow_private=_ALLOW_PRIVATE) as fetcher:
        try:
            outcome = await _run_scan.run_scan(url, fetcher)
        except ScanError as e:
            return {"ok": False, "url": url, "errorCode": e.code, "error": e.message}
    # The AI-readiness checks run in the engine (app/engine/checks/ai.py) and count in the score;
    # here they are also shown as their own section with their own sub-score.
    ai = [c for c in outcome.results if c.get("group") == "ai"]
    seo = [c for c in outcome.results if c.get("group") != "ai"]
    ai_score = compute_score(ai)

    report = {"ok": True, "url": url, "finalUrl": outcome.final_url, "createdAt": created,
              "score": outcome.score, "checks": seo, "aiScore": ai_score, "aiChecks": ai,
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
