"""A compact, capped snapshot of the page, stored on the scan row. After purchase
the fixes writer works from it, so fixes describe exactly the page that was
scored; the share preview is resolved from it. Never sent to the browser."""
import copy
import re
from typing import Optional

from bs4 import NavigableString

from app.engine.types import PageContext
from app.engine.urls import parse_url

MAX_HEADINGS = 60
MAX_IMAGES = 40
MAX_LINKS = 60
MAX_WORDS = 1500
MAX_JSON_LD = 3
MAX_JSON_LD_CHARS = 4096
# Characters, not words: a whitespace-free run (minified text, a base64 blob) is one "word".
MAX_BODY_CHARS = 12_000
MAX_STRING_CHARS = 300
# Inline images carry their bytes in the URL; they would blow up the row and the model input.
INLINE_SRC = re.compile(r"^(data|blob):", re.I)
# Response headers worth keeping for the report and the fixes writer; nothing personal.
KEPT_RESPONSE_HEADERS = ("content-type", "server", "x-powered-by", "cache-control", "content-encoding", "x-robots-tag",
                         "strict-transport-security", "content-security-policy", "x-frame-options", "last-modified", "etag", "vary", "link")
SKIPPED_LINK = re.compile(r"^(#|mailto:|tel:|javascript:)", re.I)
# Block elements end a word even when the markup has no whitespace between them.
BLOCKS = ("address, article, aside, blockquote, br, dd, div, dl, dt, figcaption, figure, form, h1, h2, h3, "
          "h4, h5, h6, hr, li, main, ol, p, pre, section, table, td, th, tr, ul, button, label, option")


def clean(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def short(s: str) -> str:
    return clean(s)[:MAX_STRING_CHARS]


def build_page_extract(ctx: PageContext) -> dict:
    soup = ctx.soup
    base = ctx.final_url

    def absolute(value: str) -> Optional[str]:
        try:
            return str(parse_url(value, base))
        except ValueError:
            return None

    def attr(selector: str, name: str) -> Optional[str]:
        el = soup.select_one(selector)
        v = (el.get(name) or "").strip() if el else ""
        return v or None

    headings = [{"level": int(el.name[1]), "text": short(el.get_text())}
                for el in soup.select("h1, h2, h3, h4, h5, h6")[:MAX_HEADINGS]]

    images = []
    for el in soup.select("img[src]"):
        if len(images) >= MAX_IMAGES:
            break
        raw = (el.get("src") or "").strip()
        if INLINE_SRC.match(raw):
            continue
        src = absolute(raw)
        alt = el.get("alt")
        if src:
            images.append({"src": src, "alt": None if alt is None else short(alt)})

    links = []
    for el in soup.select("a[href]"):
        if len(links) >= MAX_LINKS:
            break
        raw = (el.get("href") or "").strip()
        if not raw or SKIPPED_LINK.match(raw):
            continue
        href = absolute(raw)
        if href:
            links.append({"href": href, "text": short(el.get_text()), "internal": parse_url(href).host == base.host})

    body_text = ""
    if soup.body is not None:
        body = copy.copy(soup.body)
        for el in body.select("script, style, noscript, nav, footer, header, svg, template"):
            el.decompose()
        for el in body.select(BLOCKS):
            el.insert_after(NavigableString(" "))
        words = [w for w in clean(body.get_text()).split(" ") if w]
        body_text = " ".join(words[:MAX_WORDS])[:MAX_BODY_CHARS]

    json_ld = [el.get_text().strip()[:MAX_JSON_LD_CHARS] for el in soup.select('script[type="application/ld+json"]')[:MAX_JSON_LD]]

    def tags(selector: str, key: str, prefix: str) -> dict:
        out: dict = {}
        for el in soup.select(selector):
            name = (el.get(key) or "").strip().lower()
            content = (el.get("content") or "").strip()
            if name.startswith(prefix) and content and name not in out:
                out[name] = content
        return out

    title_el = soup.select_one("head title")
    return {
        "version": 1,
        "finalUrl": str(base),
        "lang": attr("html", "lang"),
        "title": (short(title_el.get_text()) or None) if title_el else None,
        "metaDescription": attr('head meta[name="description"]', "content"),
        "canonical": attr('head link[rel="canonical"]', "href"),
        "metaRobots": attr('head meta[name="robots"]', "content"),
        "h1s": [short(el.get_text()) for el in soup.select("h1")],
        "headings": headings,
        "images": images,
        "links": links,
        "bodyText": body_text,
        "jsonLd": json_ld,
        "openGraph": tags("meta[property]", "property", "og:"),
        "twitter": tags("meta[name]", "name", "twitter:"),
        "shareImage": ctx.share_image,
        "redirectChain": list(ctx.redirect_chain),
        "responseHeaders": {k: str(v)[:MAX_STRING_CHARS] for k, v in ctx.headers.items() if k in KEPT_RESPONSE_HEADERS},
    }
