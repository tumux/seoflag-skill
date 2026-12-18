"""Tells a bot-protection challenge page apart from an ordinary refusal, so the
report can say what stood in the way. The markers follow Scrapling's Cloudflare
detector (engines/_browsers/_base.py) plus the headers Cloudflare sets."""
import re
from typing import Optional

from bs4 import BeautifulSoup

# Statuses a challenge or a WAF refusal arrives with; other failures are ordinary HTTP errors.
BLOCK_STATUSES = (401, 403, 429, 503)
_CF_CHALLENGE_TYPES = ("non-interactive", "managed", "interactive")
_JUST_A_MOMENT = re.compile(r"just a moment|attention required|checking (your|if the site connection is) ", re.I)


def classify_block(status: int, headers: dict, html: str) -> Optional[str]:
    """A short kind for a challenge page ('cloudflare-managed', 'cloudflare-interactive',
    'cloudflare-non-interactive', 'cloudflare-embedded', 'cloudflare'), or None when the
    response is a plain refusal rather than a challenge."""
    if status not in BLOCK_STATUSES:
        return None
    lower = {k.lower(): v for k, v in headers.items()}
    if lower.get("cf-mitigated", "").lower() == "challenge":
        return _cloudflare_type(html) or "cloudflare-managed"
    kind = _cloudflare_type(html)
    if kind:
        return kind
    if "cloudflare" in lower.get("server", "").lower():
        title = BeautifulSoup(html[:20000], "lxml").title
        if title and _JUST_A_MOMENT.search(title.get_text()):
            return "cloudflare"
    return None


def _cloudflare_type(html: str) -> Optional[str]:
    for ctype in _CF_CHALLENGE_TYPES:
        if f"cType: '{ctype}'" in html:
            return f"cloudflare-{ctype}"
    if "challenges.cloudflare.com/turnstile/v" in html:
        return "cloudflare-embedded"
    return None


def describe_block(kind: Optional[str], status: int) -> str:
    if kind is None:
        return f"The page responded with HTTP {status}."
    if kind == "cloudflare-embedded":
        return f"The page responded with HTTP {status} and shows a Cloudflare Turnstile check."
    return f"The page responded with HTTP {status} behind a Cloudflare challenge ({kind.removeprefix('cloudflare-') or 'challenge'})."
