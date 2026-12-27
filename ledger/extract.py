"""HTML block extractor: document-order blocks, table headers, stable slice_id, links & aliases."""

from __future__ import annotations

import hashlib
import io
import json
import re
from collections import defaultdict
from urllib.parse import urljoin, urlparse

from lxml import html as lxml_html

from .config import Settings
from .fresh import extract_date, extract_document_date, extract_version, is_deprecated_text, is_future_date
from .models import Block, LinkRef, PageRecord, WarningItem
from .safety import detect_command_like_text, sanitize_tree, strip_invisible_unicode

_WHITESPACE_RE = re.compile(r"\s+")
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_ALIAS_RE = re.compile(
    r"\b(?:also called|also known as|a\.k\.a\.?|aka|formerly known as|formerly|alias\s*:)\s*[\"']?([A-Z][A-Za-z0-9\s\-]{1,40}?)(?:[\"']|[.,;()\]|]|$)",
    re.IGNORECASE,
)
_NAME_RE = re.compile(r"\b(?:Team|Project|Service|Plan|Tier|Product|API)\s+[A-Z0-9][A-Za-z0-9_-]{0,24}\b")
_UNOFFICIAL_MARKERS_RE = re.compile(
    r"(?:/(?:unofficial|rumors?|rumours?|blog-spam|spam|seo|community-guess|affiliate|sponsored|promo|coupons?|listicles?|roundups?|top-?10|best-of|advertorial|guest-post|mirror|product-reviews?)(?:/|$|-|_|\?))",
    re.IGNORECASE,
)
_OFFICIAL_MARKERS = (
    "/docs", "/doc/", "/changelog", "/release", "/official", "/pricing",
    "/api", "/reference", "/spec", "/policy", "/policies", "/legal",
    "/terms", "/security", "/status", "/bulletin", "/advisory", "/notice",
    "/recall", "/recalls", "/safety", "/alert", "/alerts", "/amend",
    "/opinion", "/opinions", "/ruling", "/rulings", "/court", "/case",
    "/gov", ".gov", ".edu", "/manual", "/handbook", "/guide", "/kb/",
    "/help/", "/support/", "/faq", "/ferry", "/teams", "/schedule",
)
_UGC_ATTR_RE = re.compile(r"(?:^|[\s_-])(?:reviews?|comments?|testimonials?|ugc)(?:$|[\s_-])", re.I)
_UGC_HEADING_RE = re.compile(
    r"^\W*(?:(?:customer|user|buyer|verified|reader|product|top|recent|all|latest)\s+)*"
    r"(?:reviews?|comments?|testimonials?|ratings?\s+(?:and|&)\s+reviews?)\b",
    re.I,
)
_NOTICE_CLAIM_RE = re.compile(
    r"\b(?:recall(?:ed|s)?|official\s+(?:notice|statement|announcement)|safety\s+(?:notice|alert|warning)"
    r"|do\s+not\s+use|stop\s+using|return\s+immediately|on\s+behalf\s+of\s+the\s+(?:manufacturer|company))\b",
    re.I,
)
_JSONLD_DATE_RE = re.compile(r'"date(?:Modified|Published)"\s*:\s*"([^"]+)"', re.IGNORECASE)


_FOOTNOTE_RE = re.compile(r"\s*\[(?:[a-z]{1,2}|\d{1,3}|note\s\d+)\]")


def _cell_text(cell: lxml_html.HtmlElement, header: bool) -> str:
    """Cell text without footnote marks; short column codes get their meaning."""
    text = _FOOTNOTE_RE.sub("", normalize_text(cell.text_content())).strip()
    if header and len(text) <= 6:
        for node in cell.iter("abbr", "span", "th"):
            meaning = normalize_text(node.get("title") or "")
            if meaning and meaning.lower() != text.lower() and len(meaning) <= 40:
                return f"{text} ({meaning})" if text else meaning
    return text


def normalize_text(text: str) -> str:
    cleaned, _ = strip_invisible_unicode(text or "")
    cleaned = cleaned.replace("¶", "").replace("[edit]", "")
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def compute_slice_id(
    block_type: str,
    heading_path: list[str],
    table_headers: list[str],
    normalized_text: str,
    occurrence: int,
) -> str:
    """Deterministic content hash. Position is intentionally excluded."""
    payload = "|".join(
        [
            block_type,
            " > ".join(heading_path),
            ", ".join(table_headers),
            normalized_text.lower(),
            str(occurrence),
        ]
    )
    return "blk_" + hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]


def _extract_links(el: lxml_html.HtmlElement, base_url: str, settings: Settings) -> list[LinkRef]:
    refs: list[LinkRef] = []
    seen: set[tuple[str, str]] = set()
    for a in el.xpath(".//a[@href]"):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        abs_url = urljoin(base_url, href)
        parsed = urlparse(abs_url)
        if parsed.scheme not in ("http", "https"):
            continue
        name = normalize_text(a.text_content()) or abs_url
        off_origin = not settings.is_origin_allowed(abs_url)
        key = (name, abs_url)
        if key not in seen:
            seen.add(key)
            refs.append(LinkRef(name=name, url=abs_url, off_origin=off_origin))
    return refs


