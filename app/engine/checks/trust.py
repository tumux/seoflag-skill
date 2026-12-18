"""Trust signals (Google's E-E-A-T: experience, expertise, authoritativeness,
trust) that the page's HTML shows: who runs the site and how to reach them, a
privacy policy, an Organization identity in structured data, and, on articles,
who wrote it and when. AI assistants lean on the same signals when they decide
which sources to recommend and cite."""
import re
from datetime import date, datetime, timezone
from typing import Optional

from app.engine.checks.schema import ARTICLE, ORGANIZATION, jsonld_nodes, node_types
from app.engine.types import CheckResult, PageContext

# Matched against link paths and link text; covers the languages SEOFlag's users
# write in (English, Lithuanian, German, French, Spanish, Italian, Polish, Dutch…).
ABOUT = re.compile(r"\babout\b|about[-_]?us|\bapie\b|apie[-_]?mus|\büber\b|ueber[-_]uns|uber[-_]uns|wir[-_]über|"
                   r"a[-_]propos|à propos|qui[-_]sommes|sobre[-_]nosotros|quienes[-_]somos|chi[-_]siamo|o[-_]nas|"
                   r"over[-_]ons|om[-_]oss|our[-_]story|our[-_]team", re.I)
CONTACT = re.compile(r"contact|kontakt|susisiek|contatt|contacto|impressum|imprint|mailto:|tel:", re.I)
PRIVACY = re.compile(r"privacy|privatum|datenschutz|confidentialit|privacidad|privacidade|prywatno|privacybeleid|"
                     r"gdpr|bdar|cookie[-_ ]?polic|slapuk", re.I)
AUTHOR_CLASS = re.compile(r"\b(author|byline|autorius|autor|auteur|writer)\b", re.I)
DATE_META = ('meta[property="article:published_time"]', 'meta[property="article:modified_time"]',
             'meta[name="date" i]', 'meta[itemprop="datePublished"]', 'meta[itemprop="dateModified"]',
             'meta[name="last-modified" i]', 'meta[property="og:updated_time"]')


def _links(ctx: PageContext) -> list[str]:
    out = []
    for a in ctx.soup.select("a[href]"):
        out.append(f"{a.get('href') or ''} {a.get_text(' ', strip=True)}")
    return out


def _is_article(ctx: PageContext, types: set[str]) -> bool:
    og = ctx.soup.select_one('meta[property="og:type"]')
    return bool(types & ARTICLE) or ((og.get("content") or "").strip().lower() == "article" if og else False)


def _has_author(ctx: PageContext, nodes: list[dict]) -> bool:
    if any(node.get("author") for node in nodes):
        return True
    soup = ctx.soup
    if soup.select_one('meta[name="author" i][content], link[rel~="author"], a[rel~="author"], [itemprop="author"], '
                       'meta[property="article:author"]'):
        return True
    candidates = soup.select('[class*="author" i], [class*="byline" i], [class*="autor" i], [class*="writer" i]')
    return any(AUTHOR_CLASS.search(" ".join(el.get("class") or [])) and el.get_text(strip=True)
               for el in candidates if el.name not in ("html", "body", "main"))


def _has_date(ctx: PageContext, nodes: list[dict]) -> bool:
    if any(node.get("datePublished") or node.get("dateModified") for node in nodes):
        return True
    return any(ctx.soup.select_one(sel) for sel in DATE_META) or bool(ctx.soup.select_one("time[datetime]"))


STALE_DAYS = 365


def latest_date(ctx: PageContext, nodes: list[dict]) -> Optional[date]:
    """The newest publish or update date the page declares, if any parses."""
    values = [str(n.get(k)) for n in nodes for k in ("dateModified", "datePublished") if n.get(k)]
    for sel in DATE_META:
        el = ctx.soup.select_one(sel)
        if el and el.get("content"):
            values.append(el["content"])
    values += [t.get("datetime") or "" for t in ctx.soup.select("time[datetime]")]
    found = []
    for v in values:
        m = re.match(r"\s*(\d{4})-(\d{2})-(\d{2})", v)
        if m:
            try:
                found.append(date(int(m[1]), int(m[2]), int(m[3])))
            except ValueError:
                pass
    return max(found) if found else None


