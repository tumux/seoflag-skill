"""Generative engine optimization (GEO): how easily an AI assistant can lift a
quotable, trustworthy passage from the page. AI search tools retrieve pages
from ordinary web indexes, split them into passages and quote the ones that
answer a question directly, carry concrete facts and name who is speaking.

All four checks read the raw HTML only, like the rest of the engine."""
import copy
import re
from typing import Optional

from app.engine.checks.schema import LOCAL_BUSINESS, ORGANIZATION, jsonld_nodes, node_types
from app.engine.types import CheckResult, PageContext
from app.engine.urls import parse_url, raw_path

MIN_WORDS = 150  # below this the page is judged thin by word-count, not here
ANSWER_MIN_WORDS, ANSWER_MAX_WORDS = 8, 80
_CHROME = "script, style, noscript, template, svg, nav, header, footer, aside, form"
_HEADINGS = ["h1", "h2", "h3", "h4", "h5", "h6"]
_BLOCKS = ["p", "ul", "ol", "table", "dl", "blockquote"]

# Headings phrased as the question a searcher asks (EN, LT, DE, FR, ES, PL).
QUESTION = re.compile(r"\?\s*$|^(what|why|how|when|where|who|which|can|is|are|does|do|should|kas|kodėl|kaip|kada|kur|"
                      r"kiek|ar|kuris|kuri|was|warum|wie|wann|wo|wer|welche|kann|qu['’]est|pourquoi|comment|quand|"
                      r"qué|por qué|cómo|cuándo|dónde|czy|jak|dlaczego|ile)\b", re.I)
# Claims an assistant cannot verify or quote as a fact.
VAGUE = re.compile(r"\b(trusted by (?:many|thousands|hundreds)|world[- ]class|industry[- ]leading|best[- ]in[- ]class|"
                   r"cutting[- ]edge|state[- ]of[- ]the[- ]art|leading provider|second to none|unparalleled|unrivall?ed|"
                   r"top[- ]notch|highest quality|best quality|premium quality|innovative solutions?|tailored solutions?|"
                   r"one[- ]stop[- ]shop|game[- ]chang\w+|aukščiausios kokybės|aukštos kokybės|geriausi\w*|profesionalūs sprendimai|"
                   r"inovatyv\w+ sprendim\w+|ilgametė patirtis|individualūs sprendimai|höchste qualität|erstklassig\w*|"
                   r"führende[rn]? anbieter|maßgeschneiderte lösungen)\b", re.I)
NUMBER = re.compile(r"(?<![\w.])(?:\d{1,3}(?:[ ,. ]\d{3})+|\d+(?:[.,]\d+)?)(?:\s?(?:%|€|\$|£|eur|usd|km|m²|m2|kg|h|min|ms|s))?(?![\w])", re.I)


def content_root(ctx: PageContext):
    """The page body without navigation, header, footer, forms and scripts: what an
    assistant would quote. Prefers <main> or <article> when the page has one."""
    root = ctx.soup.select_one("main") or ctx.soup.select_one("article") or ctx.soup.body
    if root is None:
        return None
    clone = copy.copy(root)
    for el in clone.select(_CHROME):
        el.decompose()
    return clone


def _text(el) -> str:
    return re.sub(r"\s+", " ", el.get_text(" ")).strip()


def _words(text: str) -> int:
    return len(text.split())


def _opening(heading) -> Optional[str]:
    """The first block of text after a heading, or None when another heading comes first."""
    for el in heading.find_all_next(_HEADINGS + _BLOCKS):
        if el.name in _HEADINGS:
            return None
        text = _text(el)
        if text:
            return text
    return None


def check_answer_first(ctx: PageContext) -> CheckResult:
    base = {"id": "answer-first", "name": "Answer first", "tier": "paid", "weight": 1}
    root = content_root(ctx)
    if root is None or _words(_text(root)) < MIN_WORDS:
        return {**base, "status": "pass", "value": "too little text to judge",
                "explanation": "The page has too little text for an answer-first structure to matter; content length is judged separately.",
                "fix": "No change needed."}
    sections = [h for h in root.select("h1, h2") if _text(h)]
    if not sections:
        return {**base, "status": "warn", "value": "no H1 or H2 headings",
                "explanation": "The text is not divided into sections, so an AI assistant has no clear passage that answers one question.",
                "fix": "Split the page into sections with H2 headings, and open each with a 1–3 sentence direct answer to the question the heading asks."}
    weak: list[str] = []
    for h in sections:
        opening = _opening(h)
        n = _words(opening) if opening else 0
        if not (ANSWER_MIN_WORDS <= n <= ANSWER_MAX_WORDS):
            label = _text(h)[:60]
            weak.append(f"“{label}” ({'no text before the next heading' if n == 0 else f'{n}-word opening' if n > ANSWER_MAX_WORDS else 'opening too short'})")
    good = len(sections) - len(weak)
    share = good / len(sections)
    status = "pass" if share >= 0.7 else "warn" if share >= 0.3 else "fail"
    value = f"{good} of {len(sections)} sections open with a short, direct answer"
    if status == "pass":
        return {**base, "status": status, "value": value,
                "explanation": "Most sections open with a short, self-contained answer. AI assistants and featured snippets quote exactly these opening sentences.",
                "fix": "No change needed."}
    return {**base, "status": status, "value": value,
            "explanation": "AI assistants assemble answers from short, self-contained passages and favour the sentences right under a heading. "
            f"These sections do not open with one ({ANSWER_MIN_WORDS}–{ANSWER_MAX_WORDS} words): " + "; ".join(weak[:4]) + ".",
            "fix": "Start the page and each H2 section with a direct 1–3 sentence answer that makes sense on its own (who, what, how much, for whom), "
            "then go into detail. Example: “A roof repair in Vilnius costs €40–90 per m² and takes 1–3 days.”"}


