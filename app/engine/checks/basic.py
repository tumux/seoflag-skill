from app.engine.score import js_round
from app.engine.types import CheckResult, PageContext


def _text(el) -> str:
    return el.get_text() if el is not None else ""


def check_title(ctx: PageContext) -> CheckResult:
    title = _text(ctx.soup.select_one("head title")).strip()
    n = len(title)
    base = {"id": "title", "name": "Title tag", "tier": "free", "weight": 3}
    if not title:
        return {**base, "status": "fail", "value": "missing",
                "explanation": "The page has no <title> tag. The title is the headline search engines show in results.",
                "fix": "Add a unique, descriptive <title> of 30–60 characters inside <head>."}
    if n < 30 or n > 60:
        return {**base, "status": "warn", "value": f"“{title}” ({n} chars)",
                "explanation": f"The title is {n} characters; the sweet spot is 30–60 so it neither looks thin nor gets truncated in results.",
                "fix": "Expand the title with your primary keyword and brand, e.g. “Product name — key benefit | Brand”." if n < 30
                else "Shorten the title below 60 characters so it is not cut off in search results."}
    return {**base, "status": "pass", "value": f"“{title}” ({n} chars)",
            "explanation": "The title tag is present and a good length for search results.", "fix": "No change needed."}


def check_meta_description(ctx: PageContext) -> CheckResult:
    el = ctx.soup.select_one('head meta[name="description"]')
    desc = ((el.get("content") if el else None) or "").strip()
    n = len(desc)
    base = {"id": "meta-description", "name": "Meta description", "tier": "free", "weight": 2}
    if not desc:
        return {**base, "status": "fail", "value": "missing",
                "explanation": "No meta description found. Search engines will improvise a snippet, which usually converts worse.",
                "fix": 'Add <meta name="description" content="…"> of 70–160 characters summarizing the page with a reason to click.'}
    if n < 70 or n > 160:
        return {**base, "status": "warn", "value": f"{n} chars",
                "explanation": f"The meta description is {n} characters; 70–160 fills the snippet without truncation.",
                "fix": "Lengthen the description toward 70–160 characters with concrete detail." if n < 70
                else "Trim the description under 160 characters so it is not cut off."}
    return {**base, "status": "pass", "value": f"{n} chars",
            "explanation": "Meta description is present and well-sized for the results snippet.", "fix": "No change needed."}


def check_h1(ctx: PageContext) -> CheckResult:
    h1s = ctx.soup.select("h1")
    count = len(h1s)
    base = {"id": "h1", "name": "H1 heading", "tier": "free", "weight": 2}
    if count == 1:
        return {**base, "status": "pass", "value": f"“{_text(h1s[0]).strip()}”",
                "explanation": "Exactly one H1 — a clear main topic signal for search engines.", "fix": "No change needed."}
    return {**base, "status": "fail", "value": f"{count} found",
            "explanation": "No H1 heading. The H1 tells search engines the main topic of the page." if count == 0
            else f"{count} H1 headings dilute the main-topic signal; the page should have exactly one.",
            "fix": "Add a single <h1> containing the page’s primary topic/keyword." if count == 0
            else "Keep one <h1> and demote the others to <h2>."}


def check_https(ctx: PageContext) -> CheckResult:
    secure = ctx.final_url.scheme == "https"
    return {"id": "https", "name": "HTTPS", "tier": "free", "weight": 3,
            "status": "pass" if secure else "fail", "value": ctx.final_url.scheme,
            "explanation": "The page is served over HTTPS." if secure
            else "The page is served over plain HTTP. HTTPS is a confirmed (lightweight) ranking signal and browsers mark HTTP pages “Not secure”.",
            "fix": "No change needed." if secure
            else "Install a TLS certificate (e.g. Let’s Encrypt) and 301-redirect all http:// URLs to https://."}


def check_viewport(ctx: PageContext) -> CheckResult:
    el = ctx.soup.select_one('head meta[name="viewport"]')
    vp = el.get("content") if el else None
    return {"id": "viewport", "name": "Mobile viewport", "tier": "free", "weight": 2,
            "status": "pass" if vp else "fail", "value": vp if vp is not None else "missing",
            "explanation": "A viewport meta tag is present, so the page can render responsively on phones." if vp
            else "No viewport meta tag — mobile browsers will render the desktop layout zoomed out, and Google indexes mobile-first.",
            "fix": "No change needed." if vp
            else 'Add <meta name="viewport" content="width=device-width, initial-scale=1"> to <head>.'}


def check_image_alts(ctx: PageContext) -> CheckResult:
    imgs = ctx.soup.select("img")
    total = len(imgs)
    # alt="" is the correct markup for a decorative image, so any alt attribute counts.
    with_alt = sum(1 for img in imgs if img.get("alt") is not None)
    base = {"id": "image-alts", "name": "Image alt text", "tier": "free", "weight": 1}
    if total == 0:
        return {**base, "status": "pass", "value": "no images",
                "explanation": "The page has no <img> elements, so there is nothing to describe.", "fix": "No change needed."}
    pct = js_round(with_alt / total * 100)
    status = "pass" if pct == 100 else "warn" if pct >= 80 else "fail"
    return {**base, "status": status, "value": f"{with_alt}/{total} images ({pct}%)",
            "explanation": "Every image has an alt attribute." if status == "pass"
            else f"{total - with_alt} of {total} images have no alt attribute at all. Alt text is how search engines (and screen readers) understand images.",
            "fix": "No change needed." if status == "pass"
            else 'Add a descriptive alt="…" to every meaningful image, and an explicit alt="" to purely decorative ones.'}
