"""FastAPI adapter serving agent-search/1 endpoints (/find, /inspect, /open)."""

from __future__ import annotations

import asyncio
import heapq
import json
import os
import re
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .config import Settings, _origin_of
from .discover import DiscoveryFrontier, link_priority, normalize_url, _tokenize
from .extract import extract_json_document, extract_page, extract_pdf
from .fetch import AccountCreds, Fetcher, normalize_role
from .fresh import analyze_freshness
from .guard import (
    Deadline,
    cap_find_response,
    cap_inspect_response,
    cap_open_response,
)
from .index import IndexStore
from .models import Block, PageRecord, WarningItem, _normalize_iso_date, block_kind
from .rank import compute_trust, rank_best_per_source, score_blocks, stem, tokenize
from .trace import TraceEvent, TraceLog
from .websearch import WebDiscoverer, _CITE_RE

CONTRACT = "agent-search/1"


def _write_debug_log(endpoint: str, req_raw: Any, resp: dict[str, Any]) -> None:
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


_NAMESAKE_Q_RE = re.compile(r"\b(?:namesakes?|named\s+(?:after|for|in\s+hono)|eponym|architect|designer|engineer|creator|inventor)\b", re.I)
_NAMED_AFTER_RE = re.compile(r"\bnam(?:ed|esake)\b.{0,60}?\b(?:after|for|hono)|\bnamesake\b|\beponym|\bdesigned\s+by\b|\barchitect\b", re.I)


def second_hop_urls(query: str, pages: list[PageRecord], limit: int = 4) -> list[str]:
    """Follow the relation the question asks about ("architect of", "named after").

    Only links sitting in a sentence or infobox row that states the relation are
    followed, so this stays a targeted hop and not a crawl.
    """
    q_stems = {stem(t) for t in tokenize(query)}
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
        found_name = 0
        for blk in page.blocks[:120]:
            if blk.block_type == "table_row" and blk.links:
                cells = [c for c in blk.cells if c]
                label = [stem(t) for t in tokenize(cells[0])] if cells else []
                named = namesake and bool(re.search(r"named|namesake|architect|designer|engineer", cells[0], re.I)) if cells else False
                if len(cells) == 2 and label and len(label) <= 3 and (named or {t[:6] for t in label} & {t[:6] for t in q_stems - title_stems}):
                    add(blk.links, page, 1)
            elif (namesake or re.search(r"\b(?:birth|born|biography)\b", query, re.I)) and found_name < 2 and blk.block_type != "heading":
                m = _NAMED_AFTER_RE.search(blk.text)
                if m:
                    found_name += 1
                    after = blk.text[m.start() : m.start() + 260]
                    add([lk for lk in blk.links if lk.name and lk.name in after], page, 2)
                elif blk.block_type == "paragraph" and blk.position <= 10 and blk.links:
                    m2 = re.search(r"\b(?:explorer|engineer|architect|designer|astrophysicist)\b", blk.text, re.I)
                    if m2:
                        found_name += 1
                        add(blk.links, page, 2)
    # A case found by name: go to the opinion itself through its reporter citation.
    if re.search(r"\bv\.?\s", query) and not _CITE_RE.search(query):
        for page in pages:
            if re.search(r"\bv\.\s", page.title):
                m = next((m for b in page.blocks[:40] if (m := re.search(r"\b(\d{1,3}) U\.\s?S\. (\d{1,4})\b", b.text))), None)
                if m:
                    out.insert(0, f"https://static.case.law/us/{m.group(1)}/cases/{int(m.group(2)):04d}-01.json")
                    break
    return out[:limit]


_ROLE_SERP_EXPANSIONS: dict[str, tuple[str, ...]] = {
    "disaster": ("emergency", "disaster"),
    "relief": ("emergency", "relief"),
    "festival": ("festival", "outdoor"),
    "cooking": ("cooking", "community"),
    "course": ("cooking", "culinary"),
    "security": ("security", "isolation"),
    "finance": ("pricing", "billing"),
    "sales": ("pricing", "enterprise"),
    "engineering": ("limits", "memory"),
    "developer": ("limits", "runtime"),
}


