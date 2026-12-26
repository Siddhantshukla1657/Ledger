"""FastAPI adapter serving agent-search/1 endpoints (/find, /inspect, /open)."""

from __future__ import annotations

import asyncio
import heapq
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .config import Settings, _origin_of
from .discover import DiscoveryFrontier, link_priority, normalize_url, _tokenize
from .extract import extract_page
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

CONTRACT = "agent-search/1"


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
        if res.error_reason or not res.body:
            return None, WarningItem(
                kind="page_skipped",
                detail=f"Skipped {url} ({res.error_reason or 'empty_body'}).",
            )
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
        if req.source and req.source.search_url and req.source.search_url.startswith(("http://", "https://")):
            s_url = req.source.search_url.strip()
            seeds.append(s_url)
            q_url = _append_query_param(s_url, query)
            if q_url:
                seeds.append(q_url)
        if req.seeds:
            seeds.extend(req.seeds)
        if not seeds:
            seeds = list(self.settings.seeds)

        # Allow caller-provided seeds explicitly when present
        for s in seeds:
            if s.startswith(("http://", "https://")):
                self.settings.allow_seed(s)

        request_origins = {o for s in seeds if (o := _origin_of(s))}
        role_idx = self.store.for_role(index_role)

        if seeds:
            q_tokens = _tokenize(query)
            heap, seen = await self.frontier.seed_queue(seeds, query, role, deadline, account=acct)
            fetched_count = 0
            seq = len(seen) + 1000
            skipped_count = 0
            login_warn_urls: set[str] = set()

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

        role_idx.refresh_inbound_counts()
        pages = role_idx.all_pages()
        if request_origins:
            pages = [p for p in pages if _origin_of(p.url) in request_origins]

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
            "content": target.text,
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
        try:
            raw = await request.json()
            req = FindRequest.model_validate(raw if isinstance(raw, dict) else {})
        except Exception:
            return JSONResponse(
                {
                    "contract": CONTRACT,
                    "results": [],
                    "warnings": [{"code": "other", "kind": "invalid_request", "detail": "Could not parse JSON request body."}],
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
                    "warnings": [{"code": "other", "kind": "invalid_request", "detail": "Could not parse JSON request body."}],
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
                    "warnings": [{"code": "other", "kind": "invalid_request", "detail": "Could not parse JSON request body."}],
                }
            )
        return JSONResponse(await engine.open_slice(req))

    return app


app = create_app()
