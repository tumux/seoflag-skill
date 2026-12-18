"""The SSRF guard: only public http(s) hosts are ever fetched."""
import asyncio
import ipaddress
import re
import socket
from typing import Awaitable, Callable

import httpx

from app.engine.types import ScanError
from app.engine.urls import parse_url

ResolveIps = Callable[[str], Awaitable[list[str]]]

_PRIVATE_V4 = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16",
    "172.16.0.0/12", "192.168.0.0/16", "198.18.0.0/15", "224.0.0.0/4", "240.0.0.0/4",
)]
_SCHEME = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


async def default_resolver(hostname: str) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    return [info[4][0] for info in infos]


def is_private_ip(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv4Address):
        return any(addr in net for net in _PRIVATE_V4)
    if addr.ipv4_mapped is not None:
        return is_private_ip(str(addr.ipv4_mapped))
    return addr.is_loopback or addr.is_unspecified or addr.is_link_local or addr in ipaddress.ip_network("fc00::/7")


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
        return True
    except ValueError:
        return False


async def validate_scan_url(value: str, resolve_ips: ResolveIps = default_resolver) -> httpx.URL:
    trimmed = value.strip()
    with_scheme = trimmed if _SCHEME.match(trimmed) else f"https://{trimmed}"
    try:
        url = parse_url(with_scheme)
    except ValueError:
        raise ScanError("invalid_url", "That does not look like a valid URL.")
    if url.scheme not in ("http", "https"):
        raise ScanError("invalid_url", "Only http and https URLs can be scanned.")
    host = url.host.strip("[]").lower()
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        raise ScanError("blocked_host", "This host cannot be scanned.")
    if _is_ip(host):
        if is_private_ip(host):
            raise ScanError("blocked_host", "This host cannot be scanned.")
        return url
    try:
        ips = await resolve_ips(host)
    except Exception:
        raise ScanError("blocked_host", "This hostname could not be resolved.")
    if not ips or any(is_private_ip(ip) for ip in ips):
        raise ScanError("blocked_host", "This host cannot be scanned.")
    return url
