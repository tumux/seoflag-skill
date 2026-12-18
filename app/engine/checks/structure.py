import json

from app.engine.types import CheckResult, PageContext


def check_heading_hierarchy(ctx: PageContext) -> CheckResult:
    levels = [int(el.name[1]) for el in ctx.soup.select("h1, h2, h3, h4, h5, h6")]
    base = {"id": "heading-hierarchy", "name": "Heading hierarchy", "tier": "paid", "weight": 1}
    if not levels:
        return {**base, "status": "fail", "value": "no headings",
                "explanation": "The page has no headings at all; headings outline the content for crawlers and readers.",
                "fix": "Structure the content with one <h1> and <h2>/<h3> subsections."}
    skip = None
    for prev, cur in zip(levels, levels[1:]):
        if cur > prev + 1:
            skip = f"h{prev} → h{cur}"
            break
    if skip:
        return {**base, "status": "fail", "value": f"level skip: {skip}",
                "explanation": f"Heading levels skip ({skip}). A clean h1→h2→h3 outline helps search engines understand content structure.",
                "fix": "Adjust heading tags so each level is at most one deeper than the previous heading."}
    return {**base, "status": "pass", "value": f"{len(levels)} headings, no skips",
            "explanation": "Headings form a clean hierarchical outline.", "fix": "No change needed."}


def check_lang(ctx: PageContext) -> CheckResult:
    html = ctx.soup.find("html")
    lang = (html.get("lang") or "").strip() if html else ""
    return {"id": "lang", "name": "Language attribute", "tier": "paid", "weight": 1,
            "status": "pass" if lang else "fail", "value": lang or "missing",
            "explanation": f"The page declares its language ({lang})." if lang
            else "The <html> tag has no lang attribute — search engines and screen readers must guess the language.",
            "fix": "No change needed." if lang else 'Add lang to the html tag, e.g. <html lang="en">.'}


def check_favicon(ctx: PageContext) -> CheckResult:
    el = ctx.soup.select_one('head link[rel="icon"], head link[rel="shortcut icon"], head link[rel="apple-touch-icon"]')
    icon = el.get("href") if el else None
    return {"id": "favicon", "name": "Favicon", "tier": "paid", "weight": 1,
            "status": "pass" if icon else "warn", "value": icon if icon is not None else "not declared",
            "explanation": "A favicon is declared; it appears next to your result in Google mobile SERPs and in browser tabs." if icon
            else "No favicon link found. Google shows favicons in mobile results; a missing one looks unpolished.",
            "fix": "No change needed." if icon else 'Add <link rel="icon" href="/favicon.ico"> (plus a 48×48+ PNG variant).'}


def check_structured_data(ctx: PageContext) -> CheckResult:
    blocks = ctx.soup.select('script[type="application/ld+json"]')
    base = {"id": "structured-data", "name": "Structured data (JSON-LD)", "tier": "paid", "weight": 1}
    if not blocks:
        return {**base, "status": "warn", "value": "none found",
                "explanation": "No JSON-LD structured data. Structured data makes the page eligible for rich results (ratings, FAQs, breadcrumbs…).",
                "fix": "Add a JSON-LD <script type=\"application/ld+json\"> block describing the page (Organization, Article, Product… — see schema.org)."}
    types: list[str] = []
    invalid = False
    for el in blocks:
        try:
            parsed = json.loads(el.get_text())
        except ValueError:
            invalid = True
            continue
        top = parsed if isinstance(parsed, list) else [parsed]
        # A single node may hold several entities under @graph.
        nodes = []
        for n in top:
            graph = n.get("@graph") if isinstance(n, dict) else None
            nodes.extend(graph if isinstance(graph, list) else [n])
        for node in nodes:
            t = node.get("@type") if isinstance(node, dict) else None
            if isinstance(t, str):
                types.append(t)
            elif isinstance(t, list):
                types.extend(x for x in t if isinstance(x, str))
    if invalid:
        return {**base, "status": "fail", "value": "invalid JSON",
                "explanation": "A JSON-LD block contains invalid JSON, so search engines ignore it entirely.",
                "fix": "Validate the JSON-LD (e.g. with Google’s Rich Results Test) and fix the syntax error."}
    return {**base, "status": "pass", "value": ", ".join(types) if types else "JSON-LD present",
            "explanation": f"Valid JSON-LD structured data found{' declaring: ' + ', '.join(types) if types else ''}.",
            "fix": "No change needed."}
