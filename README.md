# SEOFlag skill for Claude Code

A free SEO and AI-visibility audit that runs on your own computer, inside
[Claude Code](https://claude.com/claude-code). It is the same analyzer behind
the paid reports on [seoflag.com](https://seoflag.com).

Ask Claude "seoflag scan https://example.com" and you get:

- **SEO score (0–100)** from 19 checks: title, meta description, H1, HTTPS,
  viewport, image alts, heading outline, canonical, meta robots, robots.txt,
  sitemap, Open Graph (with a real og:image probe), Twitter card, JSON-LD,
  lang, favicon, content length, text/HTML ratio, link profile.
- **AI readiness (0–100)**: whether GPTBot, ClaudeBot, PerplexityBot,
  Google-Extended and other AI crawlers may read the page, whether
  `/llms.txt` exists, and whether `noindex` / `nosnippet` / `noai` hide it
  from AI answers.
- **Mobile performance** (optional): score, LCP, CLS, INP from Google
  PageSpeed Insights.
- **Full-site crawl**: broken pages, duplicate titles and descriptions, thin
  pages, redirect chains, orphan pages, sitemap problems.
- **Content gaps** from your own Google Search Console data: searches you
  already appear for that no page is written for.
- **Written fixes**: Claude writes page-specific fixes from the scan.

No account, no payment and no paid API. Everything runs locally.

## Install

Needs Python 3.11+ and Claude Code.

```bash
git clone https://github.com/tumux/seoflag-skill ~/.claude/skills/seoflag
~/.claude/skills/seoflag/setup.sh
```

Then in Claude Code, in any project:

```
seoflag scan https://example.com
seoflag crawl https://example.com
```

To scan a local dev server, say so ("scan http://localhost:3000"): the
scanner refuses private addresses unless asked.

You can also run the scripts directly:

```bash
~/.claude/skills/seoflag/.venv/bin/python ~/.claude/skills/seoflag/scripts/scan.py https://example.com
```

`SKILL.md` is the full guide Claude follows (scan, crawl, PageSpeed key,
Search Console setup, how fixes are written).

## Want it without the terminal?

[seoflag.com](https://seoflag.com) runs the same checks in the browser, with
a shareable report, PDF/Markdown export and written fixes.

## License

MIT