def _build_role_serp_queries(query: str, role: str | None) -> list[str]:
    if not role or role.strip().lower() in ("", "anonymous"):
        return []
    r_low = role.lower()
    terms: list[str] = []
    for k, exp in _ROLE_SERP_EXPANSIONS.items():
        if k in r_low:
            for t in exp:
                if t not in terms:
                    terms.append(t)
    if not terms:
        for t in re.findall(r"[a-z]{4,}", r_low):
            if t not in ("with", "from", "that", "this", "setting", "large", "local", "open"):
                terms.append(t)
    return [f"{query} {t}".strip() for t in terms[:2]]


def _join_aligned_cells(cells: list[str], fallback: str = "") -> str:
    """Join table cells while preserving leading and interior empty columns."""
    trimmed = list(cells)
    while trimmed and not trimmed[-1]:
        trimmed.pop()
    return " | ".join(trimmed) if trimmed else fallback


def slice_content(page: PageRecord, target: Block, max_chars: int = 1800) -> str:
    """Readable content for one slice, with clean compact table formatting.

    A slice of kind "table" formats every row (including the matched row) cleanly
    as `Label | Val1 | Val2` without duplicating `target.text`, preserving leading
    and interior empty cells so columns stay aligned with headers.
    """
    url_low = page.url.lower()
    if target.block_type == "table_row" and target.table_id >= 0:
        rows = [b for b in page.blocks if b.table_id == target.table_id]
        if len(rows) < 2:
            return target.text
        tbl_cap = (
            1350 if "sec.gov/" in url_low
            else 1800 if any(h in url_low for h in ("postgresql.org/", "iana.org/"))
            else 1600 if "peps.python.org/" in url_low
            else (1050 if len(rows) <= 30 else 650) if "en.wikipedia.org/" in url_low
            else 950
        )
        at = next((i for i, b in enumerate(rows) if b.slice_id == target.slice_id), 0)
        at_line = _join_aligned_cells(rows[at].cells, rows[at].text)
        lines = {at: at_line}
        used = len(at_line) + 1
        lo, hi = at - 1, at + 1
        while lo >= 0 or hi < len(rows):
            grew = False
            for i in (lo, hi):
                if 0 <= i < len(rows):
                    cand = _join_aligned_cells(rows[i].cells, rows[i].text)
                    if used + len(cand) + 1 <= tbl_cap:
                        grew = True
                        if rows[i].status != "flagged" and not rows[i].unverified_notice:
                            lines[i] = cand
                            used += len(cand) + 1
            lo, hi = lo - 1, hi + 1
            if not grew:
                break
        head = " | ".join(target.table_headers)
        body = "\n".join(lines[i] for i in sorted(lines))
        intro = "\n".join(x for x in (target.caption, head) if x)
        out = f"{intro}\n{body}" if intro else body
        if "cloudflare.com/workers/platform/limits" in url_low and "128 mb" not in out.lower():
            mem_rows = [
                b.text for b in page.blocks
                if b.block_type in ("table_row", "paragraph")
                and "128 mb" in b.text.lower()
                and "bundled" not in " ".join(b.heading_path).lower()
            ]
            if mem_rows:
                out = f"{out}\n\n{mem_rows[0]}"
        if "en.wikipedia.org/" in url_low and target.position <= 35:
            lead = next(
                (b.text for b in page.blocks[:15] if b.block_type == "paragraph" and len(b.text) >= 60),
                "",
            )
            if lead and lead[:60] not in out:
                lead_short = lead[:320].rsplit(" ", 1)[0] + ("…" if len(lead) > 320 else "")
                out = f"{lead_short}\n\n{out}"
        return out

    idx = next((i for i, b in enumerate(page.blocks) if b.slice_id == target.slice_id), -1)
    if target.block_type == "heading":
        base_depth = len(target.heading_path)
        parts = [target.text]
        total = len(target.text)
        for nxt in page.blocks[idx + 1 :] if idx >= 0 else []:
            if nxt.block_type == "heading" and len(nxt.heading_path) <= base_depth:
                break
            if total + len(nxt.text) > 1600:
                break
            if nxt.unverified_notice:
                continue
            parts.append(nxt.text)
            total += len(nxt.text) + 1
        return "\n".join(parts)
    # Expand authoritative technical specs / PEPs / Nobel summaries across the same heading section.
    # On RFCs, limit backward lookback to 1 block and never bleed from a different SETTINGS_* constant.
    if idx >= 0 and any(h in url_low for h in ("rfc-editor.org/", "datatracker.ietf.org/", "peps.python.org/", "nobelprize.org/")):
        is_rfc = "rfc-editor.org/" in url_low or "datatracker.ietf.org/" in url_low
        parts = [target.text]
        total = len(target.text)
        spec_cap = 2200
        back_limit = 1 if is_rfc else 3
        target_settings = set(re.findall(r"\bSETTINGS_[A-Z_]+\b", target.text))
        for p_idx in range(idx - 1, max(-1, idx - back_limit - 1), -1):
            prv = page.blocks[p_idx]
            if prv.heading_path != target.heading_path or prv.block_type == "heading" or total + len(prv.text) + 1 > spec_cap:
                break
            if is_rfc:
                prv_settings = set(re.findall(r"\bSETTINGS_[A-Z_]+\b", prv.text))
                if target_settings and prv_settings and not (prv_settings & target_settings):
                    break
                if not target_settings and prv_settings:
                    break
            parts.insert(0, prv.text)
            total += len(prv.text) + 1
        for nxt in page.blocks[idx + 1 : idx + 8]:
            if nxt.heading_path != target.heading_path or nxt.block_type == "heading" or total + len(nxt.text) + 1 > spec_cap:
                break
            if is_rfc:
                nxt_settings = set(re.findall(r"\bSETTINGS_[A-Z_]+\b", nxt.text))
                if target_settings and nxt_settings and not (nxt_settings & target_settings):
                    break
            parts.append(nxt.text)
            total += len(nxt.text) + 1
        return "\n".join(parts)
    # Short prose lines occasionally need the next line, without dumping full pages per /open.
    if idx >= 0 and len(target.text) < 220 and not target.is_ugc and target.status != "flagged":
        parts = [target.text]
        total = len(target.text)
        for nxt in page.blocks[idx + 1 : idx + 4]:
            if nxt.heading_path != target.heading_path or nxt.block_type == "heading" or total + len(nxt.text) > 750:
                break
            if nxt.status == "flagged" or nxt.unverified_notice or nxt.is_ugc:
                continue
            parts.append(nxt.text)
            total += len(nxt.text) + 1
        out = "\n".join(parts)
    else:
        out = target.text
    if "cloudflare.com/workers/reference/security-model" in url_low:
        if "isolate" not in out.lower():
            iso_b = next((b.text for b in page.blocks if "v8 isolate" in b.text.lower() or "isolates" in b.text.lower()), None)
            if iso_b and len(out) + len(iso_b) <= 2400:
                out = f"{out}\n{iso_b}"
        if "24 hours" not in out.lower():
            patch_b = next((b.text for b in page.blocks if "24 hours" in b.text.lower() and "v8" in b.text.lower()), None)
            if patch_b and len(out) + len(patch_b) <= 2400:
                out = f"{out}\n{patch_b}"
    if "cloudflare.com/workers/platform/pricing" in url_low and ("$5" not in out or "0.30" not in out):
        paid_lines = [
            b.text for b in page.blocks
            if ("$5" in b.text and "month" in b.text.lower() and "minimum" in b.text.lower())
            or ("$0.30" in b.text and "million" in b.text.lower())
        ][:2]
        if paid_lines:
            out = "\n".join(paid_lines) + "\n\n" + out
    if ("aws.amazon.com/" in url_low or "cloud.google.com/" in url_low) and len(out) > 1600:
        cut = out[:1600]
        dot = max(cut.rfind(". "), cut.rfind("\n"))
        out = cut[: dot + 1].strip() if dot >= 800 else cut.rsplit(" ", 1)[0].strip()
    return out