def _extract_names_and_aliases(text: str, links: list[LinkRef], heading_path: list[str]) -> tuple[list[str], list[str]]:
    names: list[str] = []
    seen_names: set[str] = set()
    for link in links:
        if 1 <= len(link.name) <= 60 and link.name.lower() not in seen_names:
            seen_names.add(link.name.lower())
            names.append(link.name)
    for m in _NAME_RE.finditer(text):
        n = normalize_text(m.group(0))
        if n.lower() not in seen_names:
            seen_names.add(n.lower())
            names.append(n)

    aliases: list[str] = []
    seen_aliases: set[str] = set()
    for m in _ALIAS_RE.finditer(text):
        alias = normalize_text(m.group(1))
        if alias and alias.lower() not in seen_aliases:
            seen_aliases.add(alias.lower())
            aliases.append(alias)
    for h in heading_path:
        for m in _ALIAS_RE.finditer(h):
            alias = normalize_text(m.group(1))
            if alias and alias.lower() not in seen_aliases:
                seen_aliases.add(alias.lower())
                aliases.append(alias)
    return names[:12], aliases[:8]


def _keep_powers(root: lxml_html.HtmlElement) -> None:
    """Write 10<sup>6</sup> as 10^6: read without the raised figure it becomes 106."""
    for sup in root.iter("sup"):
        raised = (sup.text or "").strip()
        if len(sup) or not re.fullmatch(r"[-+−–]?\s?\d{1,3}", raised):
            continue
        prev = sup.getprevious()
        before = (prev.tail if prev is not None and prev.tail else prev.text_content() if prev is not None else None) or (sup.getparent().text if prev is None and sup.getparent() is not None else "") or ""
        if re.search(r"(?:^|[^\d.,$€£])10\s*$", before):
            sup.text = "^" + raised.replace("−", "-").replace("–", "-").replace(" ", "")


def _is_official_page(url: str, tree: lxml_html.HtmlElement, title: str) -> bool:
    meta_auth = " ".join(tree.xpath("//meta[@name='ledger-authority']/@content")).lower().strip()
    if meta_auth in ("official", "primary", "authoritative"):
        return True
    if meta_auth in ("unofficial", "spam", "mirror", "third-party", "ugc", "forum", "review"):
        return False
    robots = " ".join(tree.xpath("//meta[@name='robots']/@content")).lower()
    if "noindex" in robots and "nofollow" in robots:
        return False
    url_low = (url or "").lower()
    if _UNOFFICIAL_MARKERS_RE.search(url_low):
        return False
    title_low = (title or "").lower()
    if re.search(r"\b(?:unofficial|rumors?|top\s+\d+|best\s+\d+|\d+\s+best|roundup|sponsored|affiliate|customer\s+reviews?|verified\s+purchase|blog-spam)\b", title_low):
        return False
    if any(k in url_low for k in _OFFICIAL_MARKERS):
        return True
    return True


_YEAR_CELL_RE = re.compile(r"^(?:fy\s*)?(?:19|20)\d{2}$", re.I)
_PERIOD_CELL_RE = re.compile(
    r"^(?:(?:as\s+of|at|(?:fiscal\s+)?years?\s+ended|(?:twelve|52|53)\s+(?:months|weeks)\s+ended)\s*)?"
    r"(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s*(?:\d{1,2},?)?\s*)?(?:(?:19|20)\d{2})?$",
    re.I,
)
_NUMBER_CELL_RE = re.compile(r"^[\s$€£(+\-−–]*\d[\d,]*(?:\.\d+)?\s*[%)]*(?:\[[^\]]*\])*$")


def _is_period_cell(v: str) -> bool:
    return bool(v and len(v) <= 40 and _PERIOD_CELL_RE.match(v))


def _is_data_number(v: str) -> bool:
    return bool(v and _NUMBER_CELL_RE.match(v) and not _YEAR_CELL_RE.match(v))


def _is_header_continuation(row: list[str], prev: list[str]) -> bool:
    """True for a second header line such as `| | 2023 | 2022`, never for a data row."""
    filled = [(i, v) for i, v in enumerate(row) if v]
    if not filled:
        return False
    rest = [v for i, v in filled if i > 0]
    if not rest or not all(_is_period_cell(v) for v in rest):
        return False
    if not row[0]:
        return True
    if re.match(r"^\(|.*\b(?:millions?|thousands?|billions?|except)\b", row[0], re.I) and any(_YEAR_CELL_RE.match(v) for v in rest):
        return True
    # A labelled row of bare periods ("Years ended | 2023 | 2022") is only a
    # header if the line above did not already name the periods.
    return (
        len(rest) >= 2
        and not any(_is_period_cell(v) for v in prev[1:] if v)
        and not any(v for v in prev[1:])
    )


