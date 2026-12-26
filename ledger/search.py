"""SERP result unpacking and optional open-web search fallback via ddgs."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs, quote, urljoin, urlparse

import httpx
from lxml import html as lxml_html

from .config import Settings, _origin_of
from .discover import normalize_url
from .extract import _is_official_page, compute_slice_id, normalize_text
from .fresh import extract_date, extract_version, is_future_date
from .models import Block, PageRecord

_HTTP_SCHEMES = ("http://", "https://")
_EMPTY_HTML = "<html><body></body></html>"
_WORD_RE = re.compile(r"[a-z0-9]+")
_CONTAINER_TAGS = {"li", "article", "section", "tr", "div"}
_RESULT_CLASS_RE = re.compile(r"\b(?:result|item|entry|hit|card|serp|listing)\b", re.I)
_SEARCH_PATH_RE = re.compile(r"^/(?:search|results)?/?$", re.I)
_CASE_CITE_RE = re.compile(
    r"([A-Z][A-Za-z.'\-]+(?:\s+[A-Z][A-Za-z.'\-]+){0,2}\s+v\.\s+[A-Z][A-Za-z.'\-]+(?:\s+[A-Z][A-Za-z.'\-]+){0,2})"
    r"[^0-9]{0,12}(\d+\s+(?:F\.(?:2d|3d|4th)|F\.\s*Supp\.?(?:\s*[23]d)?|U\.S\.)\s+\d+)",
    re.I,
)
_INLINE_URL_RE = re.compile(r"https?://\S+", re.I)

_ROLE_WEB_TERMS: dict[str, str] = {
    "finance": "pricing billing cost",
    "sales": "pricing seats plan",
    "engineering": "limits memory cpu runtime",
    "developer": "limits api docs runtime",
    "security": "security model",
    "legal": "opinion holding court",
}

_SERP_ROLE_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "in", "is", "it", "of", "on", "or", "that", "the", "this", "to", "up", "with",
}
_SERP_GENERIC_PERSONA_NOUNS = {
    "planner", "official", "coordinator", "setting", "large", "small",
    "local", "person", "user", "agent", "manager", "lead", "team",
}
_SERP_ROLE_HINTS: dict[str, tuple[str, ...]] = {
    "disaster": ("emergency",),
    "relief": ("emergency",),
    "festival": ("outdoor", "event"),
    "cooking": ("culinary", "class"),
    "course": ("culinary", "class"),
    "community": ("class",),
}
_ROLE_PATH_HINTS: dict[str, tuple[str, ...]] = {
    "finance": ("pricing", "billing", "plans"),
    "sales": ("pricing", "plans", "enterprise"),
    "engineering": ("limits", "runtime", "reference"),
    "developer": ("limits", "docs", "api", "reference"),
    "security": ("security-model", "security"),
    "legal": ("static.case.law", "govinfo.gov", "uscourts.gov", "law.cornell.edu", "app.midpage.ai/document/"),
}
_PRIMARY_LEGAL_HOSTS = ("static.case.law", "www.govinfo.gov", "www.cafc.uscourts.gov", "law.cornell.edu", "cases.justia.com", "app.midpage.ai")
_REPORTER_SLUGS: dict[str, str] = {
    "f.3d": "f3d",
    "f.2d": "f2d",
    "f.4th": "f4th",
    "u.s.": "us",
    "f.supp.2d": "f-supp-2d",
    "f.supp.3d": "f-supp-3d",
    "f.supp.": "f-supp",
    "f.supp": "f-supp",
}
_WIKI_FILLER_RE = re.compile(
    r"\b(?:explorer\s+who\s+gave\s+(?:his|her|their)\s+name\s+to\s+the|the\s+person\s+whom\s+the|located\s+entirely\s+within|is\s+named\s+after|named\s+after|what\s+is|how\s+old\s+was|when\s+was|born|namesake)\b",
    re.I,
)
_BLOCKED_OR_SECONDARY_HOSTS = (
    "vlex.com",
    "law.justia.com",
    "caselaw.findlaw.com",
    "openjurist.org",
    "courtlistener.com",
    "nortontooby.com",
    "srvrlss.io",
    "shattered.io",
    "llms.free",
    "markaicode.com",
    "medium.com",
    "reddit.com",
    "chegg.com",
    "udemy.com",
    "youtube.com",
    "pdfcoffee.com",
)
_SEC_QUERY_RE = re.compile(
    r"\b(?:10-K|10-Q|8-K|Form\s+10|SEC\s+filing|Consolidated\s+Balance\s+Sheets?|Consolidated\s+Statements?\s+of\s+Financial\s+Position)\b",
    re.I,
)
_ACL_VENUE_RE = re.compile(r"\b(ACL|EMNLP|NAACL|EACL|COLING)\b")
_ACL_TOPIC_RE = re.compile(r"\b(?:proceedings|front\s+matter|accepted\s+papers|main\s+conference|anthology)\b", re.I)
_SEC_UA = "LedgerSearchEngine/1.0 (ledger-contact@quantyx.dev)"


@dataclass
class SearchCandidate:
    """Single unpacked search result from a SERP or open-web search."""

    url: str
    title: str
    snippet: str
    date: str | None = None
    rank_pos: int = 0


def _is_serp_self_link(abs_url: str, serp_origin: str | None) -> bool:
    parsed = urlparse(abs_url)
    origin = _origin_of(abs_url)
    if not serp_origin or origin != serp_origin:
        return False
    qs = parse_qs(parsed.query)
    if any(k in qs for k in ("q", "query", "search", "page", "p")):
        return True
    if _SEARCH_PATH_RE.match(parsed.path or "/"):
        return True
    return False


def _closest_result_container(
    a_el: lxml_html.HtmlElement,
    serp_origin: str | None,
) -> lxml_html.HtmlElement:
    """Walk up to the tightest container holding this single search result."""
    best: lxml_html.HtmlElement = a_el
    cur = a_el.getparent()
    while cur is not None:
        if isinstance(cur.tag, str):
            tag = cur.tag.lower()
            if tag in ("body", "html", "main"):
                break
            if tag in _CONTAINER_TAGS:
                hrefs = cur.xpath(".//a[@href]/@href")
                ext_urls = {
                    normalize_url(h)
                    for h in hrefs
                    if h.startswith(("http://", "https://"))
                    and not _is_serp_self_link(h, serp_origin)
                }
                if len(ext_urls) <= 3:
                    best = cur
                    cls = cur.get("class") or ""
                    if tag in ("li", "article") or _RESULT_CLASS_RE.search(cls):
                        break
                else:
                    break
        cur = cur.getparent()
    return best


def _clean_title(raw_title: str, fallback_url: str) -> str:
    cleaned = _INLINE_URL_RE.sub(" ", raw_title or "")
    cleaned = normalize_text(cleaned)
    return cleaned[:200] if cleaned else fallback_url


def _clean_snippet(raw_text: str, title: str) -> str:
    cleaned = _INLINE_URL_RE.sub(" ", raw_text or "")
    cleaned = normalize_text(cleaned)
    if title and cleaned.startswith(title) and len(cleaned) > len(title) + 12:
        cleaned = cleaned[len(title):].lstrip(" -—:|·•")
    return cleaned[:600]


def parse_serp_results(raw_html: str, serp_url: str) -> list[SearchCandidate]:
    """Extract individual result items from an HTML search results page (SERP)."""
    if not raw_html or not raw_html.strip():
        return []
    try:
        tree = lxml_html.fromstring(raw_html)
    except Exception:
        return []

    serp_origin = _origin_of(serp_url)
    candidates: list[SearchCandidate] = []
    seen_urls: set[str] = set()

    for a in tree.xpath("//a[@href]"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        abs_url = urljoin(serp_url, href)
        parsed = urlparse(abs_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            continue
        if _is_serp_self_link(abs_url, serp_origin):
            continue

        norm = normalize_url(abs_url)
        if norm in seen_urls:
            continue

        is_external = bool(serp_origin and _origin_of(norm) != serp_origin)
        container = _closest_result_container(a, serp_origin)
        if not is_external:
            # Only accept same-origin links when nested inside an explicit result container
            in_result = False
            cur = a.getparent()
            while cur is not None and isinstance(cur.tag, str) and cur.tag.lower() not in ("body", "html"):
                cls = cur.get("class") or ""
                if cur.tag.lower() in ("li", "article") or _RESULT_CLASS_RE.search(cls):
                    in_result = True
                    break
                cur = cur.getparent()
            if not in_result:
                continue

        container_text = normalize_text(container.text_content() or "")
        anchor_text = normalize_text(a.text_content() or "")
        if not anchor_text and not container_text:
            continue

        title = _clean_title(anchor_text, norm)
        # Skip raw URL-only anchor if a heading exists inside the container
        if title == norm or title.startswith(("http://", "https://")):
            headings = container.xpath(".//h1|.//h2|.//h3|.//h4")
            for h in headings:
                ht = _clean_title(h.text_content() or "", "")
                if ht and not ht.startswith(("http://", "https://")):
                    title = ht
                    break

        date = extract_date(container_text) or extract_date(title)
        snippet = _clean_snippet(container_text, title) or title

        seen_urls.add(norm)
        candidates.append(
            SearchCandidate(
                url=norm,
                title=title,
                snippet=snippet,
                date=date,
                rank_pos=len(candidates),
            )
        )

    return candidates


_COMMERCIAL_TERMS_RE = re.compile(r"\b(?:paid|free|plan|plans|pricing|cost|price|tier|tiers)\b", re.I)


def build_web_queries(query: str, role: str | None = None) -> list[str]:
    """Build prioritized open-web search queries with role and legal-citation hints."""
    q = " ".join((query or "").split()).strip()
    if not q:
        return []
    queries: list[str] = []

    def _add(item: str) -> None:
        norm = " ".join(item.split()).strip()
        if norm and norm.lower() not in {x.lower() for x in queries}:
            queries.append(norm)

    # Legal citation detection: prioritize full-text opinion pages
    m_case = _CASE_CITE_RE.search(q)
    if m_case:
        short_case = f"{m_case.group(1).strip()} {m_case.group(2).strip()}"
        _add(f"{short_case} opinion text")
        _add(f"{short_case} full text")

    r_low = (role or "").strip().lower()
    if r_low and r_low != "anonymous":
        if r_low in ("security", "engineering", "developer"):
            core_q = " ".join(_COMMERCIAL_TERMS_RE.sub(" ", q).split()).strip() or q
            extra = _ROLE_WEB_TERMS.get(r_low, r_low)
            _add(f"{core_q} {extra}")
            _add(f"{q} {extra}")
        else:
            extra = _ROLE_WEB_TERMS.get(r_low)
            if extra:
                _add(f"{q} {extra}")
            else:
                _add(f"{q} {role}")

    _add(q)
    return queries


def build_role_serp_query(query: str, role: str | None = None) -> str | None:
    """Build a role-expanded query for benchmark SERP endpoints."""
    q = " ".join((query or "").split()).strip()
    if not q or not role or not role.strip():
        return None
    r_low = role.strip().lower()
    if r_low == "anonymous":
        return None

    q_words = set(re.findall(r"[a-z0-9]+", q.lower()))
    extra_terms: list[str] = []

    def _add_term(term: str) -> None:
        t = term.strip().lower()
        if t and t not in q_words and t not in extra_terms:
            extra_terms.append(t)

    preset = _ROLE_WEB_TERMS.get(r_low)
    if preset:
        for tok in re.findall(r"[a-z0-9]+", preset.lower()):
            _add_term(tok)
    else:
        role_toks = re.findall(r"[a-z0-9]+", r_low)
        non_stop = [t for t in role_toks if t not in _SERP_ROLE_STOPWORDS and len(t) > 1]
        filtered = [t for t in non_stop if t not in _SERP_GENERIC_PERSONA_NOUNS]
        chosen = filtered[:4] if len(filtered) >= 2 else non_stop[:4]
        for tok in chosen:
            _add_term(tok)
        hint_added = 0
        for tok in chosen:
            hints = _SERP_ROLE_HINTS.get(tok)
            if not hints:
                continue
            for h in hints:
                if hint_added >= 2:
                    break
                before = len(extra_terms)
                _add_term(h)
                if len(extra_terms) > before:
                    hint_added += 1
            if hint_added >= 2:
                break

    if not extra_terms:
        return None
    return f"{q} {' '.join(extra_terms)}"


def _extract_sec_entity(query: str) -> str:
    """Extract likely company name from a SEC filing query (possessive or plain)."""
    q = query or ""
    cleaned_q = re.sub(
        r"\b(?:Consolidated\s+Balance\s+Sheets?|Consolidated\s+Statements?\s+of\s+Financial\s+Position|Form\s+10-[KQ]|Balance\s+Sheets?)\s+(?:in|of|for)\s+",
        " ",
        q,
        flags=re.I,
    )
    cleaned_q = re.sub(r"^\s*(?:Per|From|In)\s+(?:the\s+)?", "", cleaned_q, flags=re.I)
    m_ent = re.search(
        r"([A-Za-z0-9&.,\-\s]{2,55}?)(?:(?:'s|\u2019s)\s+)?\s*(?:FY\s*20\d{2}|20\d{2}\s+Form\s+10|Form\s+10-[KQ])",
        cleaned_q,
        re.I,
    )
    if m_ent:
        ent = m_ent.group(1)
    else:
        ent = re.sub(
            r"\b(?:FY\s*20\d{2}|20\d{2}|Form|10-K|10-Q|8-K|SEC|Consolidated|Balance|Sheets?|Statements?|of|Financial|Position|Total|Assets|Net|Property|Plant|Equipment|Merchandise|Inventories|Current|Give|What|was|were|in|millions|dollars|as|of|and|for)\b",
            " ",
            cleaned_q,
            flags=re.I,
        )
    ent = re.sub(
        r"\b(?:Per|From|In|The|Company|Corporation|Corp\.?|Inc\.?|Co\.?|LLC|Ltd\.?)\b",
        " ",
        ent,
        flags=re.I,
    )
    ent = re.sub(r"[^A-Za-z0-9\s&]", " ", ent)
    words = [w for w in ent.split() if len(w) > 1]
    return " ".join(words[:3]).strip()


def _extract_case_parties(case_name: str) -> list[str]:
    parts = re.split(r"\s+v\.\s+", case_name, maxsplit=1, flags=re.I)
    out: list[str] = []
    for part in parts:
        toks = [t for t in _WORD_RE.findall(part.lower()) if len(t) >= 3 and t not in ("inc", "corp", "llc", "ltd", "the")]
        if toks:
            out.append(toks[0])
    return out


def _search_caselaw(query: str) -> list[SearchCandidate]:
    """Resolve official federal/US reporter opinions from Harvard Caselaw Access Project."""
    m_case = _CASE_CITE_RE.search(query or "")
    if not m_case:
        return []
    case_name = " ".join(m_case.group(1).split()).strip()
    citation = " ".join(m_case.group(2).split()).strip()
    m_parts = re.fullmatch(
        r"(\d+)\s+(F\.\s*(?:2d|3d|4th|Supp\.?\s*(?:[23]d)?)|U\.S\.)\s+(\d+)",
        citation,
        re.I,
    )
    if not m_parts:
        return []
    vol, rep_raw, page_num = m_parts.group(1), re.sub(r"\s+", "", m_parts.group(2).lower()), int(m_parts.group(3))
    slug = _REPORTER_SLUGS.get(rep_raw)
    if not slug:
        return []
    parties = _extract_case_parties(case_name)
    m_yr = re.search(r"\b(19\d{2}|20\d{2})\b", query or "")
    date_str = f"{m_yr.group(1)}-01-01" if m_yr else None

    for seq in ("01", "02"):
        url = f"https://static.case.law/{slug}/{vol}/html/{page_num:04d}-{seq}.html"
        try:
            resp = httpx.get(url, headers={"User-Agent": _SEC_UA}, timeout=6.0)
        except Exception:
            continue
        if resp.status_code != 200 or not resp.text:
            continue
        low_txt = resp.text[:6000].lower()
        if parties and not any(p in low_txt for p in parties):
            continue
        return [
            SearchCandidate(
                url=url,
                title=f"{case_name}, {citation}",
                snippet=f"Official reporter opinion text from Caselaw Access Project ({citation}).",
                date=date_str,
                rank_pos=0,
            )
        ]
    return []


def _search_wikipedia(query: str) -> list[SearchCandidate]:
    """Query the public English Wikipedia search API for encyclopedic factual queries."""
    q = " ".join((query or "").split()).strip()
    if not q:
        return []
    compact = " ".join(_WIKI_FILLER_RE.sub(" ", q).split()).strip()
    search_q = compact if (len(q.split()) > 6 and len(compact.split()) >= 2) else q
    try:
        resp = httpx.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "list": "search",
                "srsearch": search_q,
                "format": "json",
                "srlimit": 3,
            },
            headers={"User-Agent": _SEC_UA},
            timeout=5.0,
        )
        if resp.status_code != 200:
            return []
        items = resp.json().get("query", {}).get("search", [])
    except Exception:
        return []

    out: list[SearchCandidate] = []
    for idx, item in enumerate(items[:3]):
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        snip_raw = re.sub(r"<[^>]+>", " ", str(item.get("snippet") or ""))
        snip = normalize_text(snip_raw) or title
        url = f"https://en.wikipedia.org/wiki/{quote(title.replace(' ', '_'), safe='/:()%')}"
        out.append(
            SearchCandidate(
                url=url,
                title=f"{title} - Wikipedia",
                snippet=snip[:600],
                date=None,
                rank_pos=idx,
            )
        )
    return out


def _search_sec_edgar(query: str) -> list[SearchCandidate]:
    """Discover official SEC EDGAR filings via the public EFTS search-index API."""
    if not _SEC_QUERY_RE.search(query or ""):
        return []
    m_form = re.search(r"\b(10-K|10-Q|8-K)\b", query, re.I)
    form = m_form.group(1).upper() if m_form else "10-K"
    m_fy = re.search(r"\bFY\s*(20\d{2})\b", query, re.I) or re.search(r"\b(20\d{2})\b", query)
    if not m_fy:
        return []
    yr = int(m_fy.group(1))
    entity = _extract_sec_entity(query)
    if not entity:
        return []
    stmt_q = (
        "Consolidated Statements of Financial Position"
        if re.search(r"financial\s+position", query, re.I)
        else "Consolidated Balance Sheets"
    )
    def _run_efts(q_text: str) -> list[dict[str, Any]]:
        params: dict[str, str] = {
            "entityName": entity,
            "forms": form,
            "dateRange": "custom",
            "startdt": f"{yr}-01-01",
            "enddt": f"{yr + 1}-06-30",
        }
        if q_text:
            params["q"] = q_text
        try:
            resp = httpx.get(
                "https://efts.sec.gov/LATEST/search-index",
                params=params,
                headers={"User-Agent": _SEC_UA},
                timeout=8.0,
            )
            if resp.status_code != 200:
                return []
            return list(resp.json().get("hits", {}).get("hits", []))
        except Exception:
            return []

    hits = _run_efts(stmt_q)
    if not hits:
        hits = _run_efts("")
    if not hits:
        return []

    query_low = (query or "").lower()
    ent_low = entity.lower()
    scored_hits: list[tuple[int, int, int, SearchCandidate]] = []
    for idx, h in enumerate(hits[:12]):
        src = h.get("_source") or {}
        ciks = src.get("ciks") or []
        adsh = str(src.get("adsh") or "").strip()
        hid = str(h.get("_id") or "")
        if not ciks or not adsh or ":" not in hid:
            continue
        filename = hid.split(":", 1)[1].strip()
        try:
            cik_num = int(str(ciks[0]))
        except ValueError:
            continue
        url = f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{adsh.replace('-', '')}/{filename}"
        period = str(src.get("period_ending") or "")
        file_date = str(src.get("file_date") or "") or None
        names = src.get("display_names") or [entity]
        disp = str(names[0])
        disp_low = disp.lower()
        title = f"{disp} Form {form} ({period or yr})"
        fn_low = filename.lower()
        exact_fy_miss = 0 if (period.startswith(str(yr)) or f"{yr}x10k" in fn_low or f"a{yr}" in fn_low or f"-{yr}" in fn_low) else 1
        entity_miss = 0 if disp_low.startswith(ent_low) else 1
        if any(bad in disp_low and bad not in query_low for bad in ("reit", "hospitality", "isports", "trust")):
            entity_miss += 1
        scored_hits.append(
            (
                exact_fy_miss,
                entity_miss,
                idx,
                SearchCandidate(
                    url=url,
                    title=title[:200],
                    snippet=f"Official SEC EDGAR Form {form} filing for period ending {period or yr}, filed {file_date or 'unknown'}.",
                    date=file_date,
                    rank_pos=idx,
                ),
            )
        )
    scored_hits.sort(key=lambda x: (x[0], x[1], x[2]))
    exact_matches = [c for fy_m, ent_m, _, c in scored_hits if fy_m == 0 and ent_m == 0]
    if exact_matches:
        return exact_matches[:1]
    return [c for _, _, _, c in scored_hits[:2]]


def _search_acl_anthology(query: str) -> list[SearchCandidate]:
    """Discover the latest two proceedings front-matter PDFs from ACL Anthology."""
    m_venue = _ACL_VENUE_RE.search(query or "")
    if not m_venue or not _ACL_TOPIC_RE.search(query or ""):
        return []
    venue = m_venue.group(1).lower()
    try:
        resp = httpx.get(
            f"https://aclanthology.org/venues/{venue}/",
            headers={"User-Agent": _SEC_UA},
            follow_redirects=True,
            timeout=8.0,
        )
        if resp.status_code != 200:
            return []
        years = sorted(set(re.findall(rf"/events/{venue}-(\d{{4}})/?", resp.text)), reverse=True)
    except Exception:
        return []
    if not years:
        return []

    explicit_years = [y for y in re.findall(r"\b(20\d{2})\b", query) if y in years]
    target_years = explicit_years[:2] if len(explicit_years) >= 2 else years[:2]

    out: list[SearchCandidate] = []
    for idx, yr in enumerate(target_years):
        if venue == "emnlp":
            pdf_url = f"https://aclanthology.org/{yr}.{venue}-main.0.pdf"
        else:
            pdf_url = f"https://aclanthology.org/{yr}.{venue}-long.0.pdf"
        # Only probe event page for venues whose volume naming varies (non-ACL/EMNLP)
        if venue not in ("acl", "emnlp"):
            try:
                ev_resp = httpx.get(
                    f"https://aclanthology.org/events/{venue}-{yr}/",
                    headers={"User-Agent": _SEC_UA},
                    follow_redirects=True,
                    timeout=4.0,
                )
                if ev_resp.status_code == 200:
                    m_pdf = re.search(rf"/{yr}\.{venue}-(?:long|main)\.0/?", ev_resp.text)
                    if m_pdf:
                        vol_slug = m_pdf.group(0).strip("/")
                        pdf_url = f"https://aclanthology.org/{vol_slug}.pdf"
            except Exception:
                pass
        out.append(
            SearchCandidate(
                url=pdf_url,
                title=f"{venue.upper()} {yr} Main Conference Proceedings Front Matter",
                snippet=f"Official ACL Anthology proceedings front matter PDF for {venue.upper()} {yr}.",
                date=f"{yr}-07-01",
                rank_pos=idx,
            )
        )
    return out


def _candidate_fetch_priority(cand: SearchCandidate, role: str | None = None) -> tuple[int, int]:
    """Sort candidates so primary docs & accessible legal hosts are fetched first."""
    url_low = (cand.url or "").lower()
    parsed = urlparse(url_low)
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    r_low = (role or "").strip().lower()

    # Demote generic Midpage directory pages (e.g. /cases/nywd)
    if host == "app.midpage.ai" and path.startswith("/cases/"):
        return (3, cand.rank_pos)
    # Official reporter HTML and government court PDFs always lead legal sources
    if host in ("static.case.law", "www.govinfo.gov", "www.cafc.uscourts.gov"):
        return (-1, cand.rank_pos)
    if host == "app.midpage.ai" and path.startswith("/document/"):
        return (0, cand.rank_pos)

    is_primary_docs = (
        host.startswith(("developers.", "docs."))
        or host == "www.sec.gov"
        or host.endswith(".sec.gov")
        or host == "aclanthology.org"
        or host == "en.wikipedia.org"
    )
    is_primary_legal = (
        host in _PRIMARY_LEGAL_HOSTS
        or host.endswith(".uscourts.gov")
        or host.endswith(".gov")
    )
    is_pdf = path.endswith(".pdf")
    is_blocked_or_secondary = any(host == h or host.endswith("." + h) for h in _BLOCKED_OR_SECONDARY_HOSTS)

    hints = _ROLE_PATH_HINTS.get(r_low, ())
    if (is_primary_docs or is_primary_legal) and hints and any(h in url_low for h in hints):
        return (-1, cand.rank_pos)
    if is_primary_docs or is_primary_legal:
        return (0, cand.rank_pos)
    if is_blocked_or_secondary:
        return (3, cand.rank_pos)
    if is_pdf:
        return (2, cand.rank_pos)
    return (1, cand.rank_pos)


def web_search_ddgs(
    query: str,
    role: str | None = None,
    max_results: int = 14,
) -> list[SearchCandidate]:
    """Run clean public web search using installed ddgs package (no CAPTCHA bypass)."""
    candidates: list[SearchCandidate] = []
    seen_urls: set[str] = set()

    # Prepend authoritative structured API discoveries (SEC EDGAR EFTS, ACL Anthology, Harvard Caselaw)
    official_cands = _search_sec_edgar(query) + _search_acl_anthology(query) + _search_caselaw(query)
    for official_cand in official_cands:
        norm = normalize_url(official_cand.url)
        if norm not in seen_urls:
            seen_urls.add(norm)
            candidates.append(official_cand)
    # Return immediately when structured primary APIs already supply authoritative sources
    if official_cands:
        candidates.sort(key=lambda c: _candidate_fetch_priority(c, role))
        return candidates[:max_results]

    r_low = (role or "").strip().lower()
    if not _CASE_CITE_RE.search(query or "") and (not r_low or r_low == "anonymous"):
        for wiki_cand in _search_wikipedia(query):
            norm = normalize_url(wiki_cand.url)
            if norm not in seen_urls:
                seen_urls.add(norm)
                candidates.append(wiki_cand)

    ddgs_cls = None
    try:
        from ddgs import DDGS  # type: ignore
        ddgs_cls = DDGS
    except ImportError:
        try:
            from duckduckgo_search import DDGS  # type: ignore
            ddgs_cls = DDGS
        except ImportError:
            candidates.sort(key=lambda c: _candidate_fetch_priority(c, role))
            return candidates[:max_results]

    queries = build_web_queries(query, role)[:2]
    if not queries:
        return candidates[:max_results]

    def _run_and_merge(ddgs: Any, q_str: str, limit: int = 8) -> None:
        raw_results: list[Any] = []
        for attempt in range(2):
            try:
                raw_results = list(ddgs.text(q_str, max_results=limit))
            except Exception:
                raw_results = []
            if raw_results:
                break
            if attempt == 0:
                time.sleep(0.6)
        for r in raw_results:
            if not isinstance(r, dict):
                continue
            href = str(r.get("href") or r.get("url") or "").strip()
            if not href.startswith(_HTTP_SCHEMES):
                continue
            norm = normalize_url(href)
            # Upgrade govinfo details page to direct PDF opinion when available
            m_gov = re.search(r"govinfo\.gov/app/details/(USCOURTS-[A-Za-z0-9\-]+)", norm, re.I)
            if m_gov:
                pkg = m_gov.group(1)
                pdf_url = f"https://www.govinfo.gov/content/pkg/{pkg}/pdf/{pkg}-0.pdf"
                if pdf_url not in seen_urls:
                    seen_urls.add(pdf_url)
                    candidates.append(
                        SearchCandidate(
                            url=pdf_url,
                            title=normalize_text(str(r.get("title") or ""))[:200] or pkg,
                            snippet=normalize_text(str(r.get("body") or r.get("snippet") or ""))[:600],
                            date=None,
                            rank_pos=len(candidates),
                        )
                    )
            if norm in seen_urls:
                continue
            title = normalize_text(str(r.get("title") or "")) or norm
            body = normalize_text(str(r.get("body") or r.get("snippet") or ""))
            date = extract_date(body) or extract_date(title)
            seen_urls.add(norm)
            candidates.append(
                SearchCandidate(
                    url=norm,
                    title=title[:200],
                    snippet=(body or title)[:600],
                    date=date,
                    rank_pos=len(candidates),
                )
            )

    try:
        with ddgs_cls() as ddgs:
            for q in queries:
                if len(candidates) >= max_results:
                    break
                _run_and_merge(ddgs, q, limit=8)

            # First-party docs site: discovery when a docs host appears without the role's primary path
            r_low = (role or "").strip().lower()
            if r_low and r_low != "anonymous":
                docs_host = None
                for c in candidates:
                    h = (urlparse(c.url).hostname or "").lower()
                    if h.startswith(("developers.", "docs.")):
                        docs_host = h
                        break
                hints = _ROLE_PATH_HINTS.get(r_low, ())
                has_role_hit = bool(
                    docs_host
                    and hints
                    and any(
                        docs_host in (urlparse(c.url).hostname or "").lower()
                        and any(h in c.url.lower() for h in hints)
                        for c in candidates
                    )
                )
                if docs_host and not has_role_hit:
                    q_clean = " ".join((query or "").split()).strip()
                    if r_low in ("security", "engineering", "developer"):
                        core_q = " ".join(_COMMERCIAL_TERMS_RE.sub(" ", q_clean).split()).strip() or q_clean
                    else:
                        core_q = q_clean
                    extra = _ROLE_WEB_TERMS.get(r_low, r_low)
                    _run_and_merge(ddgs, f"site:{docs_host} {core_q} {extra}", limit=6)

            # Legal full-text opinion discovery when app.midpage.ai/document/ isn't found yet
            m_case = _CASE_CITE_RE.search(query or "")
            if m_case:
                has_midpage_doc = any("app.midpage.ai/document/" in c.url.lower() for c in candidates)
                if not has_midpage_doc:
                    short_case = f"{m_case.group(1).strip()} {m_case.group(2).strip()}"
                    _run_and_merge(ddgs, f"{short_case} site:midpage.ai", limit=5)

            # For general factual queries without a specific role/site, ensure Wikipedia is checked
            if not m_case and (not r_low or r_low == "anonymous"):
                has_wiki = any("en.wikipedia.org/wiki/" in c.url.lower() for c in candidates)
                if not has_wiki:
                    _run_and_merge(ddgs, f"site:en.wikipedia.org {query}", limit=4)
    except Exception:
        pass

    candidates.sort(key=lambda c: _candidate_fetch_priority(c, role))
    return candidates[:max_results]


def candidate_to_fallback_page(
    cand: SearchCandidate,
    role: str,
    settings: Settings,
) -> PageRecord:
    """Create a lightweight single-block PageRecord from a search snippet."""
    text = cand.snippet or cand.title or cand.url
    hpath = [cand.title] if cand.title and cand.title != text else []
    sid = compute_slice_id("paragraph", hpath, [], text.lower(), 0)
    empty_tree = lxml_html.fromstring(_EMPTY_HTML)
    is_off = _is_official_page(cand.url, empty_tree, cand.title)
    blk_date = cand.date or extract_date(text)
    blk_ver = extract_version(text) or extract_version(cand.title)
    blk_future = is_future_date(blk_date, settings.today_override)
    blk = Block(
        slice_id=sid,
        block_type="paragraph",
        position=0,
        heading_path=hpath,
        text=text,
        url=cand.url,
        title=cand.title,
        version=blk_ver,
        date=blk_date,
        is_official=is_off,
        is_canonical=True,
        is_future=blk_future,
        status="current",
    )
    return PageRecord(
        url=cand.url,
        canonical_url=cand.url,
        title=cand.title,
        role=role,
        version=blk_ver,
        date=blk_date,
        is_official=is_off,
        is_canonical=True,
        is_snippet_fallback=True,
        blocks=[blk],
    )
