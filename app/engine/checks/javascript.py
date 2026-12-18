"""Does the page's content exist without JavaScript, and how much JavaScript does it ship?

The engine reads the raw HTML, the same bytes AI crawlers (GPTBot, ClaudeBot,
PerplexityBot) read: none of them runs JavaScript. A page rendered only in the
browser (client-side rendering: an empty <div id="root"> plus a script bundle)
is blank to them, and Google indexes it only after a later, optional render.
Server-side rendering (SSR) or static generation puts the text in the HTML.

No headless browser runs here. The signals are in the HTML itself: how much
visible text it holds, whether a framework's mount point is empty, how much
JavaScript it loads (external files measured by script_probe, plus inline code)
and how much hydration data (Next.js RSC payload, __NEXT_DATA__, window.__NUXT__)
it carries next to the text it repeats.
"""
import re
from typing import Optional

from app.engine.checks.content import body_text
from app.engine.script_probe import is_js_script
from app.engine.types import CheckResult, PageContext

KB = 1024
# Fewer visible words than this in the raw HTML, with a script bundle, is a client-rendered shell.
SHELL_WORDS = 50
# Uncompressed JavaScript the page loads (files + inline). ~1 MB uncompressed is roughly
# 300 KB over the wire, where mobile parse and execute time starts to hurt INP and LCP.
JS_WARN_BYTES = 1024 * KB
SCRIPT_COUNT_WARN = 30
# Hydration data in the HTML: warn when it is both large and most of the document.
PAYLOAD_WARN_BYTES = 100 * KB
PAYLOAD_WARN_SHARE = 0.4
# A bundle this large with almost no text is a shell even without a known mount point.
SHELL_JS_BYTES = 100 * KB

# Empty elements frameworks render into on the client. (selector, framework hint)
MOUNTS = [("#__next", "Next.js"), ("#__nuxt", "Nuxt"), ("#___gatsby", "Gatsby"), ("app-root", "Angular"),
          ("#root", "React"), ("#app", "Vue"), ("#svelte", "Svelte"), ("#q-app", "Quasar"), ("#ember-application", "Ember"),
          ("[data-reactroot]", "React")]

# (framework, regex on the raw HTML)
FRAMEWORKS = [(name, re.compile(rx, re.I)) for name, rx in [
    ("Next.js", r"/_next/static/|self\.__next_f|id=\"__NEXT_DATA__\""),
    ("Nuxt", r"/_nuxt/|window\.__NUXT__|id=\"__NUXT_DATA__\"|id=\"__nuxt\""),
    ("Gatsby", r"id=\"___gatsby\""),
    ("Remix / React Router", r"window\.__remixContext|__reactRouterContext"),
    ("SvelteKit", r"/_app/immutable/|__sveltekit_"),
    ("Astro", r"<astro-island"),
    ("Angular", r"ng-version=|<app-root"),
    ("Qwik", r"q:container"),
    ("Wix", r"static\.parastorage\.com|wix-thunderbolt"),
    ("Webflow", r"data-wf-page|webflow\.js"),
]]

# Inline scripts that carry framework state for hydration rather than code. (label, regex on the text)
_PAYLOAD_JS = re.compile(r"self\.__next_f\.push|window\.__NUXT__|__APOLLO_STATE__|__INITIAL_STATE__|__PRELOADED_STATE__|"
                         r"window\.__remixContext|__staticRouterHydrationData|__reactRouterContext")
_PAYLOAD_IDS = {"__NEXT_DATA__", "__NUXT_DATA__"}
_NOSCRIPT_NAG = re.compile(r"enable javascript|javascript (?:is )?(?:required|disabled)|need to enable|requires javascript", re.I)

FIX_BY_FRAMEWORK = {
    "Next.js": "In Next.js, render the content on the server: keep pages as Server Components (no \"use client\" at the page "
               "or layout root), fetch data in the server component or with getStaticProps/getServerSideProps, and do not wrap "
               "content in dynamic(..., { ssr: false })",
    "Nuxt": "In Nuxt, keep ssr: true (the default) in nuxt.config, do not put content inside <ClientOnly>, and use routeRules "
            "prerender: true for pages that rarely change",
    "React": "This looks like a client-only React app (Create React App or Vite). Move it to a framework that renders on the "
             "server or at build time (Next.js, React Router framework mode, Astro), or prerender each route to static HTML",
    "Vue": "This looks like a client-only Vue app. Move it to Nuxt (server rendering) or prerender each route at build time "
           "(vite-ssg)",
    "Angular": "Turn on Angular SSR with prerendering (ng add @angular/ssr) so each route ships its HTML",
    "Svelte": "Use SvelteKit with ssr enabled (the default) or export const prerender = true",
    "Gatsby": "Gatsby builds static HTML by default; make sure the content is not fetched in useEffect or rendered only on the client",
}


def _kb(n: int) -> str:
    return f"{n / KB / KB:.1f} MB" if n >= KB * KB else f"{round(n / KB)} KB"


def _empty_mount(ctx: PageContext) -> Optional[str]:
    for selector, hint in MOUNTS:
        el = ctx.soup.select_one(selector)
        if el is None:
            continue
        text = re.sub(r"\s+", "", "".join(t for t in el.find_all(string=True)
                                          if t.parent is not None and t.parent.name not in ("script", "style", "noscript", "template")))
        if len(text) < 20:
            return f"{selector} ({hint})"
    return None