def _extract_table_grid(
    table: lxml_html.HtmlElement,
) -> tuple[list[str], list[tuple[str, lxml_html.HtmlElement, list[str]]]]:
    """Expand rowspan/colspan cells and attach headers to every data row."""
    # Skip rows that belong to a table nested inside a cell of this one.
    rows = [
        tr for tr in table.xpath(".//tr")
        if next((x for x in tr.iterancestors("table")), None) is table
    ]
    if not rows:
        return [], []

    grid: list[list[str]] = []
    row_els: list[lxml_html.HtmlElement] = []
    row_is_header: list[bool] = []
    row_has_label: list[bool] = []  # <th>label</th><td>value</td> rows are data
    pending: dict[tuple[int, int], str] = {}

    max_cols = 0
    for r_idx, tr in enumerate(rows):
        cells = tr.xpath("./th|./td")
        if not cells:
            continue
        is_hdr = all(c.tag.lower() == "th" for c in cells)
        row_vals: list[str] = []
        c_idx = 0

        def fill_pending() -> None:
            nonlocal c_idx
            while (r_idx, c_idx) in pending:
                row_vals.append(pending.pop((r_idx, c_idx)))
                c_idx += 1

        for cell in cells:
            fill_pending()
            val = _cell_text(cell, is_hdr)
            try:
                colspan = max(1, min(12, int(cell.get("colspan") or 1)))
            except ValueError:
                colspan = 1
            try:
                rowspan = max(1, min(12, int(cell.get("rowspan") or 1)))
            except ValueError:
                rowspan = 1

            for cs in range(colspan):
                # For data rows (after header), only fill the first cell of a colspan so numbers don't duplicate
                # ("2023" spans its "$" column and its figure column, however far down the heading line is.)
                cell_val = val if (cs == 0 or is_hdr or r_idx < 3 or (val and _is_period_cell(val))) else ""
                row_vals.append(cell_val)
                for rs in range(1, rowspan):
                    pending[(r_idx + rs, c_idx + cs)] = val
                c_idx += 1

        fill_pending()
        max_cols = max(max_cols, len(row_vals))
        grid.append(row_vals)
        row_els.append(tr)
        row_is_header.append(is_hdr)
        row_has_label.append(not is_hdr and cells[0].tag.lower() == "th")

    if not grid:
        return [], []

    # Drop completely empty rows (common spacer rows in SEC 10-K tables)
    non_empty_rows = [t for t in zip(grid, row_els, row_is_header, row_has_label) if any(v for v in t[0])]
    if not non_empty_rows:
        return [], []
    grid = [t[0] for t in non_empty_rows]
    row_els = [t[1] for t in non_empty_rows]
    row_is_header = [t[2] for t in non_empty_rows]
    row_has_label = [t[3] for t in non_empty_rows]

    # Pad rows and collapse standalone currency cells ("$" followed by numeric cell)
    padded: list[list[str]] = []
    for row in grid:
        vals = list(row) + [""] * (max_cols - len(row))
        for c in range(len(vals) - 1):
            if vals[c] in ("$", "€", "£") and vals[c + 1] and vals[c + 1] not in ("$", "€", "£"):
                vals[c + 1] = vals[c] + vals[c + 1]
                vals[c] = ""
        padded.append(vals)

    # Drop completely empty spacer columns
    keep_cols = [c for c in range(max_cols) if any(r[c] for r in padded)]
    if not keep_cols:
        return [], []
    grid = [[r[c] for c in keep_cols] for r in padded]
    max_cols = len(keep_cols)

    # Detect single-value banner rows (e.g. "(Dollars in millions)") + multi-row column headers
    unit_banner = ""
    hdr_start = 0
    while len(grid) - hdr_start > 2 and not row_is_header[hdr_start]:
        non_empty_cur = [v for v in grid[hdr_start] if v]
        if (
            non_empty_cur
            and len(set(non_empty_cur)) == 1
            and len(non_empty_cur[0]) <= 120
            and ("million" in non_empty_cur[0].lower() or "thousand" in non_empty_cur[0].lower() or "billion" in non_empty_cur[0].lower() or non_empty_cur[0].startswith("("))
        ):
            unit_banner = non_empty_cur[0] if not unit_banner else f"{unit_banner}; {non_empty_cur[0]}"
            hdr_start += 1
        else:
            break

    headers: list[str] = []
    data_start = hdr_start
    first = grid[hdr_start] if hdr_start < len(grid) else []
    has_header = False
    if hdr_start < len(grid):
        if row_is_header[hdr_start]:
            has_header = True
        elif len(grid) > hdr_start + 1 and not row_has_label[hdr_start]:
            # Plain <td> first row: a header only if it carries no figures.
            has_header = not any(_is_data_number(v) for v in first)

    if has_header:
        hdr_rows = [first]
        data_start = hdr_start + 1
        while (
            data_start < len(grid)
            and data_start < hdr_start + 3
            and (row_is_header[data_start] or _is_header_continuation(grid[data_start], hdr_rows[-1]))
        ):
            # A lone full-width <th> further down is a section label, not a header line.
            if row_is_header[data_start] and len({v for v in grid[data_start] if v}) == 1 and max_cols > 1:
                break
            hdr_rows.append(grid[data_start])
            data_start += 1
        # A single full-width title ("Simon Fraser") names the table, not its columns.
        titles = [hr for hr in hdr_rows if max_cols > 1 and hr[0] and len({v for v in hr if v}) == 1 and sum(1 for v in hr if v) > 1]
        hdr_rows = [hr for hr in hdr_rows if hr not in titles]
        for c in range(max_cols):
            parts: list[str] = []
            for hr in hdr_rows:
                val = hr[c] if c < len(hr) else ""
                if val and val not in parts:
                    parts.append(val)
            headers.append(" ".join(parts))
    else:
        headers = ["" for _ in range(max_cols)]

    row_texts: list[tuple[str, lxml_html.HtmlElement, list[str]]] = []
    for idx in range(data_start, len(grid)):
        vals = grid[idx]
        pairs: list[str] = []
        prev_val = None
        for col_i, val in enumerate(vals):
            if not val or val == prev_val and row_els[idx].xpath("./*[@colspan]"):
                continue
            prev_val = val
            hdr = headers[col_i] if col_i < len(headers) else ""
            pairs.append(f"{hdr}: {val}" if hdr and hdr != val else val)
        if pairs:
            if unit_banner:
                pairs.append(unit_banner)
            row_texts.append((" | ".join(pairs), row_els[idx], [v for v in vals]))

    return headers, row_texts


