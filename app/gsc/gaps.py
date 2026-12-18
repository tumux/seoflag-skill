"""Content gaps from Google Search Console: which searches Google already shows a site
for, but no page on the site is written for. Pure analysis, shared by the paid report
(app/gsc/job.py) and the free local skill (.claude/skills/seoflag/scripts/gaps.py).

Queries with real impressions but a weak position (default 8-30) or a poor
click-through rate, where no page targets them in its title, H1, headings or URL, are
grouped into topics; each topic becomes a new page or a new section of an existing
page in one copy/paste-ready prompt for a coding agent.
"""
import re
import unicodedata
from typing import Optional
from urllib.parse import urlparse


# A query counts as targeted when this share of its words is in a page's title, H1,
# headings or URL.
COVERED = 0.75
# Two queries are one topic when this share of the shorter one's words is in the other.
SAME_TOPIC = 0.6
# Typical organic click-through rate by position (1-7). Below half of it, the result
# is shown but not chosen: often a sign the page does not answer that search.
EXPECTED_CTR = {1: 0.28, 2: 0.15, 3: 0.10, 4: 0.07, 5: 0.05, 6: 0.04, 7: 0.03}

STOPWORDS = set("""
a an the and or of for to in on at by with from as is are be was were it its this that these those
what which who whom how why when where can do does did i you we my your our me us vs versus
best top free online near new 2024 2025 2026 2027
ir ar bei kaip kas kur kada kodel kuris kuri kurie su be per prie uz is iki nuo apie del
tai ta tas mano tavo jusu musu yra buvo bus kad jei arba ne net tik dar jau
""".split())
_WORD = re.compile(r"\w+", re.UNICODE)


# --- text matching ---

def fold(text: str) -> str:
    """Lower case without accents, so "kainą" and "kaina" are the same word."""
    text = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in text if not unicodedata.combining(c))


def words(text: str) -> list[str]:
    return [w for w in _WORD.findall(fold(text or "").replace("_", " ")) if len(w) > 1 or w.isdigit()]


def significant(text: str) -> list[str]:
    """The words of a query that say what it is about, in order, without repeats."""
    return list(dict.fromkeys(w for w in words(text) if w not in STOPWORDS))


def same_word(a: str, b: str) -> bool:
    """Equal, or the same stem with a different ending (tool/tools, audit/auditas,
    skaiciuokle/skaiciuokles). Short words must match exactly."""
    if a == b:
        return True
    if min(len(a), len(b)) < 4:
        return False
    common = 0
    for x, y in zip(a, b):
        if x != y:
            break
        common += 1
    return common >= max(4, min(len(a), len(b)) - 2)


class Vocab:
    """The words of a text, with stem-tolerant lookup."""

    def __init__(self, text_words):
        self.words = set(text_words)
        self.by_prefix: dict = {}
        for w in self.words:
            if len(w) >= 4:
                self.by_prefix.setdefault(w[:4], set()).add(w)

    def has(self, word: str) -> bool:
        if word in self.words:
            return True
        return len(word) >= 4 and any(same_word(word, w) for w in self.by_prefix.get(word[:4], ()))


def share_in(query_words: list[str], vocab: Vocab) -> float:
    return sum(1 for w in query_words if vocab.has(w)) / len(query_words) if query_words else 0.0


def same_topic(a: list[str], b: list[str]) -> bool:
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if not short:
        return False
    hits = sum(1 for w in short if any(same_word(w, x) for x in long_))
    return hits / len(short) >= SAME_TOPIC


def norm_url(url: str) -> str:
    """For matching Search Console URLs with crawled ones: no scheme, no www, no trailing slash."""
    p = urlparse(url)
    host = (p.hostname or "").lower()
    host = host[4:] if host.startswith("www.") else host
    path = p.path.rstrip("/") or "/"
    return host + path + (f"?{p.query}" if p.query else "")


def path_of(url: str) -> str:
    p = urlparse(url)
    return (p.path or "/") + (f"?{p.query}" if p.query else "")


