"""Plain-language framing for the performance numbers, shared by the Markdown export.
The data source is not named anywhere a user can see: how the analysis is done is not disclosed."""
from app.engine.score import js_round


def score_band(score: int) -> dict:
    if score >= 90:
        return {"label": "Good", "rating": "good", "summary": "This page is fast. Keep an eye on it after major changes; no action needed now."}
    if score >= 50:
        return {"label": "Needs improvement", "rating": "needs-improvement", "summary": "The page works but loads slower than it should. Fix the highest-saving items below first — they usually move the score most."}
    return {"label": "Poor", "rating": "poor", "summary": "Visitors on phones are waiting a long time for this page. Treat the items below as a priority list; the first one or two usually account for most of the delay."}


METRIC_GUIDES = [
    {"key": "lcp", "name": "Largest Contentful Paint", "short": "LCP",
     "measures": 'How long until the biggest visible element (usually a hero image or headline) is on screen. It is what a visitor feels as "the page has loaded".',
     "thresholds": "Good ≤ 2.5 s · Needs improvement ≤ 4.0 s · Poor > 4.0 s",
     "fixes": ["Compress and resize the hero image; serve it as WebP/AVIF and preload it.",
               "Speed up the server response (caching, a CDN, fewer redirects).",
               "Remove render-blocking CSS and JavaScript from the top of the page."]},
    {"key": "cls", "name": "Cumulative Layout Shift", "short": "CLS",
     "measures": "How much the layout jumps around while loading — text moving as images, ads, embeds or fonts arrive late.",
     "thresholds": "Good ≤ 0.1 · Needs improvement ≤ 0.25 · Poor > 0.25",
     "fixes": ["Give every image, video and embed explicit width and height (or aspect-ratio).",
               "Reserve space for ads, banners and cookie notices instead of inserting them above content.",
               "Load web fonts with font-display: swap and preload them so text does not reflow."]},
    {"key": "inp", "name": "Interaction to Next Paint", "short": "INP",
     "measures": "How quickly the page reacts when a real visitor taps or clicks — measured from real visitors, so it only appears once the page has traffic.",
     "thresholds": "Good ≤ 200 ms · Needs improvement ≤ 500 ms · Poor > 500 ms",
     "fixes": ["Reduce JavaScript work on the main thread; defer scripts that are not needed immediately.",
               "Break long tasks into smaller pieces so taps are handled between them.",
               "Avoid heavy work in click handlers; update the screen first, then compute."]},
]


def _js_number(v) -> str:
    return str(int(v)) if float(v).is_integer() else repr(v)


def metric_value(results: dict, key: str) -> tuple[str, object]:
    if key == "lcp":
        return ("no data" if results["lcpMs"] is None else f"{results['lcpMs'] / 1000:.1f} s", results["lcpRating"])
    if key == "cls":
        return ("no data" if results["cls"] is None else _js_number(results["cls"]), results["clsRating"])
    return ("no field data yet" if results["inpMs"] is None else f"{results['inpMs']} ms", results["inpRating"])


def format_savings(ms: int) -> str:
    if ms <= 0:
        return ""
    return f"saves ~{ms / 1000:.1f} s" if ms >= 1000 else f"saves ~{ms} ms"


def format_bytes(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{max(1, js_round(n / 1024))} KB"


def describe_item_waste(item: dict) -> str:
    if item.get("wastedBytes") is not None:
        if item.get("totalBytes") is not None:
            return f"wasted {format_bytes(item['wastedBytes'])} of {format_bytes(item['totalBytes'])}"
        return f"wasted {format_bytes(item['wastedBytes'])}"
    if item.get("wastedMs") is not None:
        return f"blocks {item['wastedMs']} ms"
    if item.get("totalBytes") is not None:
        return format_bytes(item["totalBytes"])
    return ""
