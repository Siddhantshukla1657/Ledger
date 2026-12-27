"""Reference sources that answer a kind of question directly.

General web search is weak at "the co-laureate born in X", "the person Y is
named for" or "row Z of a registry". These look the answer's *page* up in the
body that keeps the record: the Nobel Prize data service, Wikidata relations,
the IANA registry index, PostgreSQL's own manual and vendors' own documentation.
They return addresses to read, never answers.
"""

from __future__ import annotations

import asyncio
import html
import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlparse

from .fetch import Fetcher
from .guard import Deadline
from .rank import stem, tokenize

BIO_RE = re.compile(r"\b(?:birth|born|biograph\w*|birthday|birthplace)\b", re.I)
# "namesake", "named after", "the explorer who gave his name to ..."
NAMESAKE_RE = re.compile(
    r"\bnamesakes?\b|\bnamed\b|\beponym|\b(?:gave|gives?|lent)\s+(?:his|her|its|their)\s+names?\s+to\b|\b(?:after|for)\s+whom\b|\bbears?\s+(?:his|her|the)\s+name\b|\borigin\s+of\s+(?:the\s+|its\s+)?name\b", re.I
)
RELATION_RE = re.compile(
    r"\b(?:architects?|design(?:ed|er|ers)?|engineers?|(?:gave|gives?|lent)\s+(?:his|her|its|their)\s+names?\s+to|(?:after|for)\s+whom|bears?\s+(?:his|her|the)\s+name|namesakes?|named|eponym\w*|founders?|founded\s+by|discover(?:ed|er)|invent(?:ed|or)|creator|author|sculptor)\b", re.I
)


async def _json(fetcher: Fetcher, url: str, deadline: Deadline) -> Any:
    if deadline.remaining() < 1.0:
        return None
    res = await fetcher.get(url, deadline=deadline, allow_js=False)
    if (res.status_code in (0, 429) or res.status_code >= 500) and deadline.remaining() > 4:
        await asyncio.sleep(0.4)  # a passing fault: ask once more
        res = await fetcher.get(url, deadline=deadline, allow_js=False)
    if res.status_code != 200 or not res.body:
        return None
    try:
        return json.loads(res.body)
    except Exception:
        return None


# ---------------------------------------------------------------- Nobel Prizes

_NOBEL_CATEGORIES = [
    ("phy", r"physics"), ("che", r"chemistry|chemical"), ("med", r"medicine|physiology|medical"),
    ("pea", r"peace"), ("lit", r"literature"), ("eco", r"economics?|economic\s+sciences"),
]
_NOBEL_NOISE = {
    stem(w) for w in (
        "nobel prize prizes laureate laureates co-laureate co award awarded awards recipient recipients corecipient winner year years birth born "
        "biography name first later second third shared share same joint before after age calendar who won win physics chemistry medicine physiology "
        "peace literature economics daughter mother father son husband wife law daughter's official discovery work works contribution contributions"
    ).replace("-", " ").split()
}


