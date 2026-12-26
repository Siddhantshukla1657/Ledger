"""HTML block extractor: document-order blocks, table headers, stable slice_id, links & aliases."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from urllib.parse import urljoin, urlparse

from lxml import html as lxml_html

from .config import Settings
from .fresh import extract_date, extract_version, is_deprecated_text, is_future_date
from .models import Block, LinkRef, PageRecord
from .safety import detect_command_like_text, sanitize_tree, strip_invisible_unicode

_WHITESPACE_RE = re.compile(r"\s+")
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_ALIAS_RE = re.compile(
    r"\b(?:also called|also known as|a\.k\.a\.?|aka|formerly known as|formerly|alias\s*:)\s*[\"']?([A-Z][A-Za-z0-9\s\-]{1,40}?)(?:[\"']|[.,;()\]|]|$)",
    re.IGNORECASE,
)
_NAME_RE = re.compile(r"\b(?:Team|Project|Service|Plan|Tier|Product|API)\s+[A-Z0-9][A-Za-z0-9_-]{0,24}\b")
_UNOFFICIAL_MARKERS = (
    "unofficial", "rumor", "rumour", "mirror", "blog-spam", "spam", "seo",
    "forum", "forums", "community-guess", "guess", "reviews", "review",
    "comments", "thread", "threads", "reddit", "ugc", "affiliate",
    "sponsored", "promo", "coupon", "listicle", "roundup", "top-10",
    "top10", "best-of", "blog/", "/blog", "wordpress", "medium.com",
    "guest-post", "advertorial", "comparison-site",
)
_OFFICIAL_MARKERS = (
    "/docs", "/doc/", "/changelog", "/release", "/official", "/pricing",
    "/api", "/reference", "/spec", "/policy", "/policies", "/legal",
    "/terms", "/security", "/status", "/bulletin", "/advisory", "/notice",
    "/gov", ".gov", ".edu", "/manual", "/handbook", "/guide", "/kb/",
    "/help/", "/support/", "/faq", "/ferry", "/teams", "/schedule",
)
_JSONLD_DATE_RE = re.compile(r'"date(?:Modified|Published)"\s*:\s*"([^"]+)"', re.IGNORECASE)


def normalize_text(text: str) -> str:
    cleaned, _ = strip_invisible_unicode(text or "")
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


def _is_official_page(url: str, tree: lxml_html.HtmlElement, title: str) -> bool:
    meta_auth = " ".join(tree.xpath("//meta[@name='ledger-authority']/@content")).lower().strip()
    if meta_auth in ("official", "primary", "authoritative"):
        return True
    if meta_auth in ("unofficial", "spam", "mirror", "third-party", "blog", "ugc", "forum", "review"):
        return False
    robots = " ".join(tree.xpath("//meta[@name='robots']/@content")).lower()
    if "noindex" in robots and "nofollow" in robots:
        return False
    low = f"{url} {title}".lower()
    if any(k in low for k in _UNOFFICIAL_MARKERS):
        return False
    if any(k in low for k in _OFFICIAL_MARKERS):
        return True
    # Check for review/comment/forum title patterns
    title_low = (title or "").lower()
    if re.search(r"\b(?:top\s+\d+|best\s+\d+|reviews?|user\s+comments?|forum|discussion|rumors?|sponsored|affiliate)\b", title_low):
        return False
    return True


def _extract_table_grid(table: lxml_html.HtmlElement) -> tuple[list[str], list[tuple[str, lxml_html.HtmlElement]]]:
    """Expand rowspan/colspan cells and attach headers to every data row."""
    rows = table.xpath(".//tr")
    if not rows:
        return [], []

    grid: list[list[str]] = []
    row_els: list[lxml_html.HtmlElement] = []
    row_is_header: list[bool] = []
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
            val = normalize_text(cell.text_content())
            try:
                colspan = max(1, min(12, int(cell.get("colspan") or 1)))
            except ValueError:
                colspan = 1
            try:
                rowspan = max(1, min(12, int(cell.get("rowspan") or 1)))
            except ValueError:
                rowspan = 1

            for cs in range(colspan):
                row_vals.append(val)
                for rs in range(1, rowspan):
                    pending[(r_idx + rs, c_idx + cs)] = val
                c_idx += 1

        fill_pending()
        max_cols = max(max_cols, len(row_vals))
        grid.append(row_vals)
        row_els.append(tr)
        row_is_header.append(is_hdr)

    if not grid:
        return [], []

    headers: list[str] = []
    data_start = 0
    if row_is_header[0]:
        headers = [h or f"Column {i + 1}" for i, h in enumerate(grid[0])]
        data_start = 1
    elif len(grid) > 1:
        headers = [h or f"Column {i + 1}" for i, h in enumerate(grid[0])]
        data_start = 1
    else:
        headers = [f"Column {i + 1}" for i in range(max_cols)]

    row_texts: list[tuple[str, lxml_html.HtmlElement]] = []
    for idx in range(data_start, len(grid)):
        vals = grid[idx]
        pairs = []
        for col_i, val in enumerate(vals):
            if not val:
                continue
            hdr = headers[col_i] if col_i < len(headers) else f"Column {col_i + 1}"
            pairs.append(f"{hdr}: {val}")
        if pairs:
            row_texts.append((" | ".join(pairs), row_els[idx]))

    return headers, row_texts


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
        tree = lxml_html.fromstring(raw_html or "<html><body></body></html>")
    except Exception:
        tree = lxml_html.fromstring("<html><body></body></html>")

    title_nodes = tree.xpath("//title/text()")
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

    page_date = extract_date(meta_date) or extract_date(jsonld_dates) or extract_date(time_text)
    page_version = extract_version(meta_version) or extract_version(title)
    is_official = _is_official_page(final_url, tree, title)

    # Remove hidden / off-screen / comment text
    safety = sanitize_tree(tree)

    body = tree.find(".//body")
    root = body if body is not None else tree

    blocks: list[Block] = []
    all_outbound: list[LinkRef] = []
    seen_outbound: set[str] = set()
    heading_stack: list[tuple[int, str]] = []
    occ_counter: dict[str, int] = defaultdict(int)
    pos = 0

    def current_heading_path() -> list[str]:
        return [h for _, h in heading_stack]

    def add_block(
        block_type: str,
        text: str,
        el: lxml_html.HtmlElement,
        table_headers: list[str] | None = None,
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

        links = _extract_links(el, final_url, settings)
        for lk in links:
            if lk.url not in seen_outbound:
                seen_outbound.add(lk.url)
                all_outbound.append(lk)

        names, aliases = _extract_names_and_aliases(norm, links, hpath)
        blk_date = extract_date(norm) or page_date
        blk_version = extract_version(norm) or page_version
        blk_dep = is_deprecated_text(norm) or is_deprecated_text(" ".join(hpath))
        blk_future = is_future_date(blk_date, settings.today_override)

        warnings = detect_command_like_text(norm)
        status = "flagged" if warnings else "current"
        if blk_dep and status == "current":
            status = "superseded"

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
            )
        )
        pos += 1

    def walk(node: lxml_html.HtmlElement) -> None:
        for child in node:
            if not isinstance(child.tag, str):
                continue
            tag = child.tag.lower()
            if tag in _HEADING_TAGS:
                level = int(tag[1])
                htext = normalize_text(child.text_content())
                if htext:
                    heading_stack[:] = [(l, h) for l, h in heading_stack if l < level]
                    heading_stack.append((level, htext))
                    add_block("heading", htext, child)
            elif tag == "p":
                add_block("paragraph", child.text_content(), child)
            elif tag == "li":
                # Keep direct text cleanly without duplicating nested lists
                text = normalize_text(child.text_content())
                add_block("list_item", text, child)
            elif tag == "table":
                headers, row_items = _extract_table_grid(child)
                for row_text, tr_el in row_items:
                    add_block("table_row", row_text, tr_el, table_headers=headers)
            elif tag == "pre":
                add_block("paragraph", child.text_content(), child)
            else:
                # Recurse into structural containers (div, section, article, main, ul, ol, details, etc.)
                walk(child)

    walk(root)

    # Fallback if page has bare text inside body with no block tags
    if not blocks:
        body_text = normalize_text(root.text_content())
        if body_text:
            add_block("paragraph", body_text, root)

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