def slugify(text: str) -> str:
    return "-".join(words(text))[:60].strip("-") or "page"



def crawled_pages(crawl) -> list[dict]:
    """The pages of a site_crawl.CrawlResult run with keep_text=True, as analyse() reads them."""
    return [{"url": r.final_url, "title": r.title or "", "description": r.description or "",
             "h1": r.h1, "headings": r.headings, "text": r.text, "words": r.words, "noindex": r.noindex}
            for r in crawl.pages if r.html and 200 <= (r.status or 0) < 300]


def brand_filter(site_url: str, extra: Optional[str] = None) -> Optional[re.Pattern]:
    """Searches for the site's own name are not content gaps: the domain label is always
    left out, plus any extra regex (other brand spellings)."""
    host_label = (urlparse(site_url).hostname or "").removeprefix("www.").split(".")[0]
    patterns = [re.escape(fold(host_label))] if len(host_label) > 2 else []
    if extra:
        patterns.append(f"(?:{fold(extra)})")
    return re.compile("|".join(patterns)) if patterns else None


# --- Search Console properties ---

def pick_property(properties: list[dict], url: str) -> Optional[str]:
    """The property that covers url: the longest matching URL-prefix property, else the domain property."""
    target = norm_url(url)
    host = target.split("/", 1)[0]
    prefixes = [p["siteUrl"] for p in properties if not p["siteUrl"].startswith("sc-domain:")
                and target.startswith(norm_url(p["siteUrl"]).rstrip("/"))]
    if prefixes:
        return max(prefixes, key=len)
    domains = [p["siteUrl"] for p in properties if p["siteUrl"].startswith("sc-domain:")
               and (host == p["siteUrl"][10:] or host.endswith("." + p["siteUrl"][10:]))]
    return max(domains, key=len) if domains else None



# --- the analysis ---

def aggregate(rows: list[dict]) -> list[dict]:
    """Search Console rows (query x page) into one entry per query, with the pages Google showed."""
    by_query: dict = {}
    for r in rows:
        query, page = r["keys"][0], r["keys"][1]
        q = by_query.setdefault(query, {"query": query, "impressions": 0, "clicks": 0, "_pos": 0.0, "pages": {}})
        q["impressions"] += r["impressions"]
        q["clicks"] += r["clicks"]
        q["_pos"] += r["position"] * r["impressions"]
        q["pages"][page] = q["pages"].get(page, 0) + r["impressions"]
    out = []
    for q in by_query.values():
        q["position"] = round(q.pop("_pos") / q["impressions"], 1) if q["impressions"] else None
        q["ctr"] = q["clicks"] / q["impressions"] if q["impressions"] else 0.0
        q["pages"] = [u for u, _ in sorted(q["pages"].items(), key=lambda kv: -kv[1])]
        out.append(q)
    return sorted(out, key=lambda q: -q["impressions"])


def opportunity(q: dict, *, min_impressions: int, positions: tuple) -> Optional[str]:
    """Why a query is worth a look: "position" (shown, but too low to be clicked) or "ctr"
    (high enough, but rarely chosen); None when it is not worth it."""
    if q["impressions"] < min_impressions or q["position"] is None:
        return None
    if positions[0] <= q["position"] <= positions[1]:
        return "position"
    expected = EXPECTED_CTR.get(max(1, round(q["position"])))
    if expected and q["position"] < positions[0] and q["ctr"] < expected / 2:
        return "ctr"
    return None