def check_extractable_structure(ctx: PageContext) -> CheckResult:
    base = {"id": "extractable-structure", "name": "Lists, tables and question headings", "tier": "paid", "weight": 1}
    root = content_root(ctx)
    words = _words(_text(root)) if root is not None else 0
    if root is None or words < MIN_WORDS:
        return {**base, "status": "pass", "value": "too little text to judge",
                "explanation": "The page has too little text for structure to matter; content length is judged separately.",
                "fix": "No change needed."}
    subheads = [_text(h) for h in root.select("h2, h3") if _text(h)]
    questions = [h for h in subheads if QUESTION.search(h)]
    lists = [el for el in root.select("ul, ol") if len(el.find_all("li", recursive=False)) >= 3]
    tables = [t for t in root.select("table") if len(t.select("tr")) >= 2]
    found = []
    if questions:
        found.append(f"{len(questions)} question heading{'s' if len(questions) != 1 else ''}")
    if lists:
        found.append(f"{len(lists)} list{'s' if len(lists) != 1 else ''}")
    if tables:
        found.append(f"{len(tables)} table{'s' if len(tables) != 1 else ''}")
    value = ", ".join(found) if found else "no question headings, lists or tables"
    has_shape = bool(lists or tables)
    has_questions = bool(questions) or len(subheads) >= 3
    if has_shape and has_questions:
        return {**base, "status": "pass", "value": value,
                "explanation": "The content is split into headed sections with lists or tables, which AI retrieval systems lift as clean passages.",
                "fix": "No change needed."}
    status = "fail" if not found and words >= 600 else "warn"
    missing = []
    if not has_questions:
        missing.append("phrase some H2/H3 headings as the questions customers ask (“How much does it cost?”)")
    if not has_shape:
        missing.append("put steps, features and options in bulleted lists, and comparisons, prices or specs in an HTML table")
    return {**base, "status": status, "value": value,
            "explanation": f"The page has {words} words of mostly running text. AI search tools cut pages into passages; question headings, "
            "lists and tables map straight onto the questions people ask and are quoted far more often than long paragraphs.",
            "fix": "To make passages easy to extract: " + "; ".join(missing) + "."}


def check_fact_density(ctx: PageContext) -> CheckResult:
    base = {"id": "fact-density", "name": "Facts and sources", "tier": "paid", "weight": 1}
    root = content_root(ctx)
    text = _text(root) if root is not None else ""
    words = _words(text)
    if words < MIN_WORDS:
        return {**base, "status": "pass", "value": "too little text to judge",
                "explanation": "The page has too little text to measure; content length is judged separately.", "fix": "No change needed."}
    numbers = len(NUMBER.findall(text))
    vague = list(dict.fromkeys(m.group(0).lower() for m in VAGUE.finditer(text)))
    host = ctx.final_url.host.removeprefix("www.")
    sources = set()
    for a in root.select("a[href]"):
        try:
            target = parse_url(a.get("href") or "", ctx.final_url)
        except ValueError:
            continue
        if target.scheme.startswith("http") and target.host.removeprefix("www.") != host:
            sources.add(target.host)
    per100 = numbers / words * 100
    value = f"{numbers} figures in {words} words ({per100:.1f} per 100), {len(sources)} external source{'s' if len(sources) != 1 else ''}"
    if vague:
        value += f", {len(vague)} vague claim{'s' if len(vague) != 1 else ''}"
    dense = per100 >= 1.0
    if dense and len(vague) <= 1:
        return {**base, "status": "pass", "value": value,
                "explanation": "The page states concrete figures (prices, dates, quantities) that AI assistants can verify and quote.",
                "fix": "No change needed."}
    status = "fail" if per100 < 0.3 and len(vague) >= 2 else "warn"
    problems = []
    if not dense:
        problems.append(f"few concrete figures ({per100:.1f} per 100 words)")
    if len(vague) > 1:
        problems.append("marketing claims an assistant cannot check: " + ", ".join(f"“{v}”" for v in vague[:5]))
    return {**base, "status": status, "value": value,
            "explanation": "AI assistants prefer verifiable statements over marketing language, and cite pages that give numbers, dates and sources. "
            "Found " + " and ".join(problems) + ".",
            "fix": "Replace general claims with specifics: prices, sizes, delivery times, years in business, number of customers or projects, "
            "test results, dates. Link to primary sources (standards, studies, official data) where you cite them. "
            "“Trusted by many teams” becomes “Used by 340 companies in 12 countries since 2016”."}


