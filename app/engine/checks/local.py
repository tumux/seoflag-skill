"""Local business details: for a business people visit or call (a guesthouse, a
dentist, a plumber), search engines and AI assistants match the name, address and
phone (NAP) on the site with maps and directories. This check looks for
LocalBusiness structured data with the details they use, and for a phone number
that agrees with the one on the page. Pages with no sign of a physical business
pass as not applicable."""
import re

from app.engine.checks.schema import LOCAL_BUSINESS, jsonld_nodes, node_types
from app.engine.types import CheckResult, PageContext

_MAPS = re.compile(r"(google\.[a-z.]+/maps|maps\.google\.|goo\.gl/maps|maps\.app\.goo\.gl|openstreetmap\.org|maps\.apple\.com)", re.I)


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _same_phone(a: str, b: str) -> bool:
    """Equal on the last 8 digits, so +370 612 34567 matches 8 612 34567."""
    a, b = _digits(a), _digits(b)
    return len(a) >= 6 and len(b) >= 6 and a[-8:] == b[-8:]


def is_local_type(node: dict) -> bool:
    return any(t in LOCAL_BUSINESS or (t.endswith("Business") and t != "OnlineBusiness") for t in node_types(node))


def _address_parts(address) -> set:
    if isinstance(address, list):
        address = address[0] if address else {}
    if isinstance(address, str):
        return {"streetAddress", "addressLocality"} if address.strip() else set()
    if not isinstance(address, dict):
        return set()
    return {k for k in ("streetAddress", "addressLocality", "postalCode", "addressCountry") if str(address.get(k) or "").strip()}


def check_local_business(ctx: PageContext) -> CheckResult:
    base = {"id": "local-business", "name": "Local business details", "tier": "free", "weight": 1}
    nodes, _top, _invalid = jsonld_nodes(ctx.soup)
    local = [n for n in nodes if is_local_type(n)]
    page_phones = [a["href"][4:] for a in ctx.soup.select('a[href^="tel:" i]')]
    has_postal = any("PostalAddress" in node_types(n) for n in nodes) or ctx.soup.find("address") is not None
    has_map = any(_MAPS.search(el.get("href") or el.get("src") or "") for el in ctx.soup.select("a[href], iframe[src]"))
    if not local:
        if page_phones and (has_postal or has_map):
            return {**base, "status": "warn", "value": "phone and address on the page, no LocalBusiness data",
                    "explanation": "The page shows a phone number and an address or map, so it looks like a business people visit, but it "
                                   "has no LocalBusiness structured data. Google Maps, local results and AI assistants answering "
                                   "\"near me\" questions rely on it to confirm name, address, phone and opening hours.",
                    "fix": "Add JSON-LD with the most specific type (Hotel, Dentist, Plumber… or LocalBusiness) and name, address "
                           "(PostalAddress), telephone, openingHoursSpecification, geo and url, written exactly as on your Google "
                           "Business Profile."}
        return {**base, "status": "pass", "value": "not applicable",
                "explanation": "No sign of a physical business (phone plus address or map) on this page, so local details are not needed.",
                "fix": "No change needed. If customers visit or call you, add LocalBusiness structured data."}
    node = local[0]
    kind = next((t for t in node_types(node) if is_local_type({"@type": t})), "LocalBusiness")
    missing = []
    if not str(node.get("name") or "").strip():
        missing.append("name")
    parts = _address_parts(node.get("address"))
    if not {"streetAddress", "addressLocality"} <= parts:
        missing.append("full address (street and city)")
    if not _digits(node.get("telephone")):
        missing.append("telephone")
    if not (node.get("openingHoursSpecification") or node.get("openingHours")):
        missing.append("opening hours")
    if not node.get("geo"):
        missing.append("geo coordinates")
    mismatch = ""
    phone = node.get("telephone")
    if _digits(phone) and page_phones and not any(_same_phone(phone, p) for p in page_phones):
        mismatch = f"the structured-data phone ({phone}) differs from the phone linked on the page ({page_phones[0]})"
    if mismatch:
        return {**base, "status": "warn", "value": f"{kind}: phone mismatch",
                "explanation": f"In {kind}, {mismatch}. Search engines and AI assistants trust a business less when its "
                               "name, address and phone disagree between the site, maps and directories.",
                "fix": "Use one phone number, in the same form, in the structured data, on the page and on your Google Business Profile."}
    if missing:
        core = [m for m in missing if m in ("name", "full address (street and city)", "telephone")]
        return {**base, "status": "warn", "value": f"{kind} without {', '.join(missing)}",
                "explanation": f"The page declares {kind}, but without {', '.join(missing)}. "
                               + ("Without name, address and phone, Google cannot match it with your map listing. " if core else "")
                               + "Opening hours and coordinates let maps and AI assistants answer \"is it open now\" and \"near me\".",
                "fix": f"Add {', '.join(missing)} to the {kind} JSON-LD, matching your Google Business Profile exactly."}
    return {**base, "status": "pass", "value": f"{kind} with name, address, phone, hours and geo",
            "explanation": "LocalBusiness data gives name, address, phone, opening hours and coordinates, and the phone matches the page.",
            "fix": "No change needed. Keep it identical to your Google Business Profile."}
