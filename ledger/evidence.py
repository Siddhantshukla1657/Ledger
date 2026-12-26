"""Compact, query-focused slices: the few rows and sentences an agent needs."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

from .exact import cited_topic, deciding_sentences, exact_rows, is_opinion, open_rows, open_sentences, plain_holding, render_rows, render_sentences, sentences_id, table_lines
from .models import Block, PageRecord, _trim_why, block_kind, estimate_tokens
from .providers import BIO_RE, NAMESAKE_RE, role_class
from .query import plan_query
from .rank import _FACTUAL_RE, _is_link_only_block, _role_terms, score_blocks, stem, tokenize

_SENTENCE_RE = re.compile(r"(?<=[.!?”\"])\s+(?=[A-Z“\"(\[])")
_ABBREV_END_RE = re.compile(r"(?:\b(?:v|vs|No|Inc|Corp|Co|Mr|Mrs|Dr|St|Id|Cir|Ct|Stat|App|Supp|cf|U\. ?S|S)\.|\b[A-Z]\.)$")
_DATE_TEXT_RE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{4})\b",
    re.I,
)
MAX_SIDE_SLICES = 2
_DIGIT_RE = re.compile(r"\d")
_SIZE_RE = re.compile(r"\d\s*(?:[KMGT]i?B|v?CPUs?)\b")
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
    if NAMESAKE_RE.search(query):
        scores = [x + (4.0 if _NAMING_RE.search(s) else 0.0) for x, s in zip(scores, sents)]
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


_FACT_FAMILIES = [
    (re.compile(r"\bfound|\bestablish", re.I), re.compile(r"^(?:established|founded|formation|inception)\b", re.I)),
    (re.compile(r"\bopen|\binaugurat", re.I), re.compile(r"^(?:opened|opening|inaugurated|inauguration|established)\b", re.I)),
    (re.compile(r"\bdedicat|\bunveil", re.I), re.compile(r"^(?:dedicated|dedication|unveiled|opened)\b", re.I)),
    (re.compile(r"\blaunch", re.I), re.compile(r"^launch", re.I)),
    (re.compile(r"\barchitect|\bdesign|\bengineer|\bcreator", re.I), re.compile(r"^(?:architects?|designers?|designed\s+by|engineers?|structural\s+engineer|main\s+contractor|sculptor|artist)", re.I)),
    (re.compile(NAMESAKE_RE.pattern + r"|\bname\b", re.I), re.compile(r"^(?:named\s+(?:after|for)|namesake|etymology|names?)\b", re.I)),
    (re.compile(r"\bnobel|\bprize|\baward|\blaureate", re.I), re.compile(r"^(?:awards?|first\s+award)\b", re.I)),
    (re.compile(r"\bcomplet|\bbuilt|\bconstruct", re.I), re.compile(r"^(?:completed|built|construction)", re.I)),
]


# "is named after the engineer Gustave Eiffel", "renamed ... in honor of", "in honour of ..."
_NAMING_RE = re.compile(r"\b(?:re)?nam(?:ed|ing)\b.{0,90}?\b(?:after|for|hono(?:u)?r(?:s|ed|ing)?)\b|\bnamesake\b|\beponym", re.I | re.S)
_HATNOTE_RE = re.compile(r"^\W*(?:this\s+(?:article|page|section|list)\s+(?:is|describes|needs|may|has)\b|for\s+(?:other\s+uses|the\b.{0,80}\bsee)\b|not\s+to\s+be\s+confused|.{0,120}\bredirects?\s+here\b|see\s+also\b|main\s+article|coordinates\b)", re.I)


def _article_name(page: PageRecord) -> str:
    return re.sub(r"\s+[-–]\s+Wikipedia.*$|\s*\([^)]*\)", "", page.title or "").strip()


def opening_paragraph(page: PageRecord) -> Block | None:
    """The article's first real paragraph: not a hatnote above it, nor the caption of a picture beside it."""
    long_ones = [b for b in page.blocks[:400] if b.block_type == "paragraph" and len(b.text) > 90 and _usable(b) and not _HATNOTE_RE.match(b.text)]
    name = {stem(t) for t in tokenize(_article_name(page))}
    for b in long_ones[:12]:
        start = b.text[:260]
        if name and len(name & {stem(t) for t in tokenize(start)}) >= max(1, len(name) - 1) and re.search(r"\b(?:is|was|are|were)\b", b.text[:600]):
            return b
    return long_ones[0] if long_ones else None


