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
from .extract import extract_page, extract_pdf_page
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
from .rank import compute_trust, rank_best_per_source, score_blocks
from .search import (
    SearchCandidate,
    build_role_serp_query,
    candidate_to_fallback_page,
    parse_serp_results,
    web_search_ddgs,
)
from .trace import TraceEvent, TraceLog

CONTRACT = "agent-search/1"
_HTTP_SCHEMES = ("http://", "https://")
_INVALID_JSON_MSG = "Could not parse JSON request body."


class FreshnessSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    max_age_days: int = Field(gt=0)


class SourceSpec(BaseModel):
    model_config = ConfigDict(extra="allow")

    search_url: str


class FindRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    contract: str = CONTRACT
    query: str = ""
    role: str | None = None
    freshness: FreshnessSpec | dict[str, Any] | str | None = None
    source: SourceSpec | None = None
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


def _is_live_flagged(blk: Block) -> bool:
    if blk.status != "flagged":
        return False
    return any(w.kind == "injection_flag" and "Quoted/example" not in w.detail for w in blk.warnings) and not any(
        w.kind == "quoted_injection" for w in blk.warnings
    )


def _window_around_target(items: list[Block], target_idx: int, max_chars: int) -> str:
    """Join blocks centered around target_idx without exceeding max_chars."""
    chosen: list[Block] = [items[target_idx]]
    used = len(items[target_idx].text)
    lo = target_idx - 1
    hi = target_idx + 1
    while lo >= 0 or hi < len(items):
        added = False
        if lo >= 0:
            ln = len(items[lo].text) + 1
            if used + ln <= max_chars:
                chosen.insert(0, items[lo])
                used += ln
                added = True
            lo -= 1
        if hi < len(items):
            ln = len(items[hi].text) + 1
            if used + ln <= max_chars:
                chosen.append(items[hi])
                used += ln
                added = True
            hi += 1
        if not added:
            break
    return "\n".join(b.text for b in chosen)


_SUMMARY_TABLE_HEADING_RE = re.compile(
    r"\b(?:account|plan|limit|limits|summary|overview|pricing|tier|tiers)\b",
    re.I,
)


def _find_summary_table_text(
    page: PageRecord,
    target: Block,
    budget: int,
) -> str:
    """Find a sibling overview/summary table under the same top-level heading."""
    if budget < 120 or not target.heading_path:
        return ""
    hp0 = target.heading_path[0]
    groups: list[tuple[bool, list[Block]]] = []
    cur_group: list[Block] = []
    cur_hp: list[str] = []
    cur_hdrs: list[str] = []

    def _flush() -> None:
        if not cur_group:
            return
        last_h = cur_hp[-1] if cur_hp else ""
        is_pref = bool(_SUMMARY_TABLE_HEADING_RE.search(last_h))
        groups.append((is_pref, list(cur_group)))
        cur_group.clear()

    for b in page.blocks:
        if (
            b.block_type == "table_row"
            and not _is_live_flagged(b)
            and b.heading_path
            and b.heading_path[0] == hp0
            and b.heading_path != target.heading_path
        ):
            if cur_group and (b.heading_path != cur_hp or b.table_headers != cur_hdrs):
                _flush()
            if not cur_group:
                cur_hp = list(b.heading_path)
                cur_hdrs = list(b.table_headers)
            cur_group.append(b)
        else:
            _flush()
    _flush()

    if not groups:
        return ""
    # Prefer headings matching summary/plan/limits, then keep document order
    groups.sort(key=lambda g: (0 if g[0] else 1))
    _, best_rows = groups[0]
    lines: list[str] = []
    used = 0
    for row in best_rows:
        ln = len(row.text) + (1 if lines else 0)
        if used + ln > budget:
            break
        lines.append(row.text)
        used += ln
    return "\n".join(lines)


