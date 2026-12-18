"""How each platform turns a page's tags into a link card. Rules come from each
platform's documentation (see `source`); the numbers were re-read 2026-09-24."""
from typing import Optional

from app.engine.urls import parse_url

PLATFORMS = [
    {"id": "facebook", "name": "Facebook", "source": "https://developers.facebook.com/docs/sharing/webmasters/images",
     "titleOrder": ["og:title", "title"], "descriptionOrder": ["og:description", "description"], "imageOrder": ["og:image"],
     "largeImageMin": (600, 315), "largeNeedsTwitterCard": False, "smallImageMin": (200, 200), "maxImageBytes": 8 * 1024 * 1024},
    # Images under 401 px wide are shown as a thumbnail.
    {"id": "linkedin", "name": "LinkedIn", "source": "https://www.linkedin.com/help/linkedin/answer/a521928",
     "titleOrder": ["og:title", "title"], "descriptionOrder": ["og:description", "description"], "imageOrder": ["og:image"],
     "largeImageMin": (401, 1), "largeNeedsTwitterCard": False, "smallImageMin": (1, 1), "maxImageBytes": 5 * 1024 * 1024},
    # X reads twitter: tags first, then Open Graph; twitter:card has no fallback.
    {"id": "x", "name": "X", "source": "https://developer.x.com/en/docs/x-for-websites/cards/overview/markup",
     "titleOrder": ["twitter:title", "og:title", "title"], "descriptionOrder": ["twitter:description", "og:description", "description"],
     "imageOrder": ["twitter:image", "og:image"],
     "largeImageMin": (300, 157), "largeNeedsTwitterCard": True, "smallImageMin": (144, 144), "maxImageBytes": 5 * 1024 * 1024},
    # Chat apps show a compact card; WhatsApp commonly skips images above about 300 KB.
    {"id": "messaging", "name": "WhatsApp, Slack, iMessage", "source": "https://faq.whatsapp.com/",
     "titleOrder": ["og:title", "title"], "descriptionOrder": ["og:description", "description"], "imageOrder": ["og:image"],
     "largeImageMin": None, "largeNeedsTwitterCard": False, "smallImageMin": (1, 1), "maxImageBytes": 300 * 1024},
]

_TAG_LABEL = {"title": "the <title> tag", "description": "the meta description"}


def _lookup(x: dict, ref: str) -> Optional[str]:
    if ref == "title":
        return x.get("title")
    if ref == "description":
        return x.get("metaDescription")
    if ref.startswith("og:"):
        return x.get("openGraph", {}).get(ref)
    return x.get("twitter", {}).get(ref)


def _pick(x: dict, order: list, field: str, verdicts: list) -> Optional[str]:
    for ref in order:
        value = _lookup(x, ref)
        if value:
            if ref != order[0]:
                verdicts.append(f"The {field} comes from {_TAG_LABEL.get(ref, ref)} because {order[0]} is missing.")
            return value
    verdicts.append(f"No {field}: none of {', '.join(order)} is set.")
    return None


def _kb(n: int) -> str:
    from app.engine.score import js_round
    return f"{js_round(n / 1000)} KB"


def _describe(size: tuple) -> str:
    return f"{size[0]} px wide" if size[1] <= 1 else f"{size[0]}×{size[1]}"


def _fits(w: int, h: int, size: tuple) -> bool:
    return w >= size[0] and h >= size[1]


def _absolute(value: str, base: str) -> str:
    try:
        return str(parse_url(value, parse_url(base)))
    except ValueError:
        return value


def _domain(x: dict) -> str:
    og_url = x.get("openGraph", {}).get("og:url")
    if og_url:
        try:
            return parse_url(og_url).host
        except ValueError:
            pass  # not a URL: the page host is what platforms show
    return parse_url(x["finalUrl"]).host


def _resolve(x: dict, p: dict) -> dict:
    verdicts: list[str] = []
    title = _pick(x, p["titleOrder"], "title", verdicts)
    description = _pick(x, p["descriptionOrder"], "description", verdicts)

    image_url = None
    for ref in p["imageOrder"]:
        v = _lookup(x, ref)
        if v:
            image_url = _absolute(v, x["finalUrl"])
            break

    twitter_card = x.get("twitter", {}).get("twitter:card")
    large_allowed = p["largeImageMin"] is not None and (not p["largeNeedsTwitterCard"] or twitter_card == "summary_large_image")
    if p["largeNeedsTwitterCard"] and not twitter_card:
        verdicts.append("twitter:card is missing, so X shows a small summary card.")
    probe = x.get("shareImage") if image_url and x.get("shareImage") and x["shareImage"]["url"] == image_url else None

    if not image_url:
        mode = "none"
        verdicts.append(f"No image: {' or '.join(p['imageOrder'])} is not set.")
    elif probe and not probe["ok"]:
        mode = "none"
        if probe["reason"] == "not_image":
            verdicts.append(f"No image: the image URL returns {probe['contentType'] or 'something'} instead of an image.")
        elif probe["reason"] == "undecodable":
            verdicts.append("No image: the image file could not be decoded.")
        else:
            status = f" (HTTP {probe['status']})" if probe["status"] else ""
            verdicts.append(f"No image: the image URL could not be loaded{status}.")
    elif probe and probe["bytes"] and probe["bytes"] > p["maxImageBytes"]:
        mode = "none"
        verdicts.append(f"No image: at {_kb(probe['bytes'])} the file is over the {_kb(p['maxImageBytes'])} {p['name']} accepts.")
    elif not probe or probe["width"] is None or probe["height"] is None:
        mode = "large" if large_allowed else "small"
        verdicts.append("Image size not measured for this tag, so the image may still be rejected.")
    elif large_allowed and _fits(probe["width"], probe["height"], p["largeImageMin"]):
        mode = "large"
    elif _fits(probe["width"], probe["height"], p["smallImageMin"]):
        mode = "small"
        if large_allowed:
            verdicts.append(f"Small image: {probe['width']}×{probe['height']} is below the {_describe(p['largeImageMin'])} needed for a large image.")
    else:
        mode = "none"
        verdicts.append(f"No image: {probe['width']}×{probe['height']} is below the {_describe(p['smallImageMin'])} minimum.")

    return {"platform": p["id"], "name": p["name"], "title": title, "description": description,
            "imageUrl": image_url, "imageMode": mode, "domain": _domain(x), "verdicts": verdicts}


def resolve_share_cards(extract: dict) -> list[dict]:
    return [_resolve(extract, p) for p in PLATFORMS]
