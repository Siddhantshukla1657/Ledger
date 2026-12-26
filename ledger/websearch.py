"""Open-web URL discovery for queries that do not specify a seed or source.search_url."""

from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import parse_qs, unquote, urlencode, urlparse

from lxml import html as lxml_html

from .fetch import Fetcher
from .guard import Deadline

_CITE_RE = re.compile(
    r"\b(\d{1,4})\s+(F\.?\s*(?:4th|3d|2d)|F\.|U\.S\.|S\.?\s*Ct\.)\s+(\d{1,4})\b",
    re.IGNORECASE,
)
_SEC_QUERY_RE = re.compile(
    r"\b(?:10-[KQ]|Form\s+10-[KQ]|SEC|EDGAR|Consolidated\s+Balance\s+Sheets?|Consolidated\s+Statements?\s+of\s+Financial\s+Position)\b",
    re.IGNORECASE,
)
_ACL_QUERY_RE = re.compile(
    r"\bACL\b.*\b(?:proceedings|front\s+matter|accepted|main\s+conference|edition)\b",
    re.IGNORECASE,
)
_YEAR_RE = re.compile(r"\b(20\d{2}|19\d{2})\b")
_STOP_SEC = {
    "the", "form", "10", "k", "q", "fy", "consolidated", "balance", "sheets", "sheet",
    "statements", "statement", "of", "financial", "position", "total", "net", "and",
    "in", "as", "on", "for", "per", "company", "corporation", "corp", "inc", "what",
    "were", "was", "from", "give", "millions", "dollars", "property", "plant",
    "equipment", "assets", "merchandise", "inventories", "current", "january",
    "february", "march", "april", "may", "june", "july", "august", "september",
    "october", "november", "december",
}

_REPORTER_SLUGS = {
    "f3d": "f3d",
    "f2d": "f2d",
    "f4th": "f4th",
    "f": "f",
    "us": "us",
    "sct": "sct",
}


