"""Compact, query-focused slices: the few rows and sentences an agent needs."""

from __future__ import annotations

import re
from typing import Any

from .exact import deciding_sentences, exact_rows, open_rows, open_sentences, render_rows, render_sentences, sentences_id
from .models import Block, PageRecord, _trim_why, block_kind, estimate_tokens
from .query import plan_query
from .rank import _FACTUAL_RE, _role_terms, score_blocks, stem, tokenize

_SENTENCE_RE = re.compile(r"(?<=[.!?”\"])\s+(?=[A-Z“\"(\[])")
_ABBREV_END_RE = re.compile(r"(?:\b(?:v|vs|No|Inc|Corp|Co|Mr|Mrs|Dr|St|Id|Cir|Ct|Stat|App|Supp|cf|U\. ?S|S)\.|\b[A-Z]\.)$")
_DATE_TEXT_RE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{4})\b",
    re.I,
)
MAX_SIDE_SLICES = 2
_FACT_LABELS = {"born", "found", "open", "launch", "dedicat", "design", "nam", "complet", "built", "died"}


def sentences(text: str) -> list[str]:
    out: list[str] = []
    for part in _SENTENCE_RE.split(text):
        if out and _ABBREV_END_RE.search(out[-1]):
            out[-1] += " " + part
        else:
            out.append(part)
    return out


def focus_sentences(text: str, query: str, max_len: int = 700) -> str:
    """Whole sentences around the best-matching one; never cuts a sentence."""
    if len(text) <= max_len:
        return text
    sents = sentences(text)
    want = {stem(t) for t in tokenize(query)}
    scores = [len(want & {stem(t) for t in tokenize(s)}) / (1 + len(s) / 900) for s in sents]
    best = max(range(len(sents)), key=lambda i: scores[i])
    lo = hi = best
    size = len(sents[best])
    while True:
        left = scores[lo - 1] if lo > 0 else -1.0
        right = scores[hi + 1] if hi + 1 < len(sents) else -1.0
        if left < 0 and right < 0:
            break
        i = lo - 1 if left > right else hi + 1
        if size + len(sents[i]) + 1 > max_len:
            break
        size += len(sents[i]) + 1
        lo, hi = min(lo, i), max(hi, i)
    return " ".join(sents[lo : hi + 1])


def _same_title(heading: str, title: str) -> bool:
    """Menus come before the article; its heading repeats the page title."""
    h, t = " ".join(tokenize(heading)), " ".join(tokenize(title))
    return bool(h) and len(h) > 5 and h in t


def article_facts(page: PageRecord, query: str, scored: list[tuple[Block, PageRecord, float]]) -> list[Block]:
    """Encyclopedia page: its opening paragraph, matching infobox rows, two best passages."""
    want = {stem(t) for t in tokenize(plan_query(query).core)}
    out: list[Block] = []
    lead = next((b for b in page.blocks[:80] if b.block_type == "paragraph" and len(b.text) > 90 and _usable(b)), None)
    if lead is not None:
        out.append(lead)
    for b in page.blocks[:80]:
        cells = [c for c in b.cells if c]
        if b.table_id >= 0 and len(cells) == 2 and len(cells[0]) <= 40:
            label = {stem(t) for t in tokenize(cells[0])}
            if label & want & {stem(x) for x in _FACT_LABELS} or label & want and len(label) <= 2:
                out.append(b)
        if len(out) >= 6:
            break
    for b, _, _ in scored:
        if len(out) >= 8 or sum(1 for x in out if x.table_id < 0) >= 3:
            break
        if b not in out and b.block_type != "heading" and b.table_id < 0 and _usable(b) and len(b.text) > 40:
            out.append(b)
    return out


def role_facts(page: PageRecord, query: str, role: str) -> list[Block]:
    """The facts on a page that matter to one kind of reader.

    The query only names the topic, so rank by the role's vocabulary, prefer
    concrete figures, the sections about the topic itself, and earlier text.
    """
    q = {stem(t) for t in tokenize(plan_query(query).core)}
    terms = {t: w for t, w in _role_terms(role).items() if w >= 0.6 and t not in q}
    n = max(1, len(page.blocks))
    ranked: list[tuple[float, Block]] = []
    seen: set[str] = set()
    for i, b in enumerate(page.blocks):
        if b.block_type == "heading" or not _usable(b) or len(b.text) < 30 or b.text in seen:
            continue
        seen.add(b.text)
        toks = {stem(t) for t in tokenize(b.text)}
        hits = sum(w for t, w in terms.items() if t in toks)
        if hits <= 0:
            continue
        head = b.heading_path[-1] if b.heading_path else ""
        h = {stem(t) for t in tokenize(head)}
        s = min(hits, 4.0) * (3.0 if _FACTUAL_RE.search(b.text) else 1.3 if re.search(r"\d", b.text) else 1.0) * (1.4 if toks & q else 1.0)
        s *= 1.6 if h and h <= q else 1.0
        s *= 1.3 if h & set(terms) else 1.0
        s *= 0.5 if any(re.search(r"\bexample|deprecated|legacy|previous", x, re.I) for x in b.heading_path) else 1.0
        s *= 1.0 / (0.6 + i / n)
        ranked.append((s, b))
    out: list[Block] = []
    used = 0
    covered: set[str] = set()
    pool = sorted(ranked, key=lambda r: -r[0])[:80]
    while pool and len(out) < 12:
        def gain(r: tuple[float, Block]) -> float:
            mine = {stem(t) for t in tokenize(r[1].text)} & set(terms)
            return r[0] * (0.35 + 0.65 * len(mine - covered) / max(1, len(mine)))

        k = max(range(len(pool)), key=lambda i: gain(pool[i]))
        _, b = pool.pop(k)
        cost = min(len(b.text), 450)
        if used + cost > 4000:
            continue
        out.append(b)
        used += cost
        covered |= {stem(t) for t in tokenize(b.text)} & set(terms)
    return out


