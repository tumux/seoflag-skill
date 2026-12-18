import copy
import re

from app.engine.score import js_round
from app.engine.types import CheckResult, PageContext
from app.engine.urls import parse_url


def body_text(ctx: PageContext) -> str:
    body = ctx.soup.body
    if body is None:
        return ""
    clone = copy.copy(body)
    for el in clone.select("script, style, noscript, template"):
        el.decompose()
    return re.sub(r"\s+", " ", clone.get_text()).strip()


def check_word_count(ctx: PageContext) -> CheckResult:
    words = len([w for w in body_text(ctx).split(" ") if w])
    status = "pass" if words >= 300 else "warn" if words >= 150 else "fail"
    return {"id": "word-count", "name": "Content length", "tier": "paid", "weight": 2, "status": status,
            "value": f"{words} words",
            "explanation": f"The page has {words} words of visible text — enough substance to rank for its topic." if status == "pass"
            else f"Only {words} words of visible text. Thin pages struggle to rank because they answer little.",
            "fix": "No change needed." if status == "pass"
            else "Expand the page to 300+ words of genuinely useful content covering the topic (not filler)."}


def check_text_html_ratio(ctx: PageContext) -> CheckResult:
    pct = js_round(len(body_text(ctx)) / (len(ctx.html) or 1) * 100)
    status = "pass" if pct >= 10 else "warn" if pct >= 5 else "fail"
    return {"id": "text-html-ratio", "name": "Text-to-HTML ratio", "tier": "paid", "weight": 1, "status": status,
            "value": f"{pct}%",
            "explanation": f"Visible text is {pct}% of the HTML — a healthy content-to-markup balance." if status == "pass"
            else f"Visible text is only {pct}% of the HTML. Heavy markup/scripts relative to content can indicate bloat and slow parsing.",
            "fix": "No change needed." if status == "pass"
            else "Reduce inline scripts/markup bloat or add more substantive text content."}


GENERIC_ANCHORS = {"click here", "here", "read more", "more", "link", "this"}
_SKIPPED = ("#", "mailto:", "tel:", "javascript:")


def check_link_profile(ctx: PageContext) -> CheckResult:
    host = ctx.final_url.host
    internal = external = 0
    generic: list[str] = []
    for a in ctx.soup.select("a[href]"):
        href = a.get("href") or ""
        if href.startswith(_SKIPPED):
            continue
        try:
            target = parse_url(href, ctx.final_url)
        except ValueError:
            continue
        if target.host == host:
            internal += 1
        else:
            external += 1
        text = a.get_text().strip().lower()
        if text in GENERIC_ANCHORS:
            generic.append(text)
    base = {"id": "link-profile", "name": "Link profile", "tier": "paid", "weight": 1}
    if internal + external == 0:
        return {**base, "status": "fail", "value": "no links",
                "explanation": "The page links to nothing. Internal links distribute authority and help crawlers discover pages.",
                "fix": "Add relevant internal links to related pages and cite external sources where useful."}
    if generic:
        unique = list(dict.fromkeys(generic))
        return {**base, "status": "warn", "value": f"{internal} internal, {external} external, {len(generic)} generic anchor(s)",
                "explanation": f"Found generic anchor text ({', '.join(f'“{g}”' for g in unique)}). Anchor text tells search engines what the target page is about — “click here” tells them nothing.",
                "fix": "Rewrite generic anchors to describe the destination, e.g. “browse the widget catalog” instead of “click here”."}
    return {**base, "status": "pass", "value": f"{internal} internal, {external} external",
            "explanation": "The page has links with descriptive anchor text.", "fix": "No change needed."}
