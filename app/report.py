"""Shapes a scan row into what a viewer may see, and the Markdown brief for a coding assistant."""
from datetime import datetime
from typing import Optional
from urllib.parse import urlsplit

from app.psi_guidance import METRIC_GUIDES, describe_item_waste, format_savings, metric_value, score_band
from app.share_preview import resolve_share_cards


def _public_psi(psi):
    """The performance data as the report shows it: the vendor's documentation links
    would reveal where the numbers come from, which is not disclosed."""
    if not isinstance(psi, dict):
        return psi
    out = dict(psi)
    if isinstance(out.get("opportunities"), list):
        out["opportunities"] = [{k: v for k, v in o.items() if k != "learnMoreUrl"} for o in out["opportunities"] if isinstance(o, dict)]
    return out


def shape_report(row: dict, unlocked: bool) -> dict:
    results = row.get("results") or []
    checks = [r if unlocked or r["tier"] == "free"
              else {"id": r["id"], "name": r["name"], "tier": "paid", "status": r["status"], "locked": True}
              for r in results]
    fixes = row.get("fixes")
    extract = row.get("page_extract")
    is_error_fixes = isinstance(fixes, dict) and "error" in fixes
    visibility = row.get("visibility")
    visibility_status = row.get("visibility_status", "none")
    is_error_visibility = isinstance(visibility, dict) and "error" in visibility
    return {
        "id": row["id"], "url": row["url"], "status": row["status"], "errorCode": row.get("error_code"),
        "score": row.get("score"), "createdAt": row["created_at"], "unlocked": unlocked,
        "rescanOf": row.get("rescan_of"),
        "psiStatus": row.get("psi_status", "none"), "psiStartedAt": row.get("psi_started_at"),
        "psi": _public_psi(row.get("psi_results")) if unlocked else None,
        "checks": checks,
        "hasExtract": extract is not None,
        # How the link looks when shared: free for every viewer. The extract itself never leaves the server.
        "share": resolve_share_cards(extract) if extract else None,
        "fixesStatus": row.get("fixes_status", "none"), "fixesStartedAt": row.get("fixes_started_at"),
        "fixesError": fixes["error"] if row.get("fixes_status") == "error" and is_error_fixes else None,
        "siteStatus": row.get("site_status", "none"), "siteStartedAt": row.get("site_started_at"),
        "site": row.get("site_results") if unlocked and row.get("site_status") == "complete" else None,
        # Search Console content gaps: the buyer's own Google data, so nothing of it shows when locked.
        "gscStatus": row.get("gsc_status", "none"), "gscStartedAt": row.get("gsc_started_at"),
        "gscError": row.get("gsc_error") if row.get("gsc_status") == "error" else None,
        "gscChoices": row.get("gsc_choices") if unlocked and row.get("gsc_status") == "choose" else None,
        "gsc": row.get("gsc_results") if unlocked and row.get("gsc_status") == "complete" else None,
        "fixes": fixes if unlocked and row.get("fixes_status") == "complete" and fixes and not is_error_fixes else None,
        "visibilityStatus": visibility_status, "visibilityStartedAt": row.get("visibility_started_at"),
        "visibilityError": visibility["error"] if visibility_status == "error" and is_error_visibility else None,
        "visibility": visibility if unlocked and visibility_status == "complete" and visibility and not is_error_visibility else None,
    }


def _fence(code: str) -> str:
    """A code fence longer than any backtick run inside the snippet."""
    longest = 0
    run = 0
    for ch in code:
        run = run + 1 if ch == "`" else 0
        longest = max(longest, run)
    return "`" * max(3, longest + 1)


def build_report_markdown(view: dict) -> str:
    full = [c for c in view["checks"] if not c.get("locked")]
    tasks = [c for c in full if c["status"] != "pass"]
    passing = [c for c in full if c["status"] == "pass"]
    scanned = view["createdAt"][:10]
    fixes = view.get("fixes")
    lines: list[str] = [f"# SEO fixes for {view['url']}", "", f"SEOFlag report · scanned {scanned} · SEO score: {view.get('score') or 0}/100", ""]
    if fixes and fixes.get("keyword"):
        lines += [f"Target keyword: {fixes['keyword']}", ""]
    if view.get("fixesStatus") == "error":
        lines += ["Written fixes could not be generated for this report; the fixes below are the general guidance.", ""]
    elif view.get("fixesStatus") in ("none", "pending"):
        lines += ["Written fixes were still being generated when this was exported; re-export for them.", ""]
    lines += [f"You are helping fix on-page SEO issues on the page at {view['url']}. Apply the fixes below in the codebase that renders this page. "
              "Each task states what was found, why it matters, and the concrete change to make. Keep the existing content and design; "
              'change only what each task calls for. Do not touch anything listed under "Already passing".', ""]
    lines += ["## Tasks", ""]
    if not tasks:
        lines += ["No failed or warning checks — the on-page fundamentals are in place.", ""]
    for i, c in enumerate(tasks, 1):
        lines += [f"### {i}. {c['name']} — {c['status'].upper()}", "", f"**Found:** {c['value']}",
                  f"**Why it matters:** {c['explanation']}", f"**Fix:** {c['fix']}"]
        written = next((f for f in (fixes or {}).get("fixes", []) if f["checkId"] == c["id"]), None)
        if written:
            lines.append(f"**Use this:** {written['summary']}")
            for s in written["snippets"]:
                fence = _fence(s["code"])
                lines += ["", f"{s['label']}:", "", fence + s["language"], s["code"], fence]
        lines.append("")
    if view.get("psi"):
        lines += _performance(view["psi"])
    if view.get("visibility"):
        lines += _visibility(view["visibility"])
    if view.get("site"):
        lines += _site(view["site"])
    lines += ["## Already passing (do not change)", ""]
    lines += [f"- {c['name']} — {c['value']}" for c in passing]
    lines += ["", "Generated by SEOFlag (https://seoflag.com). Re-scan the page after the changes to confirm the score.", ""]
    return "\n".join(lines)