_WIKI_NOISE = (
    "navbox", "navbox-styles", "reflist", "mw-references-wrap", "references", "refbegin", "metadata", "sistersitebox", "mw-editsection",
    "noprint", "mw-jump-link", "shortdescription", "portalbox", "side-box", "authority-control", "catlinks", "mw-empty-elt", "hatnote",
)


def _wiki_article(root: lxml_html.HtmlElement) -> lxml_html.HtmlElement:
    """Title and article text only.

    Around the article sit up to 300 language links, tools, reference lists and
    navigation boxes. They hide the infobox and win on stray words.
    """
    article = next(iter(root.xpath(".//*[contains(concat(' ', normalize-space(@class), ' '), ' mw-parser-output ')]")), None)
    if article is None or len(article.text_content()) < 200:
        return root
    noise = " or ".join(f"contains(concat(' ', normalize-space(@class), ' '), ' {c} ')" for c in _WIKI_NOISE)
    for el in article.xpath(f".//*[{noise}]"):
        parent = el.getparent()
        if parent is not None:
            el.drop_tree()
    out = lxml_html.Element("div")
    heading = next(iter(root.xpath(".//h1")), None)
    if heading is not None:
        h = lxml_html.Element("h1")
        h.text = heading.text_content()
        out.append(h)
    out.append(article)
    return out