def analyse(queries: list[dict], pages: list[dict], *, min_impressions: int = 10, positions: tuple = (8, 30),
            exclude: Optional[re.Pattern] = None, max_topics: int = 15) -> dict:
    indexed = []
    for p in pages:
        strong = words(" ".join([p["title"], *p["h1"], *p["headings"], path_of(p["url"]).replace("-", " ")]))
        body = words(p["description"] + " " + p["text"])
        indexed.append((p, Vocab(strong), Vocab(strong + body)))
    by_url = {norm_url(p["url"]): (p, s, b) for p, s, b in indexed}

    candidates, covered = [], []
    for q in queries:
        reason = opportunity(q, min_impressions=min_impressions, positions=positions)
        if reason is None or (exclude and exclude.search(fold(q["query"]))):
            continue
        qw = significant(q["query"])
        if not qw:
            continue
        ranked = [by_url[norm_url(u)] for u in q["pages"] if norm_url(u) in by_url]
        best_strong = max(((share_in(qw, s), p) for p, s, _ in indexed), key=lambda x: x[0], default=(0.0, None))
        if best_strong[0] >= COVERED:
            covered.append({**q, "reason": reason, "targetedBy": best_strong[1]["url"]})
            continue
        # A page that already has every word in its text gets a section, not a new page. The
        # page Google shows for the query wins over another page with the same words.
        mentions = [(p, share_in(qw, b)) for p, _, b in ranked] + [(p, share_in(qw, b)) for p, _, b in indexed]
        host, share = max(mentions, key=lambda x: x[1], default=(None, 0.0))
        candidates.append({**q, "reason": reason, "words": qw,
                           "action": "section" if share >= 1.0 else "new-page",
                           "host": host["url"] if host and share >= 1.0 else None,
                           "closest": host["url"] if host and share > 0 else None})

    topics: list = []
    for c in candidates:  # already sorted by impressions: the head of a topic is its biggest query
        for t in topics:
            if same_topic(c["words"], t["queries"][0]["words"]):
                t["queries"].append(c)
                break
        else:
            topics.append({"queries": [c]})
    for t in topics:
        qs = t["queries"]
        t["head"] = qs[0]["query"]
        t["impressions"] = sum(q["impressions"] for q in qs)
        t["clicks"] = sum(q["clicks"] for q in qs)
        t["position"] = round(sum(q["position"] * q["impressions"] for q in qs) / t["impressions"], 1)
        new_page = sum(q["impressions"] for q in qs if q["action"] == "new-page")
        t["action"] = "new-page" if new_page * 2 >= t["impressions"] else "section"
        hosts = [q["host"] for q in qs if q["host"]]
        t["host"] = max(set(hosts), key=hosts.count) if t["action"] == "section" and hosts else None
        shown = [u for q in qs for u in q["pages"][:1]]
        t["shownPage"] = max(set(shown), key=shown.count) if shown else None
        t["slug"] = "/" + slugify(t["head"])
    topics.sort(key=lambda t: -t["impressions"])
    for i, t in enumerate(topics, 1):
        t["id"] = i
    return {"queriesConsidered": len(candidates) + len(covered), "gapQueries": len(candidates),
            "topics": topics[:max_topics], "topicsTotal": len(topics),
            "covered": sorted(covered, key=lambda q: -q["impressions"])[:15], "coveredTotal": len(covered)}


# --- the prompt ---

def _n(x) -> str:
    return f"{x:,}".replace(",", " ")


def _brief_lines(brief: dict) -> list[str]:
    out = []
    for key, label in (("url", "URL"), ("title", "Title tag"), ("metaDescription", "Meta description"), ("h1", "H1")):
        if brief.get(key):
            out.append(f"- **{label}:** {brief[key]}")
    if brief.get("outline"):
        out.append("- **Outline:**")
        out += [f"  - {h}" for h in brief["outline"]]
    if brief.get("faq"):
        out.append("- **FAQ:**")
        out += [f"  - {h}" for h in brief["faq"]]
    if brief.get("internalLinks"):
        out.append("- **Link to it from:** " + ", ".join(brief["internalLinks"]))
    if brief.get("notes"):
        out.append(f"- **Notes:** {brief['notes']}")
    return out