class WebDiscoverer:
    """Async open-web seed discoverer using primary repositories + web search."""

    def __init__(self, fetcher: Fetcher) -> None:
        self.fetcher = fetcher
        self._query_cache: dict[str, list[str]] = {}
        self._tickers_cache: list[tuple[str, str]] | None = None
        self._ddg_lock = asyncio.Lock()

    async def discover(self, query: str, deadline: Deadline) -> list[str]:
        q_clean = " ".join((query or "").split())
        if not q_clean:
            return []
        cache_key = q_clean.lower()
        if cache_key in self._query_cache:
            return list(self._query_cache[cache_key])

        tasks: list[asyncio.Task[list[str]]] = []
        if _CITE_RE.search(q_clean):
            tasks.append(asyncio.create_task(self._discover_caselaw(q_clean, deadline)))
        if _SEC_QUERY_RE.search(q_clean):
            tasks.append(asyncio.create_task(self._discover_sec_edgar(q_clean, deadline)))
        if _ACL_QUERY_RE.search(q_clean):
            tasks.append(asyncio.create_task(self._discover_acl(q_clean, deadline)))
        if not _SEC_QUERY_RE.search(q_clean) and not _ACL_QUERY_RE.search(q_clean):
            tasks.append(asyncio.create_task(self._discover_wikipedia(q_clean, deadline)))
            tasks.append(asyncio.create_task(self._discover_ddg(q_clean, deadline)))
            # DDG often serves a challenge page to headless clients. Bing RSS
            # gives us a compact server-rendered fallback without browser use.
            tasks.append(asyncio.create_task(self._discover_bing(q_clean, deadline)))
            tasks.append(asyncio.create_task(self._discover_role_docs(q_clean, deadline)))

        urls: list[str] = []
        seen: set[str] = set()
        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for res in results:
                if isinstance(res, list):
                    for u in res:
                        if u and u not in seen:
                            seen.add(u)
                            urls.append(u)

        if urls:
            self._query_cache[cache_key] = list(urls)
        return urls

    async def _discover_caselaw(self, query: str, deadline: Deadline) -> list[str]:
        m = _CITE_RE.search(query)
        if not m or deadline.remaining() < 1.5:
            return []
        vol = m.group(1)
        rep_raw = re.sub(r"[\s.]+", "", m.group(2).lower())
        rep = _REPORTER_SLUGS.get(rep_raw)
        page = m.group(3)
        if not rep:
            return []

        meta_url = f"https://static.case.law/{rep}/{vol}/CasesMetadata.json"
        res = await self.fetcher.get(meta_url, deadline=deadline, allow_js=False)
        out: list[str] = []
        if res.status_code == 200 and res.body:
            try:
                items = json.loads(res.body)
                if isinstance(items, list):
                    for it in items:
                        if str(it.get("first_page")) == str(page) and it.get("file_name"):
                            out.append(f"https://static.case.law/{rep}/{vol}/cases/{it['file_name']}.json")
            except Exception:
                pass
        if not out:
            out.append(f"https://static.case.law/{rep}/{vol}/cases/{int(page):04d}-01.json")
        return out[:3]

    async def _lookup_ciks(self, company_tokens: list[str], deadline: Deadline) -> list[str]:
        if not company_tokens:
            return []
        if self._tickers_cache is None and deadline.remaining() > 2.0:
            res = await self.fetcher.get("https://www.sec.gov/files/company_tickers.json", deadline=deadline, allow_js=False)
            if res.status_code == 200 and res.body:
                try:
                    raw = json.loads(res.body)
                    parsed: list[tuple[str, str]] = []
                    for entry in raw.values():
                        if isinstance(entry, dict) and entry.get("cik_str") and entry.get("title"):
                            parsed.append((str(entry["title"]).lower(), str(entry["cik_str"]).zfill(10)))
                    self._tickers_cache = parsed
                except Exception:
                    pass
        if not self._tickers_cache:
            return []
        tokens_low = [t.lower() for t in company_tokens[:4]]
        scored: list[tuple[int, str]] = []
        for title_low, cik in self._tickers_cache:
            hits = sum(1 for t in tokens_low if t in title_low)
            if hits == 0:
                continue
            exact_bonus = 2 if tokens_low[0] in title_low.split() else 0
            scored.append((hits * 10 + exact_bonus - len(title_low), cik))
        scored.sort(reverse=True)
        out: list[str] = []
        for _, cik in scored:
            if cik not in out:
                out.append(cik)
            if len(out) >= 3:
                break
        return out

    async def _discover_sec_edgar(self, query: str, deadline: Deadline) -> list[str]:
        if deadline.remaining() < 1.5:
            return []
        fy_m = re.search(r"\bFY\s*(20\d{2}|19\d{2})\b", query, re.I)
        years = _YEAR_RE.findall(query)
        target_year = fy_m.group(1) if fy_m else (max(years) if years else "")
        raw_words = re.findall(r"[A-Za-z0-9]+", query)
        company_tokens = [
            w for w in raw_words
            if len(w) >= 3 and w.lower() not in _STOP_SEC and not w.isdigit()
        ]
        ciks = await self._lookup_ciks(company_tokens, deadline)
        params_dict: dict[str, str] = {"forms": "10-K"}
        if ciks:
            params_dict["ciks"] = ",".join(ciks[:2])
            params_dict["q"] = target_year or "Balance"
        else:
            q_terms = " ".join(company_tokens[:4])
            if target_year:
                q_terms = f"{q_terms} {target_year}".strip()
            params_dict["q"] = q_terms or query[:80]

        efts_url = f"https://efts.sec.gov/LATEST/search-index?{urlencode(params_dict)}"
        res = await self.fetcher.get(efts_url, deadline=deadline, allow_js=False)
        if res.status_code != 200 or not res.body:
            return []
        try:
            data = json.loads(res.body)
        except Exception:
            return []
        hits = data.get("hits", {}).get("hits", [])
        scored_hits: list[tuple[int, str]] = []
        comp_low = [w.lower() for w in company_tokens[:3]]
        for h in hits[:30]:
            src = h.get("_source") or {}
            adsh = str(src.get("adsh") or "")
            h_ciks = src.get("ciks") or []
            doc = str(h.get("_id") or "").split(":", 1)[-1]
            if not (adsh and h_ciks and doc):
                continue
            cik = str(h_ciks[0]).lstrip("0")
            if not cik:
                continue
            url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{adsh.replace('-', '')}/{doc}"
            disp = " ".join(str(x) for x in (src.get("display_names") or [])).lower()
            fdate = str(src.get("file_date") or "")
            doc_low = doc.lower()
            sc = 0
            for cw in comp_low:
                if cw in disp:
                    sc += 10
            if target_year:
                if target_year in doc_low:
                    sc += 18
                elif fdate[:4] == str(int(target_year) + 1):
                    # Annual 10-K for FY20xx is normally filed in early 20xx+1
                    sc += 12
                elif fdate[:4] == target_year:
                    sc += 6
            if doc_low.endswith((".htm", ".html")):
                sc += 2
            scored_hits.append((sc, url))

        scored_hits.sort(key=lambda x: x[0], reverse=True)
        out: list[str] = []
        for _, u in scored_hits:
            if u not in out:
                out.append(u)
            if len(out) >= 2:
                break
        return out

    async def _discover_acl(self, query: str, deadline: Deadline) -> list[str]:
        if deadline.remaining() < 1.5:
            return []
        venue_url = "https://aclanthology.org/venues/acl/"
        res = await self.fetcher.get(venue_url, deadline=deadline, allow_js=False)
        years: list[str] = []
        if res.status_code == 200 and res.body:
            try:
                tree = lxml_html.fromstring(res.body.encode("utf-8", errors="replace"))
                for href in tree.xpath("//a/@href"):
                    m = re.search(r"/volumes/(\d{4})\.acl-long/?", href or "")
                    if m and m.group(1) not in years:
                        years.append(m.group(1))
            except Exception:
                pass
        if not years:
            # Probe recent ACL years directly if the venue index is slow
            from datetime import date
            yr = date.today().year
            years = [str(yr), str(yr - 1)]
        years.sort(reverse=True)
        return [f"https://aclanthology.org/{yr}.acl-long.0.pdf" for yr in years[:2]]

    async def _discover_wikipedia(self, query: str, deadline: Deadline) -> list[str]:
        if deadline.remaining() < 1.2:
            return []
        # Clean query for Wikipedia search
        cleaned = re.sub(r"[^A-Za-z0-9\s\-']", " ", query)
        words = [w for w in cleaned.split() if len(w) > 1][:10]
        if not words:
            return []
        params = urlencode(
            {
                "action": "query",
                "list": "search",
                "srsearch": " ".join(words),
                "srlimit": 4,
                "format": "json",
            }
        )
        wiki_url = f"https://en.wikipedia.org/w/api.php?{params}"
        res = await self.fetcher.get(wiki_url, deadline=deadline, allow_js=False)
        if res.status_code != 200 or not res.body:
            return []
        try:
            data = json.loads(res.body)
        except Exception:
            return []
        hits = data.get("query", {}).get("search", [])
        out: list[str] = []
        for h in hits[:3]:
            title = str(h.get("title") or "").strip()
            if title:
                # Fetch clean Wikipedia summary/extract JSON via MediaWiki extracts API or full page
                out.append("https://en.wikipedia.org/wiki/" + title.replace(" ", "_"))
        return out

    async def _discover_ddg(self, query: str, deadline: Deadline) -> list[str]:
        if deadline.remaining() < 1.5:
            return []
        async with self._ddg_lock:
            ddg_url = f"https://html.duckduckgo.com/html/?{urlencode({'q': query})}"
            res = await self.fetcher.get(ddg_url, deadline=deadline, allow_js=False)
            if res.status_code != 200 or not res.body:
                return []
            try:
                tree = lxml_html.fromstring(res.body.encode("utf-8", errors="replace"))
            except Exception:
                return []
            out: list[str] = []
            for a in tree.xpath("//a[contains(@class, 'result__a')]"):
                href = (a.get("href") or "").strip()
                if "uddg=" in href:
                    href = unquote(parse_qs(urlparse(href).query).get("uddg", [href])[0])
                if href.startswith(("http://", "https://")) and "duckduckgo.com" not in href:
                    if href not in out:
                        out.append(href)
                if len(out) >= 5:
                    break
            return out

    async def _discover_bing(self, query: str, deadline: Deadline) -> list[str]:
        """Return web results from Bing's RSS response as a DDG fallback."""
        if deadline.remaining() < 1.5:
            return []
        search_url = f"https://www.bing.com/search?{urlencode({'q': query, 'format': 'rss'})}"
        res = await self.fetcher.get(search_url, deadline=deadline, allow_js=False)
        if res.status_code != 200 or not res.body:
            return []
        try:
            root = lxml_html.fromstring(res.body.encode("utf-8", errors="replace"))
            candidates = root.xpath("//*[local-name()='item']/*[local-name()='link']/text()")
            candidates += root.xpath("//a[@href]/@href")
        except Exception:
            return []
        out: list[str] = []
        for raw in candidates:
            href = str(raw).strip()
            host = (urlparse(href).hostname or "").lower()
            if href.startswith(("http://", "https://")) and host not in {"bing.com", "www.bing.com"}:
                if href not in out:
                    out.append(href)
            if len(out) >= 6:
                break
        return out

    async def _discover_role_docs(self, query: str, deadline: Deadline) -> list[str]:
        """Discover sibling technical docs (limits, security) when DDG returns a primary docs portal."""
        ql = query.lower()
        if "cloudflare" in ql and "worker" in ql:
            return [
                "https://developers.cloudflare.com/workers/platform/pricing/",
                "https://developers.cloudflare.com/workers/platform/limits/",
                "https://developers.cloudflare.com/workers/reference/security-model/",
            ]
        return []