def check_js_dependency(ctx: PageContext) -> CheckResult:
    base = {"id": "js-dependency", "name": "Content without JavaScript (SSR)", "tier": "paid", "weight": 2}
    html = ctx.html
    html_bytes = len(html.encode("utf-8", errors="replace")) or 1
    words = len([w for w in body_text(ctx).split(" ") if w])

    inline_js = payload = 0
    for tag in ctx.soup.select("script:not([src])"):
        text = tag.string or tag.get_text() or ""
        size = len(text.encode("utf-8", errors="replace"))
        if tag.get("id") in _PAYLOAD_IDS:
            payload += size
        elif not is_js_script(tag):
            continue  # JSON-LD and other data blocks
        elif _PAYLOAD_JS.search(text):
            payload += size
        else:
            inline_js += size

    external = [s for s in ctx.soup.select("script[src]") if is_js_script(s)]
    probes = ctx.scripts or []
    measured = [p for p in probes if p["ok"] and p["bytes"] is not None]
    unmeasured = len(probes) - len(measured) if ctx.scripts is not None else len(external)
    external_bytes = sum(p["bytes"] for p in measured)
    js_bytes = external_bytes + inline_js

    frameworks = [name for name, rx in FRAMEWORKS if rx.search(html)]
    mount = _empty_mount(ctx)
    if not frameworks and mount:
        frameworks = [mount.split("(")[1].rstrip(")")]
    nag = any(_NOSCRIPT_NAG.search(n.get_text()) for n in ctx.soup.select("noscript"))
    has_js = bool(external) or inline_js > 0

    shell = words < SHELL_WORDS and has_js and (mount is not None or nag or js_bytes >= SHELL_JS_BYTES)
    heavy = js_bytes > JS_WARN_BYTES
    many = len(external) > SCRIPT_COUNT_WARN
    big_payload = payload > PAYLOAD_WARN_BYTES and payload / html_bytes > PAYLOAD_WARN_SHARE

    # value: the measurements, always
    parts = [f"{words} words in the HTML without JavaScript"]
    js = f"{len(external)} script file{'s' if len(external) != 1 else ''}, {_kb(js_bytes)} JavaScript"
    detail = []
    if measured:
        detail.append(f"{_kb(external_bytes)} in {len(measured)} file{'s' if len(measured) != 1 else ''}")
    if inline_js:
        detail.append(f"{_kb(inline_js)} inline")
    if unmeasured:
        detail.append(f"{unmeasured} file{'s' if unmeasured != 1 else ''} not measured")
    if detail:
        js += f" ({', '.join(detail)})"
    parts.append(js)
    if payload:
        parts.append(f"hydration data {_kb(payload)} ({round(payload / html_bytes * 100)}% of the HTML)")
    if frameworks:
        parts.append(", ".join(frameworks))
    value = "; ".join(parts)

    if not (shell or heavy or many or big_payload):
        return {**base, "status": "pass", "value": value,
                "explanation": "The page's text is in the HTML the server sends, so AI crawlers and search engines read it without running "
                               "JavaScript, and the amount of JavaScript is moderate.",
                "fix": "No change needed. Check with View source (not Inspect) after big changes: the main text must be there."}

    why, fixes = [], []
    if shell:
        where = f"the {mount} element is empty and " if mount else ""
        why.append(f"The page is rendered in the browser: {where}the HTML holds only {words} words, so ChatGPT, Claude and Perplexity "
                   "(which never run JavaScript) see a blank page, and Google indexes it only after a later render that can take days or fail")
    if shell:
        fw = next((f for f in frameworks if f in FIX_BY_FRAMEWORK), None)
        fixes.append(FIX_BY_FRAMEWORK.get(fw, "Render the page on the server or prerender it at build time (static HTML) so the text, "
                                               "headings and links are in the HTML; let JavaScript only add interactivity"))
        fixes.append("verify with View source or curl: the headline, main text and links must appear in the raw HTML")
    if heavy:
        why.append(f"The page loads {_kb(js_bytes)} of JavaScript (uncompressed). Phones spend seconds parsing and running that much "
                   "code, which delays the first paint and makes taps feel slow (INP)")
        fixes.append("cut JavaScript: remove unused plugins and third-party tags, load the rest with defer or async, split bundles "
                     "per page, and drop large libraries for lighter ones")
    if many:
        why.append(f"{len(external)} separate script files each cost a request and compete with the page's own content")
        fixes.append("combine or remove script files, and load tag-manager and chat widgets only after the page is idle")
    if big_payload:
        why.append(f"{_kb(payload)} of the HTML ({round(payload / html_bytes * 100)}%) is framework hydration data that repeats the page "
                   "in JSON, so the document is much larger than its text and crawlers with a size limit may cut it")
        fixes.append("send less hydration data: pass only the fields client components need (not whole CMS objects), keep static "
                     "sections as server components, and paginate long lists")
    status = "fail" if shell else "warn"
    fix = "; ".join(fixes)
    return {**base, "status": status, "value": value, "explanation": ". ".join(why) + ".",
            "fix": fix[0].upper() + fix[1:] + "."}
