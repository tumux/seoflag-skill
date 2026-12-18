"""Image optimization as the raw HTML shows it: modern formats, declared
dimensions and descriptive file names. File sizes and compression are measured
by PageSpeed (the speed section), so this check does not download images."""
import re
from typing import Optional
from urllib.parse import unquote, urlsplit

from app.engine.types import CheckResult, PageContext

LEGACY = {"jpg", "jpeg", "png", "gif", "bmp", "tif", "tiff"}
MODERN = {"webp", "avif", "jxl"}
# Image CDNs that convert to WebP/AVIF on the fly when the URL asks for it.
NEGOTIATED = re.compile(r"(?:[?&](?:format|fm|auto|output|f)=(?:webp|avif|auto|format)\b)|/f_auto\b|/format:(?:webp|avif)|"
                        r"\bimage/fetch/.*f_auto|/_next/image\?|/cdn-cgi/image/", re.I)
GENERIC_NAME = re.compile(r"^(?:img|image|dsc|dscn|dcim|pxl|photo|pic|picture|screenshot|screen[-_ ]?shot|"
                          r"untitled|unnamed|whatsapp[-_ ]image|file|scan|mvimg)[-_ ]?\d*(?:[-_ ]\w{0,12})?$|"
                          r"^[0-9a-f]{16,}$|^\d{6,}(?:[-_]\d+)*$|^[-_\d]+$", re.I)
MAX_EXAMPLES = 3


def _src(img) -> Optional[str]:
    for attr in ("src", "data-src", "data-lazy-src"):
        value = (img.get(attr) or "").strip()
        if value and not value.startswith("data:"):
            return value
    return None


def _ext(url: str) -> str:
    path = urlsplit(url).path
    name = path.rsplit("/", 1)[-1]
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _stem(url: str) -> str:
    name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    stem = name.rsplit(".", 1)[0] if "." in name else name
    # WordPress adds -300x200 / -scaled to resized copies; judge the original name.
    return re.sub(r"(?:-\d+x\d+|-scaled|-e\d{10,})+$", "", stem)


def _has_modern_source(img) -> bool:
    srcset = " ".join((img.get(a) or "") for a in ("srcset", "data-srcset")).lower()
    if any(f".{fmt}" in srcset for fmt in MODERN):
        return True
    picture = img.find_parent("picture")
    if picture is None:
        return False
    for source in picture.select("source"):
        kind = (source.get("type") or "").lower()
        if any(fmt in kind for fmt in MODERN) or any(f".{fmt}" in (source.get("srcset") or "").lower() for fmt in MODERN):
            return True
    return False


def _sized(img) -> bool:
    if img.get("width") and img.get("height"):
        return True
    style = (img.get("style") or "").lower().replace(" ", "")
    return ("width:" in style and "height:" in style) or "aspect-ratio" in style


def check_image_optimization(ctx: PageContext) -> CheckResult:
    base = {"id": "image-optimization", "name": "Image formats, sizes and names", "tier": "paid", "weight": 1}
    images = []
    for img in ctx.soup.select("img"):
        src = _src(img)
        if src and _ext(src) != "svg":
            images.append((img, src))
    if not images:
        return {**base, "status": "pass", "value": "no raster images in the HTML",
                "explanation": "The page has no photos or other raster images in its HTML, so there is nothing to optimize.",
                "fix": "No change needed."}
    legacy = [src for img, src in images
              if _ext(src) in LEGACY and not _has_modern_source(img) and not NEGOTIATED.search(src)]
    unsized = [src for img, src in images if not _sized(img)]
    generic = list(dict.fromkeys(src for _img, src in images if _ext(src) not in ("", "php") and GENERIC_NAME.match(_stem(src))))
    total = len(images)
    findings, fixes = [], []

    def names(urls: list[str]) -> str:
        return ", ".join(unquote(urlsplit(u).path.rsplit("/", 1)[-1]) for u in urls[:MAX_EXAMPLES])

    if legacy:
        findings.append(f"{len(legacy)} of {total} images are served only as JPEG/PNG/GIF ({names(legacy)})")
        fixes.append("Serve WebP or AVIF: convert the files, or let your CMS, image CDN or framework image component do it "
                     "(e.g. a <picture> with a WebP <source>, WordPress WebP conversion, Cloudflare Polish). They are usually 25–50% smaller.")
    if unsized:
        findings.append(f"{len(unsized)} of {total} images have no width and height ({names(unsized)})")
        fixes.append('Add width="…" height="…" (the image\'s real pixel size) to every <img> so the browser reserves its space '
                     "and the layout does not jump while it loads (Cumulative Layout Shift).")
    if generic:
        findings.append(f"{len(generic)} images have camera or random file names ({names(generic)})")
        fixes.append("Rename image files to describe what they show, with hyphens: sea-view-double-room.webp instead of IMG_4821.jpg. "
                     "Google Images uses the file name to understand the picture.")
    if not findings:
        return {**base, "status": "pass", "value": f"{total} images: modern formats, sizes declared, descriptive names",
                "explanation": "Images use modern formats (or a format-converting CDN), declare their size and have descriptive file names.",
                "fix": "No change needed."}
    share = (len(set(legacy) | set(unsized))) / total
    return {**base, "status": "fail" if share >= 0.5 and len(findings) >= 2 else "warn", "value": "; ".join(findings),
            "explanation": "Images are usually the heaviest part of a page. Modern formats load faster, declared sizes stop the layout from jumping, "
            "and descriptive file names help image search. Found: " + "; ".join(findings) + ". File sizes themselves are measured in the speed section.",
            "fix": " ".join(fixes)}