def title_date(page: PageRecord) -> tuple[Block, str] | None:
    """The date printed at the top of the article itself, not in menus around it."""
    start = next((i for i, b in enumerate(page.blocks) if b.block_type == "heading" and _same_title(b.text, page.title)), 0)
    for blk in page.blocks[start : start + 15]:
        m = _DATE_TEXT_RE.search(blk.text)
        if m and len(blk.text) <= 300 and _usable(blk):
            return blk, m.group(0)
    return None


def _usable(block: Block) -> bool:
    if block.unverified_notice:
        return False
    if block.status == "flagged":
        inj = [w for w in block.warnings if w.kind in ("injection_flag", "quoted_injection")]
        return bool(inj) and all("Quoted/example" in w.detail for w in inj)
    return True


def pick_evidence(page: PageRecord, query: str, scored: list[tuple[Block, PageRecord, float]], role: str | None = None) -> list[Block]:
    """Greedy choice of blocks: strong matches first, preferring new query terms."""
    plan = plan_query(query)
    want = {stem(t) for t in tokenize(plan.core)}
    pool = []
    texts: set[str] = set()
    interests = {t for t, w in _role_terms(role).items() if w >= 0.6} if role and role != "anonymous" else set()
    for b, _, s in scored if interests else scored[:120]:
        if not _usable(b) or b.block_type == "heading" or b.text in texts:
            continue
        texts.add(b.text)
        if interests:
            # The query only names the topic; the role says which facts matter.
            hits = len(interests & {stem(t) for t in tokenize(b.text)})
            # Square root: one exact phrase match must not hide the other role facts.
            s = s**0.5 * (0.2 + min(hits, 4) * (1.6 if re.search(r"\d", b.text) else 1.0))
        pool.append((b, s))
    pool = sorted(pool, key=lambda it: -it[1])[:60]
    want |= interests
    if not pool:
        pool = [(b, s) for b, _, s in scored[:5] if _usable(b)]
    chosen: list[Block] = []
    covered: set[str] = set()
    limit = 8 if plan.is_claim else 7
    budget = 4800 if plan.is_claim else 2400
    top = pool[0][1] if pool else 0.0
    used = 0
    while pool and len(chosen) < limit:
        def gain(item: tuple[Block, float]) -> float:
            terms = want & {stem(t) for t in tokenize(item[0].text)}
            return item[1] * (0.6 + 0.4 * (len(terms - covered) / max(1, len(terms))))

        i = max(range(len(pool)), key=lambda k: gain(pool[k]))
        blk, sc = pool.pop(i)
        # A short label ("Inventory") scores low next to a long one, yet it can
        # be the second thing asked for: keep it when it adds a missing term.
        fresh_terms = (want & {stem(t) for t in tokenize(blk.text)}) - covered
        if sc < (0.06 if fresh_terms else 0.25) * top:
            continue
        cost = min(len(blk.text), 700)
        if chosen and used + cost > budget:
            continue
        chosen.append(blk)
        used += cost
        covered |= want & {stem(t) for t in tokenize(blk.text)}
    if plan.wants_dates:
        # A release page often states its date on a bare line under the title.
        dated = title_date(page)
        if dated and dated[0] not in chosen:
            chosen.insert(0, dated[0])
    return chosen


SHORT_PAGE_CHARS = 7000


def whole_short_page(page: PageRecord) -> list[Block]:
    """Every usable block of a short page; empty if the page is long.

    Below about 1,100 tokens, picking sentences saves nothing and risks losing
    a reply, an amendment or a condition.
    """
    usable = [b for b in page.blocks if _usable(b)]
    if usable and sum(len(b.text) + len(b.heading_path[-1] if b.heading_path else "") for b in usable) <= SHORT_PAGE_CHARS:
        return usable
    return []


def evidence_id(blocks: list[Block]) -> str:
    return "ev-" + ".".join(str(b.position) for b in blocks)


