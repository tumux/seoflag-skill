"""hreflang: the links that tell search engines which language or country version
of a page to show. The single-page check validates what this page declares; the
site crawl (site_crawl.summarise) checks that the versions link back to each other."""
import re
from typing import Optional

import httpx

from app.engine.types import CheckResult, PageContext
from app.engine.urls import parse_url

# language (ISO 639-1/2), optional script, optional region (ISO 3166-1 alpha-2 or UN M.49), or x-default.
_CODE = re.compile(r"^(x-default|[a-z]{2,3}(-[a-z]{4})?(-([a-z]{2}|\d{3}))?)$", re.I)
# Codes people write that look valid but are not the ISO ones.
_WRONG_REGION = {"uk": "gb"}


def hreflang_links(soup, base: httpx.URL) -> list[tuple[str, str]]:
    """(code as written, absolute URL or the raw href when it cannot be resolved) for each
    <link rel="alternate" hreflang> in the page."""
    out = []
    for el in soup.select('link[hreflang]'):
        rel = " ".join(el.get("rel") or []).lower()
        if "alternate" not in rel:
            continue
        code = (el.get("hreflang") or "").strip()
        href = (el.get("href") or "").strip()
        try:
            url = str(parse_url(href, base)) if href else ""
        except ValueError:
            url = href
        out.append((code, url))
    return out


def code_problem(code: str) -> Optional[str]:
    if not _CODE.match(code):
        hint = code.replace("_", "-") if "_" in code else None
        return f"“{code}” is not a valid code" + (f" (use “{hint}”)" if hint and _CODE.match(hint) else "")
    parts = code.lower().split("-")
    if len(parts) >= 2 and parts[-1] in _WRONG_REGION:
        return f"“{code}” uses {parts[-1].upper()}, the ISO code is {_WRONG_REGION[parts[-1]].upper()}"
    return None


def _norm(url: str) -> str:
    return url.split("#", 1)[0].rstrip("/")


def check_hreflang(ctx: PageContext) -> CheckResult:
    base = {"id": "hreflang", "name": "Language versions (hreflang)", "tier": "free", "weight": 1}
    links = hreflang_links(ctx.soup, ctx.final_url)
    if not links:
        return {**base, "status": "pass", "value": "not used",
                "explanation": "The page declares no language versions. That is right for a site in one language; a site with "
                               "translated pages should link them with hreflang so each country sees its own version.",
                "fix": "No change needed for a one-language site. For translations, add <link rel=\"alternate\" hreflang=\"lt\" href=\"…\"> "
                       "for every version (this page included) plus hreflang=\"x-default\"."}
    problems: list[str] = []
    for code, url in links:
        bad = code_problem(code)
        if bad:
            problems.append(bad)
        if not url:
            problems.append(f"“{code}” has no href")
    seen: dict = {}
    for code, url in links:
        key = code.lower()
        if key in seen and _norm(seen[key]) != _norm(url):
            problems.append(f"“{code}” points to two different URLs")
        seen.setdefault(key, url)
    canonical = ctx.soup.select_one('head link[rel="canonical"]')
    own = {_norm(str(ctx.final_url))}
    if canonical and canonical.get("href"):
        try:
            own.add(_norm(str(parse_url(canonical["href"], ctx.final_url))))
        except ValueError:
            pass
    self_ref = any(_norm(url) in own for _, url in links)
    codes = [c for c, _ in links]
    value = f"{len(links)} versions: {', '.join(codes[:8])}" + ("…" if len(codes) > 8 else "")
    if problems:
        return {**base, "status": "fail", "value": "; ".join(dict.fromkeys(problems)),
                "explanation": "Search engines ignore hreflang entries with invalid codes, missing URLs or conflicts, and may show "
                               "visitors the wrong language version.",
                "fix": "Use ISO codes (language like \"lt\", or language-country like \"en-GB\", with a hyphen), one absolute URL "
                       "per code, and the same set of links on every version."}
    notes = []
    if not self_ref:
        notes.append("the page does not list itself")
    if "x-default" not in {c.lower() for c in codes}:
        notes.append("no x-default")
    if not self_ref:
        return {**base, "status": "warn", "value": f"{value}; " + "; ".join(notes),
                "explanation": "The hreflang set does not include this page itself. Google requires each version to list every "
                               "version, itself included, or it may ignore the set.",
                "fix": "Add an hreflang link for this page's own language pointing to its own URL"
                       + (", and an hreflang=\"x-default\" for visitors whose language you do not serve." if "no x-default" in notes else ".")}
    tip = " Tip: add hreflang=\"x-default\" for visitors whose language you do not serve." if notes else ""
    return {**base, "status": "pass", "value": value,
            "explanation": "The page links its language versions with valid hreflang codes, itself included." + tip
                           + " The full-site scan checks that the other versions link back.",
            "fix": "No change needed." if not notes else "Optionally add hreflang=\"x-default\"."}
