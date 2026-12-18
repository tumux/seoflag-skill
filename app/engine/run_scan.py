import asyncio
from dataclasses import dataclass

from app.engine.checks.registry import ALL_CHECKS
from app.engine.fetch_page import build_page_context
from app.engine.fetcher import ScanFetcher
from app.engine.page_extract import build_page_extract
from app.engine.score import compute_score
from app.engine.types import CheckResult, ScanError
from app.engine.url_validation import ResolveIps, default_resolver, validate_scan_url


DNS_TIMEOUT_S = 5.0


@dataclass
class ScanOutcome:
    final_url: str
    score: int
    results: list[CheckResult]
    extract: dict


async def run_scan(raw_url: str, fetcher: ScanFetcher, *, resolve_ips: ResolveIps = default_resolver) -> ScanOutcome:
    try:
        # A slow authoritative nameserver must not hold a worker indefinitely.
        url = await asyncio.wait_for(validate_scan_url(raw_url, resolve_ips), DNS_TIMEOUT_S)
    except asyncio.TimeoutError:
        raise ScanError("fetch_timeout", "The site's DNS took too long to answer.")
    ctx = await build_page_context(url, fetcher, resolve_ips=resolve_ips)
    results = [check(ctx) for check in ALL_CHECKS]
    return ScanOutcome(final_url=str(ctx.final_url), score=compute_score(results), results=results,
                       extract=build_page_extract(ctx))
