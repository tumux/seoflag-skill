"""AI readiness: can AI search and assistants (ChatGPT, Claude, Perplexity, Gemini)
read, quote and recommend this page?

Three checks, all free and all part of the 0-100 score: robots.txt access for the
AI crawlers (weight 3, as heavy as a noindex, because a page they may not read is a
page they cannot recommend), the snippet directives that forbid quoting (weight 2),
and /llms.txt (weight 1: a cheap brief, not yet read by every assistant).
Ported from the local skill (.claude/skills/seoflag/scripts/scan.py), which now uses
these functions.
"""
import re

from app.engine.robots import is_path_disallowed
from app.engine.types import CheckResult, PageContext
from app.engine.urls import raw_path

# The crawlers behind AI search and assistants: (user agent, operator, what it is for).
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
# Blocking this many or more is a fail; fewer is a warning (often a deliberate training opt-out).
FAIL_BLOCKED = 4
# Meta noindex is already the meta-robots check; only the header form of it counts here.
_RESTRICTIVE = ("nosnippet", "noai", "noimageai", "max-snippet:0")


def check_ai_crawlers(ctx: PageContext) -> CheckResult:
    base = {"id": "ai-crawlers", "name": "AI crawler access", "tier": "free", "group": "ai", "weight": 3}
    robots = ctx.robots_txt
    path = raw_path(ctx.final_url)
    blocked = [name for name, _, _ in AI_CRAWLERS if robots and is_path_disallowed(robots, path, name)]
    if blocked:
        detail = "; ".join(f"{n} ({o}: {w})" for n, o, w in AI_CRAWLERS if n in blocked)
        return {**base, "status": "fail" if len(blocked) >= FAIL_BLOCKED else "warn",
                "value": f"{len(blocked)}/{len(AI_CRAWLERS)} blocked: {', '.join(blocked)}",
                "explanation": f"robots.txt stops these AI crawlers from reading this page: {detail}. "
                               "A page the assistants cannot read is a page they cannot quote or recommend.",
                "fix": "In robots.txt remove the Disallow rules that cover this path for the crawlers you want, or give each one "
                       "its own group (e.g. \"User-agent: OAI-SearchBot\" + \"Allow: /\"). A named group replaces the * group for "
                       "that crawler, so repeat any private paths there. Keep training bots blocked only if that is a deliberate choice."}
    named = [name for name, _, _ in AI_CRAWLERS
             if robots and re.search(rf"^\s*user-agent\s*:\s*{re.escape(name)}\s*$", robots, re.I | re.M)]
    return {**base, "status": "pass",
            "value": f"all {len(AI_CRAWLERS)} allowed" + (f" ({len(named)} named explicitly)" if named else ""),
            "explanation": "No AI search or assistant crawler is blocked from this page by robots.txt.",
            "fix": "No change needed."}


def check_ai_snippet_directives(ctx: PageContext) -> CheckResult:
    base = {"id": "ai-snippet-directives", "name": "AI snippet directives", "tier": "free", "group": "ai", "weight": 2}
    meta = " ".join((el.get("content") or "") for el in ctx.soup.select('head meta[name="robots"], head meta[name="googlebot"]')).lower()
    header = str({k.lower(): v for k, v in ctx.headers.items()}.get("x-robots-tag", "")).lower()
    found = [d for d in _RESTRICTIVE if d in meta or d in header]
    if "noindex" in header:
        found.insert(0, "noindex (X-Robots-Tag header)")
    if found:
        return {**base, "status": "fail", "value": ", ".join(found),
                "explanation": "The meta robots tag or the X-Robots-Tag header tells search and AI systems not to show or reuse "
                               "this page's text, so it cannot appear in AI answers.",
                "fix": "Remove " + ", ".join(found) + " from the meta robots tag and the X-Robots-Tag header unless the page must stay out of results."}
    return {**base, "status": "pass", "value": "none restrictive",
            "explanation": "Nothing in meta robots or X-Robots-Tag stops search or AI systems from quoting this page.",
            "fix": "No change needed."}


def check_llms_txt(ctx: PageContext) -> CheckResult:
    base = {"id": "llms-txt", "name": "llms.txt", "tier": "free", "group": "ai", "weight": 1}
    text = ctx.llms_txt
    if text and text.lstrip().startswith("#"):
        return {**base, "status": "pass", "value": f"present ({len(text)} chars)",
                "explanation": "/llms.txt gives AI assistants a plain-Markdown brief of the site (llmstxt.org).",
                "fix": "No change needed. Keep it in step with prices and product facts."}
    return {**base, "status": "warn", "value": "not a Markdown file" if text else "not found",
            "explanation": "No usable /llms.txt. It is a cheap way to tell AI assistants, in your own words, what the site is, "
                           "who it is for and which pages matter.",
            "fix": "Serve /llms.txt as plain-text Markdown: \"# Site name\", a \"> one-line summary\", then sections with links "
                   "to the key pages, prices and FAQ."}