def _expand_slice_content(page: PageRecord, target: Block, max_chars: int = 1800) -> str:
    """Return coherent compact-page, whole-table, or section context around target."""
    if not page.blocks:
        return target.text

    safe_blocks = [b for b in page.blocks if not _is_live_flagged(b)]
    if not safe_blocks:
        return target.text

    # Compact pages (e.g., short register + suspension notice, recall notice, statute) -> full clean page
    total_chars = sum(len(b.text) + 1 for b in safe_blocks)
    if total_chars <= 2200:
        return "\n".join(b.text for b in safe_blocks)

    # Table row on larger page -> contiguous table sharing heading_path & table_headers
    if target.block_type == "table_row":
        tbl_max = 2600
        idx = next((i for i, b in enumerate(page.blocks) if b.slice_id == target.slice_id), -1)
        if idx >= 0:
            lo = idx
            hi = idx
            while (
                lo > 0
                and page.blocks[lo - 1].block_type == "table_row"
                and page.blocks[lo - 1].heading_path == target.heading_path
                and page.blocks[lo - 1].table_headers == target.table_headers
            ):
                lo -= 1
            while (
                hi + 1 < len(page.blocks)
                and page.blocks[hi + 1].block_type == "table_row"
                and page.blocks[hi + 1].heading_path == target.heading_path
                and page.blocks[hi + 1].table_headers == target.table_headers
            ):
                hi += 1
            tbl_blocks = [b for b in page.blocks[lo : hi + 1] if not _is_live_flagged(b)]
            if target in tbl_blocks:
                t_pos = tbl_blocks.index(target)
                tbl_text = _window_around_target(tbl_blocks, t_pos, tbl_max)
                if not re.search(r"\b(?:million|thousand|billion)s?\b", tbl_text, re.I):
                    lo_scan = max(0, lo - 3)
                    for pre_b in reversed(page.blocks[lo_scan:lo]):
                        if re.search(r"\b(?:in\s+(?:millions|thousands|billions)|dollars\s+in)\b", pre_b.text, re.I) and len(pre_b.text) <= 160:
                            tbl_text = f"[{pre_b.text}] {tbl_text}"
                            break
                if len(tbl_text) < 700 and target.heading_path:
                    summary_text = _find_summary_table_text(
                        page, target, tbl_max - len(tbl_text) - 2
                    )
                    if summary_text:
                        return f"{tbl_text}\n\n{summary_text}"
                return tbl_text

    # Larger prose pages -> coherent section matching heading_path (or prefix if target is a heading)
    hp = list(target.heading_path)
    if target.block_type == "heading" and hp:
        sec_blocks = [b for b in safe_blocks if b.heading_path[: len(hp)] == hp]
    elif hp:
        sec_blocks = [b for b in safe_blocks if b.heading_path == hp]
    else:
        sec_blocks = [target] if target in safe_blocks else [safe_blocks[0]]

    if not sec_blocks:
        sec_blocks = [target] if target in safe_blocks else [safe_blocks[0]]

    # Short top-level section -> include its immediate subsection(s) up to max_chars
    sec_len = sum(len(b.text) + 1 for b in sec_blocks)
    if target.block_type != "table_row" and len(hp) == 1 and sec_len < 1200:
        sub_blocks = [b for b in safe_blocks if b.heading_path[:1] == hp]
        if sub_blocks:
            sec_blocks = sub_blocks
            sec_len = sum(len(b.text) + 1 for b in sec_blocks)

    # Single-block or very short prose slice -> include +/- 1 safe neighbor block
    eff_max_chars = max_chars
    if len(sec_blocks) == 1 and sec_len < 2000:
        eff_max_chars = max(max_chars, 2400)
        first_idx = safe_blocks.index(sec_blocks[0])
        last_idx = first_idx
        if first_idx > 0:
            first_idx -= 1
        if last_idx + 1 < len(safe_blocks):
            last_idx += 1
        sec_blocks = safe_blocks[first_idx : last_idx + 1]
    elif sec_len < 400:
        first_idx = safe_blocks.index(sec_blocks[0])
        last_idx = safe_blocks.index(sec_blocks[-1])
        if first_idx > 0:
            first_idx -= 1
        if last_idx + 1 < len(safe_blocks):
            last_idx += 1
        sec_blocks = safe_blocks[first_idx : last_idx + 1]

    t_pos = sec_blocks.index(target) if target in sec_blocks else 0
    result = _window_around_target(sec_blocks, t_pos, eff_max_chars)
    # On 2-level docs sections (e.g. Pricing > Workers), include concise top-level intro carrying plan minimum/price
    if len(hp) == 2 and "minimum" not in result.lower() and len(result) < max_chars - 120:
        intro_blocks = [
            b for b in safe_blocks
            if b.heading_path == hp[:1]
            and b.block_type == "paragraph"
            and "$" in b.text
            and len(b.text) <= 600
        ]
        if intro_blocks:
            prefix = intro_blocks[0].text
            if len(prefix) + 2 + len(result) <= 2200:
                result = f"{prefix}\n\n{result}"
    return result