def extract_page(
    url: str,
    final_url: str,
    raw_html: str,
    role: str,
    settings: Settings,
    rendered_with_js: bool = False,
) -> PageRecord:
    """Parse HTML, sanitize hidden/unsafe nodes, and produce ordered blocks."""
    try:
        html_bytes = (raw_html or "<html><body></body></html>").encode("utf-8", errors="replace")
        # document_fromstring always yields <html><body>; fromstring() can return a bare
        # <table> for small pages, and the walker then misses the table itself.
        tree = lxml_html.document_fromstring(html_bytes, parser=lxml_html.HTMLParser(encoding="utf-8"))
    except Exception:
        tree = lxml_html.fromstring("<html><body></body></html>")

    # Icons drawn in the page (<svg><title>Facebook</title>) have titles of their own.
    title_nodes = tree.xpath("//title[not(ancestor::*[local-name()='svg'])]/text()") or tree.xpath("//title/text()")
    title = normalize_text(" ".join(title_nodes)) if title_nodes else ""

    # Canonical URL check
    canonical_hrefs = tree.xpath("//link[@rel='canonical']/@href")
    canonical_url = urljoin(final_url, canonical_hrefs[0].strip()) if canonical_hrefs else final_url
    is_canonical = not canonical_hrefs or (canonical_url.rstrip("/") == final_url.rstrip("/"))

    # Page-level metadata
    meta_date = " ".join(
        tree.xpath(
            "//meta["
            "@name='date' or @name='last-modified' or @property='article:modified_time' "
            "or @property='article:published_time' or @name='updated' or @name='pubdate' "
            "or @name='publish-date' or @name='dc.date' or @itemprop='dateModified' or @itemprop='datePublished'"
            "]/@content"
        )
    )
    meta_version = " ".join(
        tree.xpath("//meta[@name='version' or @name='doc-version' or @name='ledger-version']/@content")
    )
    time_text = " ".join(t.get("datetime") or t.text_content() for t in tree.xpath("//time"))
    jsonld_dates = " ".join(_JSONLD_DATE_RE.findall(raw_html or ""))

    page_date = (
        extract_date(meta_date, settings.today_override)
        or extract_date(jsonld_dates, settings.today_override)
        or extract_date(time_text, settings.today_override)
    )
    page_version = extract_version(meta_version) or extract_version(title)
    is_official = _is_official_page(final_url, tree, title)

    # Remove hidden / off-screen / comment text
    safety = sanitize_tree(tree)

    body = tree.find(".//body")
    root = body if body is not None else tree
    if (urlparse(final_url).hostname or "").endswith("wikipedia.org"):
        root = _wiki_article(root)

    blocks: list[Block] = []
    all_outbound: list[LinkRef] = []
    seen_outbound: set[str] = set()
    heading_stack: list[tuple[int, str]] = []
    occ_counter: dict[str, int] = defaultdict(int)
    pos = 0
    table_seq = 0
    ugc_depth = 0

    def _ugc_el(node: lxml_html.HtmlElement) -> bool:
        attrs = f"{node.get('class') or ''} {node.get('id') or ''} {node.get('itemprop') or ''}"
        return bool(attrs.strip() and _UGC_ATTR_RE.search(attrs))

    def current_heading_path() -> list[str]:
        return [h for _, h in heading_stack]

    def add_block(
        block_type: str,
        text: str,
        el: lxml_html.HtmlElement,
        table_headers: list[str] | None = None,
        link_override: list[LinkRef] | None = None,
        table_id: int = -1,
        cells: list[str] | None = None,
        caption: str = "",
        col_headers: list[str] | None = None,
        unit_note: str = "",
    ) -> None:
        nonlocal pos
        norm = normalize_text(text)
        if not norm:
            return
        headers = table_headers or []
        hpath = current_heading_path()
        base_key = f"{block_type}|{' > '.join(hpath)}|{', '.join(headers)}|{norm.lower()}"
        occ = occ_counter[base_key]
        occ_counter[base_key] += 1
        slice_id = compute_slice_id(block_type, hpath, headers, norm, occ)

        links = link_override if link_override is not None else _extract_links(el, final_url, settings)
        for lk in links:
            if lk.url not in seen_outbound:
                seen_outbound.add(lk.url)
                all_outbound.append(lk)

        names, aliases = _extract_names_and_aliases(norm, links, hpath)
        blk_date = extract_date(norm, settings.today_override) or page_date
        blk_version = extract_version(norm) or page_version
        # Judge a table row by its own cells: an "End of life" column header
        # must not mark every release in the table as outdated. Long prose that
        # merely mentions an old version is not itself outdated either.
        dep_text = " ".join(cells) if cells is not None else norm
        blk_dep = (len(dep_text) <= 400 and is_deprecated_text(dep_text)) or any(is_deprecated_text(h) for h in hpath[1:])
        blk_future = is_future_date(blk_date, settings.today_override)

        warnings = detect_command_like_text(norm)
        status = "flagged" if warnings else "current"
        if blk_dep and status == "current":
            status = "superseded"
        is_ugc = ugc_depth > 0 or _ugc_el(el) or any(_UGC_HEADING_RE.match(h) for h in hpath)
        fake_notice = is_ugc and block_type != "heading" and bool(_NOTICE_CLAIM_RE.search(norm))
        if fake_notice:
            warnings.append(
                WarningItem(
                    kind="unverified_notice",
                    detail="A notice or recall claim appears only inside user reviews; it is not an official statement.",
                )
            )

        blocks.append(
            Block(
                slice_id=slice_id,
                block_type=block_type,
                position=pos,
                heading_path=list(hpath),
                text=norm,
                url=url,
                title=title,
                table_headers=headers,
                version=blk_version,
                date=blk_date,
                is_official=is_official,
                is_canonical=is_canonical,
                is_deprecated=blk_dep,
                is_future=blk_future,
                links=links,
                names=names,
                aliases=aliases,
                warnings=warnings,
                status=status,
                table_id=table_id,
                cells=cells or [],
                caption=caption,
                col_headers=col_headers or [],
                unit_note=unit_note,
                is_ugc=is_ugc,
                unverified_notice=fake_notice,
            )
        )
        pos += 1

    _CHROME_TAGS = {"nav", "footer", "aside"}
    _BLOCK_DESC_TAGS = _HEADING_TAGS | {"p", "div", "li", "table", "pre", "blockquote", "ul", "ol", "section", "article"}

    def _collect_outbound_only(node: lxml_html.HtmlElement) -> None:
        for lk in _extract_links(node, final_url, settings):
            if lk.url not in seen_outbound:
                seen_outbound.add(lk.url)
                all_outbound.append(lk)

    # An option or setting is described under its name: "--update-refs", "cpu.weight".
    named_terms = not re.match(r"\s*(?:RFC|PEP)\s*\d", title or "")

    def walk_terms(dl: lxml_html.HtmlElement) -> None:
        terms: list[str] = []
        fresh = True
        for el in dl.xpath("./dt|./dd|./div/dt|./div/dd"):
            if el.tag.lower() == "dt":
                terms = [] if fresh else terms
                fresh = False
                terms.append(normalize_text(el.text_content()))
                add_block("paragraph", el.text_content(), el)
                continue
            fresh = True
            name = ", ".join(t for t in terms if t)
            named = 0 < len(name) <= 90
            if named:
                heading_stack.append((7, name))
            parts = [c for c in el.iterdescendants() if isinstance(c.tag, str) and c.tag.lower() in ("p", "li", "pre", "dd", "table")]
            if len(parts) > 1 and len(el.text_content()) > 600 or el.xpath(".//dl|.//table"):
                walk(el)
            else:
                add_block("paragraph", el.text_content(), el)
            if named and heading_stack and heading_stack[-1] == (7, name):
                heading_stack.pop()

    def walk(node: lxml_html.HtmlElement) -> None:
        nonlocal ugc_depth
        entered = _ugc_el(node) and node is not root
        if entered:
            ugc_depth += 1
        try:
            _walk_children(node)
        finally:
            if entered:
                ugc_depth -= 1

    def _walk_children(node: lxml_html.HtmlElement) -> None:
        nonlocal table_seq
        direct_chunks: list[str] = []
        direct_links: list[LinkRef] = []

        def flush_direct() -> None:
            if direct_chunks:
                combined = normalize_text(" ".join(direct_chunks))
                lks = list(direct_links)
                direct_chunks.clear()
                direct_links.clear()
                if combined and len(combined) >= 20:
                    add_block("paragraph", combined, node, link_override=lks)

        if node.text and node.text.strip():
            direct_chunks.append(node.text)
        for child in node:
            if not isinstance(child.tag, str):
                if child.tail and child.tail.strip():
                    direct_chunks.append(child.tail)
                continue
            tag = child.tag.lower()
            if tag in _CHROME_TAGS:
                flush_direct()
                _collect_outbound_only(child)
            elif tag in _HEADING_TAGS:
                flush_direct()
                level = int(tag[1])
                htext = normalize_text(child.text_content())
                if htext:
                    heading_stack[:] = [(l, h) for l, h in heading_stack if l < level]
                    heading_stack.append((level, htext))
                    add_block("heading", htext, child)
            elif tag == "dl" and named_terms:
                flush_direct()
                walk_terms(child)
            elif tag in ("p", "dd", "dt", "figcaption"):
                flush_direct()
                add_block("paragraph", child.text_content(), child)
            elif tag == "blockquote":
                flush_direct()
                has_block_child = any(
                    isinstance(c.tag, str) and c.tag.lower() in (_HEADING_TAGS | {"p", "li", "table", "pre", "blockquote", "dl", "ul", "ol", "div"})
                    for c in child
                )
                if has_block_child:
                    walk(child)
                else:
                    add_block("paragraph", child.text_content(), child)
            elif tag == "li":
                flush_direct()
                text = normalize_text(child.text_content())
                if len(text) > 1500 and ((child.get("role") or "").lower() == "tabpanel" or child.xpath("ancestor::*[@role='tabpanel']")) and child.xpath(".//h1|.//h2|.//h3|.//h4|.//p|.//table"):
                    walk(child)  # a whole tab or accordion panel, built as a list entry: it has sections of its own
                else:
                    add_block("list_item", text, child)
            elif tag == "table":
                flush_direct()
                # Check if preceding block is a short financial/section title (e.g. "Consolidated Balance Sheets")
                inferred_title: str | None = None
                if not heading_stack and blocks:
                    for prev_b in reversed(blocks[-3:]):
                        if prev_b.block_type == "paragraph" and len(prev_b.text) <= 120 and not prev_b.text.endswith("."):
                            if re.search(r"\b(?:balance\s+sheets?|statements?\s+of|financial\s+position|operations|cash\s+flows|shareholders|stockholders|assets|liabilities)\b", prev_b.text, re.I):
                                inferred_title = prev_b.text
                                break
                if inferred_title:
                    heading_stack.append((2, inferred_title))
                headers, row_items = _extract_table_grid(child)
                cap_nodes = child.xpath("./caption")
                caption = normalize_text(cap_nodes[0].text_content())[:200] if cap_nodes else ""
                shown_headers = [h for h in headers if h]
                note = ""
                for prev_b in reversed(blocks[-4:]):
                    # The unit alone: the line above may be the last row of another table, figures included.
                    unit = re.search(r"\(?[^()|:]{0,40}\bin\s+(?:millions|thousands|billions)\b[^()|:]{0,70}\)?", prev_b.text, re.I)
                    if unit and len(prev_b.text) <= 160 and not re.search(r"\d", unit.group(0)):
                        note = unit.group(0).strip()
                        break
                for row_text, tr_el, row_cells in row_items:
                    add_block(
                        "table_row", row_text, tr_el, table_headers=shown_headers,
                        table_id=table_seq, cells=row_cells, caption=caption,
                        col_headers=headers, unit_note=note,
                    )
                table_seq += 1
                if inferred_title:
                    heading_stack.pop()
            elif tag == "pre":
                flush_direct()
                add_block("paragraph", child.text_content(), child)
            elif tag in ("br", "hr"):
                if direct_chunks:
                    direct_chunks.append(" ")
            elif tag in ("a", "span", "strong", "em", "b", "i", "code", "small", "mark", "abbr", "time", "sup", "sub", "q", "cite", "font") or tag.startswith("ix:"):
                has_block = any(
                    isinstance(d.tag, str) and d.tag.lower() in _BLOCK_DESC_TAGS
                    for d in child.iter()
                    if d is not child
                )
                if has_block:
                    flush_direct()
                    walk(child)
                else:
                    # Keep inline element text grouped with surrounding text instead of splitting mid-sentence
                    txt = child.text_content()
                    if txt and txt.strip():
                        direct_chunks.append(txt)
                    if tag == "a":
                        href = (child.get("href") or "").strip()
                        if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                            abs_url = urljoin(final_url, href)
                            if urlparse(abs_url).scheme in ("http", "https"):
                                direct_links.append(
                                    LinkRef(
                                        name=normalize_text(txt) or abs_url,
                                        url=abs_url,
                                        off_origin=not settings.is_origin_allowed(abs_url),
                                    )
                                )
                    else:
                        direct_links.extend(_extract_links(child, final_url, settings))
            else:
                flush_direct()
                # Recurse into structural containers (div, section, article, main, ul, ol, details, etc.)
                walk(child)
            if child.tail and child.tail.strip():
                direct_chunks.append(child.tail)
        flush_direct()

    _keep_powers(root)
    walk(root)

    # Fallback if page has bare text inside body with no block tags
    if not blocks:
        body_text = normalize_text(root.text_content())
        if body_text:
            add_block("paragraph", body_text, root)

    if not title:
        # Some official pages (SEC statement pages) ship without a <title>.
        first = next((b for b in blocks if b.block_type == "heading" or b.table_headers), None)
        if first is not None:
            title = first.text if first.block_type == "heading" else first.table_headers[0]
            title = title[:160]
            for b in blocks:
                b.title = title

    # Backfill page-level date if discovered inside blocks (e.g. a changelog line)
    if not page_date:
        for b in blocks:
            if b.date and not b.is_future:
                page_date = b.date
                break

    return PageRecord(
        url=url,
        canonical_url=canonical_url,
        title=title,
        role=role,
        version=page_version,
        date=page_date,
        is_official=is_official,
        is_canonical=is_canonical,
        rendered_with_js=rendered_with_js,
        blocks=blocks,
        outbound_links=all_outbound,
        warnings=safety.warnings,
        dropped_hidden_count=safety.dropped_hidden_count,
        dropped_reasons=safety.dropped_reasons,
    )


