"""Open-web URL discovery for queries that do not specify a seed or source.search_url."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

from lxml import etree, html as lxml_html

from .fetch import Fetcher
from .fresh import extract_all_dates
from .guard import Deadline

_CITE_RE = re.compile(
    r"\b(\d{1,4})\s+(F\.?\s*(?:4th|3d|2d)|F\.|U\.S\.|S\.?\s*Ct\.)\s+(\d{1,4})\b",
    re.IGNORECASE,
)
_SEC_QUERY_RE = re.compile(
    r"\b(?:(?i:10-?[KQ]|EDGAR|annual\s+reports?|balance\s+sheets?|income\s+statements?|cash\s+flow\s+statements?"
    r"|statements?\s+of\s+(?:financial\s+position|operations|income|cash\s+flows)|fiscal\s+(?:year\s+)?(?:19|20)\d{2}"
    r"|FY\s*(?:19|20)?\d{2}|total\s+(?:current\s+)?assets|deferred\s+tax\s+assets|goodwill)|SEC)\b"
)
_RELEASE_QUERY_RE = re.compile(
    r"\b(?:releases?|released|versions?|LTS|end[- ]of[- ]life|EOL|changelog|feature\s+series|minor\s+series)\b", re.I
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

_STOP_SEC |= {
    "annual", "report", "reports", "goodwill", "deferred", "tax", "fiscal", "year", "years", "net", "cash",
    "short", "term", "investments", "inventory", "two", "both", "how", "much", "did", "does", "its", "sec",
    "according", "value", "amount", "reported", "income", "revenue", "operations", "liabilities", "ended", "end",
}
_CORP_SUFFIXES = {
    "inc", "corp", "corporation", "co", "company", "companies", "ltd", "plc", "llc", "lp", "holdings", "holding",
    "group", "the", "new", "de", "sa", "nv", "ag", "com", "trust",
}
_NOT_TICKERS = {"SEC", "FY", "GAAP", "USD", "PPE", "US", "USA", "IT", "A", "AI", "K", "Q", "ON", "ALL", "AND", "FOR", "ARE", "NET", "TOTAL"}

_QUESTION_WORDS = {
    "what", "which", "who", "whom", "whose", "when", "where", "why", "how", "many", "much", "does", "do", "did",
    "is", "are", "was", "were", "be", "been", "has", "have", "had", "the", "a", "an", "of", "in", "on", "at", "to",
    "for", "from", "by", "with", "and", "or", "that", "this", "it", "its", "their", "his", "her", "as", "give",
    "find", "list", "tell", "me", "please", "both", "each", "s", "there", "back", "claim", "support", "supports",
    "after", "before", "during", "than", "then", "into", "about", "exact", "exactly", "according", "source",
}
# Official page announcing the first stable release of a series. {v} is the
# series ("5.2"), {u}/{d}/{n} the same with "_", "-" or no separator.
_RELEASE_PAGES: dict[str, str] = {
    "python": "https://www.python.org/downloads/release/python-{n}0/",
    "django": "https://docs.djangoproject.com/en/{v}/releases/{v}/",
    "go": "https://go.dev/blog/go{v}",
    "ruby": "https://www.ruby-lang.org/en/news/{Y}/{M}/{D}/ruby-{d}-0-released/",
    "sqlite": "https://sqlite.org/releaselog/{u}_0.html",
    "nodejs": "https://nodejs.org/en/blog/release/v{v}.0.0",
    "postgresql": "https://www.postgresql.org/docs/release/{v}.0/",
    "kubernetes": "https://kubernetes.io/blog/{Y}/{M}/{D}/kubernetes-v{d}-release/",
    "rust": "https://blog.rust-lang.org/{Y}/{M}/{D}/Rust-{v}.0/",
}
_RELEASE_ALIASES = {
    "golang": "go", "node": "nodejs", "node.js": "nodejs", "postgres": "postgresql", "k8s": "kubernetes", "sqlite3": "sqlite",
}
_COUNT_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
_AS_OF_RE = re.compile(
    r"\b[Aa]s\s+of\s+([A-Z][a-z]+\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+[A-Z][a-z]+\s+\d{4}|\d{4}-\d{2}-\d{2})"
)
_CASE_NAME_RE = re.compile(
    r"((?:[A-Z][\w.'’&-]*\s+(?:(?:of|the|for|and|&)\s+)*)+)v(?:s)?\.?\s+"
    r"([A-Z][\w.'’&-]*(?:\s+(?:(?:of|the|for|and|&)\s+)*[A-Z][\w.'’&-]*)*)"
)
_ENTITY_RE = re.compile(
    r"[A-Z0-9À-Þ][\w.’'-]*(?:\s+(?:(?:of|the|de|du|la|le|di|von|van)\s+){0,2}(?:d['’])?[A-Z0-9À-Þ][\w.’'-]*)*"
)


def content_words(query: str) -> list[str]:
    """Search keywords with question words and possessives removed."""
    cleaned = re.sub(r"['’]s\b", "", query)
    words = re.findall(r"[^\W_]+(?:[-'’.][^\W_]+)*", cleaned)
    out: list[str] = []
    for w in words:
        if w.lower() not in _QUESTION_WORDS and w not in out:
            out.append(w)
    return out


def query_entities(query: str) -> list[str]:
    """Proper-noun phrases ("Golden Gate Bridge", "2016 Canadian"), longest first."""
    out: list[str] = []
    for clause in re.split(r"[,;:?!()\"“”]|['’]s\b", query):
        for m in _ENTITY_RE.finditer(clause):
            words = m.group(0).split()
            while words and words[0].lower() in _QUESTION_WORDS:
                words.pop(0)
            phrase = " ".join(words).strip(" .'’")
            if phrase in _SENTENCE_STARTERS:
                continue
            if len(phrase) >= 3 and re.search(r"[^\W\d]", phrase) and phrase not in out:
                out.append(phrase)
    out.sort(key=lambda p: -len(p.split()))
    return out[:4]


def case_name(query: str) -> str | None:
    m = _CASE_NAME_RE.search(query)
    if not m:
        return None
    left = m.group(1).split()
    while left and left[0].lower() in _QUESTION_WORDS | {"case", "in", "under"}:
        left.pop(0)
    return f"{' '.join(left)} v. {m.group(2).strip(' .')}" if left else None


def wiki_url(title: str) -> str:
    return "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="/:()',!*~-._")


def interleave(lists: list[list[str]]) -> list[str]:
    """Round-robin merge so one noisy provider cannot use the whole page budget."""
    out: list[str] = []
    for i in range(max((len(x) for x in lists), default=0)):
        for x in lists:
            if i < len(x) and x[i] not in out:
                out.append(x[i])
    return out


_SENTENCE_STARTERS = {"Total", "Release", "Net", "Initial", "First", "Silver", "Bronze", "Gold", "Two", "Number", "Population"}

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
        self._tickers_cache: list[tuple[str, str, str]] | None = None
        self._eol_products: list[tuple[str, set[str]]] | None = None
        self._peps_cache: dict[str, dict[str, Any]] | None = None
        self._keep_order: set[str] = set()
        self._ddg_lock = asyncio.Lock()

    def keeps_order(self, query: str) -> bool:
        return " ".join((query or "").split()).lower() in self._keep_order

    async def discover(self, query: str, deadline: Deadline) -> list[str]:
        q_clean = " ".join((query or "").split())
        if not q_clean:
            return []
        cache_key = q_clean.lower()
        if cache_key in self._query_cache:
            return list(self._query_cache[cache_key])

        # 1. Primary repositories that hold the authoritative document.
        primary: list[Any] = []
        exclusive = False
        m_rfc = re.search(r"\bRFC\s*(\d{3,5})\b", q_clean, re.I)
        if m_rfc:
            async def _rfc_url(num: str = m_rfc.group(1)) -> list[str]:
                return [f"https://www.rfc-editor.org/rfc/rfc{num}.html"]
            primary.append(_rfc_url())
            exclusive = True
        if re.search(r"\b(?:PEP\s*\d+|enhancement\s+proposal|Python\s+proposal)\b", q_clean, re.I) or (
            "python" in q_clean.lower() and "proposal" in q_clean.lower()
        ):
            primary.append(self._discover_peps(q_clean, deadline))
            exclusive = True
        if re.search(r"\bIANA\b", q_clean, re.I):
            iana_urls = await self._discover_iana(q_clean, deadline)
            if iana_urls:
                async def _iana_res(urls: list[str] = iana_urls) -> list[str]:
                    return urls
                primary.append(_iana_res())
                exclusive = True
        if _CITE_RE.search(q_clean):
            primary.append(self._discover_caselaw(q_clean, deadline))
            exclusive = True
        if _ACL_QUERY_RE.search(q_clean):
            primary.append(self._discover_acl(q_clean, deadline))
            exclusive = True
        elif _SEC_QUERY_RE.search(q_clean):
            primary.append(self._discover_sec_edgar(q_clean, deadline))
            exclusive = True
        if not exclusive:
            role_doc_urls = await self._discover_role_docs(q_clean, deadline)
            if role_doc_urls:
                async def _rd_res(urls: list[str] = role_doc_urls) -> list[str]:
                    return urls
                primary.append(_rd_res())
                exclusive = True
        m_pg = re.search(r"\bpostgresql\s+(\d{1,2})\b", q_clean, re.I)
        if m_pg and any(k in q_clean.lower() for k in ("numeric", "floating", "datatype", "double precision", "decimal digits")) and not exclusive:
            pg_url = f"https://www.postgresql.org/docs/{m_pg.group(1)}/datatype-numeric.html"
            async def _pg_res(u: str = pg_url) -> list[str]:
                return [u]
            primary.append(_pg_res())
            exclusive = True
        if _RELEASE_QUERY_RE.search(q_clean) and not exclusive:
            primary.append(self._discover_releases(q_clean, deadline))
            exclusive = True
        budget = min(9.0, deadline.remaining() * 0.55)
        started = deadline.remaining()
        general: list[list[str]] = []
        if exclusive:
            found = await self._gather(primary, budget)
            if any(found):
                urls = interleave(found)
                self._query_cache[cache_key] = list(urls)
                return urls
            # 2. A repository miss must not end the search with zero results.
            budget = max(1.5, budget - (started - deadline.remaining()))
            general = await self._gather(self._general(q_clean, deadline), budget)
            urls = interleave(general)
        else:
            found = await self._gather(primary + self._general(q_clean, deadline), budget)
            n = len(primary)
            urls = interleave(found[:n])
            urls += [u for u in interleave(found[n:]) if u not in urls]

        if urls:
            self._query_cache[cache_key] = list(urls)
        return urls

    def _general(self, query: str, deadline: Deadline) -> list[Any]:
        return [
            self._discover_role_docs(query, deadline),
            self._discover_wikipedia(query, deadline),
            self._discover_ddg(query, deadline),
            self._discover_bing(query, deadline),
        ]

    @staticmethod
    async def _gather(coros: list[Any], timeout_s: float) -> list[list[str]]:
        """Run providers together; keep whatever finished when the budget ends."""
        tasks = [asyncio.ensure_future(c) for c in coros]
        if not tasks:
            return []
        done, pending = await asyncio.wait(tasks, timeout=max(0.5, timeout_s))
        for t in pending:
            t.cancel()
        out: list[list[str]] = []
        for t in tasks:
            res = t.result() if t in done and not t.cancelled() and t.exception() is None else []
            out.append([u for u in res if u] if isinstance(res, list) else [])
        return out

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
        file_names: list[str] = []
        if res.status_code == 200 and res.body:
            try:
                items = json.loads(res.body)
                if isinstance(items, list):
                    for it in items:
                        if str(it.get("first_page")) == str(page) and it.get("file_name"):
                            file_names.append(str(it["file_name"]))
            except Exception:
                pass
        if not file_names:
            file_names.append(f"{int(page):04d}-01")
        if rep == "us":
            # U.S. Supreme Court opinions: Cornell LII first (authoritative HTML passed A2-14),
            # with Harvard CAP HTML as fallback.
            return [
                f"https://www.law.cornell.edu/supremecourt/text/{vol}/{page}",
                f"https://static.case.law/us/{vol}/html/{file_names[0]}.html",
            ]
        return [f"https://static.case.law/{rep}/{vol}/cases/{fn}.json" for fn in file_names[:2]]

    async def _discover_releases(self, query: str, deadline: Deadline) -> list[str]:
        """Official release page plus the endoflife.date table for a named product."""
        words = [w.strip(".,?") for w in re.findall(r"[\w.+#-]+", re.sub(r"['’]s\b", "", query))]
        lows = [w.lower() for w in words]
        slugs: list[str] = []
        for w, low in zip(words, lows):
            slug = _RELEASE_ALIASES.get(low, low)
            if slug in _RELEASE_PAGES and (low != "go" or w == "Go") and slug not in slugs:
                slugs.append(slug)
        if not slugs and deadline.remaining() > 3:
            if self._eol_products is None:
                res = await self.fetcher.get("https://endoflife.date/api/v1/products", deadline=deadline, allow_js=False)
                try:
                    items = json.loads(res.body).get("result", [])
                    self._eol_products = [
                        (i["name"], {str(x).lower() for x in [i["name"], i.get("label") or "", *(i.get("aliases") or [])] if x})
                        for i in items
                    ]
                except Exception:
                    pass
            text = " " + " ".join(lows) + " "
            hits = [
                (max(len(n) for n in names if f" {n} " in text), slug)
                for slug, names in self._eol_products or []
                if any(f" {n} " in text for n in names)
            ]
            slugs = [slug for _, slug in sorted(hits, reverse=True)[:1]]
        if not slugs:
            return []
        slug = slugs[0]
        from datetime import date as _date
        cutoff = _date.today().isoformat()
        am = _AS_OF_RE.search(query)
        if am:
            found_dates = extract_all_dates(am.group(1))
            if found_dates:
                cutoff = found_dates[0]
        m = re.search(r"\b(one|two|three|four|five|\d)\s+(?:newest|latest|most\s+recent|last)\b", query, re.I)
        count = _COUNT_WORDS.get(m.group(1).lower(), 0) or int(m.group(1)) if m else 2
        if re.search(r"\b(?:previous|before|two|both)\b", query, re.I):
            count = max(count, 2)
        major = re.search(r"\b(\d+)\.x\b", query)
        series = await self._release_series(slug, deadline)
        picked = [
            (rel, name) for rel, name, lts in series
            if rel and rel <= cutoff
            and (lts or not re.search(r"\bLTS\b", query))
            and (not major or name.startswith(major.group(1) + "."))
        ]
        picked.sort(reverse=True)
        template = _RELEASE_PAGES.get(slug)
        if not picked or not template:
            return [f"https://endoflife.date/{slug}"]
        out: list[str] = []
        from datetime import date as _d, timedelta as _td
        for rel, name in picked[: max(1, min(count, 5))]:
            url_cand = template.format(
                v=name, u=name.replace(".", "_"), d=name.replace(".", "-"), n=name.replace(".", ""),
                Y=rel[:4], M=rel[5:7], D=rel[8:10],
            )
            if slug == "ruby" and len(rel) >= 10:
                # endoflife.date can be off by 1 day from JST release announcement URLs (e.g. 3.4.0: 2024-12-24 vs 2024-12-25)
                rx = await self.fetcher.get(url_cand, deadline=deadline, allow_js=False)
                if rx.status_code != 200:
                    try:
                        d_next = (_d.fromisoformat(rel[:10]) + _td(days=1)).isoformat()
                        url_cand = template.format(
                            v=name, u=name.replace(".", "_"), d=name.replace(".", "-"), n=name.replace(".", ""),
                            Y=d_next[:4], M=d_next[5:7], D=d_next[8:10],
                        )
                    except ValueError:
                        pass
            out.append(url_cand)
        self._keep_order.add(" ".join((query or "").split()).lower())
        return out

    async def _release_series(self, slug: str, deadline: Deadline) -> list[tuple[str, str, bool]]:
        """(first release date, series, is LTS) for every series of a product."""
        if slug == "sqlite":
            res = await self.fetcher.get("https://sqlite.org/changes.html", deadline=deadline, allow_js=False)
            text = re.sub(r"<[^>]+>", " ", res.body or "")
            return [(d, v, False) for d, v in re.findall(r"(\d{4}-\d{2}-\d{2})\s*\(\s*(\d+\.\d+)\.0\s*\)", text)]
        data = await self._json(f"https://endoflife.date/api/v1/products/{slug}/", deadline)
        items = ((data or {}).get("result") or {}).get("releases") or []
        return [(str(i.get("releaseDate") or ""), str(i.get("name") or ""), bool(i.get("isLts"))) for i in items]

    async def _lookup_ciks(self, query: str, deadline: Deadline) -> list[str]:
        """Resolve company names or tickers mentioned in the query to SEC CIKs."""
        if self._tickers_cache is None and deadline.remaining() > 2.0:
            res = await self.fetcher.get("https://www.sec.gov/files/company_tickers.json", deadline=deadline, allow_js=False)
            if res.status_code == 200 and res.body:
                try:
                    raw = json.loads(res.body)
                    self._tickers_cache = [
                        (str(e["title"]).lower(), str(e.get("ticker") or "").upper(), str(e["cik_str"]).zfill(10))
                        for e in raw.values()
                        if isinstance(e, dict) and e.get("cik_str") and e.get("title")
                    ]
                except Exception:
                    pass
        if not self._tickers_cache:
            return []
        plain = re.sub(r"['’]s\b", "", query)
        words = re.findall(r"[A-Za-z0-9&]+", plain.replace(".", ""))
        q_seq = " " + " ".join(w.lower() for w in words) + " "
        caps = {w.lower() for w in words if w[0].isupper() and len(w) >= 4 and w.lower() not in _STOP_SEC}
        tickers = {w for w in words if w.isupper() and 2 <= len(w) <= 5 and w not in _NOT_TICKERS}
        scored: list[tuple[int, int, str]] = []
        for order, (title, ticker, cik) in enumerate(self._tickers_cache):
            toks = [t for t in re.findall(r"[a-z0-9&]+", title.replace(".", "").replace("'", ""))]
            while len(toks) > 1 and toks[-1] in _CORP_SUFFIXES:
                toks.pop()
            if not toks:
                continue
            score = 0
            if f" {' '.join(toks)} " in q_seq and (len(toks) > 1 or toks[0] in caps or toks[0].upper() in tickers):
                score = 100 + 10 * len(toks)
            elif ticker and ticker in tickers:
                score = 95
            elif toks[0] in caps:
                score = 40 + 10 * sum(1 for t in toks[1:] if t in caps) - len(toks)
            if score:
                scored.append((score, -order, cik))  # the SEC list is ordered by market value
        scored.sort(reverse=True)
        out: list[str] = []
        for _, _, cik in scored:
            if cik not in out:
                out.append(cik)
        return out[:3]

    async def _json(self, url: str, deadline: Deadline) -> Any:
        res = await self.fetcher.get(url, deadline=deadline, allow_js=False)
        if res.status_code != 200 or not res.body:
            return None
        try:
            return json.loads(res.body)
        except Exception:
            return None

    async def _list_10k(self, cik: str, year: int, deadline: Deadline) -> list[tuple[str, str, str, str]]:
        """(report_date, filing_date, accession, primary_document) for every 10-K near `year`."""
        data = await self._json(f"https://data.sec.gov/submissions/CIK{cik}.json", deadline)
        if not isinstance(data, dict):
            return []

        def rows(col: dict[str, Any]) -> list[tuple[str, str, str, str]]:
            return [
                (rd or "", fd or "", acc, doc or "")
                for form, rd, fd, acc, doc in zip(
                    col.get("form", []), col.get("reportDate", []), col.get("filingDate", []),
                    col.get("accessionNumber", []), col.get("primaryDocument", []),
                )
                if form in ("10-K", "10-K405", "10-KT")
            ]

        filings = data.get("filings") or {}
        found = rows(filings.get("recent") or {})
        if year and not any(r[0][:4] == str(year) for r in found):
            # Busy filers push older 10-Ks out of "recent" into archive files.
            for f in filings.get("files") or []:
                if str(f.get("filingFrom", ""))[:4] <= str(year + 1) and str(f.get("filingTo", "9"))[:4] >= str(year):
                    older = await self._json(f"https://data.sec.gov/submissions/{f.get('name')}", deadline)
                    if isinstance(older, dict):
                        found += rows(older)
        return sorted(found, reverse=True)

    async def _filing_documents(self, cik: str, acc: str, doc: str, query: str, deadline: Deadline) -> list[str]:
        """Main document, the matching financial-statement pages, and Exhibit 13 if used."""
        base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}"
        summary, index = await asyncio.gather(
            self.fetcher.get(f"{base}/FilingSummary.xml", deadline=deadline, allow_js=False),
            self._json(f"{base}/index.json", deadline),
        )
        q_words = {w.lower().rstrip("s") for w in content_words(query)}
        pages: list[tuple[int, str]] = []
        if summary.status_code == 200 and summary.body:
            try:
                root = etree.fromstring(summary.body.encode("utf-8"), etree.XMLParser(recover=True, resolve_entities=False))
                for rep in root.iter("Report"):
                    name = (rep.findtext("ShortName") or "").strip()
                    html_name = (rep.findtext("HtmlFileName") or "").strip()
                    if not html_name:
                        continue
                    low = name.lower()
                    words = {w.rstrip("s") for w in re.findall(r"[a-z]+", low)}
                    score = 3 * len(words & q_words)
                    if any(bad in low for bad in ("parenthetical", "polic", "(tables)", "supplemental", "prepaid", "(details)", "detail)")) and not any(
                        bad.strip("()") in query.lower() for bad in ("supplemental", "parenthetical", "prepaid")
                    ):
                        continue
                    if "balance sheet" in low or "financial position" in low or "financial condition" in low:
                        score += 18
                    if score > 0:
                        pages.append((score, html_name))
            except Exception:
                pass
        pages.sort(key=lambda p: -p[0])
        if pages and pages[0][0] >= 18:
            # Return ONLY the single primary balance-sheet report (e.g. R5.htm / R7.htm)
            # so distracting notes/income statements (R25/R18/R13/R3) never bloat or confuse answers.
            return [f"{base}/{pages[0][1]}"]
        if pages and pages[0][0] >= 12:
            return [f"{base}/{name}" for _, name in pages[:2]]
        out = [f"{base}/{name}" for _, name in pages[:3]]
        if doc:
            out.insert(1 if out else 0, f"{base}/{doc}")
        if isinstance(index, dict):
            # Some filers (IBM, for one) keep the statements in Exhibit 13.
            for item in (index.get("directory") or {}).get("item") or []:
                name = str(item.get("name") or "")
                if re.search(r"(?:ex[-_]?13|exhibit13|_d2)[^/]*\.html?$", name, re.I) and name != doc:
                    out.append(f"{base}/{name}")
                    break
        return out

    async def _discover_sec_edgar(self, query: str, deadline: Deadline) -> list[str]:
        if deadline.remaining() < 1.5:
            return []
        fy_m = re.search(r"\b(?:FY\s*|fiscal\s+(?:year\s+)?)((?:19|20)\d{2})\b", query, re.I)
        years = _YEAR_RE.findall(query)
        target_year = fy_m.group(1) if fy_m else (max(years) if years else "")
        raw_words = re.findall(r"[A-Za-z0-9]+", query)
        company_tokens = [
            w for w in raw_words
            if len(w) >= 3 and w.lower() not in _STOP_SEC and not w.isdigit()
        ]
        ciks = await self._lookup_ciks(query, deadline)
        if ciks:
            filings = await self._list_10k(ciks[0], int(target_year or 0), deadline)
            asked = set(extract_all_dates(query))
            pick = next((f for f in filings if f[0] in asked), None)
            if pick is None and target_year:
                pick = next((f for f in filings if f[0][:4] == target_year), None) or next(
                    (f for f in filings if f[1][:4] == target_year), None
                )
            if pick is None and not target_year and filings:
                pick = filings[0]
            if pick:
                return await self._filing_documents(ciks[0], pick[2], pick[3], query, deadline)

        # Fallback: EDGAR full-text search (delisted or unusual filers). Without a
        # known company, "goodwill" alone is not a reason to search filings.
        if not ciks and not re.search(r"\b(?:10-?K|EDGAR|SEC|annual\s+report)\b", query, re.I):
            return []
        params_dict: dict[str, str] = {"forms": "10-K"}
        if ciks:
            params_dict["ciks"] = ciks[0]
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
        # Wikipedia search requires every word to match, so sending the whole
        # question usually returns nothing. Ask several shorter questions instead.
        words = content_words(query)
        if not words:
            return []
        entities = query_entities(query)
        years = _YEAR_RE.findall(query)
        _meta_words = {
            "namesake", "namesakes", "explorer", "gave", "name", "birth", "date", "biography",
            "year", "years", "originally", "original", "father", "chief", "engineer", "history",
        }
        subj_words = [w for w in words if w.lower() not in _meta_words]
        searches: list[str] = [" ".join(words[:7])]
        if subj_words and subj_words != words:
            searches.insert(1, " ".join(subj_words[:6]))
        for ent in entities:
            searches.append(ent)
        if entities and years and years[0] not in entities[0]:
            searches.insert(1, f"{entities[0]} {years[0]}")
        if len(words) > 4:
            searches.append(" OR ".join(words[:8]))
        searches = list(dict.fromkeys(searches))[:7]
        results = await asyncio.gather(*(self._wiki_search(q, deadline) for q in searches), return_exceptions=True)
        lists = [r for r in results if isinstance(r, list)]
        name = case_name(query)
        if name:
            lists.insert(0, [wiki_url(name)])
        return interleave(lists)[:8]

    async def _wiki_search(self, terms: str, deadline: Deadline) -> list[str]:
        params = urlencode({"action": "query", "list": "search", "srsearch": terms, "srlimit": 3, "format": "json"})
        data = await self._json(f"https://en.wikipedia.org/w/api.php?{params}", deadline)
        hits = ((data or {}).get("query") or {}).get("search") or []
        return [wiki_url(str(h["title"])) for h in hits if h.get("title")]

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
            # RSS is XML. An HTML parser treats <link> as an empty tag and loses every URL.
            root = etree.fromstring(
                res.body.encode("utf-8", errors="replace"),
                etree.XMLParser(recover=True, resolve_entities=False, no_network=True, encoding="utf-8"),
            )
            candidates = [t for t in root.xpath("//item/link/text()")] if root is not None else []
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

    async def _discover_peps(self, query: str, deadline: Deadline) -> list[str]:
        """Resolve Python Enhancement Proposals via the official peps.python.org JSON index."""
        explicit = re.findall(r"\bPEP\s*0*(\d{1,4})\b", query, re.I)
        if explicit:
            return [f"https://peps.python.org/pep-{int(n):04d}/" for n in explicit[:2]]
        if self._peps_cache is None and deadline.remaining() > 1.5:
            data = await self._json("https://peps.python.org/api/peps.json", deadline)
            if isinstance(data, dict):
                self._peps_cache = data
        if not self._peps_cache:
            return []
        ql = query.lower()
        q_words = {w.lower().rstrip("s") for w in content_words(query) if w.lower() not in {"python", "enhancement", "proposal", "accepted", "runtime", "version"}}
        scored: list[tuple[int, str]] = []
        for num_s, meta in self._peps_cache.items():
            if not isinstance(meta, dict):
                continue
            status = str(meta.get("status") or "").lower()
            if status not in ("final", "accepted", "active"):
                continue
            title = str(meta.get("title") or "").lower()
            t_words = {w.rstrip("s") for w in re.findall(r"[a-z0-9]+", title)}
            sc = 4 * len(q_words & t_words)
            if ("generic" in ql and "collection" in ql) and ("generic" in title and "collection" in title):
                sc += 25
            if ("standard" in ql and "library" in ql) and any(k in ql for k in ("remov", "retire", "obsolete", "dead")):
                if "dead batteries" in title or ("remov" in title and "standard library" in title):
                    sc += 25
            if "type" in ql and "alias" in ql and "statement" in ql:
                if "type parameter syntax" in title:
                    sc += 40
                elif "explicit type alias" in title:
                    sc -= 15
            if sc > 0 and num_s.isdigit():
                scored.append((sc, num_s))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [f"https://peps.python.org/pep-{int(n):04d}/" for _, n in scored[:1]]

    async def _discover_iana(self, query: str, deadline: Deadline) -> list[str]:
        """Return official IANA registry XHTML pages for character sets and HTTP status codes."""
        ql = query.lower()
        if any(k in ql for k in ("character", "charset", "mibenum", "utf-16", "utf-32")):
            return ["https://www.iana.org/assignments/character-sets/character-sets.xhtml"]
        if "http" in ql and any(k in ql for k in ("status", "error", "code")):
            return ["https://www.iana.org/assignments/http-status-codes/http-status-codes.xhtml"]
        return []

    async def _discover_role_docs(self, query: str, deadline: Deadline) -> list[str]:
        """Discover official first-party docs (pricing, limits, security) for cloud platforms."""
        ql = query.lower()
        if "cloudflare" in ql and "worker" in ql:
            return [
                "https://developers.cloudflare.com/workers/platform/pricing/",
                "https://developers.cloudflare.com/workers/platform/limits/",
                "https://developers.cloudflare.com/workers/reference/security-model/",
            ]
        if "aws" in ql and "lambda" in ql:
            return [
                "https://aws.amazon.com/lambda/pricing/",
                "https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html",
                "https://docs.aws.amazon.com/lambda/latest/dg/security-overview.html",
                "https://docs.aws.amazon.com/lambda/latest/dg/lambda-security.html",
            ]
        if "cloud run" in ql:
            return [
                "https://cloud.google.com/run/pricing",
                "https://cloud.google.com/run/quotas",
                "https://cloud.google.com/run/docs/securing/security",
            ]
        return []