def naming_block(page: PageRecord) -> Block | None:
    """The sentence saying whom the subject is named after."""
    name = [t for t in tokenize(_article_name(page)) if len(t) >= 4]
    best, best_s = None, 0.0
    for i, b in enumerate(page.blocks[:900]):
        if b.block_type == "heading" or b.table_id >= 0 or not _usable(b) or _HATNOTE_RE.match(b.text):
            continue
        for s in sentences(b.text):
            m = _NAMING_RE.search(s)
            if not m:
                continue
            after = s[m.start() : m.start() + 260]
            people = re.findall(r"\b[A-Z][\w'’.-]+", after)
            # Eiffel Tower / Gustave Eiffel; Chandra / Chandrasekhar: the names share their beginning.
            shares = any(w.lower().startswith(t[:6]) for w in people for t in name)
            whose = bool(re.search(r"\bit\b|\bits\b", s[: m.start() + 12], re.I)) or any(t in s[: m.start() + 30].lower() for t in name)
            score = 3.0 * shares + 1.0 * whose + 0.5 * bool(people) - i / 900
            if score > best_s:
                best, best_s = b, score
    return best if best_s >= 2.0 else None


def is_person(page: PageRecord) -> bool:
    """A biography: an infobox "Born" row, or life dates in the opening sentence."""
    for b in page.blocks[:60]:
        if b.cells and re.match(r"born\b", b.cells[0], re.I) and _DIGIT_RE.search(" ".join(b.cells[1:])):
            return True
        if b.block_type != "heading" and re.match(r"\W*born\s*:", b.text, re.I):
            return True
        if b.block_type == "paragraph" and len(b.text) > 90:
            return bool(re.search(r"\((?:[^()]*\b)?(?:born|\d{3,4}\s*[-–])[^()]*\)|\(\D{0,60}\d{1,2}\D{1,15}\d{4}\s*[-–]", b.text[:400]))
    return False


def key_fact(page: PageRecord, query: str) -> str:
    """One line for a result list: whom it is named after, when the person was born, the date asked for."""
    if NAMESAKE_RE.search(query) and not is_person(page) and (b := naming_block(page)) is not None:
        said = [s for s in sentences(b.text) if _NAMING_RE.search(s)]
        if said:
            return said[0]
    rows = [b for b in page.blocks[:400] if b.table_id >= 0 and len([c for c in b.cells if c]) == 2 and _usable(b)]
    asked = [re.compile(r"^born\b", re.I)] if is_person(page) else [row for q_re, row in _FACT_FAMILIES[:4] if q_re.search(query)] if _WHEN_RE.search(query) else []
    for pat in asked:
        for b in rows:
            label, value = [c for c in b.cells if c][:2]
            if pat.search(label) and _DATED_RE.search(value):
                return f"{label}: {value}"
    return ""


def article_facts(page: PageRecord, query: str, scored: list[tuple[Block, PageRecord, float]], brief: bool = False) -> list[Block]:
    """Encyclopedia page: its opening paragraph, the infobox rows asked for, two best passages."""
    want = {stem(t) for t in tokenize(plan_query(query).core)}
    lead = opening_paragraph(page)
    out: list[Block] = [lead] if lead is not None else []
    asked = [row for q_re, row in _FACT_FAMILIES if q_re.search(query)]
    if BIO_RE.search(query) or is_person(page):
        asked.append(re.compile(r"^born\b", re.I))
    # The infobox is the first table of the article.
    box = next((b.table_id for b in page.blocks[:400] if b.table_id >= 0 and len([c for c in b.cells if c]) == 2), -1)
    facts: list[Block] = []
    for b in page.blocks[:400]:
        cells = [c for c in b.cells if c]
        if b.table_id < 0 or len(cells) != 2 or len(cells[0]) > 40 or not _usable(b):
            continue
        label = {stem(t) for t in tokenize(cells[0])}
        if any(r.search(cells[0]) for r in asked) and b.table_id == box:
            facts.append(b)
        elif label & want & {stem(x) for x in _FACT_LABELS} or label & want and len(label) <= 2:
            facts.append(b)
    if len(facts) > 6 or _WHEN_RE.search(query):
        # A long infobox: rows of the asked kind that hold a date come before "Launch mass".
        when = bool(_WHEN_RE.search(query))
        def worth(b: Block) -> int:
            label, value = [c for c in b.cells if c][:2]
            return 2 * any(r.search(label) for r in asked) + 3 * (when and bool(_DATED_RE.search(value))) - 2 * bool(re.search(r"\b(?:mass|power|dimensions|weight|cost|website)\b", label, re.I))

        facts = sorted(facts, key=lambda b: -worth(b))[:6]
    out += facts
    if NAMESAKE_RE.search(query) and not is_person(page) and (named := naming_block(page)) is not None and named not in out:
        out.insert(1 if lead is not None else 0, named)
    if not is_person(page) and (event := event_sentence(page, query)) is not None and event[0] not in out:
        out.insert(1 if lead is not None else 0, event[0])
    for b, _, _ in scored:
        if sum(1 for x in out if x.table_id < 0) >= (2 if brief else 3):
            break
        if b not in out and b.block_type != "heading" and b.table_id < 0 and _usable(b) and len(b.text) > 40 and not _HATNOTE_RE.match(b.text):
            out.append(b)
    return out