def _brand(ctx: PageContext, orgs: list[dict]) -> Optional[str]:
    for node in orgs:
        if isinstance(node.get("name"), str) and node["name"].strip():
            return node["name"].strip()
    site = ctx.soup.select_one('meta[property="og:site_name"]')
    if site and (site.get("content") or "").strip():
        return site["content"].strip()
    title = ctx.soup.select_one("title")
    parts = re.split(r"\s[|–—·-]\s", _text(title)) if title else []
    return parts[-1].strip() if len(parts) > 1 else None


def check_entity_definition(ctx: PageContext) -> CheckResult:
    """Only the homepage and About pages have to say who the business is; on other
    pages it is enough that the site names itself."""
    base = {"id": "entity-definition", "name": "Who you are, what, for whom, where", "tier": "paid", "weight": 2}
    nodes, _top, _invalid = jsonld_nodes(ctx.soup)
    orgs = [n for n in nodes if set(node_types(n)) & ORGANIZATION or any(t.endswith("Business") for t in node_types(n))]
    brand = _brand(ctx, orgs)
    path = raw_path(ctx.final_url).lower()
    key_page = path in ("", "/") or bool(re.search(r"about|apie|uber|ueber|über|a-propos|quienes|chi-siamo|o-nas|over-ons", path))
    if not key_page:
        if brand:
            return {**base, "status": "pass", "value": f"site name: {brand}",
                    "explanation": "The page names the business behind it. The full description of who you are belongs on the homepage and About page.",
                    "fix": "No change needed."}
        return {**base, "status": "warn", "value": "no site name found",
                "explanation": "Nothing on the page names the business: no Organization schema, og:site_name or brand in the title. AI assistants cannot tell whose page this is.",
                "fix": 'Add your brand to the title ("Page topic | Brand"), an og:site_name meta tag and Organization JSON-LD.'}
    root = content_root(ctx)
    intro = " ".join(_text(root).split()[:150]) if root is not None else ""
    h1 = " ".join(_text(h) for h in ctx.soup.select("h1"))
    missing, found = [], []
    if not brand:
        missing.append("the business name (no Organization schema, og:site_name or brand in the title)")
    elif brand.lower() in (h1 + " " + intro).lower():
        found.append(f"names {brand} up front")
    else:
        missing.append(f"the name “{brand}” in the H1 or opening text")
    org = orgs[0] if orgs else {}
    meta_desc = ctx.soup.select_one('meta[name="description" i]')
    if org.get("description") or (meta_desc and len((meta_desc.get("content") or "").split()) >= 8):
        found.append("what you offer")
    else:
        missing.append("a one-sentence description of what you offer (Organization description or meta description)")
    is_local = any(set(node_types(n)) & LOCAL_BUSINESS or any(t.endswith("Business") for t in node_types(n)) for n in orgs)
    if org.get("address") or org.get("areaServed") or org.get("location"):
        found.append("where you operate")
    else:
        missing.append("where you operate (address or areaServed in the Organization/LocalBusiness JSON-LD)")
    if not orgs:
        missing.append("Organization or LocalBusiness JSON-LD that ties the name, description, place and profiles together")
    if not missing:
        return {**base, "status": "pass", "value": ", ".join(found),
                "explanation": "The page states plainly who the business is, what it offers and where. AI assistants store businesses as entities and use exactly these facts when recommending one.",
                "fix": "No change needed."}
    status = "fail" if not brand or len(missing) >= 3 else "warn"
    return {**base, "status": status, "value": "missing: " + "; ".join(missing),
            "explanation": "AI assistants organise knowledge around named entities. To recommend you they need to read, in one place, who you are, what you offer, "
            "for whom and where. This " + ("homepage" if path in ("", "/") else "About page") + " does not state: " + "; ".join(missing) + ".",
            "fix": "Open the page with one factual sentence such as “Brand is a family-run guesthouse in Nida, Lithuania, with 8 rooms for couples and families.” "
            f"Mirror it in {'LocalBusiness' if is_local else 'Organization'} JSON-LD with name, description, url, logo, address or areaServed, and sameAs links, "
            "and use the same name and wording on your social and directory profiles."}
