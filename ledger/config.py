"""Runtime configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import urlparse


def _parse_csv(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


def _origin_of(url: str) -> str | None:
    parsed = urlparse(url)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}".lower()
    return None


@dataclass
class Settings:
    """Configurable engine limits and discovery seeds."""

    seeds: list[str] = field(default_factory=list)
    allowed_origins: set[str] = field(default_factory=set)
    allow_private_hosts: bool = True
    max_pages: int = 40
    max_depth: int = 3
    max_redirects: int = 3
    max_page_bytes: int = 20 * 1024 * 1024  # 20 MiB per fetched page (large 10-Ks & PDFs)
    request_timeout_s: float = 18.0
    large_request_timeout_s: float = 45.0
    fetch_timeout_s: float = 8.0
    render_timeout_s: float = 6.0
    enable_js_render: bool = True
    enable_web_search: bool = True
    max_results: int = 10
    max_outline_items: int = 200
    find_max_bytes: int = 65536
    inspect_max_bytes: int = 65536
    open_max_bytes: int = 262144
    role_header: str = "X-Ledger-Role"
    user_agent: str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    today_override: str | None = None

    def is_origin_allowed(self, url: str) -> bool:
        origin = _origin_of(url)
        if not origin:
            return False
        if not self.allowed_origins:
            return True
        return origin in self.allowed_origins

    def allow_origin(self, url: str) -> None:
        origin = _origin_of(url)
        if origin and self.allowed_origins:
            self.allowed_origins.add(origin)

    def allow_seed(self, url: str) -> None:
        if url not in self.seeds:
            self.seeds.append(url)
        self.allow_origin(url)

    @classmethod
    def from_env(cls) -> "Settings":
        seeds = _parse_csv(os.environ.get("LEDGER_SEEDS", ""))
        allowed_raw = _parse_csv(os.environ.get("LEDGER_ALLOWED_ORIGINS", ""))
        allowed: set[str] = set()
        for entry in allowed_raw:
            origin = _origin_of(entry)
            if origin:
                allowed.add(origin)
        if not allowed and seeds:
            for s in seeds:
                o = _origin_of(s)
                if o:
                    allowed.add(o)
        return cls(
            seeds=seeds,
            allowed_origins=allowed,
            allow_private_hosts=os.environ.get("LEDGER_ALLOW_PRIVATE_HOSTS", "1") != "0",
            max_pages=int(os.environ.get("LEDGER_MAX_PAGES", "40")),
            max_depth=int(os.environ.get("LEDGER_MAX_DEPTH", "3")),
            max_redirects=int(os.environ.get("LEDGER_MAX_REDIRECTS", "3")),
            request_timeout_s=float(os.environ.get("LEDGER_REQUEST_TIMEOUT_S", "18.0")),
            fetch_timeout_s=float(os.environ.get("LEDGER_FETCH_TIMEOUT_S", "4.0")),
            render_timeout_s=float(os.environ.get("LEDGER_RENDER_TIMEOUT_S", "6.0")),
            enable_js_render=os.environ.get("LEDGER_ENABLE_JS_RENDER", "1") != "0",
            enable_web_search=os.environ.get("LEDGER_ENABLE_WEB_SEARCH", "1") != "0",
            role_header=os.environ.get("LEDGER_ROLE_HEADER", "X-Ledger-Role"),
            today_override=os.environ.get("LEDGER_TODAY") or None,
        )