class NobelPrizes:
    def __init__(self, fetcher: Fetcher) -> None:
        self.fetcher = fetcher
        self._cache: dict[str, list[dict[str, Any]]] = {}
        self._loading: dict[str, asyncio.Future[list[dict[str, Any]]]] = {}
        self._dir: Path | None = None
        self.records: dict[str, str] = {}  # facts page address -> the same facts from the official list

    async def _laureates(self, category: str, deadline: Deadline) -> list[dict[str, Any]]:
        if category in self._cache:
            return self._cache[category]
        # One download per category, shared by every question that needs it. A question that runs out
        # of time leaves the download running, so the next one finds the list in place.
        task = self._loading.get(category)
        if task is None or task.done() or task.get_loop() is not asyncio.get_running_loop():
            task = self._loading[category] = asyncio.ensure_future(self._load(category))
        saved = self._saved(category)
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=min(2.0, deadline.remaining()) if saved else max(0.5, deadline.remaining()))
        except asyncio.TimeoutError:
            return saved

    async def _load(self, category: str) -> list[dict[str, Any]]:
        for wait in (0.0, 0.5, 1.5):
            await asyncio.sleep(wait)
            try:
                items = await self._download(category, Deadline(25))
            except Exception:
                items = []
            if items:
                self._cache[category] = items
                self._save(category, items)
                return items
        return self._saved(category)

    async def _download(self, category: str, deadline: Deadline) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": 1200}
        if category:
            params["nobelPrizeCategory"] = category
        data = await _json(self.fetcher, f"https://api.nobelprize.org/2.1/laureates?{urlencode(params)}", deadline)
        items = list((data or {}).get("laureates") or [])
        total = int(((data or {}).get("meta") or {}).get("count") or 0)
        while items and len(items) < total and deadline.remaining() > 4:
            more = await _json(self.fetcher, f"https://api.nobelprize.org/2.1/laureates?{urlencode({**params, 'offset': len(items)})}", deadline)
            batch = list((more or {}).get("laureates") or [])
            if not batch:
                break
            items += batch
        return items

    async def warm(self, cache_dir: Path | None = None) -> None:
        """Fetch the lists when the engine starts, so the first question does not wait for them."""
        self._dir = cache_dir
        for category, _ in _NOBEL_CATEGORIES:
            await self._laureates(category, Deadline(60))

    def _save(self, category: str, items: list[dict[str, Any]]) -> None:
        if self._dir:
            try:
                self._dir.mkdir(parents=True, exist_ok=True)
                tmp = self._dir / f"nobel-{category or 'all'}.tmp"
                tmp.write_text(json.dumps(items), encoding="utf-8")
                tmp.replace(self._dir / f"nobel-{category or 'all'}.json")
            except OSError:
                pass

    def _saved(self, category: str) -> list[dict[str, Any]]:
        """The list as last downloaded, for when the service does not answer."""
        if not self._dir:
            return []
        try:
            return list(json.loads((self._dir / f"nobel-{category or 'all'}.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return []

    async def find(self, query: str, deadline: Deadline) -> list[str]:
        if not re.search(r"\b(?:nobel|laureates?)\b", query, re.I):
            return []
        cats = [c for c, pat in _NOBEL_CATEGORIES if re.search(rf"\b(?:{pat})\b", query, re.I)]
        items = await self._laureates(cats[0] if len(cats) == 1 else "", deadline)
        picked = pick_laureates(items, query, cats)
        out: list[str] = []
        for person, prize in picked:
            facts = next((lk["href"] for lk in prize.get("links") or [] if "laureate facts" in (lk.get("class") or [])), "")
            wiki = (person.get("wikipedia") or {}).get("english") or ""
            if facts:
                self.records[facts] = record_html(person, prize)
            out += [u for u in ((facts, wiki) if len(picked) == 1 else (facts or wiki,)) if u]
        return out


def _en(value: Any) -> str:
    return str((value or {}).get("en") or "") if isinstance(value, dict) else str(value or "")


_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")


def record_html(person: dict[str, Any], prize: dict[str, Any]) -> str:
    """A laureate's entry in the Nobel Prize organisation's own data service, laid out like their facts page."""
    name = _en(person.get("knownName")) or _en(person.get("orgName")) or _en(person.get("fullName"))
    cat = _en(prize.get("category"))
    award = _en(prize.get("categoryFullName")) or ("The Nobel Peace Prize" if cat == "Peace" else f"The Nobel Prize in {cat}")

    def life(event: dict[str, Any] | None) -> str:
        place = (event or {}).get("place") or {}
        where = _en(place.get("locationString")) or ", ".join(x for x in (_en(place.get("city")), _en(place.get("country"))) if x)
        day = str((event or {}).get("date") or (event or {}).get("year") or "")
        if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", day):
            month = int(m[2])
            day = f"{int(m[3])} {_MONTHS[month - 1]} {m[1]}" if 1 <= month <= 12 and int(m[3]) else m[1]
        return ", ".join(x for x in (day, where) if x)

    org = person.get("orgName") is not None
    rows = [("Founded" if org else "Born", life(person.get("founded") if org else person.get("birth"))), ("Died", life(person.get("death"))),
            ("Prize motivation", _en(prize.get("motivation")))]
    esc = html.escape
    title = f"{name} – Facts – {prize.get('awardYear')}"
    lines = "".join(f"<p>{esc(k)}: {esc(v)}</p>" for k, v in rows if v)
    return (f"<html><head><title>{esc(title)}</title></head><body><h1>{esc(name)}</h1><p>{esc(award)} {esc(str(prize.get('awardYear') or ''))}</p>{lines}"
            "<p>Source: laureate record of the Nobel Prize data service (api.nobelprize.org).</p></body></html>")


def pick_laureates(items: list[dict[str, Any]], query: str, cats: list[str]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """(laureate, prize) pairs that fit the description, best first."""
    q = {stem(t) for t in tokenize(query)}
    terms = q - _NOBEL_NOISE
    years = set(re.findall(r"\b(?:19|20)\d{2}\b", query))
    low = query.lower()
    codes = {"Physics": "phy", "Chemistry": "che", "Physiology or Medicine": "med", "Peace": "pea", "Literature": "lit", "Economic Sciences": "eco"}
    rows = []
    for p in items:
        prizes = [z for z in p.get("nobelPrizes") or [] if not cats or codes.get(_en(z.get("category")), "") in cats]
        if prizes:
            motive = {stem(t) for z in prizes for t in tokenize(_en(z.get("motivation")))}
            rows.append((p, prizes, motive))
    # "isolated", "isolating" and "isolation" must meet: compare word beginnings.
    rows = [(p, z, {t[:6] for t in m}) for p, z, m in rows]
    terms = {t[:6] for t in terms}
    df = Counter(t for _, _, m in rows for t in m)
    n = max(1, len(rows))
    # "Amoy born", "born in Amoy", "Berlin-born": the place next to "born" decides.
    near = {w for m in re.finditer(r"([A-Z][\w'’-]+)[\s-]+born\b|\bborn\s+in\s+([A-Z][\w'’-]+)", query) for w in m.groups() if w}
    first = bool(re.search(r"\bfirst\s+(?:ever\s+)?(?:nobel|prize|award)", low))
    female = bool(re.search(r"\b(?:daughter|mother|wife|woman|her|she|female)\b", low)) and not re.search(r"\b(?:son-in-law|husband|co-laureate|her\s+father)\b", low)
    male = bool(re.search(r"\b(?:son-in-law|husband|father|he|his)\b", low)) or bool(re.search(r"\bdaughter'?s?\b.*\b(?:co-?laureate|husband|spouse)\b", low))
    earliest = min((int(z["awardYear"]) for _, ps, _ in rows for z in ps if str(z.get("awardYear", "")).isdigit()), default=0)
    partner = bool(re.search(r"\bco-?\s?(?:laureates?|recipients?|winners?)\b|\bshared\s+(?:it\s+)?with\b", low))
    partner_of: set[tuple[str, str]] = set()
    if partner:
        # "The co-laureate of X" is not X: find whom X shared the prize with.
        for p, prizes, _ in rows:
            whole = {stem(t)[:6] for t in tokenize(_en(p.get("knownName")) or _en(p.get("orgName")))}
            if len(whole) >= 2 and whole <= {t[:6] for t in q}:
                partner_of |= {(_en(z.get("category")), str(z.get("awardYear"))) for z in prizes}
    scored = []
    for p, prizes, motive in rows:
        org = _en(p.get("orgName"))
        name = org or _en(p.get("fullName")) or _en(p.get("knownName"))
        known = _en(p.get("knownName")) or name
        names = {stem(t)[:6] for t in tokenize(f"{name} {known}")}
        place = ((p.get("birth") or {}).get("place")) or {}
        place_text = " ".join(_en(place.get(k)) for k in ("city", "country", "cityNow", "countryNow"))
        places = {t for t in tokenize(place_text)}
        s = sum(math.log(1 + n / df[t]) for t in terms & motive)
        named = terms & names
        s += 2.5 * len(named) + (6.0 if org and len(names) >= 2 and names <= {t[:6] for t in q} else 0.0)
        if near:
            hit = any(w.lower() in places or any(x[:4] == w.lower()[:4] and len(x) > 4 for x in places) for w in near)
            s += 8.0 if hit else -6.0
        else:
            s += 1.5 * len({t.lower() for t in re.findall(r"[A-Z][\w-]+", query)} & places)
        ys = [str(z.get("awardYear")) for z in prizes]
        s += 4.0 * bool(years & set(ys))
        kin = re.search(r"\b(?:daughter|son|wife|husband|mother|father|son-in-law|sister|brother)\s+of\s+(.{3,60})", query)
        if kin and len(names) >= 2 and {stem(t)[:6] for t in tokenize(known)} <= {stem(t)[:6] for t in tokenize(kin.group(1))}:
            s -= 14.0  # "the daughter of X" is not X
        if partner_of:
            s += 9.0 if partner_of & {(_en(z.get("category")), str(z.get("awardYear"))) for z in prizes} else 0.0
            s -= 14.0 if len(names) >= 2 and {stem(t)[:6] for t in tokenize(known)} <= {t[:6] for t in q} else 0.0
        if first and not org:
            s += 5.0 if str(earliest) in ys else -3.0
        gender = p.get("gender")
        if gender and female:
            s += 3.0 if gender == "female" else -3.0
        if gender and male:
            s += 3.0 if gender == "male" else -3.0
        prize = min(prizes, key=lambda z: str(z.get("awardYear")))
        if not first:
            fit = lambda z: len({stem(t)[:6] for t in tokenize(_en(z.get("motivation")))} & terms) + 3 * (str(z.get("awardYear")) in years)
            prize = max(prizes, key=lambda z: (fit(z), str(z.get("awardYear"))))
        scored.append((s, p, prize))
    scored.sort(key=lambda r: -r[0])
    if not scored or scored[0][0] < min(3.0, 0.9 * math.log(1 + n)):
        return []
    top = scored[0][0]
    return [(p, z) for s, p, z in scored[:3] if s >= 0.9 * top]


# ---------------------------------------------------------------- Wikidata relations

_RELATIONS = [
    (re.compile(r"\bwho\s+(?:first\s+)?(?:named|gave\s+it)\b|\bnamed\s+by\b|\bgave\s+it\s+(?:its|the|that)\b", re.I), ("P3938", "P138")),
    (NAMESAKE_RE, ("P138",)),
    (re.compile(r"\barchitects?\b|\bdesign", re.I), ("P84", "P287", "P170")),
    (re.compile(r"\bengineers?\b", re.I), ("P631", "P84", "P287")),
    (re.compile(r"\bsculptor|\bcreator|\bartist", re.I), ("P170",)),
    (re.compile(r"\bfounde[dr]", re.I), ("P112",)),
    (re.compile(r"\bdiscover|\binvent", re.I), ("P61",)),
    (re.compile(r"\bauthor|\bwrote", re.I), ("P50",)),
]


async def related_people(fetcher: Fetcher, titles: list[str], query: str, deadline: Deadline) -> list[str]:
    """Wikipedia pages of the people who hold the asked relation to these articles."""
    props = next((p for pat, p in _RELATIONS if pat.search(query)), ())
    titles = list(dict.fromkeys(titles))[:4]
    if not props or not titles or deadline.remaining() < 2.5:
        return []
    api = "https://www.wikidata.org/w/api.php?"
    data = await _json(fetcher, api + urlencode({"action": "wbgetentities", "sites": "enwiki", "titles": "|".join(titles), "props": "claims|sitelinks", "sitefilter": "enwiki", "format": "json"}), deadline)
    by_title: dict[str, dict[str, Any]] = {}
    for e in ((data or {}).get("entities") or {}).values():
        if isinstance(e, dict) and e.get("claims"):
            by_title[((e.get("sitelinks") or {}).get("enwiki") or {}).get("title", "")] = e
    ids: list[str] = []
    for t in titles:
        claims = (by_title.get(t.replace("_", " ")) or {}).get("claims") or {}
        for prop in props:
            found = [((c.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {} for c in claims.get(prop) or [] if c.get("rank") != "deprecated"]
            ids += [v["id"] for v in found if isinstance(v, dict) and v.get("id") and v["id"] not in ids]
            if found:
                break
    if not ids:
        return []
    more = await _json(fetcher, api + urlencode({"action": "wbgetentities", "ids": "|".join(ids[:6]), "props": "claims|sitelinks", "sitefilter": "enwiki", "format": "json"}), deadline)
    ents = (more or {}).get("entities") or {}
    out: list[str] = []
    for i in ids[:6]:
        e = ents.get(i) or {}
        kinds = {(((c.get("mainsnak") or {}).get("datavalue") or {}).get("value") or {}).get("id") for c in (e.get("claims") or {}).get("P31") or []}
        title = ((e.get("sitelinks") or {}).get("enwiki") or {}).get("title")
        if title and "Q5" in kinds:
            out.append("https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"), safe="/:()',!*~-._"))
    return out[:3]


# ---------------------------------------------------------------- IANA registries

class IanaRegistries:
    def __init__(self, fetcher: Fetcher) -> None:
        self.fetcher = fetcher
        self._slugs: list[str] = []

    async def find(self, query: str, deadline: Deadline) -> list[str]:
        if not re.search(r"\bIANA\b", query):
            return []
        if not self._slugs:
            res = await self.fetcher.get("https://www.iana.org/protocols", deadline=deadline, allow_js=False)
            self._slugs = list(dict.fromkeys(re.findall(r"/assignments/([a-z0-9][a-z0-9.+-]*)", res.body or "")))
        q = [stem(t) for t in tokenize(query.replace("-", " "))]
        slug = best_slug(self._slugs, q)
        if not slug:
            # Registry addresses are their names: "HTTP status code registry" -> http-status-codes.
            m = re.search(r"\bIANA(?:['’]s)?\s+(.{3,60}?)\s+registry\b", query, re.I)
            if not m:
                return []
            slug = re.sub(r"[^a-z0-9]+", "-", m.group(1).lower()).strip("-")
            slug += "" if slug.endswith("s") else "s"
            probe = await self.fetcher.get(f"https://www.iana.org/assignments/{slug}", deadline=deadline, allow_js=False)
            if probe.status_code != 200:
                return []
        return [f"https://www.iana.org/assignments/{slug}"]


def best_slug(slugs: list[str], q: list[str]) -> str:
    best, best_key = "", (0.0, 0)
    have = set(q)
    for s in slugs:
        words = [stem(t) for t in tokenize(s.replace("-", " "))]
        if not words or not set(words) <= have:
            continue
        at = min(q.index(w) for w in words)
        key = (len(set(words)), -at)
        if key > best_key:
            best, best_key = s, key
    return best if best_key[0] >= 2 else ""


# ---------------------------------------------------------------- Python enhancement proposals

PEP_QUERY_RE = re.compile(r"\bPEPs?\b|\benhancement\s+proposals?\b|\bPython\b.*\bproposals?\b|\b(?:accepted|rejected|final)\s+Python\b", re.I)


class PepIndex:
    """The published list of proposals; a question that describes one is matched to its title."""

    def __init__(self, fetcher: Fetcher) -> None:
        self.fetcher = fetcher
        self._items: list[dict[str, Any]] = []

    async def find(self, query: str, deadline: Deadline) -> list[str]:
        if not PEP_QUERY_RE.search(query) or not re.search(r"\bPython\b|\bPEPs?\b", query):
            return []
        if not self._items:
            data = await _json(self.fetcher, "https://peps.python.org/api/peps.json", deadline)
            self._items = [v for v in (data or {}).values() if isinstance(v, dict) and v.get("title")] if isinstance(data, dict) else []
        n = best_pep(self._items, query)
        return [f"https://peps.python.org/pep-{n:04d}/"] if n else []


_PEP_NOISE = {stem(w) for w in "python pep proposal enhancement accepted final rejected standard version runtime change make first earlier future table module use using support list".split()}


def best_pep(items: list[dict[str, Any]], query: str) -> int:
    def words(text: str) -> set[str]:
        out: set[str] = set()
        for t in tokenize(text.replace("-", " ")):
            w = stem(t)
            out.add("generic" if w.startswith("generic") else "remov" if w.startswith("remov") else w)
        return out

    q = words(query)
    rows = [(i, words(str(i.get("title") or ""))) for i in items]
    df = Counter(w for _, ws in rows for w in ws)
    n = max(1, len(rows))
    best, best_s, second = 0, 0.0, 0.0
    for i, ws in rows:
        hit = ws & q
        joined = re.sub(r"[^a-z]", "", str(i.get("title") or "").lower())
        if len(joined) >= 8 and joined in query.lower():
            hit = set(ws)  # "dataclasses" for "Data Classes"
        strong = hit - _PEP_NOISE
        if not strong:
            continue
        s = sum((math.log(1 + n / df[w])) * (0.35 if w in _PEP_NOISE else 1.0) for w in hit)
        s *= (len(hit) / len(ws)) ** 0.5
        status = str(i.get("status") or "").lower()
        if status in ("rejected", "withdrawn", "deferred", "superseded") and "reject" not in query.lower():
            s *= 0.5
        elif status == "draft" and re.search(r"\baccepted|\bfinal", query, re.I):
            s *= 0.5
        if s > best_s:
            best, best_s, second = int(i.get("number") or 0), s, best_s
        elif s > second:
            second = s
    # A title that merely shares one word with the question is no match.
    return best if best_s >= 0.6 * math.log(1 + n) and best_s >= 1.05 * second else 0


# ---------------------------------------------------------------- PostgreSQL manual

async def postgres_manual(fetcher: Fetcher, query: str, deadline: Deadline) -> list[str]:
    """The manual page for a topic, in the version the question names."""
    m = re.search(r"\bpostgres(?:ql)?\b(?:\s+(?:version\s+)?(\d{1,2}(?:\.\d)?))?", query, re.I)
    if not m or re.search(r"\breleas(?:e|es|ed)\b", query, re.I):
        return []
    ver = m.group(1) or "current"
    base = f"https://www.postgresql.org/docs/{ver}/"
    drop = {stem(w) for w in "postgresql postgres manual documentation docs official table column row version size byte value list".split()} | {ver}
    q = [stem(t) for t in tokenize(query)]
    want = [t for t in q if t not in drop]
    pages = await asyncio.gather(*(fetcher.get(base + p, deadline=deadline, allow_js=False) for p in ("index.html", "datatype.html", "bookindex.html")))
    best: list[tuple[float, str]] = []
    for res in pages:
        for href, text in re.findall(r"""<a\s[^>]*href=["']([a-z0-9-]+\.html)(?:#[^"']*)?["'][^>]*>(.*?)</a>""", res.body or "", re.S):
            label = [stem(t) for t in tokenize(re.sub(r"<[^>]+>|&\w+;", " ", text)) if not t.isdigit()]
            hits = [t for t in label if t in want]
            if hits:
                best.append((len(set(hits)) ** 2 / len(label) + (0.5 if label == want[: len(label)] else 0.0), base + href))
    best.sort(key=lambda r: -r[0])
    return [best[0][1]] if best and best[0][0] >= 1.0 else []


# ---------------------------------------------------------------- vendor documentation, per role

_ROLE_CLASSES = {
    "finance": {"finance", "financial", "cfo", "accounting", "accountant", "budget", "procurement", "buyer", "purchasing", "controller"},
    "engineering": {"engineering", "engineer", "developer", "devops", "sre", "operations", "ops", "technical", "platform", "cto"},
    "security": {"security", "ciso", "compliance", "privacy", "infosec", "risk", "audit", "auditor"},
}
ROLE_TOPICS = {"finance": "pricing free tier", "engineering": "quotas limits memory", "security": "security encryption isolation"}
ROLE_PAGE_RE = {
    "finance": re.compile(r"\bpric(?:ing|es?)\b", re.I),
    "engineering": re.compile(r"\b(?:quotas?|limits?)\b", re.I),
    "security": re.compile(r"\b(?:security|securing|encrypt\w*|isolation)\b", re.I),
}
_REVIEW_WORDS_RE = re.compile(r"\b(?:launch|production|readiness|cross-functional|reviews?|evidence|assessment|evaluation|search)\b[-\s]*", re.I)

# Where a product keeps its price list, its limits and its security design.
_PRODUCT_DOCS: list[tuple[re.Pattern[str], dict[str, list[str]]]] = [
    (re.compile(r"\bcloudflare\s+workers?\b", re.I), {
        "finance": ["https://developers.cloudflare.com/workers/platform/pricing/"],
        "engineering": ["https://developers.cloudflare.com/workers/platform/limits/"],
        "security": ["https://developers.cloudflare.com/workers/reference/security-model/"],
    }),
    (re.compile(r"\b(?:aws|amazon)\s+lambda\b", re.I), {
        "finance": ["https://aws.amazon.com/lambda/pricing/"],
        "engineering": ["https://docs.aws.amazon.com/lambda/latest/dg/configuration-memory.html", "https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html"],
        "security": ["https://docs.aws.amazon.com/lambda/latest/dg/security-encryption-at-rest.html", "https://docs.aws.amazon.com/lambda/latest/dg/configuration-envvars-encryption.html"],
    }),
    (re.compile(r"\bcloud\s+run\b", re.I), {
        "finance": ["https://cloud.google.com/run/pricing"],
        "engineering": ["https://docs.cloud.google.com/run/docs/configuring/services/memory-limits", "https://docs.cloud.google.com/run/quotas"],
        "security": ["https://docs.cloud.google.com/run/docs/securing/security"],
    }),
]


def role_class(role: str | None) -> str:
    words = set(re.findall(r"[a-z]+", (role or "").lower()))
    return next((c for c, names in _ROLE_CLASSES.items() if words & names), "")


def product_docs(query: str, role: str | None) -> list[str]:
    kind = role_class(role)
    return next((list(docs[kind]) for pat, docs in _PRODUCT_DOCS if pat.search(query)), []) if kind else []


def role_search(query: str, role: str | None) -> str:
    """The same topic, asked the way this role would ask it."""
    kind = role_class(role)
    topic = " ".join(_REVIEW_WORDS_RE.sub(" ", query).split())
    return f"{topic} {ROLE_TOPICS[kind]}" if kind and topic else ""


def vendor_price_pages(query: str) -> list[str]:
    """AWS and Google Cloud publish every product's prices at the same kind of address."""
    out = []
    if m := re.search(r"\b(?:AWS|Amazon)\s+([A-Z][\w-]*(?:\s+[A-Z][\w-]*)?)", query):
        out.append(f"https://aws.amazon.com/{'-'.join(m.group(1).lower().split())}/pricing/")
    if m := re.search(r"\bGoogle\s+(?:Cloud\s+)?([A-Z][\w-]*(?:\s+[A-Z][\w-]*)?)", query):
        out.append(f"https://cloud.google.com/{'-'.join(m.group(1).lower().split())}/pricing")
    return out


# Language and protocol references with one published address per subject.
_GIT_WORDS = {"reference", "documentation", "docs", "manual", "official", "config", "configuration", "repository", "version", "release", "branch", "worktrees"}


def manual_pages(query: str) -> list[str]:
    """The reference page a documentation question names: the Go specification, git-rebase, CSS Grid Level 2."""
    if re.search(r"\breleas(?:e|es|ed)\b|\bdownload|\bhistory\b", query, re.I):
        return []
    if re.search(r"\bGo(?:lang)?\b.*\b(?:language\s+)?spec(?:ification)?\b", query):
        return ["https://go.dev/ref/spec"]
    if m := re.search(r"\bgit[\s-]+([a-z]+(?:-[a-z]+)*)\b", query):
        if m.group(1) not in _GIT_WORDS:
            return [f"https://git-scm.com/docs/git-{m.group(1)}"]
    if re.search(r"\bDockerfile\b", query) and re.search(r"\b(?:reference|instruction|docs?|documentation|official)\b", query, re.I):
        return ["https://docs.docker.com/reference/dockerfile/"]
    if re.search(r"\bcgroups?\s*-?v2\b|\bcontrol\s+groups?\s+v(?:ersion\s+)?2\b", query, re.I) and re.search(r"\b(?:kernel|linux|docs?|documentation|admin)\b", query, re.I):
        return ["https://docs.kernel.org/admin-guide/cgroup-v2.html"]
    if m := re.search(r"\bCSS\s+((?:[A-Z][a-z]+\s+){1,3}?)(?:Layout\s+)?(?:Module\s+)?Level\s+(\d)\b", query):
        return [f"https://www.w3.org/TR/css-{'-'.join(m.group(1).lower().split())}-{m.group(2)}/"]
    return []


async def ecma_chapter(fetcher: Fetcher, query: str, deadline: Deadline) -> list[str]:
    """The chapter of the ECMAScript standard that defines what the question names."""
    if not re.search(r"\b(?:ECMAScript|ECMA-?262|TC39)\b", query, re.I) or re.search(r"\bproposals?\b", query, re.I):
        return []
    base = "https://tc39.es/ecma262/multipage/"
    res = await fetcher.get(base, deadline=deadline, allow_js=False)
    names = {t.lower() for t in re.findall(r"[A-Za-z]\w*(?:\.\w+)+", query)}
    want = {stem(t) for t in tokenize(query)} - {stem(w) for w in "tc39 ecmascript ecma official specification standard abstract operation language javascript".split()}
    score: Counter[str] = Counter()
    for href, text in re.findall(r"""<a\s[^>]*href=["']?([a-z][a-z0-9-]*\.html)(?:#[^"'\s>]*)?["']?[^>]*>(.*?)</a>""", res.body or "", re.S):
        label = html.unescape(re.sub(r"<[^>]+>", "", text)).strip()
        bare = re.sub(r"^[\d.A-Z]*\d[\d.]*\s+", "", label)
        if re.sub(r"\s*\(.*$", "", bare).strip().lower() in names:
            score[href] += 10
        words = {stem(t) for t in tokenize(bare)}
        if words and words <= want:
            score[href] += 2 * len(words)
    best = score.most_common(1)
    return [base + best[0][0]] if best and best[0][1] >= 4 else []


# NASA's crewed programmes and the article that lists their flights with what each one did.
_PROGRAMMES = [
    (re.compile(r"\bApollo\b"), "List_of_Apollo_missions"),
    (re.compile(r"\bGemini\b"), "Project_Gemini"),
    (re.compile(r"\bMercury\b"), "Project_Mercury"),
    (re.compile(r"\bshuttle\b|\borbiters?\b|\bspacewalk", re.I), "List_of_Space_Shuttle_missions"),
]
_SPACEFLIGHT_RE = re.compile(r"\b(?:NASA|astronauts?|spacecraft|spacewalks?|orbiters?|crewed|lunar|space\s+shuttle|rendezvous)\b", re.I)
_FLIGHT_NAMED_RE = re.compile(r"\b(?:Apollo|Gemini)\s+(?:\d+|[IVX]+)[A-Z]?\b|\bSTS-\d+|\bMercury-[A-Z]")


def flight_lists(query: str) -> list[str]:
    """Where to look when a question describes a flight ("first crewed lunar orbit") without naming it."""
    if not _SPACEFLIGHT_RE.search(query) or _FLIGHT_NAMED_RE.search(query):
        return []
    return [f"https://en.wikipedia.org/wiki/{t}" for pat, t in _PROGRAMMES if pat.search(query)][:3]


def same_page_key(url: str) -> str:
    """One key for the mobile, desktop and percent-encoded address of a page."""
    p = urlparse(url)
    host = (p.hostname or "").replace(".m.wikipedia.org", ".wikipedia.org").removeprefix("www.")
    return f"{host}{unquote(p.path).rstrip('/')}" + (f"?{p.query}" if p.query and "wikipedia.org" not in host and "iana.org" not in host else "")