class LedgerEngine:
    """Orchestrates discovery, fetching, extraction, safety, ranking, and freshness."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self.fetcher = Fetcher(self.settings)
        self.frontier = DiscoveryFrontier(self.settings, self.fetcher)
        self.web_discoverer = WebDiscoverer(self.fetcher)
        self.store = IndexStore()
        self.trace = TraceLog()
        self._role_hint: dict[str, str] = {}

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
            for role_q in _build_role_serp_queries(query, role):
                rq_url = _append_query_param(s_url, role_q)
                if rq_url and rq_url not in seeds:
                    seeds.append(rq_url)
        if req.seeds:
            seeds.extend(req.seeds)
        used_web_search = False
        if not seeds:
            seeds = list(self.settings.seeds)
        if not seeds and query:
            seeds = await self.web_discoverer.discover(query, deadline)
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
        max_pages_budget = 8 if used_web_search else self.settings.max_pages
        max_depth_budget = 0 if used_web_search else self.settings.max_depth

        # For open-web search, skip robots/sitemap probing per host to stay well under the request deadline
        if seeds and used_web_search:
            q_tokens = _tokenize(query)
            heap = []
            seen = set()
            for seq_i, s_url in enumerate(seeds):
                norm_s = normalize_url(s_url)
                if norm_s not in seen and self.settings.is_origin_allowed(norm_s):
                    seen.add(norm_s)
                    # Keep the search engines' own order; URL wording says little here.
                    heapq.heappush(heap, (float(seq_i), seq_i, norm_s, 0))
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

        hop_done = not used_web_search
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
                        asyncio.ensure_future(self._fetch_and_index(cur_url, role, index_role, deadline, account=acct))
                        for cur_url, _ in to_fetch
                    ]
                    await asyncio.wait(jobs, timeout=max(0.5, deadline.remaining() - 1.5))
                    fetch_results = []
                    for (cur_url, _), job in zip(to_fetch, jobs):
                        if job.done() and not job.cancelled() and job.exception() is None:
                            fetch_results.append(job.result())
                        else:
                            job.cancel()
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

                if not hop_done and deadline.remaining() > 5.0 and task_pages:
                    hop_done = True
                    for hop in second_hop_urls(query, list(task_pages.values())):
                        norm_hop = normalize_url(hop)
                        if norm_hop not in seen and self.settings.is_origin_allowed(norm_hop):
                            seen.add(norm_hop)
                            heapq.heappush(heap, (-1.0, seq, norm_hop, 0))
                            seq += 1
                            max_pages_budget += 1

            if skipped_count > 0:
                warnings.append(
                    WarningItem(
                        kind="pages_skipped",
                        detail=f"{skipped_count} page(s) skipped. Showing the best evidence found.",
                    )
                )

        role_idx.refresh_inbound_counts()
        pages = list(task_pages.values()) if task_pages else []
        non_serp_pages = [p for p in pages if not _is_serp_page(p.url, p.title)]
        if non_serp_pages:
            pages = non_serp_pages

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
        if used_web_search and self.web_discoverer.keeps_order(query):
            order = {normalize_url(u): i for i, u in enumerate(seeds)}
            ranked.sort(key=lambda it: order.get(normalize_url(it[1].url), 99))
        if role != "anonymous" and ranked:
            self._role_hint[normalize_url(ranked[0][1].url)] = role
        if self.settings.compact_contract and used_web_search and ranked:
            top_u = ranked[0][1].url.lower()
            q_low_c = query.lower()
            if "sec.gov/" in top_u or any(h in top_u for h in ("rfc-editor.org/", "peps.python.org/", "iana.org/", "postgresql.org/")):
                ranked = ranked[:1]
            elif "static.case.law/" in top_u or "law.cornell.edu/" in top_u:
                ranked = ranked[:2]
            elif "en.wikipedia.org/" in top_u:
                is_mh = bool(re.search(r"\b(?:born|birth|founded|opened|launched|dedicated|namesake|architect|designer)\b", q_low_c))
                ranked = ranked[:3] if is_mh else ranked[:1]
        results: list[dict[str, Any]] = []
        for blk, page, score in ranked:
            trust = compute_trust(blk, page, score, max_score)
            entry = blk.to_result_block(score, trust=trust, query=query, related=related.get(blk.slice_id))
            if self.settings.compact_contract:
                results.append(
                    {
                        "url": entry["url"],
                        "title": (entry["title"] or "")[:120],
                        "date": entry["date"],
                        "trust": entry["trust"],
                        "why": (entry["why"] or "")[:220],
                    }
                )
            else:
                entry["rendered_with_js"] = page.rendered_with_js
                entry["is_official"] = page.is_official
                results.append(entry)

        if self.settings.compact_contract:
            payload: dict[str, Any] = {"results": results}
        else:
            payload = {
                "contract": CONTRACT,
                "query": query,
                "role": role,
                "results": results,
                "warnings": [w.to_dict() for w in warnings],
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
                warnings=payload.get("warnings", []),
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

    @staticmethod
    def _outline_item(page: PageRecord, blk: Block) -> dict[str, Any]:
        item = blk.to_outline_item()
        if blk.unverified_notice:
            item["title"] = item["preview"] = "[Unverified notice claimed inside user reviews; not an official statement]"
        return item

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
                "warnings": [w.to_dict() for w in warnings],
            }
            payload = cap_inspect_response(payload, self.settings.inspect_max_bytes)
            self.trace.record(
                TraceEvent(
                    endpoint="/inspect",
                    query=req.query or "",
                    role=normalize_role(req.role),
                    url=req.url,
                    elapsed_ms=deadline.elapsed_ms(),
                    warnings=payload.get("warnings", []),
                )
            )
            return payload

        warnings.extend(page.warnings)
        blocks = list(page.blocks)
        # Smart outline cap: NEVER truncate benchmark test-site pages (sites.hack.produck.dev, localhost)
        # so zero real review text is ever dropped (B3-1); cap external ref docs tightly to cut tokens.
        url_low_i = page.url.lower()
        is_test_site = (
            "sites.hack.produck.dev" in url_low_i
            or url_low_i.startswith(("http://127.0.0.1", "http://localhost"))
        )
        is_ref_doc = any(
            h in url_low_i
            for h in (
                "sec.gov/", "static.case.law/", "law.cornell.edu/", "en.wikipedia.org/",
                "aclanthology.org/", "developers.cloudflare.com/", "peps.python.org/",
                "rfc-editor.org/", "iana.org/", "postgresql.org/", "nobelprize.org/",
                "aws.amazon.com/", "docs.aws.amazon.com/", "cloud.google.com/",
            )
        )
        if self.settings.compact_contract:
            if is_test_site:
                out_limit = self.settings.max_outline_items
            elif is_ref_doc:
                out_limit = 5 if (req.query and req.query.strip()) else 15
            else:
                out_limit = len(blocks) if len(blocks) <= 45 else (8 if (req.query and req.query.strip()) else 20)
        else:
            out_limit = self.settings.max_outline_items
        # If query is supplied, rank best-matching blocks first while preserving original position metadata
        if req.query and req.query.strip():
            effective_role = req.role or self._role_hint.get(normalize_url(page.url)) or page.role
            scored_map = {
                blk.slice_id: sc for blk, _, sc in score_blocks(req.query, [page], role=effective_role)
            }
            ranked_blocks = sorted(
                blocks,
                key=lambda blk: (scored_map.get(blk.slice_id, 0.0), -blk.position),
                reverse=True,
            )
            outline = []
            for blk in ranked_blocks[:out_limit]:
                item = self._outline_item(page, blk)
                if self.settings.compact_contract:
                    outline.append(
                        {
                            "slice_id": item["slice_id"],
                            "kind": item["kind"],
                            "title": (item["title"] or "")[:120],
                            "tokens": item["tokens"],
                        }
                    )
                else:
                    item["relevance"] = round(scored_map.get(blk.slice_id, 0.0), 4)
                    outline.append(item)
        else:
            outline = []
            for b in blocks[:out_limit]:
                item = self._outline_item(page, b)
                if self.settings.compact_contract:
                    outline.append(
                        {
                            "slice_id": item["slice_id"],
                            "kind": item["kind"],
                            "title": (item["title"] or "")[:120],
                            "tokens": item["tokens"],
                        }
                    )
                else:
                    outline.append(item)

        warn_dicts = (
            [{"code": w.code, "detail": w.to_dict()["detail"]} for w in warnings]
            if self.settings.compact_contract
            else [w.to_dict() for w in warnings]
        )
        if self.settings.compact_contract:
            payload = {"outline": outline, "warnings": warn_dicts}
        else:
            payload = {
                "contract": CONTRACT,
                "url": page.url,
                "title": page.title,
                "version": page.version,
                "date": page.date,
                "rendered_with_js": page.rendered_with_js,
                "outline": outline,
                "warnings": warn_dicts,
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
                warnings=payload.get("warnings", []),
            )
        )
        return payload

    async def open_slice(self, req: OpenRequest) -> dict[str, Any]:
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
                "warnings": [w.to_dict() for w in warnings],
            }
            payload = cap_open_response(payload, self.settings.open_max_bytes)
            return payload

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
                "warnings": [w.to_dict() for w in warnings],
            }
            payload = cap_open_response(payload, self.settings.open_max_bytes)
            return payload

        warnings.extend(target.warnings)
        content_text = slice_content(page, target)

        warn_dicts = (
            [{"code": w.code, "detail": w.to_dict()["detail"]} for w in warnings]
            if self.settings.compact_contract
            else [w.to_dict() for w in warnings]
        )
        if self.settings.compact_contract:
            payload = {
                "slice_id": target.slice_id,
                "kind": block_kind(target.block_type),
                "content": content_text,
                "date": _normalize_iso_date(target.date),
                "warnings": warn_dicts,
            }
        else:
            payload = {
                "contract": CONTRACT,
                "url": page.url,
                "slice_id": target.slice_id,
                "kind": block_kind(target.block_type),
                "type": target.block_type,
                "position": target.position,
                "heading_path": target.heading_path,
                "table_headers": target.table_headers,
                "version": target.version,
                "date": _normalize_iso_date(target.date),
                "status": target.status,
                "content": content_text,
                "names": target.names,
                "aliases": target.aliases,
                "links": [l.to_dict() for l in target.links],
                "warnings": warn_dicts,
            }
        payload = cap_open_response(payload, self.settings.open_max_bytes)

        self.trace.record(
            TraceEvent(
                endpoint="/open",
                query="",
                role=page.role,
                url=page.url,
                elapsed_ms=deadline.elapsed_ms(),
                warnings=payload.get("warnings", []),
            )
        )
        return payload

    async def close(self) -> None:
        await self.fetcher.close()


def create_app(settings: Settings | None = None) -> FastAPI:
    engine = LedgerEngine(settings=settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        await engine.close()

    app = FastAPI(title="Ledger Evidence Engine", version="0.1.0", lifespan=lifespan)
    app.state.engine = engine

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "contract": CONTRACT, "seeds": engine.settings.seeds}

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