def render_evidence(page: PageRecord, blocks: list[Block], query: str = "", whole: bool = False) -> str:
    """Readable digest. Table rows keep their headers; text keeps its section."""
    lines: list[str] = [page.title] if page.title else []
    last = None
    for b in blocks:
        label = " > ".join([h for h in b.heading_path if h != b.text][-2:])
        if b.block_type == "table_row" and b.caption and b.caption not in label:
            label = f"{label} — {b.caption}" if label else b.caption
        if label and label != last and label != page.title:
            lines.append(f"[{label}]")
        last = label
        if b.block_type == "heading" and b.text in (page.title, last):
            continue
        if b.block_type == "table_row":
            head = b.col_headers[0] if b.col_headers else ""
            lines.append(b.text[len(head) + 2 :] if len(head) > 30 and b.text.startswith(head + ": ") else b.text)
        elif b is blocks[0] and "wikipedia.org" in page.url:
            # The first sentences define the subject and carry birth and death years.
            sents = sentences(b.text)
            lines.append(" ".join(sents[: max(1, next((i for i in range(1, len(sents) + 1) if len(" ".join(sents[:i])) > 380), len(sents)))]))
        elif whole:
            lines.append(b.text)  # a clause cut from a rule can be the clause that decides
        else:
            lines.append(focus_sentences(b.text, query, 700 if plan_query(query).is_claim else 450))
    return "\n".join(lines)


def open_evidence(page: PageRecord, slice_id: str, query: str = "") -> tuple[list[Block], str] | None:
    special = open_rows(page, slice_id) or open_sentences(page, slice_id)
    if special:
        return special
    if slice_id == "page":
        blocks = whole_short_page(page)
        return (blocks, render_evidence(page, blocks, query, whole=True)) if blocks else None
    if not re.fullmatch(r"ev-\d+(?:\.\d+)*", slice_id or ""):
        return None
    wanted = [int(p) for p in slice_id[3:].split(".")]
    by_pos = {b.position: b for b in page.blocks}
    blocks = [by_pos[p] for p in wanted if p in by_pos]
    if len(blocks) != len(wanted):
        return None
    return blocks, render_evidence(page, blocks, query)


def _item(slice_id: str, kind: str, title: str, content: str) -> dict[str, Any]:
    return {"slice_id": slice_id, "kind": kind, "title": _trim_why(title, 160), "tokens": estimate_tokens(content)}


def slice_title(b: Block) -> str:
    if b.unverified_notice:
        return "[Unverified notice claimed inside user reviews; not an official statement]"
    if b.block_type == "heading" or not b.heading_path:
        return b.text
    return f"{b.heading_path[-1]} — {b.text}"


def build_outline(page: PageRecord, query: str, content_of: Any, role: str | None = None, official_release: bool = False) -> list[dict[str, Any]]:
    """Best-evidence slice first, then a few alternatives. Small by design."""
    scored = score_blocks(query, [page], role=role) if (query or "").strip() else []
    if not scored:
        return [
            _item(b.slice_id, block_kind(b.block_type), slice_title(b), content_of(page, b))
            for b in page.blocks
            if b.block_type == "heading" or not b.heading_path or len(page.blocks) <= 40
        ][:40]
    out: list[dict[str, Any]] = []
    plan = plan_query(query)
    rows = exact_rows(page, query)
    if rows is not None:
        text = render_rows(page, rows.blocks, rows.cols)
        return [
            _item(rows.slice_id, "table", text.split("\n", 1)[1], text),
            _item(rows.blocks[0].slice_id, "table", "Whole table — " + (rows.blocks[0].caption or page.title), content_of(page, rows.blocks[0])),
        ]
    if plan.wants_dates and official_release:
        # The announcement's own date, and no other date that could be mistaken for it.
        dated = title_date(page)
        if dated:
            text = render_evidence(page, [dated[0]])
            return [_item(evidence_id([dated[0]]), "section", f"Release date — {dated[1]}", text)]
    if plan.is_claim:
        picks = deciding_sentences(page, query)
        if picks:
            text = render_sentences(page, picks)
            return [_item(sentences_id(picks), "section", text.split("\n", 2)[1], text)]
    full = whole_short_page(page)
    if full:
        chosen = []
    elif role and role != "anonymous" and (picked := role_facts(page, query, role)):
        chosen = picked
    elif "wikipedia.org" in page.url and not plan.wants_table:
        chosen = article_facts(page, query, scored)
    else:
        chosen = pick_evidence(page, query, scored, role=role)
    if full:
        lead = next((b for b, _, _ in scored if _usable(b)), full[0])
        kind = "table" if all(b.block_type == "table_row" for b in full) else "section"
        out.append(_item("page", kind, "Full page — " + slice_title(lead), render_evidence(page, full, plan_query(query).core, whole=True)))
    if chosen:
        digest = render_evidence(page, chosen, plan_query(query).core)
        kind = "table" if all(b.block_type == "table_row" for b in chosen) else "section"
        out.append(_item(evidence_id(chosen), kind, "Best evidence — " + slice_title(chosen[0]), digest))
    tables: set[int] = set()
    for b, _, _ in scored:
        if len(out) > MAX_SIDE_SLICES:
            break
        if b.table_id >= 0:
            if b.table_id in tables:
                continue
            tables.add(b.table_id)
        elif b.block_type != "heading" and len(b.text) < 25:
            continue
        out.append(_item(b.slice_id, block_kind(b.block_type), slice_title(b), content_of(page, b)))
    return out