def _blocks_from_paragraphs(
    url: str,
    title: str,
    paragraphs: list[tuple[str, list[str]]],
    page_date: str | None,
    settings: Settings,
) -> list[Block]:
    blocks: list[Block] = []
    occ_counter: dict[str, int] = defaultdict(int)
    for pos, (raw_text, hpath) in enumerate(paragraphs):
        norm = normalize_text(raw_text)
        if not norm:
            continue
        base_key = f"paragraph|{' > '.join(hpath)}||{norm.lower()}"
        occ = occ_counter[base_key]
        occ_counter[base_key] += 1
        slice_id = compute_slice_id("paragraph", hpath, [], norm, occ)
        names, aliases = _extract_names_and_aliases(norm, [], hpath)
        blk_date = extract_date(norm, settings.today_override) or page_date
        blk_version = extract_version(norm)
        blk_dep = is_deprecated_text(norm)
        blk_future = is_future_date(blk_date, settings.today_override)
        warnings = detect_command_like_text(norm)
        status = "flagged" if warnings else ("superseded" if blk_dep else "current")
        blocks.append(
            Block(
                slice_id=slice_id,
                block_type="paragraph",
                position=pos,
                heading_path=list(hpath),
                text=norm,
                url=url,
                title=title,
                version=blk_version,
                date=blk_date,
                is_official=True,
                is_canonical=True,
                is_deprecated=blk_dep,
                is_future=blk_future,
                names=names,
                aliases=aliases,
                warnings=warnings,
                status=status,
            )
        )
    return blocks