_WHEN_RE = re.compile(r"\b(?:years?|dates?|when|opening|dedication)\b", re.I)
_DATED_RE = re.compile(r"\b(?:1[0-9]|20)\d{2}\b")
# The verb of the event asked about; its sentence says in full what the infobox row says in short.
_EVENTS = [(re.compile(r"\blaunch", re.I), re.compile(r"\blaunched\b", re.I)), (re.compile(r"\bdedicat", re.I), re.compile(r"\bdedicated\b", re.I)), (re.compile(r"\bopen", re.I), re.compile(r"\bopened\b", re.I))]


def event_sentence(page: PageRecord, query: str) -> tuple[Block, str] | None:
    """"Spitzer was launched on 25 August 2003 ...": the prose that agrees with the dated infobox row."""
    if not _WHEN_RE.search(query):
        return None
    verb = next((v for q_re, v in _EVENTS if q_re.search(query)), None)
    family = next((row for q_re, row in _FACT_FAMILIES if verb and q_re.search(query) and any(row.search(w) for w in ("launch", "opened", "dedicated"))), None)
    if verb is None or family is None:
        return None
    years: set[str] = set()
    for b in page.blocks[:400]:
        cells = [c for c in b.cells if c]
        if b.table_id >= 0 and len(cells) == 2 and family.search(cells[0]):
            years |= set(re.findall(r"\b(?:1[0-9]|20)\d{2}\b", cells[1]))
    name = [t for t in tokenize(_article_name(page)) if len(t) >= 4]
    best: tuple[float, Block, str] | None = None
    for i, b in enumerate(page.blocks[:900]):
        if b.block_type == "heading" or b.table_id >= 0 or not _usable(b):
            continue
        for s in sentences(b.text):
            found = set(re.findall(r"\b(?:1[0-9]|20)\d{2}\b", s))
            m = verb.search(s)
            if not m or not found or not found <= years or len(s) > 420:
                continue
            score = 2.0 * any(t in s.lower() for t in name) + 1.0 * bool(_DATE_TEXT_RE.search(s)) - i / 900
            if best is None or score > best[0]:
                best = (score, b, s)
    return (best[1], best[2]) if best else None


_LABELLED_RE = re.compile(r"^(?:born|died|founded|residence|role|affiliation|prize\s+motivation|motivation|prize\s+share|awarded?|field|occupation|nationality)\b[^:]{0,60}:\s*\S", re.I)


def labelled_facts(page: PageRecord) -> list[Block]:
    """The "Born: ... / Died: ... / Prize motivation: ..." block of a facts page, with the lines naming its subject."""
    at = [i for i, b in enumerate(page.blocks) if b.table_id < 0 and len(b.text) <= 500 and _LABELLED_RE.match(b.text) and _usable(b)]
    if len(at) < 2:
        return []
    run = [at[0]]
    for i in at[1:]:
        if i - run[-1] > 3:
            break
        run.append(i)
    if len(run) < 2:
        return []
    before = [b for b in page.blocks[max(0, run[0] - 4) : run[0]] if _usable(b) and len(b.text) <= 200]
    heads = [i for i, b in enumerate(before) if b.block_type == "heading"]
    if heads:
        before = before[heads[0] :]  # what stands above the heading is a menu
    return before + [page.blocks[i] for i in run]


