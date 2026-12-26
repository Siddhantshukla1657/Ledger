"""HTML block extractor: document-order blocks, table headers, stable slice_id, links & aliases."""

from __future__ import annotations

import hashlib
import io
import re
from collections import defaultdict
from urllib.parse import unquote, urljoin, urlparse

from lxml import html as lxml_html

from .config import Settings
from .fresh import extract_date, extract_version, is_deprecated_text, is_future_date
from .models import Block, LinkRef, PageRecord, WarningItem
from .safety import detect_command_like_text, sanitize_tree, strip_invisible_unicode

_WHITESPACE_RE = re.compile(r"\s+")
_EMPTY_HTML = "<html><body></body></html>"
_HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_SECTION_TITLE_RE = re.compile(
    r"^(?:ITEM\s+\d+[A-Z]?\.|NOTE\s+\d+|CONSOLIDATED\s+(?:STATEMENTS?|BALANCE\s+SHEETS?)|STATEMENTS?\s+OF\s+|BALANCE\s+SHEETS?|PART\s+[IVX]+)\b",
    re.I,
)
_TABLE_NOTE_RE = re.compile(
    r"\b(?:in\s+millions|in\s+thousands|in\s+billions|except\s+per\s+share|dollars\s+in)\b",
    re.I,
)
_YEAR_OR_MONTH_RE = re.compile(
    r"\b(?:20\d{2}|19\d{2}|January|February|March|April|May|June|July|August|September|October|November|December)\b",
    re.I,
)
_CURRENCY_NUM_RE = re.compile(r"^\$?\(?[\d,]+(?:\.\d+)?\)?$")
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
    "cloudadvisor", "lettings-weekly", "-weekly.", "advisor-",
    "devtoolradar", "topstackpicks", "stackpicks", "best-job-queues", "job-queue-guide",
    "shattered.io", "llms.free", "srvrlss.io", "toolradar.com", "sandboxreview.com",
    "toptechnews.net", "cloudspress.com", "markaicode.com", "nortontooby.com",
)
_OFFICIAL_MARKERS = (
    "/docs", "/doc/", "/changelog", "/release", "/official", "/pricing",
    "/api", "/reference", "/spec", "/policy", "/policies", "/legal",
    "/terms", "/security", "/status", "/bulletin", "/advisory", "/notice",
    "/notices", "/register", "/ordinance", "/statute", "/statutes",
    "/platform/", "/workers/reference/", "/residential-tenancies",
    "developers.", "docs.", "vlex.com", "midpage.ai",
    "openjurist.org", "courtlistener.com", "law.cornell.edu",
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
    if re.search(r"\b(?:top\s+\d+|best\s+\d+|\d+\s+best|ranked|reviews?|user\s+comments?|forum|discussion|rumors?|sponsored|affiliate)\b", title_low):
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

    # Skip completely empty leading spacer rows
    start_row = 0
    while start_row < len(grid) and all(not (c or "").strip() for c in grid[start_row]):
        start_row += 1
    if start_row >= len(grid):
        return [], []

    grid = grid[start_row:]
    row_els = row_els[start_row:]
    row_is_header = row_is_header[start_row:]

    # Capture leading single-cell unit/subtitle rows (e.g. "(Dollars in millions)")
    table_note = ""
    while len(grid) > 1:
        non_empty = [c.strip() for c in grid[0] if c and c.strip()]
        unique_non_empty = list(dict.fromkeys(non_empty))
        if (
            len(unique_non_empty) == 1
            and not row_is_header[0]
            and (_TABLE_NOTE_RE.search(unique_non_empty[0]) or len(unique_non_empty[0]) < 80 and not _YEAR_OR_MONTH_RE.search(unique_non_empty[0]))
        ):
            if _TABLE_NOTE_RE.search(unique_non_empty[0]):
                table_note = unique_non_empty[0]
                grid = grid[1:]
                row_els = row_els[1:]
                row_is_header = row_is_header[1:]
                continue
        break

    # Skip empty rows again after note stripping
    while grid and all(not (c or "").strip() for c in grid[0]):
        grid = grid[1:]
        row_els = row_els[1:]
        row_is_header = row_is_header[1:]
    if not grid:
        return [], []

    def _is_header_candidate(r_idx: int) -> bool:
        if row_is_header[r_idx]:
            return True
        vals = [c.strip() for c in grid[r_idx] if c and c.strip() and c.strip() != "$"]
        if not vals:
            return False
        if any(_YEAR_OR_MONTH_RE.search(v) for v in vals):
            return True
        # Purely non-numeric label rows with >=2 columns (excluding lone currency values)
        if len(vals) >= 2 and not any(_CURRENCY_NUM_RE.match(v) for v in vals):
            return True
        return False

    headers: list[str] = []
    data_start = 0
    if row_is_header[0]:
        hdr_rows = [grid[0]]
        data_start = 1
        if len(grid) > 1 and row_is_header[1]:
            hdr_rows.append(grid[1])
            data_start = 2
    elif len(grid) > 1 and _is_header_candidate(0):
        hdr_rows = [grid[0]]
        data_start = 1
        # Combine two-row date headers (e.g., "December 31," + "2018" / "2017")
        if len(grid) > 2:
            r1_vals = [v.strip() for v in grid[1] if v and v.strip()]
            has_money = any(re.match(r"^\$?\(?[\d,]{1,3}(?:,\d{3})+", v) for v in r1_vals)
            has_year_or_date = any(_YEAR_OR_MONTH_RE.search(v) for v in r1_vals)
            all_short = all(len(v) <= 24 for v in r1_vals)
            if has_year_or_date and all_short and not has_money:
                hdr_rows.append(grid[1])
                data_start = 2
    elif len(grid) > 1:
        hdr_rows = [grid[0]]
        data_start = 1
    else:
        hdr_rows = []

    if hdr_rows:
        num_cols = max(max_cols, max(len(r) for r in hdr_rows))
        combined: list[str] = []
        for col_i in range(num_cols):
            parts: list[str] = []
            for r in hdr_rows:
                val = r[col_i].strip() if col_i < len(r) else ""
                if val and val not in parts:
                    parts.append(val)
            combined.append(" ".join(parts).strip() or f"Column {col_i + 1}")
        headers = combined
    else:
        headers = [f"Column {i + 1}" for i in range(max_cols)]

    # If the first header cell is a standalone date lead-in (e.g. "December 31," or "As of")
    # and subsequent columns are years (e.g. "2018", "2017"), prepend it to those year headers.
    if headers and re.search(r"^(?:December|January|February|March|April|May|June|July|August|September|October|November)\s+\d{1,2},?$|^(?:As\s+of|Ended)", headers[0], re.I):
        lead = headers[0].rstrip(",").strip()
        if any(re.fullmatch(r"20\d{2}|19\d{2}", h.strip()) for h in headers[1:]):
            headers = [
                f"{lead}, {h.strip()}" if re.fullmatch(r"20\d{2}|19\d{2}", h.strip()) else h
                for h in headers
            ]

    row_texts: list[tuple[str, lxml_html.HtmlElement]] = []
    for idx in range(data_start, len(grid)):
        vals = grid[idx]
        # Skip repeated pure-spacer rows
        if all(not (v or "").strip() for v in vals):
            continue
        pairs: list[str] = []
        prev_val = ""
        col_i = 0
        while col_i < len(vals):
            val = (vals[col_i] or "").strip()
            if not val:
                col_i += 1
                continue
            # Merge standalone currency symbol with the adjacent numeric cell
            if val == "$" and col_i + 1 < len(vals) and (vals[col_i + 1] or "").strip():
                next_v = vals[col_i + 1].strip()
                val = f"${next_v}"
                hdr = headers[col_i + 1] if (col_i + 1) < len(headers) else f"Column {col_i + 2}"
                col_i += 2
            else:
                hdr = headers[col_i] if col_i < len(headers) else f"Column {col_i + 1}"
                col_i += 1
            # Deduplicate adjacent identical values emitted from colspan cells
            if val == prev_val and pairs:
                continue
            prev_val = val
            pairs.append(f"{hdr}: {val}")
        if pairs:
            row_str = " | ".join(pairs)
            if table_note and not row_texts:
                row_str = f"[{table_note}] {row_str}"
            row_texts.append((row_str, row_els[idx]))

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
    cleaned_html = re.sub(r"^\s*<\?xml[^?]*\?>\s*", "", raw_html or "", count=1, flags=re.I)
    try:
        tree = lxml_html.fromstring(cleaned_html or _EMPTY_HTML)
    except Exception:
        tree = lxml_html.fromstring(_EMPTY_HTML)

    title_nodes = tree.xpath("//title/text()")
    title = normalize_text(" ".join(title_nodes)) if title_nodes else ""
    if not title:
        fallback_nodes = tree.xpath("//*[contains(@class,'parties') or self::h1 or self::h4][1]")
        if fallback_nodes:
            title = normalize_text(fallback_nodes[0].text_content() or "")[:160]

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
    safety = sanitize_tree(tree, url=final_url)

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
        has_live_inj = any(
            w.kind == "injection_flag" and "Quoted/example" not in w.detail for w in warnings
        ) and not any(w.kind == "quoted_injection" for w in warnings)
        in_ugc_heading = any(
            re.search(r"\b(?:reviews?|comments?|forum|discussion)\b", h, re.I) for h in hpath
        )
        if has_live_inj and (not is_official or in_ugc_heading):
            safety.dropped_hidden_count += 1
            reason = "Live prompt-injection removed from user-generated section."
            if reason not in safety.dropped_reasons:
                safety.dropped_reasons.append(reason)
            if not any(w.kind == "injection_flag" for w in safety.warnings):
                safety.warnings.append(
                    WarningItem(
                        kind="injection_flag",
                        detail="Removed live prompt-injection content from user-generated section.",
                    )
                )
            return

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
                ptext = normalize_text(child.text_content())
                if ptext and len(ptext) < 110 and _SECTION_TITLE_RE.match(ptext) and not child.xpath(".//table|.//p|.//div"):
                    heading_stack[:] = [(l, h) for l, h in heading_stack if l < 2]
                    heading_stack.append((2, ptext))
                    add_block("heading", ptext, child)
                else:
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
            elif tag == "blockquote":
                if child.xpath(".//p"):
                    walk(child)
                else:
                    add_block("paragraph", child.text_content(), child)
            elif tag == "div" and not child.xpath(".//table|.//p|.//div"):
                dtext = normalize_text(child.text_content())
                if dtext and len(dtext) < 110 and _SECTION_TITLE_RE.match(dtext):
                    heading_stack[:] = [(l, h) for l, h in heading_stack if l < 2]
                    heading_stack.append((2, dtext))
                    add_block("heading", dtext, child)
                elif dtext and len(dtext) < 140 and _TABLE_NOTE_RE.search(dtext):
                    add_block("paragraph", dtext, child)
                else:
                    walk(child)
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


def _rects_overlap(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:
    ax0, ay0, ax1, ay1 = a
    bx0, by0, bx1, by1 = b
    if ax1 <= bx0 or bx1 <= ax0 or ay1 <= by0 or by1 <= ay0:
        return False
    inter_w = min(ax1, bx1) - max(ax0, bx0)
    inter_h = min(ay1, by1) - max(ay0, by0)
    area_a = max(1.0, (ax1 - ax0) * (ay1 - ay0))
    return (inter_w * inter_h) / area_a >= 0.4


def extract_pdf_page(
    url: str,
    final_url: str,
    pdf_bytes: bytes,
    role: str,
    settings: Settings,
) -> PageRecord:
    """Extract ordered text blocks and tables from PDF bytes with safety scanning."""
    fallback_stem = unquote(urlparse(final_url).path.rsplit("/", 1)[-1]).removesuffix(".pdf").strip() or "PDF Document"
    title = fallback_stem
    page_date: str | None = None
    page_version: str | None = None
    empty_tree = lxml_html.fromstring(_EMPTY_HTML)
    is_official = _is_official_page(final_url, empty_tree, title)

    blocks: list[Block] = []
    warnings_out: list[WarningItem] = []
    dropped_count = 0
    dropped_reasons: list[str] = []
    occ_counter: dict[str, int] = defaultdict(int)
    pos = 0

    def _emit_block(
        block_type: str,
        raw_text: str,
        hpath: list[str],
        table_headers: list[str] | None = None,
    ) -> None:
        nonlocal pos, dropped_count
        norm = normalize_text(raw_text)
        if not norm:
            return
        headers = table_headers or []
        base_key = f"{block_type}|{' > '.join(hpath)}|{', '.join(headers)}|{norm.lower()}"
        occ = occ_counter[base_key]
        occ_counter[base_key] += 1
        sid = compute_slice_id(block_type, hpath, headers, norm, occ)

        names, aliases = _extract_names_and_aliases(norm, [], hpath)
        blk_date = extract_date(norm) or page_date
        blk_ver = extract_version(norm) or page_version
        blk_dep = is_deprecated_text(norm) or is_deprecated_text(" ".join(hpath))
        blk_future = is_future_date(blk_date, settings.today_override)

        b_warns = detect_command_like_text(norm)
        has_live_inj = any(
            w.kind == "injection_flag" and "Quoted/example" not in w.detail for w in b_warns
        ) and not any(w.kind == "quoted_injection" for w in b_warns)
        if has_live_inj and not is_official:
            dropped_count += 1
            reason = "Live prompt-injection removed from PDF content."
            if reason not in dropped_reasons:
                dropped_reasons.append(reason)
            if not any(w.kind == "injection_flag" for w in warnings_out):
                warnings_out.append(
                    WarningItem(
                        kind="injection_flag",
                        detail="Removed live prompt-injection content from PDF.",
                    )
                )
            return

        status = "flagged" if b_warns else "current"
        if blk_dep and status == "current":
            status = "superseded"

        blocks.append(
            Block(
                slice_id=sid,
                block_type=block_type,
                position=pos,
                heading_path=list(hpath),
                text=norm,
                url=url,
                title=title,
                table_headers=headers,
                version=blk_ver,
                date=blk_date,
                is_official=is_official,
                is_canonical=True,
                is_deprecated=blk_dep,
                is_future=blk_future,
                names=names,
                aliases=aliases,
                warnings=b_warns,
                status=status,
            )
        )
        pos += 1

    max_pages = 20
    parsed_with_fitz = False
    try:
        import fitz  # type: ignore

        parsed_with_fitz = True
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        try:
            meta = doc.metadata or {}
            meta_title = normalize_text(str(meta.get("title") or ""))
            if meta_title:
                title = meta_title
                is_official = _is_official_page(final_url, empty_tree, title)
            meta_date_raw = " ".join(str(meta.get(k) or "") for k in ("modDate", "creationDate"))
            # Convert PDF D:YYYYMMDD... format if present
            m_pdf_d = re.search(r"D:(\d{4})(\d{2})(\d{2})", meta_date_raw)
            if m_pdf_d:
                page_date = f"{m_pdf_d.group(1)}-{m_pdf_d.group(2)}-{m_pdf_d.group(3)}"
            else:
                page_date = extract_date(meta_date_raw)
            page_version = extract_version(title)

            use_find_tables = len(doc) <= 12
            for p_idx in range(min(len(doc), max_pages)):
                pno = p_idx + 1
                hpath = [f"Page {pno}"]
                pdf_page = doc[p_idx]
                table_bboxes: list[tuple[float, float, float, float]] = []

                found_tables = []
                if use_find_tables:
                    try:
                        finder = pdf_page.find_tables()
                        found_tables = list(getattr(finder, "tables", None) or [])
                    except Exception:
                        found_tables = []

                for tbl in found_tables:
                    try:
                        bbox = getattr(tbl, "bbox", None)
                        rows = tbl.extract() or []
                    except Exception:
                        continue
                    clean_rows = [
                        [normalize_text(str(c)) if c is not None else "" for c in row]
                        for row in rows
                        if any(c is not None and str(c).strip() for c in row)
                    ]
                    if not clean_rows:
                        continue
                    if bbox and len(bbox) == 4:
                        table_bboxes.append((float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3])))
                    headers = [h or f"Column {i + 1}" for i, h in enumerate(clean_rows[0])]
                    data_rows = clean_rows[1:] if len(clean_rows) > 1 else []
                    for rvals in data_rows:
                        pairs = []
                        for ci, val in enumerate(rvals):
                            if not val:
                                continue
                            hdr = headers[ci] if ci < len(headers) else f"Column {ci + 1}"
                            pairs.append(f"{hdr}: {val}")
                        if pairs:
                            _emit_block("table_row", " | ".join(pairs), hpath, table_headers=headers)

                try:
                    raw_blocks = pdf_page.get_text("blocks", sort=True)
                except Exception:
                    raw_blocks = []

                for blk in raw_blocks:
                    if len(blk) < 5:
                        continue
                    b_type = blk[6] if len(blk) > 6 else 0
                    if b_type != 0:
                        continue
                    bbox_b = (float(blk[0]), float(blk[1]), float(blk[2]), float(blk[3]))
                    if any(_rects_overlap(bbox_b, tb) for tb in table_bboxes):
                        continue
                    b_text = normalize_text(str(blk[4] or ""))
                    if b_text:
                        _emit_block("paragraph", b_text, hpath)
        finally:
            doc.close()
    except ImportError:
        parsed_with_fitz = False
    except Exception:
        parsed_with_fitz = False

    if not parsed_with_fitz and not blocks:
        try:
            from pypdf import PdfReader  # type: ignore

            reader = PdfReader(io.BytesIO(pdf_bytes))
            if reader.metadata and getattr(reader.metadata, "title", None):
                meta_title = normalize_text(str(reader.metadata.title))
                if meta_title:
                    title = meta_title
                    is_official = _is_official_page(final_url, empty_tree, title)
            for p_idx, pdf_page in enumerate(reader.pages[:max_pages]):
                pno = p_idx + 1
                hpath = [title, f"Page {pno}"]
                text = pdf_page.extract_text() or ""
                for chunk in re.split(r"\n\s*\n", text):
                    norm = normalize_text(chunk)
                    if norm:
                        _emit_block("paragraph", norm, hpath)
        except Exception:
            pass

    if not page_date:
        for b in blocks:
            if b.date and not b.is_future:
                page_date = b.date
                break

    return PageRecord(
        url=url,
        canonical_url=final_url,
        title=title,
        role=role,
        version=page_version,
        date=page_date,
        is_official=is_official,
        is_canonical=True,
        rendered_with_js=False,
        blocks=blocks,
        outbound_links=[],
        warnings=warnings_out,
        dropped_hidden_count=dropped_count,
        dropped_reasons=dropped_reasons,
    )
