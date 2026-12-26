"""Site discovery: sitemap reader and query-prioritized link crawler."""

from __future__ import annotations

import heapq
import re
from urllib.parse import urldefrag, urljoin, urlparse

from lxml import etree

from .config import Settings
from .fetch import AccountCreds, Fetcher
from .guard import Deadline

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.lower()))


def normalize_url(url: str) -> str:
    clean, _ = urldefrag(url.strip())
    parsed = urlparse(clean)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()
    path = parsed.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path[:-1]
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{scheme}://{netloc}{path}{query}"


def parse_sitemap_xml(xml_text: str, base_url: str) -> list[str]:
    urls: list[str] = []
    if not xml_text.strip():
        return urls
    try:
        root = etree.fromstring(xml_text.encode("utf-8", errors="ignore"))
    except etree.XMLSyntaxError:
        return urls
    for elem in root.iter():
        tag = elem.tag.split("}")[-1].lower() if isinstance(elem.tag, str) else ""
        if tag == "loc" and elem.text:
            candidate = urljoin(base_url, elem.text.strip())
            parsed = urlparse(candidate)
            if parsed.scheme in ("http", "https"):
                urls.append(normalize_url(candidate))
    return urls


def extract_sitemap_hints(robots_txt: str, base_url: str) -> list[str]:
    hints: list[str] = []
    for line in robots_txt.splitlines():
        if line.lower().startswith("sitemap:"):
            raw = line.split(":", 1)[1].strip()
            if raw:
                hints.append(urljoin(base_url, raw))
    return hints


def link_priority(url: str, anchor_text: str, query_tokens: set[str]) -> float:
    """Lower value = higher priority in min-heap."""
    text_tokens = _tokenize(f"{anchor_text} {urlparse(url).path.replace('/', ' ')}")
    overlap = len(query_tokens & text_tokens)
    # Slightly favor changelog / docs / latest / current pages
    bonus = 0.0
    combined = f"{anchor_text} {url}".lower()
    for kw in (
        "changelog", "release", "current", "latest", "docs", "pricing", "plan", "limit",
        "recall", "safety", "advisory", "alert", "bulletin", "notice", "official",
        "amend", "amendment", "suspend", "revised", "updated", "final", "rule", "policy",
        "benchmark", "measured", "latency", "throughput", "ruling", "opinion", "holding",
    ):
        if kw in combined:
            bonus += 0.45
    return -(overlap * 2.0 + bonus)


class DiscoveryFrontier:
    """Priority queue of URLs bounded by page count, depth, and deadline."""

    def __init__(self, settings: Settings, fetcher: Fetcher) -> None:
        self.settings = settings
        self.fetcher = fetcher
        self._sitemap_cache: dict[tuple[str, str, str], list[str]] = {}

    async def seed_queue(
        self,
        seeds: list[str],
        query: str,
        role: str,
        deadline: Deadline,
        account: AccountCreds | None = None,
    ) -> tuple[list[tuple[float, int, str, int]], set[str]]:
        query_tokens = _tokenize(query)
        heap: list[tuple[float, int, str, int]] = []
        seen: set[str] = set()
        seq = 0

        def push(url: str, depth: int, anchor: str = "") -> None:
            nonlocal seq
            norm = normalize_url(url)
            if norm in seen or depth > self.settings.max_depth:
                return
            if not self.settings.is_origin_allowed(norm):
                return
            seen.add(norm)
            prio = link_priority(norm, anchor, query_tokens)
            heapq.heappush(heap, (prio, seq, norm, depth))
            seq += 1

        checked_origins: set[str] = set()
        for seed in seeds:
            push(seed, 0)
            parsed = urlparse(seed)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                continue
            origin = f"{parsed.scheme}://{parsed.netloc}".lower()
            if origin in checked_origins or deadline.expired():
                continue
            checked_origins.add(origin)
            acct_key = account.cache_key() if (account and account.has_auth()) else ""
            cache_key = (origin, role, acct_key)
            if cache_key in self._sitemap_cache:
                cached_urls = self._sitemap_cache[cache_key]
                for found_url in cached_urls:
                    push(found_url, 1, found_url)
                if not cached_urls and parsed.path.rstrip("/").endswith("/search"):
                    push(f"{origin}/", 1, origin)
                continue

            # Check robots.txt for sitemap hints (best-effort)
            sitemap_candidates = [f"{origin}/sitemap.xml"]
            if deadline.remaining() > 1.0:
                robots = await self.fetcher.get(
                    f"{origin}/robots.txt", role=role, deadline=deadline, allow_js=False, account=account
                )
                if robots.status_code == 200 and robots.body:
                    sitemap_candidates.extend(extract_sitemap_hints(robots.body, origin))

            seen_sitemaps: set[str] = set()
            discovered_urls: list[str] = []
            for sm_url in sitemap_candidates:
                if deadline.remaining() < 0.8 or sm_url in seen_sitemaps:
                    continue
                seen_sitemaps.add(sm_url)
                sm = await self.fetcher.get(sm_url, role=role, deadline=deadline, allow_js=False, account=account)
                if sm.status_code == 200 and sm.body:
                    for found_url in parse_sitemap_xml(sm.body, origin):
                        discovered_urls.append(found_url)
                        push(found_url, 1, found_url)
            self._sitemap_cache[cache_key] = discovered_urls
            if not discovered_urls and parsed.path.rstrip("/").endswith("/search"):
                push(f"{origin}/", 1, origin)

        return heap, seen