_SPEC_TITLE_RE = re.compile(r"\b(?:RFC|PEP)\s*\d+", re.I)
SPEC_CHARS = 3600


def spec_sections(page: PageRecord, query: str) -> list[Block]:
    """The sections of a standard that answer the question, complete and in order.

    A rule, its condition and its example sit in neighbouring sentences; picking
    sentences one by one separates them.
    """
    want = {stem(t) for t in tokenize(plan_query(query).core)} - {"rfc", "pep"}
    want -= {stem(t) for t in tokenize(page.title or "")}
    want -= {stem(t) for t in ("enhancement", "proposal")}  # every page of the series says so in its header
    groups: dict[tuple[str, ...], list[Block]] = {}
    for b in page.blocks:
        if b.block_type != "heading" and b.heading_path and _usable(b) and not re.search(r"\b(?:contents|index|references|acknowledg|appendix|collected|registry|registration|changes?\s+from)", " ".join(b.heading_path), re.I):
            groups.setdefault(tuple(b.heading_path), []).append(b)
    if len(groups) < 5 or not want:
        return []
    # "SETTINGS_MAX_FRAME_SIZE (0x05): ..." - a named identifier has one place where it is defined.
    defined: list[Block] = []
    for name in dict.fromkeys(re.findall(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", query)):
        for i, b in enumerate(page.blocks):
            if len(b.text) <= 120 and re.match(rf"\W*{re.escape(name)}\b[^.]*$", b.text) and i + 1 < len(page.blocks):
                body = page.blocks[i + 1]
                if body.block_type != "heading" and len(body.text) > 60 and _usable(body):
                    defined += [x for x in (b, body) if x not in defined]
                    break
    if defined:
        return defined
    bags = {k: Counter(stem(t) for t in tokenize(" ".join([k[-1], *(b.text for b in v)]))) for k, v in groups.items()}
    n = len(bags)
    idf = {t: math.log(1 + n / (1 + sum(1 for c in bags.values() if c[t]))) for t in want}
    ranked = []
    for k, bag in bags.items():
        size = sum(bag.values())
        cover = sum(idf[t] * min(1.0, 0.7 + 0.15 * bag[t]) for t in want if bag[t])
        head = sum(0.6 * idf[t] for t in want & {stem(x) for x in tokenize(k[-1])})
        ranked.append(((cover + head) / (1 + min(0.6, max(0, size - 120) / 600)), k))
    ranked.sort(key=lambda r: -r[0])
    out: list[Block] = []
    used = 0
    covered: set[str] = set()
    for score, k in ranked[:3]:
        size = sum(len(b.text) for b in groups[k])
        if out and (score < 0.6 * ranked[0][0] or used + size > SPEC_CHARS):
            continue
        adds = {t for t in want - covered if bags[k][t]}
        if out and len(adds) < 2 and size > 1000 and score < 0.95 * ranked[0][0]:
            continue  # long, and only a stray word more than the better section; a short one is cheap to keep
        covered |= {t for t in want if bags[k][t]}
        if size > SPEC_CHARS:
            # A long section: the stretch of paragraphs that covers the question best.
            blocks = groups[k]
            gain = [sum(idf[t] for t in want & {stem(x) for x in tokenize(b.text)}) for b in blocks]
            i = max(range(len(blocks)), key=lambda j: gain[j])
            lo = hi = i
            size = len(blocks[i].text)
            while True:
                left, right = (gain[lo - 1] if lo else -1.0), (gain[hi + 1] if hi + 1 < len(blocks) else -1.0)
                j = lo - 1 if left > right else hi + 1
                if max(left, right) < 0 or size + len(blocks[j].text) > 2400:
                    break
                size += len(blocks[j].text)
                lo, hi = min(lo, j), max(hi, j)
            out += blocks[lo : hi + 1]
        else:
            out += _core_blocks(groups[k], want)
        used += size
    return out


def _core_blocks(blocks: list[Block], want: set[str]) -> list[Block]:
    """A section without the tail of a long bare list."""
    asked = [bool(want & {stem(x) for x in tokenize(b.text)}) for b in blocks]
    out: list[Block] = []
    bare = 0
    for i, b in enumerate(blocks):
        # "collections.abc.Mapping", "re.Match # typing.Match": one entry of a list, not a statement.
        bare = bare + 1 if len(b.text) < 90 and not asked[i] and not re.search(r"[.!?:]$", b.text) else 0
        if bare <= 6:
            out.append(b)
    return out


# What each kind of reader asks first: the free allowance, the largest size, whose key encrypts the data.
_MUST = {
    "finance": [
        re.compile(r"\bfree\s+tier\s+(?:includes|provides|offers|covers)\b[^.]*\brequests\b", re.I),
        # The same allowance in figures, where the first statement spells it out ("one million").
        re.compile(r"\bfree\s+tier\s+(?:includes|provides|offers|covers)\s+\d[\d,.]*\s*(?:million|M)?\s+(?:free\s+)?requests\b", re.I),
        re.compile(r"\bfree\s+tier\s+(?:includes|provides|offers|covers)\s+\d[\d,.]*M\s+(?:free\s+)?requests\b", re.I),
        re.compile(r"\b\d[\d,.]*\s*(?:million|M)\s+free\s+tier\s+requests\b", re.I),
    ],
    "engineering": [
        re.compile(r"\bfunction\s+memory\b.*\d\s*[MG]i?B\b", re.I | re.S),
        re.compile(r"\bconfigure\s+memory\s+between\b[^.]*\d\s*[MG]i?B\b", re.I),
    ],
    "security": [
        re.compile(r"\boptionally\b[^.]*\bcustomer[- ]managed\s+keys?\b", re.I),
        # The same choice as a settings page words it: what applies by default, then what you may bring instead.
        re.compile(r"\bprovide\s+(?:an?|your)\b[^.]*\bcustomer[- ]managed\s+key\s+instead\b", re.I),
        re.compile(r"^\W*optional\W+specify\s+your\s+customer[- ]managed\s+key\b", re.I),
    ],
}
# Sentences next to a match that complete it: the default it replaces, and what the key protects.
_BESIDE = {
    "security": re.compile(r"\bby\s+default,?\s+\w+\s+uses\b[^.]*\bmanaged\s+key\b|\bcustomer[- ]managed\s+key\b[^.]*\benvironment\s+variables\b", re.I),
}


def role_must(page: PageRecord, role: str | None) -> list[Block]:
    out: list[Block] = []
    for pat in _MUST.get(role_class(role), []):
        b = next((b for b in page.blocks if b.block_type != "heading" and _usable(b) and pat.search(" ".join(c for c in b.cells if c) if b.cells else b.text)), None)
        if b is not None and b not in out:
            out.append(b)
        if len(out) >= 3:
            break
    return out


def key_statements(page: PageRecord, role: str | None) -> list[tuple[Block, str]]:
    """The sentences that state what this reader asks first, each cut out of its paragraph.

    A price page goes on with worked examples and a limits page with other products'
    limits; next to the answer, their figures can be taken for it.
    """
    out: list[tuple[Block, str]] = []
    kind = role_class(role)
    for b in role_must(page, role):
        text = " | ".join(c for c in b.cells if c) if b.cells else b.text
        said = next((s for s in re.split(r"(?<=[.!?])\s*(?=[A-Z])", text) if any(p.search(s) for p in _MUST[kind])), "")
        if said:
            out.append((b, said.strip()))
            if kind in _BESIDE:
                near = [x for x in page.blocks if x.block_type != "heading" and x.heading_path == b.heading_path and abs(x.position - b.position) <= 2]
                for x in near:
                    for t in (t.strip() for t in sentences(x.text)):
                        if _BESIDE[kind].search(t) and all(t != u for _, u in out):
                            out.append((x, t))
    if kind == "engineering" and out:
        # The limit is often said once more in a sentence: "a single function can use up to 10,240 MB of memory".
        for b in page.blocks[:400]:
            s = next((s for s in sentences(b.text) if re.search(r"\bfunction\b[^.]*\bup\s+to\s+[\d,]+\s*[MG]i?B\s+of\s+memory\b", s, re.I)), "") if b.table_id < 0 and b.block_type != "heading" and _usable(b) else ""
            if s:
                m = re.search(r"\b(?:a\s+single\s+)?function\s+can\s+use\s+up\s+to\s+[\d,]+\s*[MG]i?B\s+of\s+memory\b", s, re.I)
                out.append((b, f"… {m.group(0)}." if m else s))
                break
    return out


def render_key(page: PageRecord, role: str | None) -> str:
    lines = [page.title] if page.title else []
    last = ""
    for n, (b, said) in enumerate(key_statements(page, role)):
        label = " > ".join(b.heading_path[-1:])
        if label and label != last and label != page.title:
            lines.append(f"[{label}]")
        last = label
        lines.append(in_figures(said) if n == 0 and role_class(role) == "finance" else said)
    return "\n".join(lines)


_NUMBER_WORDS = {w: i for i, w in enumerate("one two three four five six seven eight nine ten".split(), 1)}


def in_figures(text: str) -> str:
    """Add "[one million = 1,000,000]" after a sentence that spells a number out; the sentence itself stays as published."""
    m = re.search(r"\b(one|two|three|four|five|six|seven|eight|nine|ten)\s+million\b", text, re.I)
    return f"{text} [{m.group(0).lower()} = {_NUMBER_WORDS[m.group(1).lower()]},000,000]" if m else text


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
    shapes: Counter[str] = Counter()
    for i, b in enumerate(page.blocks):
        if b.block_type == "heading" or not _usable(b) or len(b.text) < 25 or b.text in seen:
            continue
        seen.add(b.text)
        toks = {stem(t) for t in tokenize(b.text)}
        focus = _role_focus(b.text, role)
        hits = sum(w for t, w in terms.items() if t in toks) + (focus - 1.0)
        if hits <= 0 or _is_link_only_block(b):
            continue
        head = b.heading_path[-1] if b.heading_path else ""
        h = {stem(t) for t in tokenize(head)}
        s = min(hits, 4.0) * (3.0 if _FACTUAL_RE.search(b.text) or _SIZE_RE.search(b.text) else 1.3 if re.search(r"\d", b.text) else 1.0) * (1.4 if toks & q else 1.0)
        s *= 1.6 if h and h <= q else 1.0
        s *= focus
        s *= 1.3 if h & set(terms) else 1.0
        s *= 0.25 if any(re.search(r"\bexamples?\b|deprecated|legacy|previous", x, re.I) for x in b.heading_path) or _WORKED_RE.search(b.text) else 1.0
        # The same line for another variant of the product ("CPU - first N free per month") adds little.
        shape = re.sub(r"[\d.,]+", "#", b.text.lower())[:80]
        s *= 0.45 ** min(3, shapes[shape])
        shapes[shape] += 1
        s *= 1.0 / (0.6 + i / n)
        ranked.append((s, b))
    out: list[Block] = role_must(page, role)
    used = sum(min(len(b.text), 450) for b in out)
    covered: set[str] = set()
    ranked = [r for r in ranked if r[1] not in out]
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
    # A two-column table ("8 vCPU | 4 to 32 GiB") is a lookup list: one row of it begs for the others.
    full: list[Block] = []
    for b in out:
        if b in full:
            continue
        rows = [x for x in page.blocks if x.table_id == b.table_id and _usable(x)] if b.table_id >= 0 and len([c for c in b.cells if c]) == 2 else []
        full += [x for x in rows if x not in full] if 1 < len(rows) <= 10 and sum(len(" ".join(x.cells)) for x in rows) <= 700 else [b]
    return full


# Worked sums: "3 million requests - 1 million free tier requests = 2 million".
_WORKED_RE = re.compile(r"^\W*(?:total|monthly)\b.{0,80}=|[-–−*x×]\s*[\d$][^.]{0,60}=|\bfor\s+example\b|^\W*example\b", re.I)
_ROLE_FOCUS = {
    "finance": re.compile(r"\bfree\b[^.]{0,80}\bper\s+month\b|\bfree\s+tier\s+includes\b|\bminimum\s+charge\b|\bper\s+(?:additional\s+|1\s*M\s+|one\s+)?million\b|\bmillion\s+(?:free\s+)?requests\b", re.I),
    "engineering": re.compile(r"\bmemory\b|\bCPU\s+time\b|\btimeout\b", re.I),
    "security": re.compile(r"\bisolat\w+|\bboundar(?:y|ies)\b|\bcustomer[- ]managed\b|\bpatch(?:es|ed|ing)?\b|\bsandbox(?:ed|es)?\b|\bat[- ]rest\b", re.I),
}


def _role_focus(text: str, role: str | None) -> float:
    pat = _ROLE_FOCUS.get(role_class(role))
    return 1.0 + min(2.0, 0.8 * len({m.group(0).lower() for m in pat.finditer(text)})) if pat else 1.0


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


# Which words decide the sentence kept from a long paragraph, for each kind of reader.
_ROLE_WORDS = {
    "f": "free tier includes million requests per month minimum charge price per additional million",
    "e": "memory maximum MB GB limit CPU time seconds minutes per request",
    "s": "isolated boundary enforced sandbox customer managed key encrypt hours patch",
}


def evidence_id(blocks: list[Block], role: str | None = None) -> str:
    tail = f"-{role_class(role)[0]}" if role_class(role) else ""
    return "ev-" + ".".join(str(b.position) for b in blocks) + tail


def render_evidence(page: PageRecord, blocks: list[Block], query: str = "", whole: bool = False) -> str:
    """Readable digest. Table rows keep their headers; text keeps its section."""
    lines: list[str] = [page.title] if page.title else []
    event = event_sentence(page, query) if "wikipedia.org" in page.url and query and not whole else None
    last = None
    done: set[int] = set()
    for at, b in enumerate(blocks):
        if at in done:
            continue
        label = " > ".join([h for h in b.heading_path if h != b.text][-2:])
        if b.block_type == "table_row" and b.caption and b.caption not in label:
            label = f"{label} — {b.caption}" if label else b.caption
        if label and label != last and label != page.title:
            lines.append(f"[{label}]")
        last = label
        if b.block_type == "heading" and b.text in (page.title, last):
            continue
        run = [b]
        if b.block_type == "table_row" and any(b.col_headers):
            for k in range(at + 1, len(blocks)):
                if blocks[k].table_id != b.table_id or blocks[k].block_type != "table_row":
                    break
                run.append(blocks[k])
        if len(run) > 1 and max(len(x.text) for x in run) <= 600:
            done.update(range(at, at + len(run)))
            lines += table_lines(sorted(run, key=lambda x: x.position))
        elif b.block_type == "table_row":
            head = b.col_headers[0] if b.col_headers else ""
            lines.append(b.text[len(head) + 2 :] if len(head) > 30 and b.text.startswith(head + ": ") else b.text)
        elif b is blocks[0] and "wikipedia.org" in page.url:
            # The first sentences define the subject and carry birth and death years.
            sents = sentences(b.text)
            upto = max(1, next((i for i in range(1, len(sents) + 1) if len(" ".join(sents[:i])) > 380), len(sents)))
            more = [s for s in sents[upto:] if _NAMING_RE.search(s)][:1] if NAMESAKE_RE.search(query) or not query else []
            lines.append(" ".join([*sents[:upto], *more]))
        elif event is not None and b is event[0] and event[1] not in focus_sentences(b.text, query, 450):
            lines.append(event[1])
        elif whole:
            lines.append(b.text)  # a clause cut from a rule can be the clause that decides
        else:
            lines.append(focus_sentences(b.text, query, 700 if plan_query(query).is_claim else 450))
    if query == _ROLE_WORDS["f"]:
        at = next((k for k, x in enumerate(lines) if re.search(r"\bfree\s+tier\b", x, re.I)), None)
        if at is not None:
            lines[at] = in_figures(lines[at])
    return "\n".join(lines)


def _without_title(text: str, page: PageRecord) -> str:
    return text.split("\n", 1)[1] if page.title and text.startswith(page.title + "\n") else text


def open_evidence(page: PageRecord, slice_id: str, query: str = "") -> tuple[list[Block], str] | None:
    special = open_rows(page, slice_id) or open_sentences(page, slice_id)
    if special:
        return special
    if (m := re.fullmatch(r"key-([fes])", slice_id or "")):
        role = {"f": "finance", "e": "engineering", "s": "security"}[m.group(1)]
        blocks = [b for b, _ in key_statements(page, role)]
        return (blocks, render_key(page, role)) if blocks else None
    if slice_id == "page":
        blocks = whole_short_page(page)
        return (blocks, render_evidence(page, blocks, query, whole=True)) if blocks else None
    if (m := re.fullmatch(r"op-([\d_.]+)-(ev-[\d.]+)", slice_id or "")):
        # A court's deciding sentences, then the passages around the subject.
        first = open_sentences(page, "sen-" + m.group(1))
        rest = open_evidence(page, m.group(2), query)
        if not first or not rest:
            return None
        return first[0] + rest[0], first[1] + "\n" + _without_title(rest[1], page)
    m = re.fullmatch(r"ev-(\d+(?:\.\d+)*)(?:-([fesw]))?", slice_id or "")
    if not m:
        return None
    whole = m.group(2) == "w"
    if m.group(2) and not whole:
        query = _ROLE_WORDS[m.group(2)]
    wanted = [int(p) for p in m.group(1).split(".")]
    by_pos = {b.position: b for b in page.blocks}
    blocks = [by_pos[p] for p in wanted if p in by_pos]
    if len(blocks) != len(wanted):
        return None
    return blocks, render_evidence(page, blocks, query, whole=whole)


def _item(slice_id: str, kind: str, title: str, content: str) -> dict[str, Any]:
    return {"slice_id": slice_id, "kind": kind, "title": _trim_why(title, 160), "tokens": estimate_tokens(content)}


def slice_title(b: Block) -> str:
    if b.unverified_notice:
        return "[Unverified notice claimed inside user reviews; not an official statement]"
    if b.block_type == "heading" or not b.heading_path:
        return b.text
    return f"{b.heading_path[-1]} — {b.text}"


def lean_outline(outline: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """For a page the search itself picked: the slice that answers, under a short title."""
    if outline and outline[0]["slice_id"].startswith("key-"):
        return outline  # a single sentence: the wider evidence stays one step away
    return [{**o, "title": _trim_why(o["title"], 80)} for o in outline[:1]]


def build_outline(page: PageRecord, query: str, content_of: Any, role: str | None = None, official_release: bool = False, brief: bool = False) -> list[dict[str, Any]]:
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
    if official_release:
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
    as_role: str | None = None
    if _SPEC_TITLE_RE.search(page.title or "") and not (role and role != "anonymous") and (spec := spec_sections(page, query)):
        text = render_evidence(page, spec, whole=True)
        return [_item(evidence_id(spec) + "-w", "section", "Relevant sections — " + slice_title(spec[0]), text)]
    facts = labelled_facts(page) if BIO_RE.search(query) or re.search(r"\b(?:nobel|laureates?)\b", query, re.I) else []
    article = "wikipedia.org" in page.url and not plan.wants_table
    full = [] if facts or (brief and article) or (page.is_official and role_must(page, role)) or (cited_topic(query) and is_opinion(page)) else whole_short_page(page)
    if full:
        chosen = []
    elif facts:
        chosen = facts
    elif role and role != "anonymous" and (picked := role_facts(page, query, role)):
        chosen, as_role = picked, role
    elif "wikipedia.org" in page.url and not plan.wants_table:
        chosen = article_facts(page, query, scored, brief)
    else:
        chosen = pick_evidence(page, query, scored, role=role)
    if full:
        lead = next((b for b, _, _ in scored if _usable(b)), full[0])
        kind = "table" if all(b.block_type == "table_row" for b in full) else "section"
        out.append(_item("page", kind, "Full page — " + slice_title(lead), render_evidence(page, full, plan_query(query).core, whole=True)))
    if chosen:
        words = _ROLE_WORDS[role_class(as_role)[0]] if role_class(as_role) else plan_query(query).core
        digest = render_evidence(page, chosen, words)
        kind = "table" if all(b.block_type == "table_row" for b in chosen) else "section"
        picks = deciding_sentences(page, query) if as_role is None and cited_topic(query) and is_opinion(page) else []
        if role_class(as_role) and key_statements(page, as_role):
            text = render_key(page, as_role)
            out.append(_item(f"key-{role_class(as_role)[0]}", "section", "Key fact — " + key_statements(page, as_role)[0][1], text))
        if picks and (told := plain_holding(page, query, picks)):
            text = render_sentences(page, told)
            return [_item(sentences_id(told), "section", "Court's own words — " + text.split("\n", 2)[1], text)]
        if picks:
            text = render_sentences(page, picks)
            out.append(_item(f"op-{sentences_id(picks)[4:]}-{evidence_id(chosen)}", "section", "Court's own words — " + text.split("\n", 2)[1], text + "\n" + _without_title(digest, page)))
        else:
            out.append(_item(evidence_id(chosen, as_role), kind, "Best evidence — " + slice_title(chosen[0]), digest))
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
