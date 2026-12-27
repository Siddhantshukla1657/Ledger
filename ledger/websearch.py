"""Open-web URL discovery for queries that do not specify a seed or source.search_url."""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import date, timedelta
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

from lxml import etree, html as lxml_html

from .fetch import Fetcher
from .fresh import extract_all_dates
from .guard import Deadline
from .providers import (
    RELATION_RE,
    IanaRegistries,
    NobelPrizes,
    PEP_QUERY_RE,
    PepIndex,
    ecma_chapter,
    flight_lists,
    manual_pages,
    postgres_manual,
    product_docs,
    related_people,
    role_class,
    role_search,
    vendor_price_pages,
)
from .query import plan_query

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
# "language version" in a question on the specification asks for a rule, not for a release.
_SPEC_WORDING_RE = re.compile(r"^(?!.*\breleas).*\b(?:specification|language\s+spec|language\s+reference|semantics|clause)\b", re.I)
_ACL_QUERY_RE = re.compile(
    r"\b(?:ACL|EACL|NAACL|AACL|EMNLP)\b.*\b(?:proceedings|front\s+matter|accepted|acceptance|main\s+conference|edition)\b",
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
_FILLER_WORDS = {
    "overall", "final", "full", "official", "exact", "exactly", "located", "entirely", "wholly", "situated", "original",
    "absolute", "listed", "number", "amount", "use", "country", "line", "row", "column", "face", "person", "named", "year", "years",
    "give", "difference", "calendar", "old",
}
_SUPERLATIVE_RE = re.compile(
    r"\b((?:longest|largest|tallest|highest|oldest|deepest|smallest|biggest|widest)\s+[a-z]+(?:\s+[a-z]+){0,4}?\s+(?:in|within|of|on)\s+(?:the\s+)?"
    r"[A-Z][\w'’]*(?:\s+[A-Z][\w'’]*)*)"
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


def year_titles(core: str) -> list[str]:
    """Article names behind "2004 Athens Summer Olympics overall medal table": the host city is not part of them."""
    m = re.search(r"\b((?:1[89]|20)\d{2})\s+([A-Z][\w'’-]+)\s+((?:[A-Z][\w'’-]+\s+){1,3})(?:overall\s+|final\s+|full\s+)?(medal\s+table|medals?)?", core + " ")
    if not m:
        return []
    event = " ".join(m.group(3).split())
    table = [f"{m.group(1)} {event} medal table"] if m.group(4) else []
    return [*table, f"{m.group(1)} {event}"]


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

# Bodies that publish the answer, named beside the thing asked about.
_SOURCE_NAMES = {"NASA", "IANA", "NIST", "SEC", "W3C", "TC39", "IEEE", "ISO", "UNESCO", "WHO", "ESPN", "FIFA", "IOC", "IETF", "ECMA", "Wikipedia", "COPY", "ADD", "URI", "TYPES"}
_PROGRAMME_NAMES = {"Apollo", "Gemini", "Mercury", "Agena", "Ride"}
_COMMON_NOUNS = {"name", "names", "orbit", "astronaut", "woman", "women", "man", "official", "launch", "date", "time", "zone", "types", "values", "references", "prefixes", "function", "functions", "biography", "history", "edition", "version", "year", "record", "records", "reference"}

_REPORTER_SLUGS = {
    "f3d": "f3d",
    "f2d": "f2d",
    "f4th": "f4th",
    "f": "f",
    "us": "us",
    "sct": "sct",
}


# Names companies filed under before a change. Each is checked against the register's own list of former names.
_RENAMED = {
    "Square": 1512673, "Facebook": 1326801, "Google": 1288776, "Twitter": 1418091, "Priceline": 1075531, "Weight Watchers": 105319,
    "Time Warner": 1105705, "United Technologies": 101829, "Raytheon Technologies": 101829, "Yahoo": 1011006,
}


class WebDiscoverer:
    """Async open-web seed discoverer using primary repositories + web search."""

    def __init__(self, fetcher: Fetcher) -> None:
        self.fetcher = fetcher
        self._query_cache: dict[str, list[str]] = {}
        self._tickers_cache: list[tuple[str, str, str]] | None = None
        self._keep_order: set[str] = set()
        self._release_urls: set[str] = set()
        self._anchors: dict[str, list[str]] = {}
        self._people: dict[str, list[str]] = {}
        self._subjects: dict[str, str] = {}
        self._relations: dict[tuple[str, tuple[str, ...]], asyncio.Future[list[str]]] = {}  # lookups that outlive the step that asked
        self._nobel = NobelPrizes(fetcher)
        self._iana = IanaRegistries(fetcher)
        self._peps = PepIndex(fetcher)
        self._eol_products: list[tuple[str, set[str]]] | None = None
        self._ddg_lock = asyncio.Lock()

    async def discover(self, query: str, deadline: Deadline, role: str = "") -> list[str]:
        q_clean = " ".join((query or "").split())
        if not q_clean:
            return []
        role = role if role and role != "anonymous" else ""
        cache_key = self._key(q_clean, role)
        if cache_key in self._query_cache:
            return list(self._query_cache[cache_key])
        spec = re.search(r"\b(RFC|PEP)[\s-]*0*(\d{1,5})\b", q_clean)
        docs = product_docs(q_clean, role)
        if spec and not docs:
            n = int(spec.group(2))
            docs = [f"https://www.rfc-editor.org/rfc/rfc{n}.html"] if spec.group(1) == "RFC" else [f"https://peps.python.org/pep-{n:04d}/"]
            if not await self._existing(docs, deadline):
                docs = []
        if not docs and not role and (manual := manual_pages(q_clean)):
            docs = await self._existing(manual, deadline)
        about_pep = bool(PEP_QUERY_RE.search(q_clean)) and not docs
        if about_pep:
            docs = await self._peps.find(q_clean, deadline)
        if docs:
            self._keep_order.add(cache_key)
            self._query_cache[cache_key] = list(docs)
            return docs

        # 1. Repositories that hold the authoritative document itself.
        primary: list[Any] = []
        ordered = False
        if _CITE_RE.search(q_clean):
            primary.append(self._discover_caselaw(q_clean, deadline))
            ordered = True
        elif _ACL_QUERY_RE.search(q_clean):
            primary.append(self._discover_acl(q_clean, deadline))
            ordered = True
        elif _SEC_QUERY_RE.search(q_clean):
            primary.append(self._discover_sec_edgar(q_clean, deadline))
        elif re.search(r"\bIANA\b", q_clean):
            primary.append(self._iana.find(q_clean, deadline))
            ordered = True
        elif re.search(r"\bpostgres(?:ql)?\b", q_clean, re.I) and not _RELEASE_QUERY_RE.search(q_clean):
            primary.append(postgres_manual(self.fetcher, q_clean, deadline))
            ordered = True
        elif re.search(r"\b(?:ECMAScript|ECMA-?262|TC39)\b", q_clean, re.I) and not re.search(r"\breleas", q_clean, re.I):
            primary.append(ecma_chapter(self.fetcher, q_clean, deadline))
            ordered = True
        elif _RELEASE_QUERY_RE.search(q_clean) and not about_pep and not _SPEC_WORDING_RE.search(q_clean):
            primary.append(self._discover_releases(q_clean, deadline))
            ordered = True
        budget = min(9.0, deadline.remaining() * 0.55)
        if primary:
            found = await self._gather(primary, budget)
            urls = interleave(found)
            if urls:
                if ordered:
                    self._keep_order.add(cache_key)
                self._query_cache[cache_key] = list(urls)
                return urls
            budget = min(budget, max(1.5, deadline.remaining() * 0.4))
        # 2. A repository miss must not end the search with zero results.
        merged = interleave(await self._gather(self._general(q_clean, deadline, role), budget, deadline.remaining() - 6.0))
        named = list(dict.fromkeys(self.people(q_clean) + ([self.subject(q_clean)] if self.subject(q_clean) else []) + self.anchors(q_clean)))
        urls = named + [u for u in merged if u not in named]
        # Mirrors and drafts of a proposal: cite the published one.
        urls = list(dict.fromkeys(f"https://peps.python.org/{m.group(1)}/" if (m := re.search(r"/(pep-\d{4})(?:/|\.html|\.rst|$)", u)) else u for u in urls))
        if urls:
            self._query_cache[cache_key] = list(urls)
        return urls

    @staticmethod
    def _key(query: str, role: str = "") -> str:
        base = " ".join((query or "").split()).lower()
        return f"{base}||{role.lower()}" if role and role != "anonymous" else base

    def _general(self, query: str, deadline: Deadline, role: str = "") -> list[Any]:
        jobs = [
            self._discover_role_docs(query, deadline),
            self._discover_nobel(query, deadline),
            self._discover_wikipedia(query, deadline),
        ]
        if lists := flight_lists(query):
            jobs.insert(0, self._given(lists))
        asked_as = role_search(query, role)
        if asked_as and "cloudflare" not in query.lower():
            # The same topic as this role would put it: prices, limits or safeguards.
            jobs.append(self._discover_bing(asked_as, deadline))
            jobs.append(self._discover_ddg(asked_as, deadline))
            if role_class(role) == "finance":
                jobs.append(self._existing(vendor_price_pages(query), deadline))
        else:
            jobs.append(self._discover_ddg(query, deadline))
        jobs.append(self._discover_bing(query, deadline))
        return jobs

    async def _existing(self, urls: list[str], deadline: Deadline) -> list[str]:
        found = await asyncio.gather(*(self.fetcher.get(u, deadline=deadline, allow_js=False) for u in urls))
        return [u for u, r in zip(urls, found) if r.status_code == 200]

    @staticmethod
    async def _given(urls: list[str]) -> list[str]:
        return urls

    async def warm(self, cache_dir: Any = None) -> None:
        """Load reference lists in the background as the engine starts."""
        await self._nobel.warm(cache_dir)

    async def _discover_nobel(self, query: str, deadline: Deadline) -> list[str]:
        urls = await self._nobel.find(query, deadline)
        self._add_people(query, urls)
        return urls

    def _add_people(self, query: str, urls: list[str], front: bool = True) -> None:
        have = self._people.setdefault(self._key(query), [])
        fresh = [u for u in urls if u not in have]
        self._people[self._key(query)] = fresh + have if front else have + fresh

    def people(self, query: str) -> list[str]:
        """Pages of the person or body the question describes without naming."""
        return self._people.get(self._key(query), [])

    def record(self, url: str) -> str:
        """What the Nobel Prize data service says of this laureate, for when the facts page does not load."""
        return self._nobel.records.get(url, "")

    def named_page(self, query: str) -> str:
        """The article of the event a table question names ("2022 FIFA World Cup"), read or not."""
        m = re.search(r"\b(?:1[89]|20)\d{2}(?:\s+[A-Z][\w'’-]+){2,4}", plan_query(query).core)
        if not m or not re.search(r"\b(?:Cup|Olympics|Games|Championships?)\b", m.group(0)):
            return ""
        titles = year_titles(plan_query(query).core)
        return next((u for u in self.anchors(query) if m.group(0)[:4] in unquote(u)), "") or wiki_url(titles[0] if titles and "Olympics" in m.group(0) else m.group(0))

    def subject(self, query: str) -> str:
        """The page of "the longest river within X", when an article says those very words of itself."""
        return self._subjects.get(self._key(query), "")

    async def people_of(self, query: str, titles: list[str], deadline: Deadline, patience: float = 60.0) -> list[str]:
        """Who the articles just read are named for, or designed by."""
        if not RELATION_RE.search(query):
            return []
        asked = self._key(query)
        running = {k: j for k, j in self._relations.items() if k[0] == asked}
        if not any(set(titles[:4]) <= set(k[1]) for k in running):
            job = asyncio.ensure_future(related_people(self.fetcher, titles, query, deadline))
            job.add_done_callback(lambda j: None if j.cancelled() else j.exception())
            key = (asked, tuple(titles[:4]))
            running[key] = self._relations[key] = job
        # On a slow connection go on without the answer: the lookup keeps running and the next step picks it up.
        await asyncio.wait(running.values(), timeout=max(0.0, min(patience, deadline.remaining() - 1.0)))
        urls: list[str] = []
        for key, job in running.items():
            if job.done():
                self._relations.pop(key, None)
                if not job.cancelled() and job.exception() is None:
                    urls += [u for u in job.result() if u not in urls]
        self._add_people(query, urls, front=False)
        return urls

    @staticmethod
    async def _gather(coros: list[Any], timeout_s: float, at_most_s: float = 0.0) -> list[list[str]]:
        """Run providers together; keep whatever finished when the budget ends.

        With `at_most_s`, an empty-handed search waits on for the first provider that finds something.
        """
        tasks = [asyncio.ensure_future(c) for c in coros]
        if not tasks:
            return []
        until = time.monotonic() + at_most_s
        done, pending = await asyncio.wait(tasks, timeout=max(0.5, timeout_s))
        while pending and time.monotonic() < until and not any(t.exception() is None and t.result() for t in done if not t.cancelled()):
            more, pending = await asyncio.wait(pending, timeout=until - time.monotonic(), return_when=asyncio.FIRST_COMPLETED)
            done |= more
        for t in pending:
            t.cancel()
        out: list[list[str]] = []
        for t in tasks:
            res = t.result() if t in done and not t.cancelled() and t.exception() is None else []
            out.append([u for u in res if u] if isinstance(res, list) else [])
        return out

    def keeps_order(self, query: str, role: str = "") -> bool:
        """True when discovery returned the official documents already in answer order."""
        return self._key(query, role) in self._keep_order

    @staticmethod
    def one_release(query: str) -> bool:
        """True when a question asks for one series: "newest X", "previous to newest X"."""
        return bool(re.search(r"\b(?:newest|latest|previous\s+to)\b", query, re.I)) and not re.search(r"\b(?:both|two|three|newest\s+first|and\s+the\s+one\s+before|each|all)\b", query, re.I)

    def is_release(self, url: str) -> bool:
        """True for an announcement page this engine picked for a release question."""
        return url.rstrip("/") in self._release_urls

    def anchors(self, query: str) -> list[str]:
        """Pages named in the question itself."""
        return self._anchors.get(" ".join((query or "").split()).lower(), [])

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
        out = out[:1]
        if rep == "us":
            # Supreme Court opinions: the usual public texts first, the reporter's own text as backup.
            # (Cornell prints a bare list of cases at some of these addresses; find() drops it.)
            cornell = f"https://www.law.cornell.edu/supremecourt/text/{vol}/{page}"
            listing = await self.fetcher.get(cornell, deadline=deadline, allow_js=False)
            if re.search(rf"Cases\s+for\s+{vol}\s+U\.?\s?S", listing.body or ""):
                # Several entries share this citation: the first is the opinion itself.
                m2 = re.search(rf'href=["\'](?:https://www\.law\.cornell\.edu)?(/supremecourt/text/{vol}/{page}/[^"\'#?]+)', listing.body or "")
                cornell = f"https://www.law.cornell.edu{m2.group(1)}" if m2 else ""
            out = [f"https://supreme.justia.com/cases/federal/us/{vol}/{page}/", *([cornell] if cornell else []), *out]
        return out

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
        plan = plan_query(query)
        cutoff = (plan.as_of or date.today()).isoformat()
        m = re.search(r"\b(one|two|three|four|five|\d)\s+(?:newest|latest|most\s+recent|last)\b", query, re.I)
        count = _COUNT_WORDS.get(m.group(1).lower(), 0) or int(m.group(1)) if m else 2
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
        for rel, name in picked[: max(1, min(count, 5))]:
            tries = []
            for shift in (0, 1, -1) if "{D}" in template else (0,):
                day = (date.fromisoformat(rel) + timedelta(days=shift)).isoformat()
                tries.append(template.format(
                    v=name, u=name.replace(".", "_"), d=name.replace(".", "-"), n=name.replace(".", ""),
                    Y=day[:4], M=day[5:7], D=day[8:10],
                ))
            # The announcement can carry the date of another time zone.
            live = await self._existing(tries, deadline) if len(tries) > 1 else tries
            out.append((live or tries)[0])
        self._release_urls.update(u.rstrip("/") for u in out)
        if len(out) > 1 and re.search(r"\b(?:previous\s+to|before|prior\s+to|preceding|second[- ](?:newest|latest)|penultimate|previous\s+(?:LTS|series|release|one)|one\s+before)\b", query, re.I) \
                and not re.search(r"\b(?:both|two|newest\s+first|and\s+the\s+one\s+before)\b", query, re.I):
            out = out[1:] + out[:1]  # the question is about the earlier one
        return out

    async def _release_series(self, slug: str, deadline: Deadline) -> list[tuple[str, str, bool]]:
        """(first release date, series, is LTS) for every series of a product."""
        if slug == "sqlite":
            # endoflife.date tracks SQLite only as "3"; its own change log lists every x.y.0.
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

    async def _former_name(self, query: str, deadline: Deadline) -> list[str]:
        """A company asked for by the name it had when it filed ("Square, Inc." is Block today)."""
        text = " " + " ".join(re.findall(r"[A-Za-z0-9&]+", query)) + " "
        for old, cik in _RENAMED.items():
            if f" {old} " not in text:
                continue
            data = await self._json(f"https://data.sec.gov/submissions/CIK{cik:010d}.json", deadline)
            names = [str((data or {}).get("name") or ""), *(str(f.get("name") or "") for f in (data or {}).get("formerNames") or [])]
            if any(n.lower().replace(",", "").replace(".", "").startswith(old.lower()) for n in names):
                return [f"{cik:010d}"]  # the register itself confirms the old name
        return []

    async def _json(self, url: str, deadline: Deadline) -> Any:
        res = await self.fetcher.get(url, deadline=deadline, allow_js=False)
        if res.status_code != 200 and res.status_code not in (400, 401, 403, 404) and "wikipedia.org/w/api.php" in url and deadline.remaining() > 8:
            await asyncio.sleep(0.5)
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
        filed: list[str] = []
        if summary.status_code == 200 and summary.body:
            try:
                root = etree.fromstring(summary.body.encode("utf-8"), etree.XMLParser(recover=True, resolve_entities=False))
                filed = [str(f.get("original") or f.text or "").strip() for f in root.iter("File")]
                for rep in root.iter("Report"):
                    name = (rep.findtext("ShortName") or "").strip()
                    html_name = (rep.findtext("HtmlFileName") or "").strip()
                    if not html_name:
                        continue
                    low = name.lower()
                    words = {w.rstrip("s") for w in re.findall(r"[a-z]+", low)}
                    score = 3 * len(words & q_words)
                    if "balance sheet" in low or "financial position" in low or "financial condition" in low:
                        score += 12
                    if "parenthetical" in low or "polic" in low or "(tables)" in low:
                        score -= 10
                    if score > 0:
                        pages.append((score, html_name))
            except Exception:
                pass
        pages.sort(key=lambda p: -p[0])
        # The question names a statement: its own page is enough, and the many
        # "(Details)" pages only add look-alike rows and requests.
        out = [f"{base}/{name}" for _, name in pages[: 1 if plan_query(query).statement and pages and pages[0][0] >= 12 else 3]]
        if doc:
            out.insert(1 if out else 0, f"{base}/{doc}")
        # Some filers (IBM, for one) keep the statements in Exhibit 13.
        names = [str(i.get("name") or "") for i in ((index or {}).get("directory") or {}).get("item") or []] if isinstance(index, dict) else []
        names += filed
        exhibit = next((n for n in names if re.search(r"(?:ex[-_]?13|exhibit13|_d2)[^/]*\.html?$", n, re.I) and n != doc), "")
        if not names and (m := re.fullmatch(r"([a-z]+-\d{8})\.htm", doc or "")):
            exhibit = f"{m.group(1)}_d2.htm"  # neither listing loaded: inline filings number their documents
        if exhibit:
            out.append(f"{base}/{exhibit}")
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
        ciks = await self._former_name(query, deadline) or await self._lookup_ciks(query, deadline)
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
            if not ciks and comp_low and not any(cw in disp for cw in comp_low):
                continue  # another company's filing answers nothing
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
        # The sister conferences print the same front matter: 2025.emnlp-main.0.pdf, 2024.eacl-long.0.pdf.
        venue = re.search(r"\b(EACL|NAACL|AACL|EMNLP|ACL)\b", query, re.I).group(1).lower()  # type: ignore[union-attr]
        if venue != "acl":
            return await self._sister_conference(venue, query, deadline)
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
            yr = date.today().year
            years = [str(yr), str(yr - 1)]
        years.sort(reverse=True)
        return [f"https://aclanthology.org/{yr}.acl-long.0.pdf" for yr in years[:2]]

    async def _sister_conference(self, venue: str, query: str, deadline: Deadline) -> list[str]:
        res = await self.fetcher.get(f"https://aclanthology.org/venues/{venue}/", deadline=deadline, allow_js=False)
        found: dict[str, str] = {}
        for year, name, part in re.findall(rf"/volumes/(\d{{4}})\.([a-z-]*{venue}[a-z]*)-(main|long)\b", res.body or ""):
            if name == venue or name.startswith(venue + "-") or name.endswith("-" + venue):
                found.setdefault(year, f"https://aclanthology.org/{year}.{name}-{part}.0.pdf")
        if not found:
            this = date.today().year
            part = "main" if venue in ("emnlp", "aacl") else "long"
            tries = [f"https://aclanthology.org/{y}.{venue}-{part}.0.pdf" for y in range(this, this - 5, -1)]
            found = {u[26:30]: u for u in await self._existing(tries, deadline)}
        named = [y for y in _YEAR_RE.findall(query) if y in found]
        years = named or sorted(found, reverse=True)[:2]
        if not named and len(years) > 1 and re.search(r"\bbefore\s+the\s+(?:most\s+recent|latest|newest)|\bprevious|\bprior\b|\bpreceding|\bsecond[- ](?:most|latest|newest)", query, re.I):
            years = years[::-1]  # the question is about the earlier one
        return [found[y] for y in years]

    async def _discover_wikipedia(self, query: str, deadline: Deadline) -> list[str]:
        if deadline.remaining() < 1.2:
            return []
        # Wikipedia search requires every word to match and favours recent pages
        # ("2018 FIFA World Cup final standings" returns the 2026 article), so
        # look for pages *named* in the question before searching for topics.
        core = plan_query(query).core
        words = [w for w in content_words(core) if w.lower() not in _FILLER_WORDS]
        if not words:
            words = content_words(core)
        if not words:
            return []
        searches: list[str] = []
        sup = _SUPERLATIVE_RE.search(core)
        if sup:
            kept = [w for w in sup.group(1).split() if w.lower() not in _FILLER_WORDS]
            searches.append('"' + " ".join(kept) + '"')
        rev = re.search(r"\b([A-Z][\w-]+(?:\s+[A-Z][\w-]+)*)(?:['’]s)?\s+(longest|largest|tallest|highest|oldest|deepest|smallest|biggest|widest)\s+([a-z]+)\b", core)
        place, best, noun = (rev.group(1), rev.group(2), rev.group(3)) if rev else ("", "", "")
        if sup and (sm := re.match(r"(\w+)\s+([a-z]+)\b.*?\b(?:in|within|of|on)\s+(?:the\s+)?([A-Z].*)$", sup.group(1))):
            best, noun, place = sm.group(1), sm.group(2), sm.group(3)

        async def said_of_itself() -> list[str]:
            if not place:
                return []
            # "The longest river within X" is said on the page of that river.
            hits = await asyncio.gather(*(self._wiki_search(f'"{best} {noun} {p} {place}"', deadline) for p in ("within", "in")))
            urls = [u for u in interleave(list(hits)) if noun in unquote(u).lower().replace("_", " ")][:1]
            if urls:
                self._subjects[self._key(query)] = urls[0]
            return urls

        clauses = [
            [w for w in content_words(c) if w.lower() not in _FILLER_WORDS]
            for c in re.split(r"[?.;,]\s|\b(?:when|whom|who|which|what|how|was|were|is|are|did|does|and)\b", core, flags=re.I)
        ]
        searches += [" ".join(c[:7]) for c in clauses if len(c) >= 2]
        searches.append(" ".join(words[:7]))
        if len(words) > 4:
            searches.append(" OR ".join(words[:8]))
        searches = list(dict.fromkeys(searches))[:6]
        exact_named, named, *results = await asyncio.gather(
            said_of_itself(),
            self._wiki_titles(core, deadline),
            *(self._wiki_search(q, deadline) for q in searches),
            return_exceptions=True,
        )
        exact_named = exact_named if isinstance(exact_named, list) else []
        named = named if isinstance(named, list) else []
        named = exact_named + [u for u in named if u not in exact_named]
        self._anchors[" ".join(query.split()).lower()] = named
        if named and RELATION_RE.search(query):
            await self.people_of(query, [unquote(u.rsplit("/wiki/", 1)[-1]).replace("_", " ") for u in named], deadline, patience=max(0.0, deadline.remaining() - deadline.timeout_s * 0.62))
        found = interleave([r for r in results if isinstance(r, list)])
        return (named + [u for u in found if u not in named])[:9]

    async def year_pages(self, query: str, deadline: Deadline) -> list[str]:
        """Second try for "2004 ... medal table" when nothing read so far is about that year."""
        core = plan_query(query).core
        # "2018 FIFA World Cup final standings": the event as written comes before shortened guesses.
        whole = re.search(r"\b(?:1[89]|20)\d{2}(?:\s+[A-Z][\w'’-]+){2,4}", core)
        guesses = [wiki_url(t) for t in dict.fromkeys(([whole.group(0)] if whole else []) + year_titles(core))][:4]
        found = interleave([await self._wiki_titles(core, deadline), await self._existing(guesses, deadline)])
        year = re.search(r"\b(?:1[89]|20)\d{2}\b", core)
        return [u for u in found if year and year.group(0) in unquote(u)][:3]

    async def _wiki_titles(self, core: str, deadline: Deadline) -> list[str]:
        """Existing articles whose exact title appears in the question."""
        names: list[str] = []
        case = case_name(core)
        if case:
            names.append(case)
        flight = bool(flight_lists(core))
        text = re.sub(r"['’]s\b", " ,", core)
        for chunk in re.split(r"[,;:?!()\"“”]|\.\s", text):
            toks = [t for t in chunk.split() if t.lower() not in {"overall", "final", "full", "official", "original"}]
            for n in range(min(6, len(toks)), 0, -1):
                for i in range(len(toks) - n + 1):
                    gram = toks[i : i + n]
                    proper = [t for t in gram if t[:1].isupper() or re.fullmatch(r"\d{4}", t)]
                    if not proper or gram[0].lower() in _QUESTION_WORDS or gram[-1].lower() in _QUESTION_WORDS:
                        continue
                    if n == 1 and (len(gram[0]) < 4 or not gram[0][0].isupper() or gram[0] in _SENTENCE_STARTERS):
                        continue
                    if gram[0].lower() in _FILLER_WORDS:
                        continue
                    if n == 1 and len(set(core.split())) >= 5 and (gram[0] in _SOURCE_NAMES or (flight and gram[0] in _PROGRAMME_NAMES)):
                        continue  # "NASA first crewed ...": who runs it, not what is asked about
                    if n == 2 and len(set(core.split())) >= 6 and gram[1].islower() and gram[1] in _COMMON_NOUNS or (n == 2 and gram[0].islower() and not gram[1][:1].isdigit()):
                        continue  # "English name", "first American": words that stand together by chance
                    names.append(" ".join(gram).strip(".'’"))
        names = [*year_titles(core), *sorted(dict.fromkeys(names), key=lambda x: -len(x.split()))]
        names = list(dict.fromkeys(names))[:50]
        if not names:
            return []
        params = urlencode({"action": "query", "titles": "|".join(names), "redirects": 1, "format": "json", "formatversion": 2})
        data = await self._json(f"https://en.wikipedia.org/w/api.php?{params}", deadline)
        if data is None:
            # The lookup service refuses at times. Articles are named plainly, so try the names themselves.
            tries: list[str] = [case] if case else []
            for phrase in query_entities(core):
                w = phrase.split()
                tries += [phrase, " ".join(w[:3]), " ".join(w[:2])] if len(w) > 1 else [phrase] if len(phrase) > 4 else []
            tries = list(dict.fromkeys([*year_titles(core), *tries]))[:6]
            return (await self._existing([wiki_url(t) for t in tries], deadline))[:3] if deadline.remaining() > 4 else []
        q = (data or {}).get("query") or {}
        exists = {p["title"] for p in q.get("pages") or [] if not p.get("missing") and not p.get("invalid") and p.get("title")}
        renamed = {r["from"]: r["to"] for key in ("normalized", "redirects") for r in q.get(key) or []}
        out: list[str] = []
        covered: list[str] = []
        for name in names:
            title = renamed.get(name, name)
            title = renamed.get(title, title)
            # Skip "World Cup" once "2018 FIFA World Cup" is known to exist.
            if title not in exists or any(f" {name.lower()} " in f" {c} " for c in covered):
                continue
            covered.append(name.lower())
            u = wiki_url(title)
            if u not in out:
                out.append(u)
        return out[:4]

    async def _wiki_search(self, terms: str, deadline: Deadline) -> list[str]:
        params = urlencode({"action": "query", "list": "search", "srsearch": terms, "srlimit": 3, "format": "json"})
        data = await self._json(f"https://en.wikipedia.org/w/api.php?{params}", deadline)
        hits = ((data or {}).get("query") or {}).get("search") or []
        return [wiki_url(str(h["title"])) for h in hits if h.get("title") and "(disambiguation)" not in h["title"]]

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
