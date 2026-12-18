"""Images that only appear after JavaScript runs, or that live on another domain.

The engine reads the raw HTML, the same bytes AI crawlers (GPTBot, ClaudeBot,
PerplexityBot) read: none of them runs JavaScript. Google does render pages, but
later and not always, and image-search credit goes to the domain that serves the
file. So photos injected by a booking or gallery widget, lazy-loaded images with
no real src, and galleries defined only in script data are invisible or weak.
"""
import re
from typing import Optional

from app.engine.types import CheckResult, PageContext
from app.engine.urls import parse_url

# Third-party embeds that insert their own images with JavaScript. Matched against
# script src, inline script text and iframe src. (label, regex)
WIDGETS: list[tuple[str, re.Pattern]] = [(label, re.compile(rx, re.I)) for label, rx in [
    ("Seekda booking widget", r"seekda"),
    ("Feratel widget", r"feratel\.(?:com|at)"),
    ("SiteMinder / Little Hotelier booking engine", r"siteminder\.com|littlehotelier\.com"),
    ("Beds24 booking widget", r"beds24\.com"),
    ("Simple Booking widget", r"simplebooking\.it"),
    ("CultBooking widget", r"cultbooking\.com|cultuzz\.de"),
    ("Booking.com widget", r"booking\.com/(?:flexiproduct|affiliate|general)"),
    ("Elfsight widget", r"elfsight(?:cdn)?\.com|static\.elfsight"),
    ("Juicer social feed", r"juicer\.io"),
    ("Curator.io feed", r"curator\.io"),
    ("Taggbox / Tagembed feed", r"taggbox\.com|tagembed\.com"),
    ("LightWidget Instagram feed", r"lightwidget\.com"),
    ("SnapWidget feed", r"snapwidget\.com"),
    ("Behold Instagram feed", r"behold\.so"),
    ("Instagram embed", r"instagram\.com/embed\.js|instagram\.com/p/[^\"'\s]+/embed"),
    ("Flickr embed", r"embedr\.flickr\.com"),
    ("Pixieset gallery", r"pixieset\.com"),
    ("SmugMug gallery", r"smugmug\.com"),
    ("Cloudinary product gallery", r"product-gallery\.cloudinary\.com"),
    ("Google Photos album embed", r"publicalbum\.org"),
    ("Matterport 3D tour", r"my\.matterport\.com"),
    ("Kuula 360° tour", r"kuula\.co"),
]]

_IMG_URL = re.compile(r"https?:(?:\\?/){2}[^\s\"'<>()]+?\.(?:jpe?g|png|webp|avif|gif)(?=[\"'\s?#)\\,]|$)", re.I)
_LAZY_ATTRS = ("data-src", "data-lazy-src", "data-original", "data-lazy", "data-srcset", "data-lazy-srcset")
_PLACEHOLDER = re.compile(r"^data:|blank\.gif|placeholder|lazy[-_]?load|spacer\.gif|transparent\.(?:gif|png)", re.I)
# Hosts whose images are never content (emoji sprites, tracking pixels).
_IGNORED_HOSTS = re.compile(r"(?:^|\.)(?:s\.w\.org|facebook\.com|google-analytics\.com|googletagmanager\.com|doubleclick\.net|"
                            r"bing\.com|linkedin\.com|pinterest\.com|gravatar\.com)$", re.I)


def _site_root(host: str) -> str:
    return host[4:] if host.startswith("www.") else host


def _same_site(host: str, root: str) -> bool:
    host = _site_root(host)
    return host == root or host.endswith("." + root) or root.endswith("." + host)


def _resolve(ctx: PageContext, value: Optional[str]):
    if not value:
        return None
    try:
        url = parse_url(value.strip(), ctx.final_url)
    except ValueError:
        return None
    return url if url.scheme in ("http", "https") else None


def _srcset_urls(value: Optional[str]) -> list[str]:
    return [part.strip().split(" ")[0] for part in (value or "").split(",") if part.strip()]


def _norm(u: str) -> str:
    return u.replace("\\/", "/").split("?", 1)[0].split("#", 1)[0]


def _host_list(hosts: dict[str, int]) -> str:
    return ", ".join(f"{h} ({n})" for h, n in sorted(hosts.items(), key=lambda kv: -kv[1])[:3])


