"""Shapes shared by the engine. Check results stay plain dicts with the exact
keys the TypeScript engine stored, so rows written before the port still read."""
from dataclasses import dataclass, field
from typing import Literal, NotRequired, Optional, TypedDict

import httpx
from bs4 import BeautifulSoup

CheckStatus = Literal["pass", "warn", "fail"]


class CheckResult(TypedDict):
    id: str
    name: str
    tier: Literal["free", "paid"]
    status: CheckStatus
    weight: int
    value: str
    explanation: str
    fix: str
    # "ai" for the AI-readiness checks, shown in their own section; absent on the rest.
    group: NotRequired[Literal["ai"]]


class ShareImageProbe(TypedDict):
    """What fetching the page's og:image found. None when the page has no og:image."""
    url: str
    ok: bool
    status: Optional[int]
    contentType: Optional[str]
    bytes: Optional[int]
    width: Optional[int]
    height: Optional[int]
    reason: Optional[Literal["unreachable", "not_image", "undecodable"]]


class ScriptProbe(TypedDict):
    """One external <script src> as fetching it found it. bytes is the decoded
    (uncompressed) size read, capped; transferBytes the Content-Length, if sent."""
    url: str
    ok: bool
    status: Optional[int]
    bytes: Optional[int]
    transferBytes: Optional[int]
    truncated: bool


@dataclass
class PageContext:
    url: httpx.URL
    final_url: httpx.URL
    status: int
    html: str
    soup: BeautifulSoup
    robots_txt: Optional[str]
    sitemap_found: bool
    headers: dict = field(default_factory=dict)
    share_image: Optional[ShareImageProbe] = None
    # Final URLs of each redirect hop, in order; empty when the page answered directly.
    redirect_chain: list = field(default_factory=list)
    # HTTP status of each redirect hop (301, 302…), parallel to redirect_chain.
    redirect_statuses: list = field(default_factory=list)
    # /llms.txt as text when it answered 2xx with a non-HTML body; None when missing or unreachable.
    llms_txt: Optional[str] = None
    # External scripts measured by script_probe; None when they were not fetched.
    scripts: Optional[list] = None
    # How the other addresses of this page answer (fetch_page.probe_variants): "http" (the
    # http:// form of an https page) and "host" (the www / non-www twin), each a dict with
    # url, status, location and error; None when that variant was not probed.
    variants: Optional[dict] = None
    # What a made-up URL on the site answered (soft-404 probe): url, status, location, error.
    not_found_probe: Optional[dict] = None


ScanErrorCode = Literal[
    "invalid_url", "blocked_host", "fetch_timeout", "dns_failure", "http_error", "not_html",
    "too_large", "blocked", "blocked_challenge", "not_found", "server_error", "robots_disallowed",
]


class ScanError(Exception):
    def __init__(self, code: ScanErrorCode, message: str):
        super().__init__(message)
        self.code = code
        self.message = message