def _performance(psi: dict) -> list[str]:
    band = score_band(psi["performanceScore"])
    lines = ["## Performance (mobile)", "",
             f"Performance score: {psi['performanceScore']}/100 ({band['label']}). {band['summary']}", "", "Core Web Vitals:"]
    for g in METRIC_GUIDES:
        display, rating = metric_value(psi, g["key"])
        lines.append(f"- {g['short']}: {display}{f' ({rating})' if rating else ''} — {g['measures']} Thresholds: {g['thresholds']}")
    lines.append("")
    opportunities = psi.get("opportunities") or []
    if opportunities:
        lines.append("What to fix first (largest saving first):")
        for o in opportunities:
            savings = format_savings(o["savingsMs"])
            lines.append(f"- {o['title']}{f' ({savings})' if savings else ''}: {o['description']}")
            for item in o.get("items") or []:
                waste = describe_item_waste(item)
                lines.append(f"  - {item['url']}{f' — {waste}' if waste else ''}")
        lines.append("")
    for g in METRIC_GUIDES:
        _, rating = metric_value(psi, g["key"])
        if rating and rating != "good":
            lines.append(f"Typical fixes for {g['short']}:")
            lines += [f"- {f}" for f in g["fixes"]]
            lines.append("")
    return lines


def _visibility(v: dict) -> list[str]:
    names = {e["id"]: e["name"] for e in v["engines"]}
    lines = ["## AI visibility", "",
             f"Asked {', '.join(names.values())} {len(v['queries'])} questions a customer might ask, without naming the site. "
             f"Visibility: {v['score'] if v['score'] is not None else 'n/a'}% of answers mention or cite {v['domain']}.", ""]
    for qi, q in enumerate(v["queries"]):
        lines.append(f"- \"{q}\"")
        for r in (r for r in v["results"] if r["query"] == qi):
            if r["status"] != "ok":
                lines.append(f"  - {names.get(r['engine'], r['engine'])}: no answer")
                continue
            found = "mentioned" if r["mentioned"] else "not mentioned"
            if r["position"]:
                found += f" (#{r['position']} of {r['recommendedCount']})"
            lines.append(f"  - {names.get(r['engine'], r['engine'])}: {found}{', cited' if r['cited'] else ''}")
    lines.append("")
    if v.get("competitors"):
        lines.append("Recommended instead: " + ", ".join(f"{c['name']} ({c['answers']})" for c in v["competitors"][:5]))
        lines.append("")
    if v.get("citedDomains"):
        lines.append("Sources the assistants used: " + ", ".join(d["domain"] for d in v["citedDomains"][:5]))
        lines.append("")
    return lines


def _site(site: dict) -> list[str]:
    stopped = {"page_limit": f" (stopped at the {site['maxPages']}-page limit)", "time_limit": " (stopped at the time limit)"}.get(site.get("stopped") or "", "")
    lines = ["## Site-wide issues", "",
             f"Full-site scan of {site['startUrl']}: {site['pagesCrawled']} pages crawled{stopped}, "
             f"{site['healthyPages']} of {site['htmlPages']} pages without issues. These problems repeat across pages, "
             "so they usually come from a shared template: fix the template, not each page.", ""]
    if not site["issues"]:
        lines += ["No site-wide issues found.", ""]
    for i in site["issues"]:
        lines += [f"### {i['name']} — {i['severity'].upper()} ({i['count']} pages)", "",
                  f"**Why it matters:** {i['explanation']}", f"**Fix:** {i['fix']}", "", "Examples:"]
        for ex in i["examples"]:
            lines.append(f"- {ex['label']}: " + ", ".join(ex["urls"]))
        lines.append("")
    return lines


def export_filename(view: dict) -> str:
    import re
    host = urlsplit(view["url"]).hostname or "page"
    return f"seoflag-{re.sub(r'[^a-z0-9.-]', '', host, flags=re.I)}-{view['createdAt'][:10]}.md"