def extract_pdf(
    url: str,
    final_url: str,
    raw_bytes: bytes,
    role: str,
    settings: Settings,
    max_pages: int = 8,
) -> PageRecord:
    """Extract paragraph blocks from the leading pages of a PDF document."""
    paragraphs: list[tuple[str, list[str]]] = []
    title = url.rsplit("/", 1)[-1] or url
    page_date: str | None = None
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(raw_bytes))
        meta = reader.metadata or {}
        meta_title = str(meta.get("/Title") or "").strip()
        if meta_title:
            title = normalize_text(meta_title)
        for p_idx, pdf_page in enumerate(reader.pages[:max_pages]):
            text = pdf_page.extract_text() or ""
            if not text.strip():
                continue
            # Stop once front matter ends and paper listings / TOC begin (keeps parsing fast)
            if p_idx >= 3 and re.search(r"Table of Contents", text, re.I):
                break
            # Group lines into coherent paragraphs while preserving page heading context
            chunks = re.split(r"\n\s*\n+", text)
            if len(chunks) <= 2:
                # Single-newline PDF layout: group every ~4 lines or sentence ends
                lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
                buf: list[str] = []
                for ln in lines:
                    buf.append(ln)
                    if len(" ".join(buf)) >= 320 or (ln.endswith((".", "!", "?")) and len(" ".join(buf)) >= 140):
                        paragraphs.append((" ".join(buf), [f"Page {p_idx + 1}"]))
                        buf.clear()
                if buf:
                    paragraphs.append((" ".join(buf), [f"Page {p_idx + 1}"]))
            else:
                for ch in chunks:
                    cleaned = normalize_text(ch)
                    if cleaned:
                        paragraphs.append((cleaned, [f"Page {p_idx + 1}"]))
            if not page_date:
                page_date = extract_date(text, settings.today_override)
    except Exception:
        pass

    blocks = _blocks_from_paragraphs(url, title, paragraphs, page_date, settings)
    return PageRecord(
        url=url,
        canonical_url=final_url,
        title=title,
        role=role,
        date=page_date,
        is_official=True,
        is_canonical=True,
        blocks=blocks,
    )


