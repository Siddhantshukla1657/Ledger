"""Async HTTP fetcher with optional Playwright Chromium JS-rendering fallback."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import re
import sys
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from lxml import html as lxml_html

from .config import Settings
from .guard import Deadline
from .saved import FRESH_S, PASSING_FAULT, SavedPages, may_save

SLOW_PAGE_S = 5.0  # how long to wait for a live page when a saved copy exists

_SCRIPT_SHELL_RE = re.compile(
    r'id=["\'](?:app|root|__next|__nuxt)["\']\s*>\s*</|data-js-render|window\.__INITIAL_STATE__',
    re.IGNORECASE,
)
_DYNAMIC_CONTAINER_RE = re.compile(
    r'<(?:div|section|ul|ol|main)\b[^>]*\b(?:id|class)=["\'][^"\']*\b(?:replies|comments|posts|thread|answers|feed|results)\b[^"\']*["\'][^>]*>\s*</(?:div|section|ul|ol|main)>',
    re.IGNORECASE,
)
_JS_FETCH_RE = re.compile(r"\b(?:fetch\s*\(|XMLHttpRequest\b)", re.IGNORECASE)
_JS_DOM_WRITE_RE = re.compile(r"\b(?:innerHTML|outerHTML|insertAdjacentHTML|appendChild|createElement)\b", re.IGNORECASE)
_PASSWORD_INPUT_RE = re.compile(r"<input\b[^>]*\btype\s*=\s*[\"']?password[\"']?", re.IGNORECASE)
_LOGIN_PATH_RE = re.compile(r"/(?:login|signin|sign-in|auth)(?:/|$|\?)", re.IGNORECASE)
_LOGIN_PROMPT_RE = re.compile(
    r"\b(?:sign\s+in|log\s+in|login)\s+(?:to\s+(?:continue|view|read|access|see)|required)\b",
    re.IGNORECASE,
)
_TAG_RE = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1>|<[^>]+>", re.IGNORECASE | re.DOTALL)


@dataclass
class AccountCreds:
    """Optional caller-supplied credentials for authenticated benchmark sites."""

    username: str = ""
    password: str = ""
    login_url: str = ""
    cookie: str = ""

    def has_auth(self) -> bool:
        return bool(self.cookie or (self.login_url and self.username))

    def cache_key(self) -> str:
        raw = f"{self.login_url}|{self.username}|{self.cookie}".encode("utf-8")
        return "acct_" + hashlib.sha256(raw).hexdigest()[:12]

    @classmethod
    def from_raw(cls, raw: dict[str, Any] | str | None) -> "AccountCreds | None":
        if not isinstance(raw, dict):
            return None
        username = str(raw.get("username") or "").strip()
        password = str(raw.get("password") or "")
        login_url = str(raw.get("login_url") or "").strip()
        cookie = str(raw.get("cookie") or "").strip()
        if not any((username, password, login_url, cookie)):
            return None
        return cls(
            username=username,
            password=password,
            login_url=login_url,
            cookie=cookie,
        )


def _parse_cookie_header(cookie_header: str) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for part in (cookie_header or "").split(";"):
        chunk = part.strip()
        if not chunk or "=" not in chunk:
            continue
        k, v = chunk.split("=", 1)
        k = k.strip()
        if k:
            parsed[k] = v.strip()
    return parsed


def _merge_cookie_header(base_cookie: str, session_cookies: dict[str, str]) -> str:
    merged = _parse_cookie_header(base_cookie)
    merged.update(session_cookies)
    return "; ".join(f"{k}={v}" for k, v in merged.items())


def _origin_of(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}".lower() if p.scheme in ("http", "https") and p.netloc else ""


def _visible_text_len(html: str) -> int:
    return len(" ".join(_TAG_RE.sub(" ", html or "").split()))


def _detect_login_wall(status_code: int, initial_url: str, final_url: str, html: str) -> bool:
    if status_code in (401, 403):
        return True
    init_path = urlparse(initial_url).path or ""
    final_path = urlparse(final_url).path or ""
    if _LOGIN_PATH_RE.search(final_path) and not _LOGIN_PATH_RE.search(init_path):
        return True
    if html and _PASSWORD_INPUT_RE.search(html) and _visible_text_len(html) < 800:
        return True
    if html:
        vis = " ".join(_TAG_RE.sub(" ", html).split())
        if len(vis) < 450 and _LOGIN_PROMPT_RE.search(vis):
            return True
    return False


def _sanitize_header_value(val: str, max_len: int = 128) -> str:
    cleaned = "".join(ch for ch in (val or "") if 32 <= ord(ch) <= 126).strip()
    return cleaned[:max_len]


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
    if "<script" not in low:
        return False
    vis_len = _visible_text_len(html)
    if _SCRIPT_SHELL_RE.search(html) and vis_len < 400:
        return True
    if "noscript" in low and vis_len < 200:
        return True
    if _DYNAMIC_CONTAINER_RE.search(html):
        return True
    # A page that already ships thousands of words does not need a 6 s browser render
    # just because one of its scripts calls fetch().
    if _JS_FETCH_RE.search(html) and (vis_len < 600 or (vis_len < 4000 and _JS_DOM_WRITE_RE.search(html))):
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
    login_required: bool = False
    raw_bytes: bytes = b""


class Fetcher:
    """Shared async HTTP client + optional Playwright browser with per-role contexts."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._client: httpx.AsyncClient | None = None
        self._inflight: dict[tuple[str, str, str], asyncio.Task[FetchResult]] = {}
        self.saved: SavedPages | None = None  # set when the engine runs as a service
        self._saving: set[asyncio.Future[Any]] = set()
        self._session_cookies: dict[tuple[str, str], dict[str, str]] = {}
        self._logged_in: set[tuple[str, str]] = set()
        self._pw: Any = None
        self._browser: Any = None
        self._contexts: dict[tuple[str, str], Any] = {}
        self._render_sem = asyncio.Semaphore(2)
        self._pw_lock = asyncio.Lock()
        self._pw_available: bool | None = None
        self._next_slot: dict[str, float] = {}

    async def _pace(self, url: str) -> None:
        """SEC allows 10 requests/s in total and blocks bursts, so space them out."""
        host = (urlparse(url).hostname or "").lower()
        if not host.endswith("sec.gov"):
            return
        now = time.monotonic()
        slot = max(now, self._next_slot.get("sec", 0.0))
        self._next_slot["sec"] = slot + 0.12
        if slot > now:
            await asyncio.sleep(slot - now)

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

    def _auth_origin_for(self, url: str, account: AccountCreds | None) -> str:
        if account and account.login_url:
            lo = _origin_of(account.login_url)
            if lo:
                return lo
        return _origin_of(url)

    async def _perform_login(
        self,
        account: AccountCreds,
        login_origin: str,
        deadline: Deadline | None,
    ) -> None:
        if not account.login_url or not account.username:
            return
        sess_key = (login_origin, account.cache_key())
        if sess_key in self._logged_in:
            return
        if self._check_url_allowed(account.login_url):
            return
        timeout_s = self.settings.fetch_timeout_s
        if deadline:
            timeout_s = min(timeout_s, max(0.5, deadline.remaining() - 0.5))
        try:
            async with httpx.AsyncClient(
                follow_redirects=True,
                headers={"User-Agent": self.settings.user_agent},
                timeout=httpx.Timeout(timeout_s),
            ) as tmp:
                get_resp = await tmp.get(account.login_url)
                form_data: dict[str, str] = {}
                action_url = str(get_resp.url)
                try:
                    tree = lxml_html.fromstring(get_resp.text or "")
                    forms = tree.xpath("//form")
                    target_form = None
                    for f in forms:
                        if f.xpath(".//input[translate(@type,'PASSWORD','password')='password']"):
                            target_form = f
                            break
                    if target_form is None and forms:
                        target_form = forms[0]
                    if target_form is not None:
                        action = (target_form.get("action") or "").strip()
                        if action:
                            action_url = urljoin(str(get_resp.url), action)
                        user_field = ""
                        pass_field = ""
                        for inp in target_form.xpath(".//input[@name]"):
                            name = (inp.get("name") or "").strip()
                            itype = (inp.get("type") or "text").lower()
                            if itype == "hidden":
                                form_data[name] = inp.get("value") or ""
                            elif itype == "password" and not pass_field:
                                pass_field = name
                            elif itype in ("text", "email") and not user_field:
                                user_field = name
                        if user_field:
                            form_data[user_field] = account.username
                        if pass_field:
                            form_data[pass_field] = account.password
                except Exception:
                    pass
                if not form_data:
                    form_data = {"username": account.username, "password": account.password}
                # Only submit credentials back to the login origin
                if _origin_of(action_url) == login_origin and not self._check_url_allowed(action_url):
                    await tmp.post(action_url, data=form_data)
                    jar = {k: v for k, v in tmp.cookies.items()}
                    if jar:
                        self._session_cookies[sess_key] = jar
                        self._logged_in.add(sess_key)
        except (httpx.HTTPError, asyncio.TimeoutError):
            return

    async def get(
        self,
        url: str,
        role: str | None = None,
        deadline: Deadline | None = None,
        allow_js: bool = True,
        account: AccountCreds | None = None,
    ) -> FetchResult:
        norm_role = normalize_role(role)
        acct_key = account.cache_key() if (account and account.has_auth()) else ""
        blocked = self._check_url_allowed(url)
        if blocked:
            return FetchResult(url, url, 0, "", "", error_reason=blocked)

        key = (url, norm_role, acct_key)
        existing = self._inflight.get(key)
        if existing is not None:
            return await asyncio.shield(existing)

        task = asyncio.create_task(self._fetch_or_saved(url, norm_role, deadline, allow_js, account))
        self._inflight[key] = task
        try:
            return await task
        finally:
            self._inflight.pop(key, None)

    async def _fetch_or_saved(self, url: str, role: str, deadline: Deadline | None, allow_js: bool, account: AccountCreds | None) -> FetchResult:
        """The live page; a saved copy only when the site fails or keeps us waiting."""
        if self.saved is None or (account and account.has_auth()) or not may_save(url):
            return await self._fetch_impl(url, role, deadline, allow_js, account)
        live = asyncio.ensure_future(self._live_and_save(url, role, deadline, allow_js))
        self._saving.add(live)
        live.add_done_callback(self._saving.discard)
        have = self.saved.age(url, role) is not None
        patience = min(SLOW_PAGE_S, max(0.3, deadline.remaining() * 0.4)) if have and deadline else SLOW_PAGE_S if have else None
        await asyncio.wait({live}, timeout=patience)
        res = live.result() if live.done() and not live.cancelled() and live.exception() is None else None
        if res is not None and not PASSING_FAULT.match(res.error_reason or ""):
            return res
        if have and (kept := await asyncio.to_thread(self.saved.load, url, role)):
            why = "slow" if res is None else res.error_reason
            print(f"[saved copy] {urlparse(url).netloc}{urlparse(url).path[:80]} ({why})", file=sys.stderr, flush=True)
            return FetchResult(**kept)
        return res if res is not None else await live

    async def _live_and_save(self, url: str, role: str, deadline: Deadline | None, allow_js: bool) -> FetchResult:
        res = await self._fetch_impl(url, role, deadline, allow_js, None)
        cut = deadline is not None and deadline.remaining() < 1.0  # the end of the page may be missing
        if self.saved and res.status_code == 200 and not res.error_reason and not res.login_required and not cut and not res.body.startswith('{"error"'):
            age = self.saved.age(url, role)
            if age is None or age > FRESH_S:
                job = asyncio.ensure_future(asyncio.to_thread(self.saved.save, url, role, res.final_url, res.status_code, res.content_type, res.body, res.raw_bytes, res.rendered_with_js))
                self._saving.add(job)
                job.add_done_callback(self._saving.discard)
        return res

    async def _fetch_impl(
        self,
        url: str,
        role: str,
        deadline: Deadline | None,
        allow_js: bool,
        account: AccountCreds | None = None,
    ) -> FetchResult:
        client = await self._get_client()
        current_url = url
        origin_key = _origin_of(url)
        auth_origin = self._auth_origin_for(url, account)
        acct_key = account.cache_key() if (account and account.has_auth()) else ""

        if account and account.login_url and account.username and origin_key == auth_origin:
            await self._perform_login(account, auth_origin, deadline)

        raw_body = ""
        content_type = ""
        status_code = 0
        retried = False

        for _ in range(self.settings.max_redirects + 1):
            if deadline and deadline.expired():
                return FetchResult(url, current_url, 0, "", "", error_reason="deadline")
            blocked = self._check_url_allowed(current_url)
            if blocked:
                return FetchResult(url, current_url, 0, "", "", error_reason=blocked)

            cur_origin = _origin_of(current_url)
            headers: dict[str, str] = {}
            # Never send a role's credentials/header/cookie to another origin
            if role != "anonymous" and cur_origin == origin_key:
                safe_role = _sanitize_header_value(role)
                if safe_role:
                    headers[self.settings.role_header] = safe_role
            if account and account.has_auth() and cur_origin == auth_origin:
                sess = self._session_cookies.get((auth_origin, acct_key), {})
                cookie_hdr = _merge_cookie_header(account.cookie, sess)
                if cookie_hdr:
                    headers["Cookie"] = cookie_hdr

            timeout_s = self.settings.fetch_timeout_s
            if deadline:
                timeout_s = min(timeout_s, max(0.25, deadline.remaining() - 0.1))

            await self._pace(current_url)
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
                    if status_code in (429, 503) and not retried and (deadline is None or deadline.remaining() > 4):
                        retried = True
                        await asyncio.sleep(0.8)
                        continue
                    if status_code >= 400:
                        return FetchResult(
                            url,
                            current_url,
                            status_code,
                            content_type,
                            "",
                            error_reason=f"http_{status_code}",
                            login_required=status_code in (401, 403),
                        )
                    chunks: list[bytes] = []
                    total = 0
                    is_pdf = "pdf" in content_type.lower() or current_url.lower().endswith(".pdf")
                    async for chunk in resp.aiter_bytes():
                        total += len(chunk)
                        chunks.append(chunk)
                        if total > self.settings.max_page_bytes:
                            break
                        if not is_pdf and deadline and deadline.remaining() < 1.0:
                            break
                    raw_bytes = b"".join(chunks)
                    encoding = resp.encoding or "utf-8"
                    if is_pdf:
                        raw_body = ""
                    else:
                        raw_body = raw_bytes.decode(encoding, errors="replace")
                    break
            except (httpx.TimeoutException, asyncio.TimeoutError):
                return FetchResult(url, current_url, 0, "", "", error_reason="timeout")
            except httpx.HTTPError:
                if not retried and (deadline is None or deadline.remaining() > 4):
                    retried = True  # a dropped connection is usually gone on the next try
                    await asyncio.sleep(0.3)
                    continue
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
            js_html = await self._render_with_playwright(current_url, role, deadline, account=account, auth_origin=auth_origin)
            if js_html:
                raw_body = js_html
                rendered = True

        login_req = _detect_login_wall(status_code, url, current_url, raw_body) if "html" in content_type.lower() else False

        return FetchResult(
            url=url,
            final_url=current_url,
            status_code=status_code,
            content_type=content_type,
            body=raw_body,
            rendered_with_js=rendered,
            login_required=login_req,
            raw_bytes=raw_bytes,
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

    async def _get_context(
        self,
        role: str,
        account: AccountCreds | None = None,
        auth_origin: str = "",
    ) -> Any:
        browser = await self._ensure_browser()
        if browser is None:
            return None
        acct_key = account.cache_key() if (account and account.has_auth()) else ""
        ctx_key = (role, acct_key)
        ctx = self._contexts.get(ctx_key)
        if ctx is None:
            safe_role = _sanitize_header_value(role)
            extra = {self.settings.role_header: safe_role} if (role != "anonymous" and safe_role) else {}
            ctx = await browser.new_context(extra_http_headers=extra, java_script_enabled=True)
            self._contexts[ctx_key] = ctx
        if account and account.has_auth() and auth_origin:
            sess = self._session_cookies.get((auth_origin, acct_key), {})
            merged = _parse_cookie_header(account.cookie)
            merged.update(sess)
            if merged:
                cookies = [
                    {"name": k, "value": v, "url": auth_origin}
                    for k, v in merged.items()
                ]
                try:
                    await ctx.add_cookies(cookies)
                except Exception:
                    pass
        return ctx

    async def _render_with_playwright(
        self,
        url: str,
        role: str,
        deadline: Deadline | None,
        account: AccountCreds | None = None,
        auth_origin: str = "",
    ) -> str | None:
        if self._pw_available is False:
            return None
        async with self._render_sem:
            timeout_s = self.settings.render_timeout_s
            if deadline:
                timeout_s = min(timeout_s, max(0.5, deadline.remaining() - 0.5))
            try:
                target_origin = auth_origin if (_origin_of(url) == auth_origin) else ""
                ctx = await self._get_context(role, account=account if target_origin else None, auth_origin=target_origin)
                if ctx is None:
                    return None
                page = await ctx.new_page()
                try:
                    await page.goto(url, wait_until="domcontentloaded", timeout=int(timeout_s * 1000))
                    try:
                        await page.wait_for_load_state("networkidle", timeout=min(1500, int(timeout_s * 400)))
                    except Exception:
                        await page.wait_for_timeout(350)
                    # Keep computed styles inline on hidden elements so safety.py can drop them
                    await page.evaluate(
                        """() => {
                            for (const el of document.querySelectorAll('*')) {
                                const cs = window.getComputedStyle(el);
                                if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0 || cs.color === 'rgba(0, 0, 0, 0)' || (cs.backgroundColor && cs.backgroundColor !== 'rgba(0, 0, 0, 0)' && cs.color === cs.backgroundColor)) {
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
                # Only reset browser if it actually disconnected; never kill in-flight siblings on a single page timeout
                if self._browser is not None and not self._browser.is_connected():
                    self._contexts.clear()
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
