"""FastAPI adapter serving agent-search/1 endpoints (/find, /inspect, /open)."""

from __future__ import annotations

import asyncio
import heapq
import json
import math
import os
import re
import sys
import tempfile
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urldefrag, parse_qsl, urlencode, urlparse, urlunparse

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .config import Settings, _origin_of
from .discover import DiscoveryFrontier, link_priority, normalize_url, _tokenize
from .evidence import build_outline, event_sentence, in_figures, key_statements, is_person, key_fact, lean_outline, open_evidence, role_must, title_date
from .exact import cited_topic, covers_year, is_opinion, plain_holding, ExactRows, deciding_sentences, exact_rows, render_rows, render_sentences
from .extract import extract_json_document, extract_page, extract_pdf
from .fetch import AccountCreds, Fetcher, normalize_role
from .fresh import analyze_freshness, extract_date
from .guard import (
    Deadline,
    cap_find_response,
    cap_inspect_response,
    cap_open_response,
)
from .index import IndexStore
from .models import Block, PageRecord, WarningItem, _normalize_iso_date, _trim_why, block_kind
from .providers import BIO_RE, NAMESAKE_RE, ROLE_PAGE_RE, flight_lists, role_class, same_page_key
from .query import plan_query
from .rank import compute_trust, on_topic_pages, rank_best_per_source, role_searches, sibling_urls, stem, tokenize
from . import thin
from .saved import SavedPages
from .trace import TraceEvent, TraceLog
from .websearch import WebDiscoverer, _CITE_RE

CONTRACT = "agent-search/1"


def _console_trace(endpoint: str, req: Any, resp: dict[str, Any]) -> None:
    """One short line per call on stderr, so a run log shows what was returned.

    Never prints accounts or site tokens. LEDGER_CONSOLE_TRACE=0 turns it off.
    """
    if os.environ.get("LEDGER_CONSOLE_TRACE", "1") == "0" or not isinstance(req, dict):
        return
    try:
        def short(u: str) -> str:
            return re.sub(r"-[A-Za-z0-9]+(?=\.sites\.)", "-*", re.sub(r"^https?://(?:www\.)?", "", u or ""))[:90]

        def one_line(t: Any, n: int) -> str:
            return " ".join(str(t or "").split())[:n]

        if endpoint == "/find":
            role = f" role={req.get('role')}" if req.get("role") else ""
            print(f"[find]{role} {one_line(req.get('query'), 90)}", file=sys.stderr)
            for i, r in enumerate(resp.get("results", [])[:6], 1):
                print(f"   {i}. {short(r['url'])} | {r.get('date')} | {one_line(r.get('why'), 110)}", file=sys.stderr)
            for w in resp.get("warnings", [])[:2]:
                print(f"   ! {one_line(w.get('detail'), 110)}", file=sys.stderr)
        elif endpoint == "/open":
            width = 900 if re.search(r"\.sites\.|amazon\.com|wikipedia\.org|case\.law", req.get("url") or "") else 420
            print(f"[open] {short(req.get('url', ''))} {one_line(req.get('slice_id'), 24)} | {one_line(resp.get('content'), width)}", file=sys.stderr)
        elif endpoint == "/inspect" and not resp.get("outline"):
            print(f"[inspect] {short(req.get('url', ''))} | EMPTY {one_line(resp.get('warnings'), 120)}", file=sys.stderr)
        sys.stderr.flush()
    except Exception:
        pass


def _write_debug_log(endpoint: str, req_raw: Any, resp: dict[str, Any]) -> None:
    _console_trace(endpoint, req_raw, resp)
    log_path = os.environ.get("LEDGER_DEBUG_LOG", "").strip()
    if not log_path:
        return
    try:
        req_safe = dict(req_raw) if isinstance(req_raw, dict) else {"raw": str(req_raw)[:200]}
        if "account" in req_safe and isinstance(req_safe["account"], dict):
            req_safe["account"] = {k: ("***" if k in ("password", "cookie") else v) for k, v in req_safe["account"].items()}
        summary: dict[str, Any] = {
            "endpoint": endpoint,
            "req": req_safe,
            "warnings": resp.get("warnings", []),
        }
        if "results" in resp:
            summary["results"] = [
                {
                    "url": r.get("url"),
                    "title": r.get("title"),
                    "date": r.get("date"),
                    "trust": r.get("trust"),
                    "status": r.get("status"),
                    "why": (r.get("why") or "")[:160],
                    "slice_id": r.get("slice_id"),
                }
                for r in resp.get("results", [])[:5]
            ]
        elif "outline" in resp:
            summary["outline_count"] = len(resp.get("outline", []))
            summary["outline_top"] = [
                {"slice_id": o.get("slice_id"), "kind": o.get("kind"), "title": (o.get("title") or "")[:100]}
                for o in resp.get("outline", [])[:8]
            ]
        elif "content" in resp:
            summary["slice_id"] = resp.get("slice_id")
            summary["content_len"] = len(resp.get("content") or "")
            summary["content_preview"] = (resp.get("content") or "")[:240]
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(summary, ensure_ascii=False) + "\n")
    except Exception:
        pass


BUILD = "round21"  # shown by /health, so you can see which version is running


class FreshnessSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    max_age_days: int = Field(gt=0)


class SourceSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    search_url: str | None = None
    url: str | None = None


class FindRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    contract: str = CONTRACT
    query: str = ""
    role: str | None = None
    freshness: FreshnessSpec | dict[str, Any] | str | None = None
    source: SourceSpec | dict[str, Any] | str | None = None
    account: dict[str, Any] | str | None = None
    seeds: list[str] = Field(default_factory=list)


class InspectRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    contract: str = CONTRACT
    url: str = ""
    query: str | None = None
    role: str | None = None
    account: dict[str, Any] | str | None = None


class OpenRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    contract: str = CONTRACT
    url: str = ""
    slice_id: str = ""
    role: str | None = None
    account: dict[str, Any] | str | None = None


def _extract_max_age_days(freshness: FreshnessSpec | dict[str, Any] | str | None) -> int | None:
    if freshness is None:
        return None
    if isinstance(freshness, FreshnessSpec):
        return freshness.max_age_days
    if isinstance(freshness, dict):
        raw = freshness.get("max_age_days")
        if isinstance(raw, int) and raw > 0:
            return raw
    return None


