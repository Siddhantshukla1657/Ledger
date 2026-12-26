"""Async HTTP fetcher with optional Playwright Chromium JS-rendering fallback."""

from __future__ import annotations

import asyncio
import ipaddress
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

from .config import Settings
from .guard import Deadline

_SCRIPT_SHELL_RE = re.compile(
    r'id=["\'](?:app|root|__next|__nuxt)["\']\s*>\s*</|data-js-render|window\.__INITIAL_STATE__',
    re.IGNORECASE,
)
_TAG_RE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>|<[^>]+>", re.IGNORECASE | re.DOTALL)


def normalize_role(role: str | None) -> str:
    if not role or not str(role).strip():
        return "anonymous"
    return str(role).strip().lower()


def _is_private_or_loopback(host: str) -> bool:
    h = host.lower().strip("[]")
    if h in ("localhost",):
        return True
    try:
        ip = ipaddress.ip_address(h)
        return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
    except ValueError:
        return False


def needs_js_render(html: str) -> bool:
    """Heuristic: detect pages whose meaningful content depends on JavaScript."""
    if not html:
        return False
    low = html.lower()
    has_script = "<script" in low
    if not has_script:
        return False
    if _SCRIPT_SHELL_RE.search(html):
        visible_text = " ".join(_TAG_RE.sub(" ", html).split())
        if len(visible_text) < 280:
            return True
    if "noscript" in low:
        visible_text = " ".join(_TAG_RE.sub(" ", html).split())
        if len(visible_text) < 120:
            return True
    # Detect external/inline stylesheets that may hide text via CSS classes
    if "<style" in low and ("display:none" in low.replace(" ", "") or "visibility:hidden" in low.replace(" ", "")):
        return True
    return False


@dataclass
class FetchResult:
    url: str
    final_url: str
    status_code: int
    content_type: str
    body: str
    rendered_with_js: bool = False
    error_reason: str | None = None


