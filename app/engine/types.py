"""Shapes shared by the engine. Check results stay plain dicts with the exact
keys the TypeScript engine stored, so rows written before the port still read."""
from dataclasses import dataclass, field
from typing import Literal, Optional, TypedDict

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


ScanErrorCode = Literal[
    "invalid_url", "blocked_host", "fetch_timeout", "dns_failure", "http_error", "not_html",
    "too_large", "blocked", "blocked_challenge", "not_found", "server_error", "robots_disallowed",
]


class ScanError(Exception):
    def __init__(self, code: ScanErrorCode, message: str):
        super().__init__(message)
        self.code = code
        self.message = message