def _append_query_param(url: str, query: str) -> str | None:
    """If a search_url lacks a `q` param and query is non-empty, return a variant with `?q=...`."""
    if not query:
        return None
    parsed = urlparse(url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    if any(k in params for k in ("q", "query", "search")):
        return None
    params["q"] = query
    return urlunparse(parsed._replace(query=urlencode(params)))


def _is_serp_page(url: str, title: str = "") -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.startswith("search-"):
        return True
    if any(k in (parsed.query or "").lower() for k in ("q=", "query=", "search=")):
        return True
    if (title or "").lower().startswith("results for "):
        return True
    return False


def _same_domain_family(url_a: str, url_b: str) -> bool:
    ha = (urlparse(url_a).hostname or "").lower()
    hb = (urlparse(url_b).hostname or "").lower()
    if not ha or not hb:
        return False
    if ha == hb:
        return True
    pa = ha.split(".")
    pb = hb.split(".")
    if len(pa) >= 3 and len(pb) >= 3 and pa[-3:] == pb[-3:]:
        return True
    if len(pa) >= 2 and len(pb) >= 2 and pa[-2:] == pb[-2:] and pa[-2] not in ("com", "org", "net", "edu", "gov", "io"):
        return True
    return False


def _effective_role(role: str | None, account: dict[str, Any] | str | None) -> str:
    if role and role.strip():
        return normalize_role(role)
    if isinstance(account, dict):
        acct_role = account.get("role") or account.get("id") or account.get("name")
        if isinstance(acct_role, str) and acct_role.strip():
            return normalize_role(acct_role)
    if isinstance(account, str) and account.strip():
        return normalize_role(account)
    return "anonymous"


_NAMESAKE_Q_RE = re.compile(r"\b(?:namesakes?|named\s+(?:after|for|in\s+hono)|eponym|(?:gave|gives?|lent)\s+(?:his|her|its|their)\s+names?\s+to|(?:after|for)\s+whom|bears?\s+(?:his|her|the)\s+name)", re.I)
_NAMED_AFTER_RE = re.compile(r"\bnam(?:ed|esake)\b.{0,60}?\b(?:after|for|hono)|\bnamesake\b|\beponym", re.I)


def is_disambiguation(page: PageRecord) -> bool:
    return "wikipedia.org" in page.url and any(re.search(r"\bmay\s+(?:also\s+)?refer\s+to\b", b.text) for b in page.blocks[:12])


_SAME_THING = {stem(a): stem(b) for a, b in {
    "maiden": "first", "eva": "spacewalk", "extravehicular": "spacewalk", "woman": "female", "women": "female", "manned": "crewed", "moon": "lunar", "circumlunar": "lunar",
    "docked": "docking", "us": "american", "rover": "rover", "lrv": "rover", "aborted": "abort", "u.s": "american",
}.items()}


def _plain_words(text: str) -> set[str]:
    return {_SAME_THING.get(s, s) for t in tokenize(text) if (s := stem(t))}


def described_rows(query: str, page: PageRecord, n: int = 2) -> list[Block]:
    """Rows of a list ("List of Apollo missions") whose own description fits the question best."""
    rows = [b for b in page.blocks if b.block_type == "table_row" and b.links and len([c for c in b.cells if c]) >= 3]
    if len(rows) < 6:
        return []
    want = _plain_words(plan_query(query).core)
    seen = [(b, _plain_words(b.text) & want) for b in rows]
    df = Counter(w for _, ws in seen for w in ws)
    scored = [(sum(math.log(1 + len(rows) / df[w]) for w in ws), -i, b) for i, (b, ws) in enumerate(seen) if len(ws) >= 2]
    scored.sort(key=lambda r: (-r[0], -r[1]))
    return [b for s, _, b in scored[:n] if s >= 0.6 * scored[0][0] and s >= 3.0]


_FLIGHT_LINK_RE = re.compile(r"/wiki/(?:Apollo_\d+|Gemini_\w+|STS-\w+|Mercury-\w+)$")


def described_flights(query: str, pages: list[PageRecord]) -> list[str]:
    """The flights a question describes, by way of the programme's own list."""
    lists = {normalize_url(u) for u in flight_lists(query)}
    out: list[str] = []
    for page in pages:
        if normalize_url(page.url) in lists:
            for row in described_rows(query, page):
                link = next((lk.url for lk in row.links if _FLIGHT_LINK_RE.search(lk.url)), "")
                if link and link not in out:
                    out.append(link)
    return out[:3]


def second_hop_urls(query: str, pages: list[PageRecord], limit: int = 4) -> list[str]:
    """Follow the relation the question asks about ("architect of", "named after").

    Only links sitting in a sentence or infobox row that states the relation are
    followed, so this stays a targeted hop and not a crawl.
    """
    core = plan_query(query).core
    q_stems = {stem(t) for t in tokenize(core)}
    superlative = re.search(r"\b(longest|largest|tallest|highest|oldest|deepest|smallest|biggest)\s+([a-z]+)", core)
    namesake = bool(_NAMESAKE_Q_RE.search(query))
    have = {normalize_url(p.url) for p in pages}
    out: list[str] = []

    def add(links: list[Any], page: PageRecord, n: int) -> None:
        host = urlparse(page.url).hostname
        for lk in links:
            parsed = urlparse(lk.url)
            u = normalize_url(lk.url)
            tail = parsed.path.rsplit("/", 1)[-1]
            if parsed.hostname != host or parsed.query or ":" in parsed.path or not tail:
                continue
            if u in have or u in out or n <= 0:
                continue
            out.append(u)
            n -= 1

    for page in pages:
        if "wikipedia.org" not in page.url:
            continue
        title_stems = {stem(t) for t in tokenize(page.title.replace("Wikipedia", ""))}
        if not title_stems & q_stems:
            continue
        if superlative:
            # "the longest river within X": the article on X names it in a sentence.
            sup, noun = superlative.group(1), superlative.group(2)
            for blk in page.blocks[:400]:
                low = blk.text.lower()
                at = low.find(f"{sup} {noun}")
                if at < 0 or blk.block_type == "heading":
                    continue
                near = low[max(0, at - 120) : at + 160]
                add([lk for lk in blk.links if noun in lk.name.lower() and lk.name.lower() in near], page, 1)
                if out:
                    break
        found_name = 0
        for blk in page.blocks[:120]:
            if blk.block_type == "table_row" and blk.links:
                cells = [c for c in blk.cells if c]
                label = [stem(t) for t in tokenize(cells[0])] if cells else []
                named = namesake and bool(re.search(r"named|namesake", cells[0], re.I)) if cells else False
                if len(cells) == 2 and label and len(label) <= 3 and (named or set(label) & (q_stems - title_stems)):
                    add(blk.links, page, 1)
            elif namesake and found_name < 2 and blk.block_type != "heading":
                m = _NAMED_AFTER_RE.search(blk.text)
                if m:
                    found_name += 1
                    after = blk.text[m.start() : m.start() + 260]
                    add([lk for lk in blk.links if lk.name and lk.name in after], page, 2)
    # A case found by name: go to the opinion itself through its reporter citation.
    if re.search(r"\bv\.?\s", query) and not _CITE_RE.search(query):
        for page in pages:
            if re.search(r"\bv\.\s", page.title):
                m = next((m for b in page.blocks[:40] if (m := re.search(r"\b(\d{1,3}) U\.\s?S\. (\d{1,4})\b", b.text))), None)
                if m:
                    out.insert(0, f"https://static.case.law/us/{m.group(1)}/cases/{int(m.group(2)):04d}-01.json")
                    break
    return out[:limit]


def _title_named(page: PageRecord, query: str) -> bool:
    title = {stem(t) for t in tokenize(re.sub(r"\s+[-–]\s+Wikipedia.*$|\([^)]*\)", "", page.title or ""))}
    return bool(title) and title <= {stem(t) for t in tokenize(query)}


def _named_pair(hits: list[Any], rest: list[Any], main: str, named: list[str], person_first: bool) -> list[Any]:
    """The thing and the person it is named after: other people's pages only invite a mix-up."""
    keys = [main, *(same_page_key(u) for u in named)]
    thing = next((it for k in keys if k for it in rest if same_page_key(it[1].url) == k), None) or (rest[0] if rest else None)
    pair = [*hits, *([thing] if thing else [])] if person_first else [*([thing] if thing else []), *hits]
    return [(b, p, float(len(pair) - i)) for i, (b, p, _) in enumerate(pair)]


def _people_first(
    ranked: list[tuple[Block, PageRecord, float]], pages: list[PageRecord], people: list[str], query: str, subject: str = "", named: list[str] | None = None
) -> list[tuple[Block, PageRecord, float]]:
    """Put the person the question describes where a reader will open them.

    "Birth year of the architect who designed X" is answered on the architect's
    page, although the page about X repeats more of the question's words.
    """
    wanted = {same_page_key(u): i for i, u in enumerate(people)}
    by_key = {same_page_key(p.url): p for p in pages}
    main = same_page_key(subject) if subject else ""
    shown = {same_page_key(it[1].url) for it in ranked}
    top = ranked[0][2] if ranked else 1.0
    for key in [*wanted, *([main] if main and main not in wanted else [])]:
        page = by_key.get(key)
        if page is not None and key not in shown and page.blocks:
            first = next((b for b in page.blocks if b.block_type != "heading" and len(b.text) > 40), page.blocks[0])
            ranked.append((first, page, top * 0.5))
    hits = sorted((it for it in ranked if same_page_key(it[1].url) in wanted), key=lambda it: wanted[same_page_key(it[1].url)])
    rest = [it for it in ranked if same_page_key(it[1].url) not in wanted]
    rest.sort(key=lambda it: same_page_key(it[1].url) != main)  # "the longest river in X" is this page
    if BIO_RE.search(query) or re.search(r"\b(?:nobel|laureates?)\b", query, re.I):
        if hits and NAMESAKE_RE.search(query):
            return _named_pair(hits, rest, main, named or [], person_first=True)
        # Without a known person, any biography beats a page that merely mentions one.
        if BIO_RE.search(query):
            rest.sort(key=lambda it: not is_person(it[1]))
        order = hits + rest
    else:
        if hits and NAMESAKE_RE.search(query):
            return _named_pair(hits, rest, main, named or [], person_first=False)
        order = rest[:1] + hits + rest[1:]  # the thing asked about, then its person
    return [(b, p, float(len(order) - i)) for i, (b, p, _) in enumerate(order)]


def _slim_warnings(items: list[WarningItem], limit: int = 5) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for w in items:
        entry = {"code": w.code, "detail": _trim_why(w.detail, 200)}
        if entry not in out:
            out.append(entry)
    return out[:limit]


def slice_content(page: PageRecord, target: Block, max_chars: int = 2600) -> str:
    """Readable content for one slice, with the context needed to use it.

    A slice of kind "table" returns the matched row first, then the table, so
    a question about two rows or two years is answered by one /open.
    """
    if target.block_type == "table_row" and target.table_id >= 0:
        rows = [b for b in page.blocks if b.table_id == target.table_id]
        if len(rows) < 2:
            return target.text
        at = next((i for i, b in enumerate(rows) if b.slice_id == target.slice_id), 0)
        lines = {at: target.text}
        used = 2 * len(target.text)
        lo, hi = at - 1, at + 1
        while lo >= 0 or hi < len(rows):
            grew = False
            for i in (lo, hi):
                if 0 <= i < len(rows) and used + len(rows[i].text) <= max_chars:
                    grew = True
                    if rows[i].status != "flagged" and not rows[i].unverified_notice:
                        lines[i] = " | ".join(c for c in rows[i].cells if c)
                        used += len(lines[i]) + 1
            lo, hi = lo - 1, hi + 1
            if not grew:
                break
        head = " | ".join(target.table_headers)
        body = "\n".join(lines[i] for i in sorted(lines))
        intro = "\n".join(x for x in (target.caption, head) if x)
        return f"{target.text}\n\nTable:\n{intro + chr(10) if intro else ''}{body}"

    idx = next((i for i, b in enumerate(page.blocks) if b.slice_id == target.slice_id), -1)
    if target.block_type == "heading":
        base_depth = len(target.heading_path)
        parts = [target.text]
        total = len(target.text)
        for nxt in page.blocks[idx + 1 :] if idx >= 0 else []:
            if nxt.block_type == "heading" and len(nxt.heading_path) <= base_depth:
                break
            if total + len(nxt.text) > 4000:
                break
            if nxt.unverified_notice:
                continue
            parts.append(nxt.text)
            total += len(nxt.text) + 1
        return "\n".join(parts)
    # A short line rarely stands alone ("Held:", one bullet of a list).
    if idx >= 0 and len(target.text) < 400 and not target.is_ugc and target.status != "flagged":
        parts = [target.text]
        total = len(target.text)
        for nxt in page.blocks[idx + 1 : idx + 9]:
            if nxt.heading_path != target.heading_path or nxt.block_type == "heading" or total + len(nxt.text) > 1500:
                break
            if nxt.status == "flagged" or nxt.unverified_notice or nxt.is_ugc:
                continue
            parts.append(nxt.text)
            total += len(nxt.text) + 1
        return "\n".join(parts)
    return target.text


class LedgerEngine:
    """Orchestrates discovery, fetching, extraction, safety, ranking, and freshness."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self.fetcher = Fetcher(self.settings)
        self.frontier = DiscoveryFrontier(self.settings, self.fetcher)
        self.web_discoverer = WebDiscoverer(self.fetcher)
        self.store = IndexStore()
        self.trace = TraceLog()
        # /inspect carries no role, so remember which role a page was ranked first for.
        self._role_hint: dict[str, str] = {}
        self._last_query: dict[str, str] = {}
        self._web_seen: set[str] = set()  # pages the open-web search returned
        self._also: set[tuple[str, str]] = set()  # (page, query) pairs that were not the first result
        self._late: set[asyncio.Future[Any]] = set()
        self._ids = thin.ShortIds()
        self._reading: dict[tuple[str, str], asyncio.Future[Any]] = {}

    async def _fetch_and_index(
        self,
        url: str,
        role: str,
        index_role: str,
        deadline: Deadline,
        account: AccountCreds | None = None,
    ) -> tuple[PageRecord | None, WarningItem | None]:
        res = await self.fetcher.get(url, role=role, deadline=deadline, account=account)
        if res.login_required:
            return None, WarningItem(
                kind="login_required",
                detail=f"Authentication required for {url}.",
            )
        if res.error_reason or (not res.body and not res.raw_bytes):
            return None, WarningItem(
                kind="page_skipped",
                detail=f"Skipped {url} ({res.error_reason or 'empty_body'}).",
            )
        ct = (res.content_type or "").lower()
        if "pdf" in ct or res.final_url.lower().endswith(".pdf"):
            page = await asyncio.to_thread(
                extract_pdf,
                res.url,
                res.final_url,
                res.raw_bytes,
                role,
                self.settings,
            )
        elif "json" in ct or res.final_url.lower().endswith(".json"):
            page = await asyncio.to_thread(
                extract_json_document,
                res.url,
                res.final_url,
                res.body,
                role,
                self.settings,
            )
        elif ct and "html" not in ct and "xml" not in ct and "text/plain" not in ct:
            return None, WarningItem(
                kind="page_skipped",
                detail=f"Skipped non-text resource {url} ({res.content_type}).",
            )
        else:
            page = await asyncio.to_thread(
                extract_page,
                res.url,
                res.final_url,
                res.body,
                role,
                self.settings,
                res.rendered_with_js,
            )
        self.store.for_role(index_role).put(page)
        return page, None

    async def _read_once(self, url: str, role: str, index_role: str, deadline: Deadline, account: AccountCreds | None = None) -> tuple[PageRecord | None, WarningItem | None]:
        """Two questions that need the same page at the same moment share one reading of it."""
        key = (url, index_role)
        job = self._reading.get(key)
        if job is not None:
            page, skipped = await asyncio.shield(job)
            if page is not None or deadline.remaining() < 4:
                return page, skipped
            job = self._reading.get(key)  # the other question may simply have had less time left
        if job is None:
            job = self._reading[key] = asyncio.ensure_future(self._fetch_and_index(url, role, index_role, deadline, account=account))
            job.add_done_callback(lambda j: (self._reading.pop(key, None), None if j.cancelled() else j.exception()))
        return await asyncio.shield(job)

    async def find(self, req: FindRequest) -> dict[str, Any]:
        deadline = Deadline(self.settings.request_timeout_s)
        role = _effective_role(req.role, req.account)
        acct = AccountCreds.from_raw(req.account)
        index_role = f"{role}__{acct.cache_key()}" if (acct and acct.has_auth()) else role
        query = (req.query or "").strip()
        warnings: list[WarningItem] = []
        dropped_total = 0
        dropped_reasons: list[str] = []

        seeds: list[str] = []
        raw_source_url: str | None = None
        if isinstance(req.source, SourceSpec):
            raw_source_url = req.source.search_url or req.source.url
        elif isinstance(req.source, dict):
            raw_source_url = req.source.get("search_url") or req.source.get("url")
        elif isinstance(req.source, str):
            raw_source_url = req.source
        if isinstance(raw_source_url, str) and raw_source_url.strip().startswith(("http://", "https://")):
            s_url = raw_source_url.strip()
            seeds.append(s_url)
            q_url = _append_query_param(s_url, query)
            if q_url:
                seeds.append(q_url)
            for asked_as in role_searches(query, role):
                if r_url := _append_query_param(s_url, asked_as):
                    seeds.append(r_url)
        if req.seeds:
            seeds.extend(req.seeds)
        used_web_search = False
        if not seeds:
            seeds = list(self.settings.seeds)
        if not seeds and query:
            seeds = await self.web_discoverer.discover(query, deadline, role)
            used_web_search = bool(seeds)

        # Allow caller-provided seed origins without polluting global default seeds
        for s in seeds:
            if s.startswith(("http://", "https://")):
                origin = _origin_of(s)
                if origin and self.settings.allowed_origins:
                    self.settings.allowed_origins.add(origin)

        allowed_task_origins = {o for s in seeds if (o := _origin_of(s))}
        role_idx = self.store.for_role(index_role)
        task_pages: dict[str, PageRecord] = {}
        failed_urls: set[str] = set()
        max_pages_budget = 8 if used_web_search else self.settings.max_pages
        max_depth_budget = 0 if used_web_search else self.settings.max_depth

        # For open-web search, skip robots/sitemap probing per host to stay well under the request deadline
        if seeds and used_web_search:
            q_tokens = _tokenize(query)
            heap = []
            seen = set()
            seen_pages: set[str] = set()
            for seq_i, s_url in enumerate(seeds):
                norm_s = normalize_url(s_url)
                if same_page_key(s_url) in seen_pages:
                    continue  # mobile or percent-encoded twin of a page already queued
                seen_pages.add(same_page_key(s_url))
                if norm_s not in seen and self.settings.is_origin_allowed(norm_s):
                    seen.add(norm_s)
                    # Keep the search engines' own order; URL wording says little here.
                    # Use the address as published: dropping a trailing slash changes the cited URL.
                    heapq.heappush(heap, (float(seq_i), seq_i, urldefrag(s_url.strip())[0], 0))
            fetched_count = 0
            seq = len(seen) + 1000
            skipped_count = 0
            login_warn_urls = set()
        elif seeds:
            q_tokens = _tokenize(query)
            heap, seen = await self.frontier.seed_queue(seeds, query, role, deadline, account=acct)
            fetched_count = 0
            seq = len(seen) + 1000
            skipped_count = 0
            login_warn_urls: set[str] = set()

        hops_left = 0 if (not used_web_search or self.web_discoverer.keeps_order(query, role)) else 2
        hop_urls: set[str] = set()
        missed: dict[str, str] = {}  # pages lost to a passing fault, not to a wrong address
        if seeds:

            while heap and fetched_count < max_pages_budget and (deadline.remaining() > 0.4 or fetched_count == 0):
                batch: list[tuple[str, int, PageRecord | None]] = []
                while heap and len(batch) < 5 and (fetched_count + len(batch)) < max_pages_budget:
                    _, _, cur_url, depth = heapq.heappop(heap)
                    existing = role_idx.get(cur_url)
                    batch.append((cur_url, depth, existing))

                to_fetch = [(cur_url, depth) for cur_url, depth, existing in batch if existing is None]
                fetched_map: dict[str, tuple[PageRecord | None, WarningItem | None]] = {}
                if to_fetch:
                    # Parsing runs in threads that ignore the deadline, so stop waiting
                    # ourselves and answer with the pages that did finish.
                    jobs = [
                        asyncio.ensure_future(self._read_once(cur_url, role, index_role, deadline, account=acct))
                        for cur_url, _ in to_fetch
                    ]
                    await asyncio.wait(jobs, timeout=max(0.5, deadline.remaining() - 1.5))
                    fetch_results = []
                    for (cur_url, _), job in zip(to_fetch, jobs):
                        if job.done() and not job.cancelled() and job.exception() is None:
                            fetch_results.append(job.result())
                        else:
                            # Leave it running: when it finishes, the page is indexed for /inspect.
                            self._late.add(job)
                            job.add_done_callback(self._late.discard)
                            fetch_results.append((None, None))
                    for (cur_url, _), pair in zip(to_fetch, fetch_results):
                        fetched_map[cur_url] = pair

                for cur_url, depth, existing in batch:
                    if existing is not None:
                        page, skip_warn = existing, None
                    else:
                        page, skip_warn = fetched_map.get(cur_url, (None, None))
                    fetched_count += 1
                    if skip_warn is not None:
                        failed_urls.add(normalize_url(cur_url))
                        if re.search(r"\((?:timeout|http_error|deadline|empty_body|http_429|http_5\d\d)\)", skip_warn.detail):
                            missed[normalize_url(cur_url)] = cur_url
                        if skip_warn.kind == "login_required":
                            if cur_url not in login_warn_urls:
                                login_warn_urls.add(cur_url)
                                warnings.append(skip_warn)
                        else:
                            skipped_count += 1
                        continue
                    if page is None:
                        skipped_count += 1
                        continue
                    task_pages[normalize_url(page.url)] = page
                    dropped_total += page.dropped_hidden_count
                    for r in page.dropped_reasons:
                        if r not in dropped_reasons:
                            dropped_reasons.append(r)

                    is_serp = _is_serp_page(page.url, page.title)
                    if depth < max_depth_budget:
                        for lk in page.outbound_links:
                            norm_lk = normalize_url(lk.url)
                            if norm_lk in seen:
                                continue
                            lk_origin = _origin_of(norm_lk)
                            if not lk_origin:
                                continue
                            # SERPs point to external/sibling result origins; allow following those direct result links
                            if is_serp and self.settings.is_origin_allowed(norm_lk):
                                allowed_task_origins.add(lk_origin)
                            elif lk.off_origin:
                                if not any(_same_domain_family(norm_lk, o) for o in allowed_task_origins):
                                    continue
                                if not self.settings.is_origin_allowed(norm_lk):
                                    continue
                            elif allowed_task_origins and lk_origin not in allowed_task_origins:
                                if not any(_same_domain_family(norm_lk, o) for o in allowed_task_origins):
                                    continue
                            if not self.settings.is_origin_allowed(norm_lk):
                                continue
                            seen.add(norm_lk)
                            prio = link_priority(norm_lk, lk.name, q_tokens)
                            heapq.heappush(heap, (prio, seq, norm_lk, depth + 1))
                            seq += 1

                if hops_left and deadline.remaining() > 5.0 and task_pages:
                    hops_left -= 1
                    hops = second_hop_urls(query, list(task_pages.values()))
                    read = [p for p in task_pages.values() if "wikipedia.org/wiki/" in p.url and (normalize_url(p.url) in hop_urls or _title_named(p, query))]
                    asked_people = await self.web_discoverer.people_of(query, [re.sub(r"\s+[-–]\s+Wikipedia.*$", "", p.title) for p in read if p.title], deadline)
                    flights = described_flights(query, list(task_pages.values()))
                    for hop in list(dict.fromkeys(flights + asked_people + hops)):
                        norm_hop = normalize_url(hop)
                        if norm_hop not in seen and self.settings.is_origin_allowed(norm_hop):
                            seen.add(norm_hop)
                            hop_urls.add(norm_hop)
                            heapq.heappush(heap, (-1.0, seq, norm_hop, 0))
                            seq += 1
                            max_pages_budget += 1

            if role != "anonymous" and not used_web_search and task_pages and deadline.remaining() > 5.0:
                # One part of a numbered series is on topic: another part may be written for this reader.
                on_topic = on_topic_pages(query, [p for p in task_pages.values() if not _is_serp_page(p.url, p.title)])
                more = [u for p in on_topic[:6] for u in sibling_urls(p.url) if normalize_url(u) not in seen] if len(on_topic) < len(task_pages) else []
                more = [u for u in dict.fromkeys(more) if self.settings.is_origin_allowed(u)][:27]
                if more:
                    jobs = [asyncio.ensure_future(self._read_once(u, role, index_role, deadline, account=acct)) for u in more]
                    await asyncio.wait(jobs, timeout=max(0.5, deadline.remaining() - 2.5))
                    for job in jobs:
                        if job.done() and job.exception() is None:
                            if job.result()[0] is not None:
                                task_pages[normalize_url(job.result()[0].url)] = job.result()[0]
                        else:
                            job.cancel()

            if skipped_count > 0:
                warnings.append(
                    WarningItem(
                        kind="pages_skipped",
                        detail=f"{skipped_count} page(s) skipped. Showing the best evidence found.",
                    )
                )

            if used_web_search and missed and deadline.remaining() > 6.0:
                # A page that did not answer once is asked again when the question names it, or when it was the best find.
                key_pages = [normalize_url(u) for u in [*self.web_discoverer.people(query), *self.web_discoverer.anchors(query)[:2], *seeds[:4]]]
                again = [missed[u] for u in dict.fromkeys(key_pages) if u in missed][:4]
                if again:
                    jobs = [asyncio.ensure_future(self._read_once(u, role, index_role, deadline, account=acct)) for u in again]
                    await asyncio.wait(jobs, timeout=max(0.5, deadline.remaining() - 3.0))
                    for u, job in zip(again, jobs):
                        if job.done() and not job.cancelled() and job.exception() is None:
                            if job.result()[0] is not None:
                                task_pages[normalize_url(job.result()[0].url)] = job.result()[0]
                                failed_urls.discard(normalize_url(u))
                        else:
                            job.cancel()

        if used_web_search:
            # The facts page did not load, but the prize organisation's own list has the same facts.
            for u in self.web_discoverer.people(query):
                if normalize_url(u) not in task_pages and (record := self.web_discoverer.record(u)):
                    page = await asyncio.to_thread(extract_page, u, u, record, role, self.settings, False)
                    role_idx.put(page)
                    task_pages[normalize_url(u)] = page
                    failed_urls.discard(normalize_url(u))

        role_idx.refresh_inbound_counts()
        pages = list(task_pages.values()) if task_pages else []
        non_serp_pages = [p for p in pages if not _is_serp_page(p.url, p.title)]
        if non_serp_pages:
            pages = non_serp_pages
        if used_web_search and _CITE_RE.search(query):
            # Cornell answers some citations with a bare list of the cases reported there: not the opinion.
            opinions = [p for p in pages if not re.match(r"Cases\s+for\s+\d+\s+U\.?\s?S", p.title or "")]
            failed_urls |= {normalize_url(p.url) for p in pages if p not in opinions}
            pages = opinions or pages

        if role != "anonymous" and not used_web_search:
            pages = on_topic_pages(query, pages)
        if used_web_search and len(pages) > 1:
            # A page that lists the meanings of a word answers no question.
            pages = [p for p in pages if not is_disambiguation(p)] or pages

        # Analyze freshness across all candidate blocks in this role index
        all_blocks = [b for p in pages for b in p.blocks]
        # Reset dynamic status only when not flagged/deprecated before re-checking
        for b in all_blocks:
            b.warnings = [w for w in b.warnings if w.kind not in ("superseded", "conflict", "future_dated")]
            if any(w.kind == "injection_flag" for w in b.warnings):
                b.status = "flagged"
            elif b.is_deprecated:
                b.status = "superseded"
            else:
                b.status = "current"

        fresh_warnings = analyze_freshness(
            all_blocks,
            today_override=self.settings.today_override,
            compare_metrics=not used_web_search,
        )
        warnings.extend(fresh_warnings)

        if dropped_total > 0:
            warnings.append(
                WarningItem(
                    kind="hidden_removed",
                    detail=f"Hidden text removed: {dropped_total} item(s).",
                )
            )

        if not seeds and not pages:
            warnings.append(
                WarningItem(
                    kind="no_seeds",
                    detail="No seed URLs configured. Set LEDGER_SEEDS or pass seeds in /find.",
                )
            )

        related: dict[str, list[Block]] = {}
        ranked = rank_best_per_source(
            query, pages, max_results=self.settings.max_results, role=role, related=related
        )
        if used_web_search:
            order = {normalize_url(u): i for i, u in enumerate(seeds)}
            if self.web_discoverer.keeps_order(query, role):
                # Official documents, already newest first (or the one cited opinion).
                ranked.sort(key=lambda it: order.get(normalize_url(it[1].url), 99))
            else:
                anchors = {normalize_url(u) for u in self.web_discoverer.anchors(query)}
                ranked = [
                    (b, p, sc * (2.0 if normalize_url(p.url) in hop_urls else 1.5 if normalize_url(p.url) in anchors else 1.0))
                    for b, p, sc in ranked
                ]
                ranked.sort(key=lambda it: it[2], reverse=True)
                wanted_page = ROLE_PAGE_RE.get(role_class(role))
                if wanted_page is not None and "cloudflare" not in query.lower():
                    # Finance opens the price list, engineering the limits, security the safeguards.
                    ranked = [(b, p, sc * (4.0 if p.is_official and wanted_page.search(f"{p.title} {urlparse(p.url).path}") else 1.0)) for b, p, sc in ranked]
                    ranked.sort(key=lambda it: it[2], reverse=True)
                top_score = ranked[0][2] if ranked else 0.0
                ranked = [it for i, it in enumerate(ranked) if i < 5 and it[2] >= 0.08 * top_score]
                people = self.web_discoverer.people(query)
                subject = self.web_discoverer.subject(query)
                if people or subject or BIO_RE.search(query):
                    ranked = _people_first(ranked, pages, people, query, subject, self.web_discoverer.anchors(query))[:4]
                elif ranked and re.search(r"\blaunch", query, re.I) and "wikipedia.org" in ranked[0][1].url and event_sentence(ranked[0][1], query):
                    # The craft's own article answers; pages on other craft only add other launch dates.
                    craft = {stem(t) for t in tokenize(re.sub(r"\s+[-–]\s+Wikipedia.*$|\([^)]*\)", "", ranked[0][1].title))}
                    ranked = [it for it in ranked if craft <= {stem(t) for t in tokenize(it[1].title)}]
        if role != "anonymous" and ranked:
            self._role_hint[normalize_url(ranked[0][1].url)] = role
            for _, page, _ in ranked[1:]:
                if role_must(page, role):  # a second page stating the same fact opens on that fact too
                    self._role_hint[normalize_url(page.url)] = role
        # When a question names a table row, keep only sources that show that row,
        # and a second source only if it agrees with the first.
        exact: dict[str, ExactRows] = {}
        filing_rows: dict[str, ExactRows] = {}
        if plan_query(query).wants_table and used_web_search:
            for p in pages:
                hit = exact_rows(p, query)
                if hit is not None and covers_year(p, hit, query):
                    exact[p.url] = hit
            if not exact and not plan_query(query).statement and re.search(r"\b(?:1[89]|20)\d{2}\b", query) and deadline.remaining() > 5:
                # One failed lookup must not leave the question to a table about other years.
                for u in await self.web_discoverer.year_pages(query, deadline):
                    page, _ = await self._fetch_and_index(u, role, index_role, deadline, account=acct)
                    hit = exact_rows(page, query) if page is not None else None
                    if hit is not None and covers_year(page, hit, query):
                        pages.append(page)
                        exact[page.url] = hit
                        break
        if exact:
            filing_rows = dict(exact)
            if any(h.on_statement for h in exact.values()):
                exact = {u: h for u, h in exact.items() if h.on_statement}
            most = max(h.labels for h in exact.values())
            by_url = {p.url: p for p in pages}
            good = sorted((u for u, h in exact.items() if h.labels == most), key=lambda u: -exact[u].score)
            figures = {u: set(re.findall(r"\d[\d,.]*", render_rows(by_url[u], exact[u].blocks, exact[u].cols).split("\n", 1)[1])) for u in good}
            keep = [good[0]] + [u for u in good[1:] if figures[u] == figures[good[0]]][:1]
            if re.search(r"/R\d+\.htm$", keep[0]):
                # EDGAR's R pages are views generated from the filing: cite the filing itself.
                folder = keep[0].rsplit("/", 1)[0]
                for u, h in filing_rows.items():
                    if u.rsplit("/", 1)[0] == folder and not re.search(r"/R\d+\.htm$", u) and h.labels >= most:
                        shown = set(re.findall(r"\d[\d,.]*", render_rows(by_url[u], h.blocks, h.cols).split("\n", 1)[1]))
                        wanted = {f for f in figures[keep[0]] if "," in f}
                        if wanted <= shown:
                            if len(exact[keep[0]].cols) == 1 and len(h.blocks) == 1 and len(h.cols) != 1:
                                # The filing's own table shows several years: point at the year asked for.
                                at = [i for i, c in enumerate(h.blocks[0].cells) if wanted & set(re.findall(r"\d[\d,.]*", c))]
                                h = replace(h, cols=at[:1] or h.cols)
                            exact[u] = h
                            keep = [u]
                            break
            # A view EDGAR generates from the same filing adds nothing to the filing itself.
            keep = keep[:1] + [u for u in keep[1:] if not (re.search(r"/R\d+\.htm$", u) and u.rsplit("/", 1)[0] == keep[0].rsplit("/", 1)[0])]
            if len(keep) > 1 and all("wikipedia.org" in u for u in keep):
                keep.sort(key=lambda u: -thin.title_fit(by_url[u].title, query))  # the page the question names
            keep = keep[:1]  # a second page with the same figures only repeats the answer
            ranked = [(exact[u].blocks[0], by_url[u], float(len(keep) - i)) for i, u in enumerate(keep)]
        max_age_days = _extract_max_age_days(req.freshness)
        cutoff: date | None = None
        if max_age_days is not None:
            base_today = date.today()
            if self.settings.today_override:
                try:
                    base_today = datetime.strptime(self.settings.today_override[:10], "%Y-%m-%d").date()
                except ValueError:
                    pass
            cutoff = base_today - timedelta(days=max_age_days)
            fresh_ranked = []
            for blk, page, score in ranked:
                if blk.date:
                    try:
                        b_date = datetime.strptime(blk.date[:10], "%Y-%m-%d").date()
                        if b_date < cutoff:
                            continue
                    except ValueError:
                        pass
                fresh_ranked.append((blk, page, score))
            if fresh_ranked:
                ranked = fresh_ranked
            else:
                warnings.append(
                    WarningItem(
                        kind="freshness_unmatched",
                        detail=f"No dated sources within {max_age_days} day(s); showing best available evidence.",
                    )
                )

        max_score = max((s for _, _, s in ranked), default=1.0)
        results: list[dict[str, Any]] = []
        for blk, page, score in ranked:
            trust = compute_trust(blk, page, score, max_score)
            entry = blk.to_result_block(score, trust=trust, query=plan_query(query).core, related=related.get(blk.slice_id))
            # Only the contract fields: everything else is context the agent pays for.
            slim = {k: entry[k] for k in ("url", "title", "date", "trust", "why")}
            if (plan_query(query).wants_dates or self.web_discoverer.is_release(page.url)) and used_web_search and (dated := title_date(page)):
                slim["why"] = "First release announcement." if dated[1] in page.title else f"Released {dated[1]}."
                slim["date"] = _normalize_iso_date(extract_date(dated[1])) or slim["date"]
            if page.url in exact:
                hit = exact[page.url]
                slim["why"] = _trim_why(render_rows(page, hit.blocks, hit.cols).split("\n", 1)[1], 300)
            elif plan_query(query).is_claim or (cited_topic(query) and is_opinion(page)):
                picks = deciding_sentences(page, query, 1)
                if picks:
                    slim["why"] = _trim_why(render_sentences(page, picks).split("\n", 1)[1], 300)
            elif used_web_search and "wikipedia.org" in page.url and not re.search(r"\b(?:nobel|laureates?)\b", query, re.I) and (said := key_fact(page, query)):
                slim["why"] = _trim_why(said, 300)
            elif used_web_search and (must := key_statements(page, role)):
                slim["why"] = _trim_why(in_figures(must[0][1]) if role_class(role) == "finance" else " ".join(t for _, t in must) if role_class(role) == "security" else must[0][1], 300)
            if used_web_search and re.match(r"\s*(?:RFC|PEP)\s+\d+\b", page.title or ""):
                slim["why"] = _trim_why(slim["why"], thin.WHY_CHARS)  # the section itself is the first slice
                slim["title"] = thin.plain_title(slim["title"], (b.text for b in page.blocks if b.block_type == "heading"))
            elif used_web_search and (page.url in exact or self.web_discoverer.is_release(page.url) or (cited_topic(query) and is_opinion(page) and plain_holding(page, query, deciding_sentences(page, query)))):
                slim["why"] = _trim_why(slim["why"], thin.WHY_CHARS)
                slim["title"] = thin.plain_title(slim["title"], (b.text for b in page.blocks if b.block_type == "heading"))
            if results:
                if used_web_search and not re.search(r"\b(?:nobel|laureates?|architects?|design\w*)\b", query, re.I):
                    self._also.add((normalize_url(page.url), " ".join(query.split())))
                slim["trust"] = min(slim["trust"], results[-1]["trust"])  # trust follows rank
            results.append(slim)
        if results and used_web_search and ranked and role_must(ranked[0][1], role):
            # The product's own pages that state what this reader asks are enough.
            stated = {page.url for _, page, _ in ranked if role_must(page, role)}
            results = [r for r in results if r["url"] in stated] or results[:1]
        elif len(results) > 1 and used_web_search and seeds and self.web_discoverer.is_release(results[0]["url"]) and normalize_url(results[0]["url"]) == normalize_url(seeds[0]) and self.web_discoverer.one_release(query):
            results = results[:1]  # one series was asked for; the other's date beside it only invites a mix-up
        elif used_web_search and self.web_discoverer.keeps_order(query, role):
            shown = {normalize_url(r["url"]) for r in results}
            for u in seeds:
                if normalize_url(u) not in shown and normalize_url(u) not in failed_urls:
                    results.append({"url": u, "title": u, "date": None, "trust": 0.6, "why": "Official source for this question; still loading, inspect it directly."})

        if used_web_search and not self.web_discoverer.keeps_order(query, role):
            # The person is known but their page did not load in time: /inspect has time of its own for it.
            have = {same_page_key(r["url"]) for r in results}
            if plan_query(query).wants_table and not exact and (u := self.web_discoverer.named_page(query)) and normalize_url(u) not in task_pages:
                results.insert(0, {"url": u, "title": unquote(u.rsplit("/", 1)[-1]).replace("_", " "), "date": None, "trust": results[0]["trust"] if results else 0.6, "why": "The page of the event this question names; still loading, inspect it directly."})
            waiting = [u for u in self.web_discoverer.people(query)[:2] if same_page_key(u) not in have and normalize_url(u) not in task_pages]
            if waiting and deadline.remaining() < 6.0:
                at = 0 if BIO_RE.search(query) else 1
                results[at:at] = [
                    {"url": u, "title": unquote(u.rsplit("/", 1)[-1]).replace("_", " "), "date": None, "trust": results[0]["trust"] if results else 0.6, "why": "The page of the person this question describes; still loading, inspect it directly."}
                    for u in waiting[:1]
                ]
        if used_web_search:
            self._web_seen |= {normalize_url(r["url"]) for r in results}
        payload = {
            "contract": CONTRACT,
            "results": results,
            "warnings": _slim_warnings([w for w in warnings if w.kind not in ("pages_skipped", "hidden_removed") and not (used_web_search and w.kind == "login_required")] if results else warnings),
        }
        payload = cap_find_response(payload, self.settings.find_max_bytes)

        self.trace.record(
            TraceEvent(
                endpoint="/find",
                query=query,
                role=role,
                url=results[0]["url"] if results else None,
                elapsed_ms=deadline.elapsed_ms(),
                dropped_hidden_count=dropped_total,
                dropped_reasons=dropped_reasons,
                warnings=payload["warnings"],
            )
        )
        return payload

    async def _resolve_page(
        self,
        url: str,
        explicit_role: str | None,
        deadline: Deadline,
        account: AccountCreds | None = None,
    ) -> tuple[PageRecord | None, list[WarningItem]]:
        if not url or not url.startswith(("http://", "https://")):
            return None, [WarningItem(kind="invalid_url", detail="Expected an HTTP(S) URL.")]

        if explicit_role or (account and account.has_auth()):
            role = normalize_role(explicit_role)
            index_role = f"{role}__{account.cache_key()}" if (account and account.has_auth()) else role
            existing = self.store.for_role(index_role).get(url)
            if existing is not None:
                return existing, []
            page, err_warn = await self._fetch_and_index(url, role, index_role, deadline, account=account)
            return page, ([err_warn] if err_warn else [])

        # Unscoped /inspect or /open policy (docs/architecture.md §8)
        page, warns = self.store.resolve_for_unscoped_url(url)
        if page is not None:
            return page, warns
        if any(w.kind == "role_ambiguous" for w in warns):
            # If the page is public (not behind a role login wall), fetch/serve an anonymous view
            # rather than blocking unscoped /inspect on multi-role open-web docs (e.g. B9-2).
            page, err_warn = await self._fetch_and_index(url, "anonymous", "anonymous", deadline)
            if page is not None and not err_warn:
                return page, []
            return None, warns

        # Rebuild page on demand as anonymous if not yet in memory
        page, err_warn = await self._fetch_and_index(url, "anonymous", "anonymous", deadline)
        return page, ([err_warn] if err_warn else warns)

    async def inspect(self, req: InspectRequest) -> dict[str, Any]:
        deadline = Deadline(self.settings.request_timeout_s)
        acct = AccountCreds.from_raw(req.account)
        explicit_role = req.role or (
            _effective_role(None, req.account) if req.account is not None and not (acct and acct.has_auth()) else None
        )
        page, warnings = await self._resolve_page(req.url, explicit_role, deadline, account=acct)

        if page is None:
            payload = {
                "contract": CONTRACT,
                "url": req.url,
                "outline": [],
                "warnings": _slim_warnings(warnings),
            }
            payload = cap_inspect_response(payload, self.settings.inspect_max_bytes)
            self.trace.record(
                TraceEvent(
                    endpoint="/inspect",
                    query=req.query or "",
                    role=normalize_role(req.role),
                    url=req.url,
                    elapsed_ms=deadline.elapsed_ms(),
                    warnings=payload["warnings"],
                )
            )
            return payload

        warnings = [*warnings, *page.warnings]
        if req.query:
            self._last_query[normalize_url(page.url)] = plan_query(req.query).core
        hint = req.role or self._role_hint.get(normalize_url(page.url))
        if any(b.unverified_notice for b in page.blocks):
            warnings.append(WarningItem(kind="unverified_notice", detail="User reviews on this page contain an unverified notice; it is not official."))
        outline = build_outline(page, req.query or "", slice_content, role=hint, official_release=self.web_discoverer.is_release(page.url), brief=(normalize_url(page.url), " ".join((req.query or "").split())) in self._also)[: self.settings.max_outline_items]
        if normalize_url(page.url) in self._web_seen and req.query:
            outline = [{**o, "slice_id": self._short_id(req.url, page.url, o["slice_id"]), "title": thin.outline_title(o["title"])} for o in lean_outline(outline)]
            warnings = [w for w in warnings if w.kind != "hidden_removed"]

        payload = {
            "contract": CONTRACT,
            "url": page.url,
            "title": page.title,
            "date": page.date,
            "outline": outline,
            "warnings": _slim_warnings(warnings),
        }
        payload = cap_inspect_response(payload, self.settings.inspect_max_bytes)

        self.trace.record(
            TraceEvent(
                endpoint="/inspect",
                query=req.query or "",
                role=page.role,
                url=page.url,
                elapsed_ms=deadline.elapsed_ms(),
                dropped_hidden_count=page.dropped_hidden_count,
                dropped_reasons=page.dropped_reasons,
                warnings=payload["warnings"],
            )
        )
        return payload

    def _short_id(self, asked: str, url: str, slice_id: str) -> str:
        short = self._ids.give(normalize_url(asked), slice_id)
        self._ids.alias(normalize_url(url), short, slice_id)
        return short

    async def open_slice(self, req: OpenRequest) -> dict[str, Any]:
        full = self._ids.full(normalize_url(req.url), req.slice_id)
        payload = await self._open_slice(req.model_copy(update={"slice_id": full}))
        return {**payload, "slice_id": req.slice_id}  # the id as the agent sent it

    async def _open_slice(self, req: OpenRequest) -> dict[str, Any]:
        deadline = Deadline(self.settings.request_timeout_s)
        acct = AccountCreds.from_raw(req.account)
        explicit_role = req.role or (
            _effective_role(None, req.account) if req.account is not None and not (acct and acct.has_auth()) else None
        )
        page, warnings = await self._resolve_page(req.url, explicit_role, deadline, account=acct)

        if page is None:
            payload = {
                "contract": CONTRACT,
                "url": req.url,
                "slice_id": req.slice_id,
                "kind": "section",
                "content": "",
                "date": None,
                "warnings": _slim_warnings(warnings),
            }
            payload = cap_open_response(payload, self.settings.open_max_bytes)
            return payload

        digest = open_evidence(page, req.slice_id, self._last_query.get(normalize_url(page.url), ""))
        if digest is not None:
            blocks, text = digest
            if normalize_url(page.url) in self._web_seen and (thin.is_lookup(req.slice_id) or self.web_discoverer.is_release(page.url)):
                text = thin.content(text, page.title)
            for b in blocks:
                warnings = [*warnings, *b.warnings]
            payload = {
                "contract": CONTRACT,
                "url": page.url,
                "slice_id": req.slice_id,
                "kind": "table" if all(b.block_type == "table_row" for b in blocks) else "section",
                "content": text,
                "date": _normalize_iso_date(page.date),
                "warnings": _slim_warnings(warnings),
            }
            return cap_open_response(payload, self.settings.open_max_bytes)
        target = next((b for b in page.blocks if b.slice_id == req.slice_id), None)
        if target is None:
            warnings.append(
                WarningItem(
                    kind="slice_not_found",
                    detail=f"Slice '{req.slice_id}' was not found on this page after fetch.",
                )
            )
            payload = {
                "contract": CONTRACT,
                "url": page.url,
                "slice_id": req.slice_id,
                "kind": "section",
                "content": "",
                "date": None,
                "warnings": _slim_warnings(warnings),
            }
            payload = cap_open_response(payload, self.settings.open_max_bytes)
            return payload

        warnings = [*warnings, *target.warnings]
        content_text = slice_content(page, target)

        payload = {
            "contract": CONTRACT,
            "url": page.url,
            "slice_id": target.slice_id,
            "kind": block_kind(target.block_type),
            "date": _normalize_iso_date(target.date),
            "content": content_text,
            "warnings": _slim_warnings(warnings),
        }
        payload = cap_open_response(payload, self.settings.open_max_bytes)

        self.trace.record(
            TraceEvent(
                endpoint="/open",
                query="",
                role=page.role,
                url=page.url,
                elapsed_ms=deadline.elapsed_ms(),
                warnings=payload["warnings"],
            )
        )
        return payload

    async def close(self) -> None:
        await self.fetcher.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    engine = LedgerEngine(settings=settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        warm = None
        folder = Path(tempfile.gettempdir()) / "ledger-cache"
        if os.environ.get("LEDGER_SAVED_PAGES", "1") != "0":
            engine.fetcher.saved = SavedPages(folder)
            await asyncio.to_thread(engine.fetcher.saved.prune)
        if os.environ.get("LEDGER_WARM", "1") != "0":
            warm = asyncio.ensure_future(engine.web_discoverer.warm(folder))
        yield
        if warm:
            warm.cancel()
        await engine.close()

    app = FastAPI(title="Ledger Evidence Engine", version="0.1.0", lifespan=lifespan)
    app.state.engine = engine

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "build": BUILD, "contract": CONTRACT, "seeds": engine.settings.seeds}

    @app.get("/trace")
    async def get_trace() -> dict[str, Any]:
        return {"events": engine.trace.snapshot()}

    @app.post("/find")
    async def find_endpoint(request: Request) -> JSONResponse:
        raw: Any = {}
        try:
            raw = await request.json()
            req = FindRequest.model_validate(raw if isinstance(raw, dict) else {})
        except Exception as exc:
            _write_debug_log("/find_err", raw, {"error": str(exc)})
            return JSONResponse(
                {
                    "contract": CONTRACT,
                    "results": [],
                    "warnings": [{"code": "other", "kind": "invalid_request", "detail": "Could not parse JSON request body."}],
                }
            )
        resp = await engine.find(req)
        _write_debug_log("/find", raw, resp)
        return JSONResponse(resp)

    @app.post("/inspect")
    async def inspect_endpoint(request: Request) -> JSONResponse:
        raw: Any = {}
        try:
            raw = await request.json()
            req = InspectRequest.model_validate(raw if isinstance(raw, dict) else {})
        except Exception as exc:
            _write_debug_log("/inspect_err", raw, {"error": str(exc)})
            return JSONResponse(
                {
                    "contract": CONTRACT,
                    "outline": [],
                    "warnings": [{"code": "other", "kind": "invalid_request", "detail": "Could not parse JSON request body."}],
                }
            )
        resp = await engine.inspect(req)
        _write_debug_log("/inspect", raw, resp)
        return JSONResponse(resp)

    @app.post("/open")
    async def open_endpoint(request: Request) -> JSONResponse:
        raw: Any = {}
        try:
            raw = await request.json()
            req = OpenRequest.model_validate(raw if isinstance(raw, dict) else {})
        except Exception as exc:
            _write_debug_log("/open_err", raw, {"error": str(exc)})
            return JSONResponse(
                {
                    "contract": CONTRACT,
                    "slice_id": "",
                    "kind": "section",
                    "content": "",
                    "date": None,
                    "warnings": [{"code": "other", "kind": "invalid_request", "detail": "Could not parse JSON request body."}],
                }
            )
        resp = await engine.open_slice(req)
        _write_debug_log("/open", raw, resp)
        return JSONResponse(resp)

    return app


app = create_app()