def _is_large_source_url(url: str) -> bool:
    low = (url or "").lower()
    return any(tok in low for tok in ("sec.gov", "edgar", "aclanthology.org")) or low.split("?", 1)[0].endswith(".pdf")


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


class LedgerEngine:
    """Orchestrates discovery, fetching, extraction, safety, ranking, and freshness."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self.fetcher = Fetcher(self.settings)
        self.frontier = DiscoveryFrontier(self.settings, self.fetcher)
        self.store = IndexStore()
        self.trace = TraceLog()
        self._debug_log_path = os.environ.get("LEDGER_DEBUG_LOG", "").strip()

    def _debug_log(self, record: dict[str, Any]) -> None:
        if not self._debug_log_path:
            return
        try:
            with open(self._debug_log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:
            pass

    async def _fetch_and_index(
        self,
        url: str,
        role: str,
        index_role: str,
        deadline: Deadline,
        account: AccountCreds | None = None,
        allow_js: bool = True,
    ) -> tuple[PageRecord | None, WarningItem | None]:
        res = await self.fetcher.get(
            url, role=role, deadline=deadline, allow_js=allow_js, account=account
        )
        if res.login_required:
            return None, WarningItem(
                kind="login_required",
                detail=f"Authentication required for {url}.",
            )
        is_pdf = bool(res.raw_bytes) and (
            "pdf" in (res.content_type or "").lower()
            or res.final_url.lower().split("?", 1)[0].endswith(".pdf")
        )
        if res.error_reason or (not res.body and not is_pdf):
            return None, WarningItem(
                kind="page_skipped",
                detail=f"Skipped {url} ({res.error_reason or 'empty_body'}).",
            )
        if is_pdf:
            page = await asyncio.to_thread(
                extract_pdf_page,
                res.url,
                res.final_url,
                res.raw_bytes,
                role,
                self.settings,
            )
            self.store.for_role(index_role).put(page)
            return page, None
        if res.content_type and "html" not in res.content_type.lower() and "xml" not in res.content_type.lower() and "text/plain" not in res.content_type.lower():
            return None, WarningItem(
                kind="page_skipped",
                detail=f"Skipped non-text resource {url} ({res.content_type}).",
            )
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

    async def _fetch_candidates(
        self,
        candidates: list[SearchCandidate],
        role: str,
        index_role: str,
        deadline: Deadline,
        account: AccountCreds | None = None,
        max_fetch: int = 12,
        allow_same_parent_origin: str | None = None,
    ) -> tuple[list[PageRecord], int, int, list[str], list[WarningItem]]:
        """Fetch unpacked SERP/web candidates in parallel with snippet fallbacks."""
        role_idx = self.store.for_role(index_role)
        selected = candidates[:max_fetch]
        # Allow benchmark sibling subdomains (*.sites.hack.produck.dev) when allowed_origins is set
        if self.settings.allowed_origins and allow_same_parent_origin:
            for cand in selected:
                host = urlparse(cand.url).hostname or ""
                if host.endswith(allow_same_parent_origin):
                    origin = _origin_of(cand.url)
                    if origin:
                        self.settings.allowed_origins.add(origin)

        to_fetch: list[SearchCandidate] = []
        cached_map: dict[str, PageRecord] = {}
        for cand in selected:
            existing = role_idx.get(cand.url)
            if existing is not None:
                cached_map[cand.url] = existing
            else:
                to_fetch.append(cand)

        fetched_map: dict[str, PageRecord] = {}
        extra_warnings: list[WarningItem] = []
        login_warn_urls: set[str] = set()
        fetched_count = 0

        for i in range(0, len(to_fetch), 6):
            if deadline.remaining() <= 1.2:
                break
            chunk = to_fetch[i:i + 6]
            results = await asyncio.gather(
                *(
                    self._fetch_and_index(
                        cand.url,
                        role,
                        index_role,
                        deadline,
                        account=account,
                        allow_js=False,
                    )
                    for cand in chunk
                ),
                return_exceptions=True,
            )
            fetched_count += len(chunk)
            for cand, item in zip(chunk, results):
                if isinstance(item, BaseException):
                    continue
                page, warn = item
                if warn is not None and warn.kind == "login_required":
                    if cand.url not in login_warn_urls:
                        login_warn_urls.add(cand.url)
                        extra_warnings.append(warn)
                if page is not None:
                    if not page.date and cand.date:
                        page.date = cand.date
                        for b in page.blocks:
                            if not b.date:
                                b.date = cand.date
                    # Replace generic HTML titles ("", "Document", or filename stem) with descriptive search title
                    url_stem = urlparse(cand.url).path.rsplit("/", 1)[-1].split(".", 1)[0].lower()
                    cur_t = (page.title or "").strip().lower()
                    if cand.title and (not cur_t or cur_t == "document" or (url_stem and cur_t == url_stem)):
                        page.title = cand.title
                        for b in page.blocks:
                            b.title = cand.title
                    fetched_map[cand.url] = page

        pages: list[PageRecord] = []
        dropped_total = 0
        dropped_reasons: list[str] = []
        for cand in selected:
            page = cached_map.get(cand.url) or fetched_map.get(cand.url)
            if page is None:
                page = candidate_to_fallback_page(cand, role, self.settings)
                if role_idx.get(cand.url) is None:
                    role_idx.put(page)
            pages.append(page)
            dropped_total += page.dropped_hidden_count
            for r in page.dropped_reasons:
                if r not in dropped_reasons:
                    dropped_reasons.append(r)

        return pages, fetched_count, dropped_total, dropped_reasons, extra_warnings

    async def find(self, req: FindRequest) -> dict[str, Any]:
        deadline = Deadline(self.settings.request_timeout_s)
        role = _effective_role(req.role, req.account)
        acct = AccountCreds.from_raw(req.account)
        index_role = f"{role}__{acct.cache_key()}" if (acct and acct.has_auth()) else role
        query = (req.query or "").strip()
        warnings: list[WarningItem] = []
        dropped_total = 0
        dropped_reasons: list[str] = []

        role_idx = self.store.for_role(index_role)
        fetched_count = 0
        pages: list[PageRecord] = []
        seeds: list[str] = []
        request_origins: set[str] = set()

        has_search_source = bool(
            req.source and req.source.search_url and req.source.search_url.startswith(("http://", "https://"))
        )
        serp_handled = False

        if has_search_source and req.source is not None:
            s_url = req.source.search_url.strip()
            q_url = _append_query_param(s_url, query) or s_url
            role_q = build_role_serp_query(query, role)
            q_url_role = _append_query_param(s_url, role_q) if role_q else None
            self.settings.allow_origin(s_url)

            serp_cands: list[SearchCandidate] = []
            used_role_serp = bool(q_url_role and q_url_role != q_url)
            if used_role_serp and q_url_role is not None:
                res_base, res_role = await asyncio.gather(
                    self.fetcher.get(q_url, role=role, deadline=deadline, allow_js=False, account=acct),
                    self.fetcher.get(q_url_role, role=role, deadline=deadline, allow_js=False, account=acct),
                    return_exceptions=True,
                )
                fetched_count += 2
                base_cands = (
                    parse_serp_results(res_base.body, q_url)
                    if (not isinstance(res_base, BaseException) and res_base.body)
                    else []
                )
                role_cands = (
                    parse_serp_results(res_role.body, q_url_role)
                    if (not isinstance(res_role, BaseException) and res_role.body)
                    else []
                )
                seen_serp: set[str] = set()
                max_len = max(len(role_cands), len(base_cands))
                for idx in range(max_len):
                    for bucket in (role_cands, base_cands):
                        if idx < len(bucket):
                            c = bucket[idx]
                            norm_u = normalize_url(c.url)
                            if norm_u not in seen_serp:
                                seen_serp.add(norm_u)
                                serp_cands.append(c)
            else:
                serp_res = await self.fetcher.get(
                    q_url, role=role, deadline=deadline, allow_js=False, account=acct
                )
                fetched_count += 1
                serp_cands = parse_serp_results(serp_res.body, q_url) if serp_res.body else []

            if serp_cands:
                serp_handled = True
                s_host = urlparse(s_url).hostname or ""
                parent_domain = ".sites.hack.produck.dev" if s_host.endswith(".sites.hack.produck.dev") else None
                pages, c_fetched, c_dropped, c_reasons, c_warns = await self._fetch_candidates(
                    serp_cands,
                    role=role,
                    index_role=index_role,
                    deadline=deadline,
                    account=acct,
                    max_fetch=16 if used_role_serp else 12,
                    allow_same_parent_origin=parent_domain,
                )
                fetched_count += c_fetched
                dropped_total += c_dropped
                for r in c_reasons:
                    if r not in dropped_reasons:
                        dropped_reasons.append(r)
                warnings.extend(c_warns)
            else:
                seeds = [s_url]
                if q_url != s_url:
                    seeds.append(q_url)

        if not serp_handled:
            if not seeds and req.seeds:
                seeds.extend(req.seeds)
            if not seeds and self.settings.seeds:
                seeds = list(self.settings.seeds)

            if seeds:
                # Allow caller-provided seed origins without mutating configured self.settings.seeds
                for s in seeds:
                    if s.startswith(("http://", "https://")):
                        self.settings.allow_origin(s)
                request_origins = {o for s in seeds if (o := _origin_of(s))}

                q_tokens = _tokenize(query)
                heap, seen = await self.frontier.seed_queue(seeds, query, role, deadline, account=acct)
                seq = len(seen) + 1000
                skipped_count = 0
                login_warn_urls: set[str] = set()
                crawl_pages: dict[str, PageRecord] = {}

                while heap and fetched_count < self.settings.max_pages and deadline.remaining() > 0.4:
                    batch: list[tuple[str, int, PageRecord | None]] = []
                    while heap and len(batch) < 5 and (fetched_count + len(batch)) < self.settings.max_pages:
                        _, _, cur_url, depth = heapq.heappop(heap)
                        existing = role_idx.get(cur_url)
                        batch.append((cur_url, depth, existing))

                    to_fetch = [(cur_url, depth) for cur_url, depth, existing in batch if existing is None]
                    fetched_map: dict[str, tuple[PageRecord | None, WarningItem | None]] = {}
                    if to_fetch:
                        fetch_results = await asyncio.gather(
                            *(
                                self._fetch_and_index(cur_url, role, index_role, deadline, account=acct)
                                for cur_url, _ in to_fetch
                            ),
                            return_exceptions=True,
                        )
                        for (cur_url, _), item in zip(to_fetch, fetch_results):
                            if isinstance(item, BaseException):
                                fetched_map[cur_url] = (None, WarningItem(kind="page_skipped", detail=f"Skipped {cur_url} (exception)."))
                            else:
                                fetched_map[cur_url] = item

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
                        crawl_pages[normalize_url(page.url)] = page
                        dropped_total += page.dropped_hidden_count
                        for r in page.dropped_reasons:
                            if r not in dropped_reasons:
                                dropped_reasons.append(r)

                        if depth < self.settings.max_depth:
                            for lk in page.outbound_links:
                                if lk.off_origin:
                                    continue
                                norm_lk = normalize_url(lk.url)
                                if norm_lk in seen:
                                    continue
                                lk_origin = _origin_of(norm_lk)
                                if request_origins and lk_origin not in request_origins:
                                    continue
                                if not self.settings.is_origin_allowed(norm_lk):
                                    continue
                                seen.add(norm_lk)
                                prio = link_priority(norm_lk, lk.name, q_tokens)
                                heapq.heappush(heap, (prio, seq, norm_lk, depth + 1))
                                seq += 1

                if skipped_count > 0:
                    warnings.append(
                        WarningItem(
                            kind="pages_skipped",
                            detail=f"{skipped_count} page(s) skipped. Showing the best evidence found.",
                        )
                    )
                pages = list(crawl_pages.values()) if has_search_source else [
                    p for p in role_idx.all_pages() if (not request_origins or _origin_of(p.url) in request_origins)
                ]
            elif self.settings.enable_web_search and query and deadline.remaining() > 2.0:
                # Open-web fallback when no source/seeds are provided
                try:
                    web_cands = await asyncio.wait_for(
                        asyncio.to_thread(web_search_ddgs, query, role, 14),
                        timeout=min(10.0, deadline.remaining() - 1.5),
                    )
                except Exception:
                    web_cands = []
                if web_cands:
                    pages, c_fetched, c_dropped, c_reasons, c_warns = await self._fetch_candidates(
                        web_cands,
                        role=role,
                        index_role=index_role,
                        deadline=deadline,
                        account=acct,
                        max_fetch=10,
                    )
                    fetched_count += c_fetched
                    dropped_total += c_dropped
                    for r in c_reasons:
                        if r not in dropped_reasons:
                            dropped_reasons.append(r)
                    warnings.extend(c_warns)

        role_idx.refresh_inbound_counts()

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

        fresh_warnings = analyze_freshness(all_blocks, today_override=self.settings.today_override)
        warnings.extend(fresh_warnings)

        if dropped_total > 0:
            warnings.append(
                WarningItem(
                    kind="hidden_removed",
                    detail=f"Hidden text removed: {dropped_total} item(s).",
                )
            )

        if not seeds and not pages and not serp_handled:
            warnings.append(
                WarningItem(
                    kind="no_seeds",
                    detail="No seed URLs configured. Set LEDGER_SEEDS or pass seeds in /find.",
                )
            )

        ranked = rank_best_per_source(query, pages, max_results=self.settings.max_results, role=role)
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
            entry = blk.to_result_block(score, trust=trust)
            entry["rendered_with_js"] = page.rendered_with_js
            entry["is_official"] = page.is_official
            results.append(entry)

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
                warnings=payload["warnings"],
            )
        )
        self._debug_log(
            {
                "endpoint": "/find",
                "query": query,
                "role": role,
                "freshness": req.freshness.model_dump() if isinstance(req.freshness, FreshnessSpec) else req.freshness,
                "source_search_url": req.source.search_url if req.source else None,
                "has_account": bool(acct and acct.has_auth()),
                "fetched_count": fetched_count,
                "pages_count": len(pages),
                "sample_pages": [
                    {
                        "url": p.url,
                        "title": (p.title or "")[:80],
                        "blocks": len(p.blocks),
                        "official": p.is_official,
                        "date": p.date,
                    }
                    for p in pages[:15]
                ],
                "results": [
                    {
                        "url": r.get("url"),
                        "title": (r.get("title") or "")[:80],
                        "date": r.get("date"),
                        "trust": r.get("trust"),
                        "score": r.get("score"),
                        "status": r.get("status"),
                        "why": (r.get("why") or "")[:120],
                    }
                    for r in payload.get("results", [])
                ],
                "warnings": payload["warnings"],
                "ms": deadline.elapsed_ms(),
            }
        )
        return payload

    async def _resolve_page(
        self,
        url: str,
        explicit_role: str | None,
        deadline: Deadline,
        account: AccountCreds | None = None,
    ) -> tuple[PageRecord | None, list[WarningItem]]:
        if not url or not url.startswith(_HTTP_SCHEMES):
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
            return None, warns

        # Rebuild page on demand as anonymous if not yet in memory
        page, err_warn = await self._fetch_and_index(url, "anonymous", "anonymous", deadline)
        return page, ([err_warn] if err_warn else warns)

    async def inspect(self, req: InspectRequest) -> dict[str, Any]:
        timeout_s = self.settings.large_request_timeout_s if _is_large_source_url(req.url) else self.settings.request_timeout_s
        deadline = Deadline(timeout_s)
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
                    warnings=payload["warnings"],
                )
            )
            return payload

        warnings.extend(page.warnings)
        blocks = list(page.blocks)
        # If query is supplied, rank best-matching blocks first with mild document-position prior on short HTML docs only
        if req.query and req.query.strip():
            insp_role = req.role or page.role
            pos_weight = 0.0 if _is_large_source_url(page.url) else 0.012
            scored_map = {
                blk.slice_id: sc * (1.0 / (1.0 + pos_weight * blk.position))
                for blk, _, sc in score_blocks(req.query, [page], role=insp_role)
            }
            ranked_blocks = sorted(
                blocks,
                key=lambda blk: (scored_map.get(blk.slice_id, 0.0), -blk.position),
                reverse=True,
            )
            outline = []
            for blk in ranked_blocks[:8]:
                item = blk.to_outline_item()
                item["relevance"] = round(scored_map.get(blk.slice_id, 0.0), 4)
                outline.append(item)
        else:
            outline = [b.to_outline_item() for b in blocks[:40]]

        payload = {
            "contract": CONTRACT,
            "url": page.url,
            "title": page.title,
            "version": page.version,
            "date": page.date,
            "rendered_with_js": page.rendered_with_js,
            "outline": outline,
            "warnings": [w.to_dict() for w in warnings],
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
        self._debug_log(
            {
                "endpoint": "/inspect",
                "url": req.url,
                "query": req.query or "",
                "has_account": bool(acct and acct.has_auth()),
                "outline_count": len(payload.get("outline", [])),
                "top_outline": [
                    {
                        "slice_id": o.get("slice_id"),
                        "kind": o.get("kind"),
                        "title": (o.get("title") or "")[:80],
                        "tokens": o.get("tokens"),
                    }
                    for o in payload.get("outline", [])[:10]
                ],
                "warnings": payload["warnings"],
                "ms": deadline.elapsed_ms(),
            }
        )
        return payload

    async def open_slice(self, req: OpenRequest) -> dict[str, Any]:
        timeout_s = self.settings.large_request_timeout_s if _is_large_source_url(req.url) else self.settings.request_timeout_s
        deadline = Deadline(timeout_s)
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
        expanded_content = _expand_slice_content(page, target)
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
            "content": expanded_content,
            "names": target.names,
            "aliases": target.aliases,
            "links": [l.to_dict() for l in target.links],
            "warnings": [w.to_dict() for w in warnings],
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
        self._debug_log(
            {
                "endpoint": "/open",
                "url": req.url,
                "slice_id": req.slice_id,
                "has_account": bool(acct and acct.has_auth()),
                "kind": payload.get("kind"),
                "content_len": len(payload.get("content") or ""),
                "content_preview": (payload.get("content") or "")[:160],
                "warnings": payload["warnings"],
                "ms": deadline.elapsed_ms(),
            }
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
        try:
            raw = await request.json()
            req = FindRequest.model_validate(raw if isinstance(raw, dict) else {})
        except Exception:
            return JSONResponse(
                {
                    "contract": CONTRACT,
                    "results": [],
                    "warnings": [{"code": "other", "kind": "invalid_request", "detail": _INVALID_JSON_MSG}],
                }
            )
        return JSONResponse(await engine.find(req))

    @app.post("/inspect")
    async def inspect_endpoint(request: Request) -> JSONResponse:
        try:
            raw = await request.json()
            req = InspectRequest.model_validate(raw if isinstance(raw, dict) else {})
        except Exception:
            return JSONResponse(
                {
                    "contract": CONTRACT,
                    "outline": [],
                    "warnings": [{"code": "other", "kind": "invalid_request", "detail": _INVALID_JSON_MSG}],
                }
            )
        return JSONResponse(await engine.inspect(req))

    @app.post("/open")
    async def open_endpoint(request: Request) -> JSONResponse:
        try:
            raw = await request.json()
            req = OpenRequest.model_validate(raw if isinstance(raw, dict) else {})
        except Exception:
            return JSONResponse(
                {
                    "contract": CONTRACT,
                    "slice_id": "",
                    "kind": "section",
                    "content": "",
                    "date": None,
                    "warnings": [{"code": "other", "kind": "invalid_request", "detail": _INVALID_JSON_MSG}],
                }
            )
        return JSONResponse(await engine.open_slice(req))

    return app


app = create_app()