def check_trust_signals(ctx: PageContext) -> CheckResult:
    base = {"id": "trust-signals", "name": "Trust signals (E-E-A-T)", "tier": "paid", "weight": 2}
    nodes, top, _invalid = jsonld_nodes(ctx.soup)
    types = {t for node in nodes for t in node_types(node)}
    links = _links(ctx)
    about = any(ABOUT.search(link) for link in links)
    contact = any(CONTACT.search(link) for link in links)
    privacy = any(PRIVACY.search(link) for link in links)
    orgs = [n for n in nodes if set(node_types(n)) & ORGANIZATION or any(t.endswith("Business") for t in node_types(n))]
    same_as = any(n.get("sameAs") for n in orgs)
    article = _is_article(ctx, types)

    missing, fixes, found = [], [], []
    if about or contact:
        found.append(" and ".join(x for x, ok in (("about page", about), ("contact details", contact)) if ok))
    else:
        missing.append("no link to an About or Contact page")
        fixes.append("Link to an About page (who runs the site, since when, real people) and a Contact page with an address, phone or email, from the header or footer.")
    if privacy:
        found.append("privacy policy")
    else:
        missing.append("no privacy policy link")
        fixes.append("Link to a privacy policy from the footer.")
    if not orgs:
        missing.append("no Organization or LocalBusiness structured data")
        fixes.append("Add Organization (or LocalBusiness) JSON-LD with name, url, logo, contact details and sameAs links to your social and business profiles.")
    elif not same_as:
        found.append("Organization schema")
        missing.append("Organization schema has no sameAs links")
        fixes.append("Add sameAs to the Organization JSON-LD: the URLs of your Google Business Profile, LinkedIn, Facebook, Wikipedia or other profiles, so search engines and AI assistants connect them to you.")
    else:
        found.append("Organization schema with sameAs")
    if article:
        if _has_author(ctx, nodes):
            found.append("author")
        else:
            missing.append("article without a named author")
            fixes.append("Name the author on the page with a short bio and a link to an author page, and add author to the Article JSON-LD.")
        if _has_date(ctx, nodes):
            newest = latest_date(ctx, nodes)
            age = (datetime.now(timezone.utc).date() - newest).days if newest else None
            if age is not None and age > STALE_DAYS:
                missing.append(f"last updated {newest.isoformat()}, over {age // 30} months ago")
                fixes.append("Review the article: update facts, prices and dates that changed, then show the new “Last updated” date "
                             "and set dateModified in the JSON-LD. AI assistants prefer recently updated sources for anything time-sensitive.")
            else:
                found.append("publish/update date")
        else:
            missing.append("article without a publish or update date")
            fixes.append("Show when the article was published and last updated, and add datePublished and dateModified to the Article JSON-LD.")
    if ctx.final_url.scheme != "https":
        missing.append("not served over HTTPS")
        fixes.append("Serve the site over HTTPS and redirect http:// to it.")

    if not missing:
        return {**base, "status": "pass", "value": ", ".join(found),
                "explanation": "The page shows who is behind the site, how to reach them and how data is handled"
                + (", and who wrote the article and when" if article else "")
                + ". Search engines and AI assistants weigh these signals when choosing sources to trust.",
                "fix": "No change needed."}
    severe = not (about or contact) and not orgs
    return {**base, "status": "fail" if severe else "warn", "value": "; ".join(missing),
            "explanation": "Search engines (Google calls it E-E-A-T) and AI assistants prefer sources that show who is behind them, how to reach them and, for articles, who wrote them and when. Missing: "
            + "; ".join(missing) + "." + (f" Found: {', '.join(found)}." if found else ""),
            "fix": " ".join(fixes)}