def check_js_images(ctx: PageContext) -> CheckResult:
    base = {"id": "js-images", "name": "Images without JavaScript", "tier": "paid", "weight": 1}
    soup = ctx.soup
    root = _site_root(ctx.final_url.host or "")

    # 1. Third-party widgets that inject their own images.
    sources = [s.get("src") or "" for s in soup.select("script[src]")]
    sources += [s.get_text() for s in soup.select("script:not([src])") if (s.get("type") or "").lower() != "application/ld+json"]
    sources += [f.get("src") or f.get("data-src") or "" for f in soup.select("iframe")]
    widgets = [label for label, rx in WIDGETS if any(rx.search(s) for s in sources)]

    # Every image URL a crawler can see without running scripts.
    visible: set[str] = set()
    for img in soup.select("img, source"):
        for v in [img.get("src")] + _srcset_urls(img.get("srcset")):
            if v and not _PLACEHOLDER.search(v):
                u = _resolve(ctx, v)
                if u:
                    visible.add(_norm(str(u)))
    for ns in soup.select("noscript"):
        for m in _IMG_URL.findall(ns.decode_contents()):
            visible.add(_norm(m))
        for v in re.findall(r"""src=["']([^"']+)""", ns.decode_contents()):
            u = _resolve(ctx, v)
            if u:
                visible.add(_norm(str(u)))
    for el in soup.select('meta[property="og:image"], link[rel~="image_src"], a[href]'):
        u = _resolve(ctx, el.get("content") or el.get("href"))
        if u:
            visible.add(_norm(str(u)))

    # 2. Lazy-loaded <img> with no real src and no <noscript> fallback.
    lazy: list[str] = []
    for img in soup.select("img"):
        src = img.get("src")
        if src and not _PLACEHOLDER.search(src):
            continue
        attr = next((a for a in _LAZY_ATTRS if img.get(a)), None)
        if not attr:
            continue
        target = img.get(attr)
        u = _resolve(ctx, _srcset_urls(target)[0] if "srcset" in attr else target)
        if u and _norm(str(u)) not in visible:
            lazy.append(_norm(str(u)))

    # 3. Image URLs that exist only inside script data or data-* attributes (JS galleries, sliders).
    script_only: set[str] = set()
    blobs = [s.get_text() for s in soup.select("script:not([src])") if (s.get("type") or "").lower() != "application/ld+json"]
    for el in soup.find_all(True):
        for k, v in el.attrs.items():
            if k.startswith("data-") and k not in _LAZY_ATTRS and isinstance(v, str) and "http" in v:
                blobs.append(v)
    for blob in blobs:
        for m in _IMG_URL.findall(blob):
            u = _norm(m)
            host = _resolve(ctx, u)
            if host is None or _IGNORED_HOSTS.search(host.host or ""):
                continue
            if u not in visible and u not in lazy:
                script_only.add(u)

    # Elementor Pro's Gallery widget draws each photo as a CSS background from data-thumbnail.
    elementor_gallery = len(soup.select(".e-gallery-image[data-thumbnail]"))

    # 4. Content images served from another domain.
    foreign: dict[str, int] = {}
    for img in soup.select("img"):
        if img.get("width") in ("0", "1") or img.get("height") in ("0", "1"):
            continue
        src = img.get("src")
        if not src or _PLACEHOLDER.search(src):
            src = next((img.get(a) for a in ("data-src", "data-lazy-src", "data-original") if img.get(a)), None)
        u = _resolve(ctx, src)
        if not u or not u.host or _IGNORED_HOSTS.search(u.host) or _same_site(u.host, root):
            continue
        foreign[u.host] = foreign.get(u.host, 0) + 1
    foreign_total = sum(foreign.values())

    found: list[str] = []
    if widgets:
        found.append(", ".join(widgets))
    if lazy:
        found.append(f"{len(lazy)} lazy image{'s' if len(lazy) != 1 else ''} without a real src")
    if elementor_gallery:
        found.append(f"Elementor gallery: {elementor_gallery} photo{'s' if elementor_gallery != 1 else ''} drawn by JavaScript (no <img>, no alt)")
    elif len(script_only) >= 3:
        found.append(f"{len(script_only)} images only in script data")
    if foreign_total:
        found.append(f"{foreign_total} image{'s' if foreign_total != 1 else ''} on another domain: {_host_list(foreign)}")

    if not found:
        return {**base, "status": "pass", "value": "all images are in the HTML on this site's domain",
                "explanation": "Every image the HTML references is a real <img> on your own domain, so search engines and AI crawlers that do not run JavaScript still see it.",
                "fix": "No change needed."}

    hidden = bool(widgets) or len(lazy) >= 3 or len(script_only) >= 3 or elementor_gallery > 0
    status = "fail" if hidden else "warn"
    why = []
    if widgets:
        why.append(f"{' and '.join(widgets)} insert{'s' if len(widgets) == 1 else ''} photos with JavaScript, so the raw HTML has no <img> for them")
    if lazy:
        why.append("lazy-loaded images carry their address only in a data- attribute that just JavaScript reads")
    if elementor_gallery:
        why.append("the Elementor gallery paints its photos as CSS backgrounds with JavaScript, so they have no <img> tag and no alt text")
    elif len(script_only) >= 3:
        why.append("a gallery or slider keeps its image list in script data instead of <img> tags")
    if foreign_total:
        why.append("images served from another domain earn image-search credit for that domain, not yours")
    explanation = ("; ".join(why).capitalize() + ". AI crawlers (ChatGPT, Claude, Perplexity) never run JavaScript, so they do not see these "
                   "photos or their descriptions, and Google renders scripts later and not always, which can drop images from Google Images and slow the largest paint.")
    fixes = []
    if widgets:
        fixes.append("Keep the widget for booking, but put the key photos (rooms, house, views) on your own page as normal "
                     '<img src="/uploads/room-double.jpg" alt="Double room with mountain view" width="1200" height="800"> tags, '
                     "uploaded to your own media library, so they are in the HTML without the widget")
    if lazy:
        fixes.append('give every lazy image a real src (use loading="lazy" instead of data-src), or at least a <noscript><img src="…" alt="…"></noscript> fallback; '
                     "never lazy-load the first visible image")
        fixes.append("examples: " + ", ".join(lazy[:3]))
    if elementor_gallery:
        fixes.append("replace the Elementor \"Gallery\" widget with \"Basic Gallery\" or \"Image Carousel\" (both output real <img> tags) "
                     "and fill in each photo's Alternative Text in the WordPress media library")
    elif len(script_only) >= 3:
        fixes.append("render the gallery as <img> (or <a href> to the full image with an <img> thumbnail) in the HTML and let the script only enhance it; examples: "
                     + ", ".join(sorted(script_only)[:3]))
    if foreign_total:
        fixes.append(f"host content photos on your own domain (or a CDN subdomain such as img.{root}) instead of {', '.join(sorted(foreign)[:3])}, "
                     "and list them in an image sitemap")
    fixes.append("check with View source (not Inspect): every photo you want found must appear there with alt text")
    fix = "; ".join(fixes)
    fix = fix[0].upper() + fix[1:] + "."
    return {**base, "status": status, "value": "; ".join(found), "explanation": explanation, "fix": fix}
