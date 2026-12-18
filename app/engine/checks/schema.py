"""JSON-LD reading shared by the structured-data and trust-signal checks, and the
properties each common schema.org type needs to qualify for Google's rich results."""
import json
from typing import Any

# Required (or, for Article, the ones Google's Rich Results Test asks for first).
# Each entry is a property, or a tuple of alternatives where any one is enough.
REQUIRED: dict[str, list] = {
    "Article": ["headline", "author", "datePublished"],
    "NewsArticle": ["headline", "author", "datePublished"],
    "BlogPosting": ["headline", "author", "datePublished"],
    "Product": ["name", ("offers", "review", "aggregateRating")],
    "FAQPage": ["mainEntity"],
    "BreadcrumbList": ["itemListElement"],
    "Organization": ["name"],
    "LocalBusiness": ["name", "address"],
    "Event": ["name", "startDate", "location"],
    "Recipe": ["name", "image"],
    "Review": ["author", "itemReviewed", "reviewRating"],
    "JobPosting": ["title", "description", "datePublished", "hiringOrganization", "jobLocation"],
    "Person": ["name"],
    "VideoObject": ["name", "thumbnailUrl", "uploadDate"],
    "Course": ["name", "description"],
    "SoftwareApplication": ["name", ("offers", "aggregateRating", "review")],
    "WebApplication": ["name", ("offers", "aggregateRating", "review")],
}
# Common LocalBusiness subtypes; anything ending in "Business" also counts.
LOCAL_BUSINESS = {"LocalBusiness", "Restaurant", "Hotel", "LodgingBusiness", "BedAndBreakfast", "Store", "Dentist",
                  "MedicalClinic", "Physician", "AutoRepair", "BeautySalon", "HairSalon", "DaySpa", "CafeOrCoffeeShop",
                  "Bakery", "BarOrPub", "FoodEstablishment", "Hostel", "Motel", "Resort", "Campground", "RealEstateAgent",
                  "LegalService", "Attorney", "AccountingService", "HomeAndConstructionBusiness", "Electrician", "Plumber",
                  "GeneralContractor", "RoofingContractor", "TravelAgency", "SportsActivityLocation", "ExerciseGym",
                  "ChildCare", "Optician", "Pharmacy", "VeterinaryCare", "ProfessionalService", "ClothingStore", "OnlineStore"}
ORGANIZATION = {"Organization", "Corporation", "OnlineBusiness", "NGO", "EducationalOrganization", "MedicalOrganization",
                "SportsOrganization", "NewsMediaOrganization"} | LOCAL_BUSINESS
ARTICLE = {"Article", "NewsArticle", "BlogPosting", "TechArticle", "ScholarlyArticle", "Report"}


def jsonld_nodes(soup) -> tuple[list[dict], list[dict], bool]:
    """All JSON-LD entities on the page (nested ones included), the top-level
    entities (blocks and @graph members: what the page declares itself to be),
    and whether any block failed to parse."""
    nodes: list[dict] = []
    top: list[dict] = []
    invalid = False

    def walk(value: Any, is_top: bool, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(value, list):
            for v in value:
                walk(v, is_top, depth + 1)
        elif isinstance(value, dict):
            if "@type" in value:
                nodes.append(value)
                if is_top:
                    top.append(value)
            for key, v in value.items():
                if key != "@context":
                    walk(v, is_top and key == "@graph", depth + 1)

    for el in soup.select('script[type="application/ld+json"]'):
        try:
            walk(json.loads(el.get_text()), True)
        except ValueError:
            invalid = True
    return nodes, top, invalid


def node_types(node: dict) -> list[str]:
    t = node.get("@type")
    if isinstance(t, str):
        return [t]
    return [x for x in t if isinstance(x, str)] if isinstance(t, list) else []


def _present(node: dict, prop: str) -> bool:
    value = node.get(prop)
    return value not in (None, "", [], {})


def missing_properties(node: dict) -> tuple[str, list[str]]:
    """The node's type (as matched in REQUIRED) and the required properties it lacks."""
    for t in node_types(node):
        key = t if t in REQUIRED else "LocalBusiness" if (t in LOCAL_BUSINESS or t.endswith("Business")) else None
        if key is None:
            continue
        missing = []
        for req in REQUIRED[key]:
            options = req if isinstance(req, tuple) else (req,)
            if not any(_present(node, p) for p in options):
                missing.append(" or ".join(options))
        return t, missing
    return "", []
