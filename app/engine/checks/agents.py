"""AI agents and Bing: two more AI-readiness checks.

AI agents (ChatGPT agent, Claude in Chrome, Gemini in Chrome, Perplexity Comet) act on
a page through its accessibility tree, the same names a screen reader reads. A
button with only an icon or a field with no label is a control the agent cannot
identify. Google's Lighthouse "Agentic browsing" category audits the same thing,
plus WebMCP (tools a page declares for agents), which this check reports as a bonus.

Bing: ChatGPT search, Copilot and DuckDuckGo answer from Bing's index, so a page
robots.txt keeps Bingbot out of is a page they rarely find.
"""
import re

from app.engine.robots import is_path_disallowed
from app.engine.types import CheckResult, PageContext
from app.engine.urls import raw_path

# Unnamed controls: this many, or this share of all controls, fails.
FAIL_UNNAMED = 5
FAIL_SHARE = 0.2
_FIELD_SKIP = {"hidden", "submit", "button", "reset", "image"}
_WEBMCP = re.compile(r"navigator\.modelContext|registerTool\s*\(|provideContext\s*\(", re.I)


def _text(el) -> str:
    return re.sub(r"\s+", " ", el.get_text(" ")).strip()


def _has_aria_name(el, soup) -> bool:
    if (el.get("aria-label") or "").strip() or (el.get("title") or "").strip():
        return True
    ids = (el.get("aria-labelledby") or "").split()
    return any(soup.find(id=i) is not None and _text(soup.find(id=i)) for i in ids)


def _named_content(el) -> bool:
    if _text(el):
        return True
    for img in el.find_all(["img", "svg"]):
        if (img.get("alt") or "").strip() or (img.get("aria-label") or "").strip():
            return True
        title = img.find("title") if img.name == "svg" else None
        if title is not None and _text(title):
            return True
    return False


def _describe(el) -> str:
    if el.name == "a":
        return f"link to {el.get('href', '')[:60]}"
    if el.name == "button" or el.get("type") in ("submit", "button", "image"):
        cls = " ".join(el.get("class") or [])[:40]
        return "button" + (f" .{cls}" if cls else "")
    name = el.get("name") or el.get("id") or el.get("type") or el.name
    return f"{el.name} field “{name}”"


def unnamed_controls(soup) -> tuple[list[str], int]:
    """(descriptions of controls without an accessible name, number of controls)."""
    unnamed: list[str] = []
    total = 0
    labelled_ids = {lab.get("for") for lab in soup.find_all("label") if lab.get("for")}
    for el in soup.select("a[href], button, [role=button], input, select, textarea"):
        if el.find_parent(attrs={"aria-hidden": "true"}) is not None or el.get("aria-hidden") == "true":
            continue
        kind = (el.get("type") or "").lower()
        if el.name == "input" and kind == "hidden":
            continue
        total += 1
        if _has_aria_name(el, soup):
            continue
        if el.name in ("a", "button") or el.get("role") == "button":
            if not _named_content(el):
                unnamed.append(_describe(el))
            continue
        if el.name == "input" and kind in ("submit", "button", "reset"):
            if not (el.get("value") or "").strip() and kind != "submit" and kind != "reset":
                unnamed.append(_describe(el))
            continue
        if el.name == "input" and kind == "image":
            if not (el.get("alt") or "").strip():
                unnamed.append(_describe(el))
            continue
        if el.name == "input" and kind in _FIELD_SKIP:
            continue
        if (el.get("id") and el["id"] in labelled_ids) or el.find_parent("label") is not None:
            continue
        if (el.get("placeholder") or "").strip():
            continue
        unnamed.append(_describe(el))
    return unnamed, total


def has_webmcp(soup) -> bool:
    if soup.select_one("form[toolname]") is not None:
        return True
    return any(_WEBMCP.search(s.string or "") for s in soup.find_all("script") if not s.get("src"))


def check_agent_readiness(ctx: PageContext) -> CheckResult:
    base = {"id": "agent-readiness", "name": "AI agent readiness", "tier": "free", "group": "ai", "weight": 1}
    unnamed, total = unnamed_controls(ctx.soup)
    webmcp = has_webmcp(ctx.soup)
    bonus = " The page also declares WebMCP tools, so agents can call its actions directly." if webmcp else ""
    if unnamed:
        shown = "; ".join(list(dict.fromkeys(unnamed))[:5]) + (f" and {len(unnamed) - 5} more" if len(unnamed) > 5 else "")
        failing = len(unnamed) >= FAIL_UNNAMED and len(unnamed) >= total * FAIL_SHARE
        return {**base, "status": "fail" if failing else "warn",
                "value": f"{len(unnamed)} of {total} controls have no name" + (" · WebMCP" if webmcp else ""),
                "explanation": "AI agents that browse for people (ChatGPT agent, Gemini and Claude in Chrome) find buttons, links and form "
                               f"fields by their accessible name, as screen readers do. These have none: {shown}. An agent cannot tell "
                               "what they do, so it may not book, buy or contact you." + bonus,
                "fix": "Give every icon-only button and link an aria-label (aria-label=\"Open menu\"), every image link an alt text, "
                       "and every form field a <label for=\"id\">. Visible text is the best name."}
    return {**base, "status": "pass", "value": f"all {total} controls named" + (" · WebMCP" if webmcp else ""),
            "explanation": "Every button, link and form field has a name that AI agents and screen readers can read." + bonus,
            "fix": "No change needed." if webmcp else "No change needed. Next step: declare WebMCP tools for key actions (booking, search, contact)."}


def check_bing_access(ctx: PageContext) -> CheckResult:
    base = {"id": "bing-access", "name": "Bing access (ChatGPT search, Copilot)", "tier": "free", "group": "ai", "weight": 2}
    path = raw_path(ctx.final_url)
    blocked = bool(ctx.robots_txt) and is_path_disallowed(ctx.robots_txt, path, "bingbot")
    meta = " ".join((m.get("content") or "") for m in ctx.soup.select('meta[name="bingbot" i]')).lower()
    verified = ctx.soup.select_one('meta[name="msvalidate.01" i]') is not None
    if blocked or "noindex" in meta:
        why = "robots.txt blocks Bingbot from this page" if blocked else "a bingbot meta tag says noindex"
        return {**base, "status": "fail", "value": why,
                "explanation": f"{why[0].upper()}{why[1:]}. ChatGPT search, Microsoft Copilot and DuckDuckGo answer from Bing's index, "
                               "so the page is unlikely to appear there.",
                "fix": "Remove the Disallow for Bingbot (or the * group rule covering this path) and any noindex aimed at bingbot."}
    tip = ("A Bing Webmaster Tools verification tag is present." if verified else
           "Tip: add the site to Bing Webmaster Tools (import from Google Search Console takes a minute), submit the sitemap and "
           "turn on IndexNow, so ChatGPT search sees new pages within hours.")
    return {**base, "status": "pass", "value": "Bingbot allowed" + (" · Bing verified" if verified else ""),
            "explanation": "Bingbot may crawl this page. ChatGPT search, Copilot and DuckDuckGo answer from Bing's index. " + tip,
            "fix": "No change needed." if verified else "Optional: verify the site in Bing Webmaster Tools and enable IndexNow."}