class Fetcher:
    """Shared async HTTP client + optional Playwright browser with per-role contexts."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: httpx.AsyncClient | None = None
        self._inflight: dict[tuple[str, str], asyncio.Task[FetchResult]] = {}
        self._pw: Any = None
        self._browser: Any = None
        self._contexts: dict[str, Any] = {}
        self._render_sem = asyncio.Semaphore(2)
        self._pw_lock = asyncio.Lock()
        self._pw_available: bool | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                follow_redirects=False,
                headers={"User-Agent": self.settings.user_agent},
                timeout=httpx.Timeout(self.settings.fetch_timeout_s),
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
        return self._client

    def _check_url_allowed(self, url: str) -> str | None:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return "invalid_url"
        if not self.settings.is_origin_allowed(url):
            return "origin_not_allowed"
        if not self.settings.allow_private_hosts and parsed.hostname:
            if _is_private_or_loopback(parsed.hostname):
                return "private_host_blocked"
        return None

    async def get(
        self,
        url: str,
        role: str | None = None,
        deadline: Deadline | None = None,
        allow_js: bool = True,
    ) -> FetchResult:
        norm_role = normalize_role(role)
        blocked = self._check_url_allowed(url)
        if blocked:
            return FetchResult(url, url, 0, "", "", error_reason=blocked)

        key = (url, norm_role)
        existing = self._inflight.get(key)
        if existing is not None:
            return await asyncio.shield(existing)

        task = asyncio.create_task(self._fetch_impl(url, norm_role, deadline, allow_js))
        self._inflight[key] = task
        try:
            return await task
        finally:
            self._inflight.pop(key, None)

    async def _fetch_impl(
        self,
        url: str,
        role: str,
        deadline: Deadline | None,
        allow_js: bool,
    ) -> FetchResult:
        client = await self._get_client()
        current_url = url
        origin_url = urlparse(url)
        origin_key = f"{origin_url.scheme}://{origin_url.netloc}".lower()

        raw_body = ""
        content_type = ""
        status_code = 0

        for _ in range(self.settings.max_redirects + 1):
            if deadline and deadline.expired():
                return FetchResult(url, current_url, 0, "", "", error_reason="deadline")
            blocked = self._check_url_allowed(current_url)
            if blocked:
                return FetchResult(url, current_url, 0, "", "", error_reason=blocked)

            cur_parsed = urlparse(current_url)
            cur_origin = f"{cur_parsed.scheme}://{cur_parsed.netloc}".lower()
            headers: dict[str, str] = {}
            # Never send a role's credentials/header to another origin
            if role != "anonymous" and cur_origin == origin_key:
                headers[self.settings.role_header] = role

            timeout_s = self.settings.fetch_timeout_s
            if deadline:
                timeout_s = min(timeout_s, max(0.25, deadline.remaining() - 0.1))

            try:
                async with client.stream(
                    "GET", current_url, headers=headers, timeout=timeout_s
                ) as resp:
                    status_code = resp.status_code
                    if 300 <= status_code < 400:
                        location = resp.headers.get("location")
                        if not location:
                            return FetchResult(url, current_url, status_code, "", "", error_reason="bad_redirect")
                        current_url = urljoin(current_url, location)
                        continue
                    content_type = resp.headers.get("content-type", "")
                    if status_code >= 400:
                        return FetchResult(
                            url, current_url, status_code, content_type, "", error_reason=f"http_{status_code}"
                        )
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.aiter_bytes():
                        total += len(chunk)
                        if total > self.settings.max_page_bytes:
                            break
                        chunks.append(chunk)
                    encoding = resp.encoding or "utf-8"
                    raw_body = b"".join(chunks).decode(encoding, errors="replace")
                    break
            except (httpx.TimeoutException, asyncio.TimeoutError):
                return FetchResult(url, current_url, 0, "", "", error_reason="timeout")
            except httpx.HTTPError:
                return FetchResult(url, current_url, 0, "", "", error_reason="http_error")
        else:
            return FetchResult(url, current_url, status_code, "", "", error_reason="too_many_redirects")

        rendered = False
        if (
            allow_js
            and self.settings.enable_js_render
            and "html" in content_type.lower()
            and needs_js_render(raw_body)
            and (deadline is None or deadline.remaining() > 1.2)
        ):
            js_html = await self._render_with_playwright(current_url, role, deadline)
            if js_html:
                raw_body = js_html
                rendered = True

        return FetchResult(
            url=url,
            final_url=current_url,
            status_code=status_code,
            content_type=content_type,
            body=raw_body,
            rendered_with_js=rendered,
        )

    async def _ensure_browser(self) -> Any:
        if self._pw_available is False:
            return None
        async with self._pw_lock:
            if self._browser is not None and self._browser.is_connected():
                return self._browser
            try:
                from playwright.async_api import async_playwright  # type: ignore
            except ImportError:
                self._pw_available = False
                return None
            try:
                if self._pw is None:
                    self._pw = await async_playwright().start()
                self._browser = await self._pw.chromium.launch(headless=True)
                self._contexts.clear()
                self._pw_available = True
                return self._browser
            except Exception:
                self._pw_available = False
                return None

    async def _get_context(self, role: str) -> Any:
        browser = await self._ensure_browser()
        if browser is None:
            return None
        ctx = self._contexts.get(role)
        if ctx is None:
            extra = {self.settings.role_header: role} if role != "anonymous" else {}
            ctx = await browser.new_context(extra_http_headers=extra, java_script_enabled=True)
            self._contexts[role] = ctx
        return ctx

    async def _render_with_playwright(
        self,
        url: str,
        role: str,
        deadline: Deadline | None,
    ) -> str | None:
        if self._pw_available is False:
            return None
        async with self._render_sem:
            timeout_s = self.settings.render_timeout_s
            if deadline:
                timeout_s = min(timeout_s, max(0.5, deadline.remaining() - 0.5))
            try:
                ctx = await self._get_context(role)
                if ctx is None:
                    return None
                page = await ctx.new_page()
                try:
                    await page.goto(url, wait_until="networkidle", timeout=int(timeout_s * 1000))
                    # Keep computed styles inline on hidden elements so safety.py can drop them
                    await page.evaluate(
                        """() => {
                            for (const el of document.querySelectorAll('*')) {
                                const cs = window.getComputedStyle(el);
                                if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) {
                                    el.setAttribute('data-ledger-hidden', '1');
                                } else if (parseFloat(cs.fontSize) > 0 && parseFloat(cs.fontSize) < 8) {
                                    el.setAttribute('data-ledger-tiny', '1');
                                }
                            }
                        }"""
                    )
                    return await page.content()
                finally:
                    await page.close()
            except Exception:
                # Crash recovery: reset browser so next call can restart cleanly
                self._contexts.clear()
                if self._browser is not None:
                    try:
                        await self._browser.close()
                    except Exception:
                        pass
                    self._browser = None
                return None

    async def close(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()
        for ctx in list(self._contexts.values()):
            try:
                await ctx.close()
            except Exception:
                pass
        self._contexts.clear()
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
            self._pw = None
