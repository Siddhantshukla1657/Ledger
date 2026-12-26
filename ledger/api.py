"""FastAPI adapter serving agent-search/1 endpoints (/find, /inspect, /open)."""

from __future__ import annotations

import asyncio
import heapq
import json
import os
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
from .models import PageRecord, WarningItem, _normalize_iso_date, block_kind
from .rank import compute_trust, rank_best_per_source, score_blocks
from .trace import TraceEvent, TraceLog
from .websearch import WebDiscoverer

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


class LedgerEngine:
    """Orchestrates discovery, fetching, extraction, safety, ranking, and freshness."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings.from_env()
        self.fetcher = Fetcher(self.settings)
        self.frontier = DiscoveryFrontier(self.settings, self.fetcher)
        self.web_discoverer = WebDiscoverer(self.fetcher)
        self.store = IndexStore()
        self.trace = TraceLog()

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
        max_pages_budget = 6 if used_web_search else self.settings.max_pages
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
                    heapq.heappush(heap, (link_priority(norm_s, norm_s, q_tokens), seq_i, norm_s, 0))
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
                    fetch_results = await asyncio.gather(
                        *(
                            self._fetch_and_index(cur_url, role, index_role, deadline, account=acct)
                            for cur_url, _ in to_fetch
                        ),
                        return_exceptions=False,
                    )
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

        fresh_warnings = analyze_freshness(all_blocks, today_override=self.settings.today_override)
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
        # If query is supplied, rank best-matching blocks first while preserving original position metadata
        if req.query and req.query.strip():
            scored_map = {
                blk.slice_id: sc for blk, _, sc in score_blocks(req.query, [page], role=page.role)
            }
            ranked_blocks = sorted(
                blocks,
                key=lambda blk: (scored_map.get(blk.slice_id, 0.0), -blk.position),
                reverse=True,
            )
            outline = []
            for blk in ranked_blocks[: self.settings.max_outline_items]:
                item = blk.to_outline_item()
                item["relevance"] = round(scored_map.get(blk.slice_id, 0.0), 4)
                outline.append(item)
        else:
            outline = [b.to_outline_item() for b in blocks[: self.settings.max_outline_items]]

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
        content_text = target.text
        # When opening a heading or short lead-in line (e.g., "Held:"), include its section body
        # so the caller receives the actual supporting claim/holding instead of a bare label.
        if target.block_type == "heading":
            base_depth = len(target.heading_path)
            parts = [target.text]
            total_len = len(target.text)
            target_idx = next((i for i, b in enumerate(page.blocks) if b.slice_id == target.slice_id), -1)
            if target_idx >= 0:
                for nxt in page.blocks[target_idx + 1 :]:
                    if nxt.block_type == "heading" and len(nxt.heading_path) <= base_depth:
                        break
                    if total_len + len(nxt.text) > 4000:
                        break
                    parts.append(nxt.text)
                    total_len += len(nxt.text) + 1
            if len(parts) > 1:
                content_text = "\n".join(parts)
        elif target.block_type == "paragraph" and target.text.rstrip().endswith(":") and len(target.text) < 120:
            target_idx = next((i for i, b in enumerate(page.blocks) if b.slice_id == target.slice_id), -1)
            if target_idx >= 0 and target_idx + 1 < len(page.blocks):
                nxt = page.blocks[target_idx + 1]
                if nxt.block_type in ("paragraph", "list_item", "table_row"):
                    content_text = f"{target.text}\n{nxt.text}"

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