def to_markdown(saved: dict, result: dict, briefs: Optional[dict] = None) -> str:
    site = saved["url"]
    by_topic = {b.get("topic"): b for b in (briefs or {}).get("briefs", [])}
    lo, hi = saved["positions"]
    md = [f"# Content gaps for {site}", "",
          f"From Google Search Console ({saved['property']}, {saved['startDate']} to {saved['endDate']}) and a crawl "
          f"of {saved['crawl']['pagesCrawled']} pages. These are searches Google already shows this site for, with "
          f"at least {saved['minImpressions']} impressions, at position {lo:g}–{hi:g} or with a click-through rate far "
          f"below normal for their position, that **no page on the site is written for** (not in any title, H1, "
          f"heading or URL). {result['gapQueries']} such queries, grouped into {result['topicsTotal']} topics; "
          f"the {len(result['topics'])} biggest are below.", "",
          "## Instructions for the coding agent", "",
          "You are working in this website's source code. For each topic, make the change it names:", "",
          "- **New page**: create one page for the topic at the suggested URL (adapt it to the site's routing). "
          "A unique title tag of 30–60 characters that starts with the main query, a meta description of "
          "70–160 characters, exactly one H1 with the main query, H2 sections that answer the other queries "
          "of the topic, and enough useful content to answer the search fully (usually 600+ words). Add it to "
          "the sitemap and link to it from the page Google shows now and from a relevant menu or hub page.",
          "- **Section**: do not create a new page (it would compete with the existing one). Add an H2 section "
          "for the topic to the named page, answering its queries, and work the main query into that page's "
          "title or H1 if it fits naturally.",
          "- Write in the site's language and voice. Use only true facts about this business and its products; "
          "where a fact is needed and unknown (prices, numbers, guarantees), leave a clearly marked TODO "
          "instead of inventing it. No fake reviews or statistics.",
          "- Add FAQPage or other JSON-LD only where the page really has that content.",
          "- Do not change the URLs of existing pages.", ""]
    if not result["topics"]:
        md += ["## Topics", "", "No content gaps found with these thresholds. Lower the minimum impressions "
               "or widen the position range to look further.", ""]
    else:
        md += ["## Topics", ""]
    for t in result["topics"]:
        kind = "New page" if t["action"] == "new-page" else f"Section on {path_of(t['host'])}"
        ctr = t["clicks"] / t["impressions"] * 100 if t["impressions"] else 0
        md += [f"### {t['id']}. {kind}: “{t['head']}”", "",
               f"{_n(t['impressions'])} impressions, {_n(t['clicks'])} clicks ({ctr:.1f}% CTR), "
               f"average position {t['position']}.", ""]
        if t["shownPage"]:
            md.append(f"- **Google shows now:** {path_of(t['shownPage'])}")
        if t["action"] == "new-page":
            md.append(f"- **Suggested URL:** {t['slug']}")
            closest = next((q["closest"] for q in t["queries"] if q["closest"]), None)
            if closest:
                md.append(f"- **Closest existing content:** {path_of(closest)} (mentions some of the words; "
                          "link the new page from there)")
        brief = by_topic.get(t["id"])
        if brief:
            md += _brief_lines(brief)
        md += ["", "| Query | Impressions | Clicks | Position | Why |", "|---|---|---|---|---|"]
        for q in t["queries"][:12]:
            why = "low position" if q["reason"] == "position" else "low CTR"
            md.append(f"| {q['query']} | {_n(q['impressions'])} | {_n(q['clicks'])} | {q['position']} | {why} |")
        if len(t["queries"]) > 12:
            md.append(f"| …and {len(t['queries']) - 12} more | | | | |")
        md.append("")
    if result["covered"]:
        md += ["## Already targeted (no new pages for these)", "",
               f"{result['coveredTotal']} weak queries already have a page whose title, H1, headings or URL "
               "targets them. They need a better page, not another one, so leave them out of this task:", ""]
        md += [f"- “{q['query']}” → {path_of(q['targetedBy'])} (position {q['position']}, "
               f"{_n(q['impressions'])} impressions)" for q in result["covered"][:10]]
        md.append("")
    md += ["## When done", "",
           "List the pages and sections you added. After deploying, request indexing of the new URLs in "
           "Search Console (URL inspection) and re-run the content-gap check in 4–6 weeks."]
    return "\n".join(md) + "\n"
