"""WHATWG-style URL helpers over httpx.URL: a parsed URL always has a path
('https://a.com' → 'https://a.com/'), and relative references resolve against a base."""
from typing import Optional

from urllib.parse import urlsplit

import re

import httpx

_FORBIDDEN_HOST = re.compile(r'[\s<>^|\\"{}`%]')


def parse_url(value: str, base: Optional[httpx.URL] = None) -> httpx.URL:
    """Parse (and optionally resolve against base). Raises ValueError when unusable."""
    try:
        url = base.join(value) if base is not None else httpx.URL(value)
    except Exception as e:  # httpx raises InvalidURL and friends
        raise ValueError(str(e)) from e
    if url.scheme in ("http", "https"):
        if not url.host:
            raise ValueError("URL has no host")
        # A browser's URL parser refuses these in a host; httpx does not.
        if _FORBIDDEN_HOST.search(url.host):
            raise ValueError("URL host has forbidden characters")
        # Normalize like a browser's URL parser: default port dropped, empty path is '/'.
        url = url.copy_with(port=url.port, path=url.path or "/")
        if urlsplit(str(url)).path == "":
            url = httpx.URL(str(url).split("?", 1)[0].split("#", 1)[0] + "/" + str(url)[len(str(url).split("?", 1)[0].split("#", 1)[0]):])
    return url


def href(url: httpx.URL) -> str:
    return str(url)


def origin(url: httpx.URL) -> str:
    port = f":{url.port}" if url.port else ""
    return f"{url.scheme}://{url.host}{port}"


def authority(url: httpx.URL) -> str:
    """RFC 9421 @authority: host, plus the port only when it is not the scheme default."""
    return f"{url.host}:{url.port}" if url.port else url.host


def raw_path(url: httpx.URL) -> str:
    """The percent-encoded path, as a browser's URL.pathname gives it (httpx's .path decodes).
    robots.txt rules are matched against this form."""
    return urlsplit(str(url)).path or "/"
