"""Google PageSpeed Insights: fetch and reduce the Lighthouse response to what the report shows."""
import re
from typing import Optional

import httpx

from app.engine.score import js_round

MAX_OPPORTUNITIES = 6
MAX_ITEMS_PER_OPPORTUNITY = 8
PSI_ENDPOINT = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"


def _rate(value: float, good: float, poor: float) -> str:
    return "good" if value <= good else "needs-improvement" if value <= poor else "poor"


def _num(v) -> Optional[int]:
    return js_round(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) != float("inf") else None


def _strip_links(text: str) -> str:
    """Lighthouse descriptions carry markdown links; keep the link text only."""
    return re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)


def _first_link(text: str) -> Optional[str]:
    m = re.search(r"\[[^\]]+\]\((https?:[^)\s]+)\)", text)
    return m.group(1) if m else None


def _items(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    items = [{"url": e["url"], "totalBytes": _num(e.get("totalBytes")), "wastedBytes": _num(e.get("wastedBytes")),
              "wastedMs": _num(e.get("wastedMs"))}
             for e in raw if isinstance(e, dict) and isinstance(e.get("url"), str)]

    def weight(i):
        for k in ("wastedBytes", "wastedMs"):
            if i[k] is not None:
                return i[k]
        return 0
    items.sort(key=weight, reverse=True)
    return items[:MAX_ITEMS_PER_OPPORTUNITY]


def _opportunities(audits: dict) -> list[dict]:
    found = []
    for audit_id, audit in audits.items():
        if not isinstance(audit, dict):
            continue
        details = audit.get("details") or {}
        if details.get("type") != "opportunity":
            continue
        score = audit.get("score")
        if not isinstance(score, (int, float)) or score >= 1:
            continue
        savings = details.get("overallSavingsMs")
        description = audit.get("description") if isinstance(audit.get("description"), str) else ""
        found.append({
            "id": audit_id,
            "title": audit.get("title") if isinstance(audit.get("title"), str) else audit_id,
            "description": _strip_links(description),
            "savingsMs": js_round(savings) if isinstance(savings, (int, float)) else 0,
            "learnMoreUrl": _first_link(description),
            "items": _items(details.get("items")),
        })
    found.sort(key=lambda o: o["savingsMs"], reverse=True)
    return found[:MAX_OPPORTUNITIES]


def parse_psi_response(data) -> dict:
    j = data if isinstance(data, dict) else {}
    lh = j.get("lighthouseResult") or {}
    score = ((lh.get("categories") or {}).get("performance") or {}).get("score")
    if not isinstance(score, (int, float)) or isinstance(score, bool):
        raise ValueError("PSI response has no performance score")
    audits = lh.get("audits") or {}
    lcp_raw = (audits.get("largest-contentful-paint") or {}).get("numericValue")
    cls_raw = (audits.get("cumulative-layout-shift") or {}).get("numericValue")
    inp_raw = (((j.get("loadingExperience") or {}).get("metrics") or {}).get("INTERACTION_TO_NEXT_PAINT") or {}).get("percentile")
    lcp = js_round(lcp_raw) if isinstance(lcp_raw, (int, float)) else None
    cls = js_round(cls_raw * 1000) / 1000 if isinstance(cls_raw, (int, float)) else None
    inp = js_round(inp_raw) if isinstance(inp_raw, (int, float)) else None
    return {
        "performanceScore": js_round(score * 100),
        "lcpMs": lcp, "lcpRating": None if lcp is None else _rate(lcp, 2500, 4000),
        "cls": cls, "clsRating": None if cls is None else _rate(cls, 0.1, 0.25),
        "inpMs": inp, "inpRating": None if inp is None else _rate(inp, 200, 500),
        "opportunities": _opportunities(audits),
    }


def fetch_psi_results(url: str, api_key: str, client: Optional[httpx.Client] = None) -> dict:
    params = {"url": url, "strategy": "mobile", "category": "PERFORMANCE", "key": api_key}
    http = client or httpx.Client(timeout=120)
    try:
        res = http.get(PSI_ENDPOINT, params=params)
    finally:
        if client is None:
            http.close()
    if not res.is_success:
        raise RuntimeError(f"PSI API returned {res.status_code}")
    return parse_psi_response(res.json())