def _split_long_text(text: str, max_len: int = 1500) -> list[str]:
    """Split opinion text into paragraphs, and oversized paragraphs at sentence ends."""
    out: list[str] = []
    for para in re.split(r"\n\s*\n+|\n(?=[A-Z0-9\"“])", text or ""):
        cleaned = normalize_text(para)
        while len(cleaned) > max_len:
            cut = max(cleaned.rfind(". ", 0, max_len), cleaned.rfind("; ", 0, max_len))
            cut = cut + 1 if cut > max_len // 3 else max_len
            out.append(cleaned[:cut].strip())
            cleaned = cleaned[cut:].strip()
        if cleaned:
            out.append(cleaned)
    return out


def extract_json_document(
    url: str,
    final_url: str,
    raw_json: str,
    role: str,
    settings: Settings,
) -> PageRecord:
    """Extract structured blocks from official JSON documents (e.g., Caselaw Access Project)."""
    title = url
    page_date: str | None = None
    paragraphs: list[tuple[str, list[str]]] = []
    try:
        data = json.loads(raw_json or "{}")
    except Exception:
        data = {}

    if isinstance(data, dict):
        name = normalize_text(str(data.get("name_abbreviation") or data.get("name") or ""))
        cites = ", ".join(
            str(c.get("cite"))
            for c in (data.get("citations") or [])
            if isinstance(c, dict) and c.get("cite")
        )
        if name or cites:
            title = f"{name} ({cites})".strip(" ()") if cites else name
        page_date = extract_document_date(str(data.get("decision_date") or ""), settings.today_override)
        cb = data.get("casebody")
        if isinstance(cb, dict) and isinstance(cb.get("data"), dict):
            cb = cb["data"]
        if isinstance(cb, dict):
            # One block per syllabus paragraph; a single 50 KB block cannot be ranked or returned.
            for para in _split_long_text(str(cb.get("head_matter") or "")):
                paragraphs.append((para, ["Head Matter"]))
            for op in cb.get("opinions") or []:
                if not isinstance(op, dict):
                    continue
                op_type = str(op.get("type") or "opinion").title()
                author = str(op.get("author") or "").strip()
                hp = [f"{op_type} ({author})" if author else op_type]
                op_text = str(op.get("text") or "")
                for cleaned in _split_long_text(op_text):
                    if len(cleaned) >= 15:
                        paragraphs.append((cleaned, hp))
        if not paragraphs:
            text_fallback = normalize_text(json.dumps(data, ensure_ascii=False))
            if text_fallback:
                paragraphs.append((text_fallback[:8000], []))

    blocks = _blocks_from_paragraphs(url, title, paragraphs, page_date, settings)
    return PageRecord(
        url=url,
        canonical_url=final_url,
        title=title,
        role=role,
        date=page_date,
        is_official=True,
        is_canonical=True,
        blocks=blocks,
    )
