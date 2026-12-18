from app.engine.types import CheckResult, PageContext


def _og(ctx: PageContext, prop: str) -> str:
    el = ctx.soup.select_one(f'head meta[property="og:{prop}"]')
    return ((el.get("content") if el else None) or "").strip()


def check_open_graph(ctx: PageContext) -> CheckResult:
    props = ["title", "description", "image"]
    present = [p for p in props if _og(ctx, p)]
    missing = [p for p in props if not _og(ctx, p)]
    base = {"id": "open-graph", "name": "Open Graph tags", "tier": "paid", "weight": 1}
    if not present:
        return {**base, "status": "fail", "value": "none found",
                "explanation": "No Open Graph tags. Shared links will render as bare URLs or with guessed content on social platforms.",
                "fix": "Add og:title, og:description and og:image meta tags (image ≥1200×630 for large cards)."}
    # The probe fetched og:image the way a platform would: judge what it found.
    img = ctx.share_image if _og(ctx, "image") else None
    if img and not img["ok"]:
        if img["reason"] == "not_image":
            why = f"served as {img['contentType'] or 'unknown type'}"
        elif img["reason"] == "undecodable":
            why = "not a readable image"
        elif img["status"]:
            why = f"HTTP {img['status']}"
        else:
            why = "unreachable"
        return {**base, "status": "fail", "value": f"og:image cannot be loaded ({why})",
                "explanation": "The og:image URL does not return a usable image, so platforms show the link without a picture.",
                "fix": f"Make {img['url']} return the image publicly (HTTP 200, an image content type), or point og:image at one that does."}
    if img and img["width"] and img["height"] and (img["width"] < 200 or img["height"] < 200):
        return {**base, "status": "fail", "value": f"og:image is {img['width']}×{img['height']}",
                "explanation": "The share image is below 200×200, the smallest size Facebook accepts, so it is dropped.",
                "fix": "Use an og:image of 1200×630 (1.91:1)."}
    small = f"{img['width']}×{img['height']}" if img and img["width"] and img["height"] and (img["width"] < 1200 or img["height"] < 630) else None
    if missing:
        return {**base, "status": "warn", "value": "missing og:" + ", og:".join(missing),
                "explanation": f"Some Open Graph tags are missing ({', '.join(missing)}), so social previews will be incomplete.",
                "fix": "Add the missing tag(s): " + ", ".join(f"og:{m}" for m in missing) + "."}
    if small:
        return {**base, "status": "warn", "value": f"og:image is {small}",
                "explanation": f"The share image is {small}; below 1200×630 some platforms show it small or cropped.",
                "fix": "Use an og:image of 1200×630 (1.91:1)."}
    return {**base, "status": "pass", "value": "og:title, og:description, og:image",
            "explanation": "All core Open Graph tags are present and the share image loads at a good size — links unfurl with a title, description and image on social platforms and chat apps.",
            "fix": "No change needed."}


def check_twitter_card(ctx: PageContext) -> CheckResult:
    el = ctx.soup.select_one('head meta[name="twitter:card"]')
    card = ((el.get("content") if el else None) or "").strip()
    has_og = bool(_og(ctx, "title"))
    base = {"id": "twitter-card", "name": "Twitter/X card tags", "tier": "paid", "weight": 1}
    if card:
        return {**base, "status": "pass", "value": f"card={card}",
                "explanation": "twitter:card is set; X reads the rest from twitter: tags or falls back to Open Graph.",
                "fix": "No change needed."}
    if has_og:
        return {**base, "status": "warn", "value": "twitter:card missing",
                "explanation": "X falls back to your Open Graph tags but, without twitter:card, shows a small summary card instead of a large image.",
                "fix": 'Add <meta name="twitter:card" content="summary_large_image">.'}
    return {**base, "status": "fail", "value": "missing",
            "explanation": "No twitter:card and no Open Graph tags, so X shows a plain link.",
            "fix": 'Add <meta name="twitter:card" content="summary_large_image"> together with og:title, og:description and og:image.'}
