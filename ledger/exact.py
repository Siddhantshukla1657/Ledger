"""Exact answers from tables and opinions: the asked row and column, the deciding sentence.

A reader given "Total assets" next to "Total current assets" can pick the wrong
one, so when a question names a row, only that row (and the asked column) is shown.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from .fresh import extract_all_dates
from .models import Block, PageRecord
from .query import QueryPlan, plan_query
from .rank import stem, tokenize

_NUM_RE = re.compile(r"\d")
_DAY_RE = re.compile(r"(?<!\d)(?!(?:1[6-9]|20)\d\d(?!\d))\d")  # any number that is not a bare year
_GENERIC = {
    stem(w) for w in (
        "total", "assets", "liabilities", "equity", "net", "other", "number", "country", "year", "population", "state", "medals", "medal",
        "rank", "table", "amount", "current", "answer", "census", "group", "team", "nation", "bronze", "silver", "gold", "goals", "united", "page",
    )
}
_CHANGE_RE = re.compile(r"\b(?:increase|change|growth|decrease|decline|gain)\b", re.I)
_YEAR_RE = re.compile(r"\b(?:1[6-9]|20)\d{2}\b")


def _stems(text: str) -> list[str]:
    return [stem(t) for t in tokenize(text)]


def _dates(text: str) -> set[str]:
    return set(extract_all_dates(re.sub(r",(?=\d{4})", ", ", text or "")))


@dataclass
class ExactRows:
    blocks: list[Block]
    cols: list[int]  # empty = show every column
    score: float
    labels: int
    on_statement: bool = False  # found in the financial statement the question names

    @property
    def slice_id(self) -> str:
        sid = "row-" + ".".join(str(b.position) for b in self.blocks)
        return sid + ("-c" + ".".join(map(str, self.cols)) if self.cols else "")


def _labels(block: Block) -> list[tuple[int, list[str]]]:
    """(column, stems) for each cell that could name the row."""
    out: list[tuple[int, list[str]]] = []
    for i, cell in enumerate(block.cells[:4]):
        if not cell or len(cell) > 160 or not re.search(r"[A-Za-z]{3}", cell):
            continue
        plain = re.sub(r"\([^)]*\)|\[[^\]]*\]|[*†‡^]", " ", cell)
        out.append((i, _stems(plain)))
        head = re.split(r"[,:;(]", plain)[0]
        if head and head != plain:
            out.append((i, _stems(head)))
    return out


def _window(label: list[str], q: list[str]) -> tuple[int, int] | None:
    n = len(label)
    if not n or n > len(q):
        return None
    # As written first: in "total current liabilities total liabilities" the words "liabilities total" are no label.
    for i in range(len(q) - n + 1):
        if q[i : i + n] == label:
            return i, i + n
    want = Counter(label)
    for i in range(len(q) - n + 1):
        if Counter(q[i : i + n]) == want:
            return i, i + n
    return None


def _named_years(text: str) -> set[str]:
    """Years asked about, leaving out the one that only names the report ("FY2019 Form 10-K")."""
    rest = re.sub(r"\b(?:FY|fiscal(?:\s+year)?)\s*\d{4}\b|\b\d{4}\s+(?:annual\s+report|form\b|10-?K)", " ", text, flags=re.I)
    return set(_YEAR_RE.findall(rest))


def _pick_columns(block: Block, label_col: int, plan: QueryPlan, q_set: set[str]) -> list[int]:
    heads = block.col_headers
    if not heads:
        return []
    filled = [i for i, c in enumerate(block.cells) if c and i != label_col and i < len(heads)]
    dates = _dates(plan.core)
    if dates:
        hit = [i for i in filled if _dates(heads[i]) & dates]
        if not hit:
            years = {d[:4] for d in dates}
            hit = [i for i in filled if set(_YEAR_RE.findall(heads[i])) & years]
        if hit:
            # "December 31, 2023 and 2022": the second year is asked for as well.
            more = _named_years(plan.raw) - {d[:4] for d in dates}
            return [i for i in filled if i in hit or set(_YEAR_RE.findall(heads[i])) & more]
    if plan.statement:
        return []
    if _CHANGE_RE.search(plan.core):
        change = [i for i in filled if _CHANGE_RE.search(heads[i]) or "±" in heads[i]]
        no_pct = [i for i in change if "%" not in heads[i] and "percent" not in heads[i].lower() and "%" not in block.cells[i]]
        return no_pct or change
    hit = []
    for i in filled:
        h = _stems(heads[i])
        if "%" in heads[i] and not re.search(r"percent|%|share", plan.core, re.I):
            continue
        if re.fullmatch(r"\W*(?:rank(?:ing)?|pos(?:ition)?|no|r)\W*", heads[i], re.I):
            continue
        if h and set(h) <= q_set and _NUM_RE.search(block.cells[i]):
            hit.append(i)
    return hit


def _group_total(page: PageRecord, b: Block) -> Block | None:
    """"Inventory, at lower of cost:" / "Finished goods" / "Total": the figure asked for is the total."""
    rows = [x for x in page.blocks if x.table_id == b.table_id and x.position > b.position][:7]
    for x in rows:
        label = next((c for c in x.cells if c and re.search(r"[A-Za-z]{2}", c)), "")
        if re.match(r"total\b", label, re.I) and any(_NUM_RE.search(c) for c in x.cells):
            return x if len(_stems(label)) <= 1 or set(_stems(label)) - {"total"} <= set(_stems(" ".join(b.cells))) else None
        if not any(_NUM_RE.search(c) for c in x.cells):
            return None
    return None


_SPEC_RE = re.compile(r"\bPEP\s*\d+", re.I)


def identifier_rows(page: PageRecord, query: str) -> ExactRows | None:
    """Rows of a specification's table that start with a name the question lists ("asynchat", "audioop")."""
    asked = {t.lower() for t in re.findall(r"[A-Za-z_][\w.-]{2,}", query)} - {"module", "modules", "name", "version", "library", "standard", "type", "table"}
    tables: dict[int, list[Block]] = {}
    for b in page.blocks:
        name = next((c for c in b.cells if c), "") if b.table_id >= 0 and not b.unverified_notice else ""
        if name and " " not in name.strip() and name.strip().lower() in asked and len([c for c in b.cells if c]) >= 3:
            tables.setdefault(b.table_id, []).append(b)
    if not tables:
        return None
    best = max(tables.values(), key=lambda rows: (len(rows), len(rows[0].cells)))
    if len(best) == 1:
        # One name of a short table: its neighbours are what it is compared with.
        whole = [b for b in page.blocks if b.table_id == best[0].table_id and not b.unverified_notice]
        if sum(len(b.text) for b in whole) <= 3500:
            best = best + [b for b in whole if b is not best[0]]
            return ExactRows(best, [], 1.0, 1)
    return ExactRows(best[:8], [], float(len(best)), len(best))


def covers_year(page: PageRecord, rows: ExactRows, query: str) -> bool:
    """False for "all-time medal table" when the question is about 2004: right row, wrong table."""
    if not any(re.search(r"\d", c) for b in rows.blocks for i, c in enumerate(b.cells) if not rows.cols or i in rows.cols):
        return False  # "Morocco | Morocco": a menu row, not an answer
    plan = plan_query(query)
    years = set(_YEAR_RE.findall(plan.core))
    if plan.statement or not years:
        return True
    b = rows.blocks[0]
    shown = " ".join([page.title or "", page.url, b.caption or "", *b.heading_path, *b.col_headers, *(c for x in rows.blocks for c in x.cells)])
    return bool(years & set(_YEAR_RE.findall(re.sub(r"\b\d{4}\s*[-–]\s*\d{4}\b", " ", shown))))


def exact_rows(page: PageRecord, query: str) -> ExactRows | None:
    """Rows whose label is named in the question, from the best-fitting table."""
    plan = plan_query(query)
    if _SPEC_RE.match(page.title or ""):
        return identifier_rows(page, query) if re.search(r"\btables?\b", plan.raw, re.I) else None
    if not plan.wants_table:
        return None
    q = _stems(plan.core)
    q_set = set(q)
    neg = set(_stems(plan.negated)) - q_set
    proper = {stem(t.lower()) for t in re.findall(r"(?<![.?!]\s)(?<!^)\b[A-ZÀ-Þ][\w’'-]{2,}", plan.core) for t in tokenize(t)}
    tables: dict[int, list[tuple[Block, tuple[int, int], int, int]]] = {}
    weak: dict[int, list[tuple[Block, tuple[int, int], int, int]]] = {}
    for b in page.blocks:
        if b.table_id < 0 or b.unverified_notice:
            continue
        shown = b
        if not any(_NUM_RE.search(c) for c in b.cells):
            total = _group_total(page, b) if plan.statement else None
            if total is None:
                continue
            shown = total
        best: tuple[Block, tuple[int, int], int, int] | None = None
        for col, lab in _labels(b):
            if len(set(lab) - _GENERIC) == 0 and len(lab) < 2:
                continue
            if len(lab) == 1 and not plan.statement and lab[0] not in proper:
                if len(lab[0]) >= 3 and (w := _window(lab, q)) and any(_NUM_RE.search(c) for i, c in enumerate(b.cells) if i != col):
                    weak.setdefault(b.table_id, []).append((b, w, 1, col))
                continue
            w = _window(lab, q)
            if w and (best is None or w[1] - w[0] > best[2]):
                best = (shown, w, w[1] - w[0], col)
        if best and any(_NUM_RE.search(c) for i, c in enumerate(shown.cells) if i != best[3]):
            tables.setdefault(b.table_id, []).append(best)
    found: ExactRows | None = None
    for tid, rows in tables.items():
        # "real and double precision": a plain word counts as a row name beside another row name.
        ends = {e for r in rows for e in r[1]}
        rows += [r for r in weak.get(tid, []) if set(r[1]) & ends]
        rows.sort(key=lambda r: -r[2])
        kept: list[tuple[Block, tuple[int, int], int, int]] = []
        for r in rows:
            # "Current assets" lies inside "Total current assets": keep the longer label only.
            if any(r[1][0] < k[1][1] and k[1][0] < r[1][1] for k in kept):
                continue
            kept.append(r)
        kept.sort(key=lambda r: r[1][0])
        first = kept[0][0]
        name = f"{' '.join(first.heading_path[1:] or first.heading_path)} {first.caption}"
        heads = " ".join(first.col_headers)
        name_set = set(_stems(name))
        on_statement = False
        score = 1.0 * sum(r[2] for r in kept) + 0.8 * len(name_set & q_set) + 0.6 * len(set(_stems(heads)) & q_set)
        title = set(_stems(re.sub(r"\s*[-–|]\s*Wikipedia.*$", "", page.title or ""))) if not plan.statement else set()
        # "2018 FIFA World Cup Group D" is a worse home for the answer than "2018 FIFA World Cup".
        score += 0.4 * len(title & q_set) - 0.6 * len(title - q_set)
        if re.search(r"\b(?:qualification|qualifying|qualifiers?|group\s+[A-Z]|squads?|knockout|play-?offs?)\b", page.title or "", re.I) and title - q_set:
            score -= 5.0  # a page on one part of the event: its rows count other matches
        elif len(title) >= 3 and title <= q_set and re.search(r"\d{4}", page.title or ""):
            score += 2.0  # the article the question names
        score -= 1.5 * len((name_set | title) & neg)
        if plan.statement:
            where = f"{name} {page.title if first.table_id == 0 else ''} {heads}".lower()
            key = "balance sheet" if "balance" in plan.statement else plan.statement.split(" of ")[-1]
            alt = ("financial position", "financial condition") if key == "balance sheet" else ("balance sheet",) if "position" in key else ()
            if any(k.rstrip("s") in where for k in (key, *alt)) and "parenthetical" not in where:
                score += 6.0
                on_statement = True
            # The statement itself is a long table; a note repeating one figure is short.
            score += min(3.0, sum(1 for b in page.blocks if b.table_id == first.table_id) / 10)
        cols = _pick_columns(first, kept[0][3], plan, q_set)
        if len(kept) > 1 and not plan.statement and len([h for h in first.col_headers if h]) <= 4:
            cols = []  # several rows of a small table: the other column may be the code asked for
        if len(kept) > 1 and plan.statement and len(cols) == 1:
            # Several lines of a statement are read side by side with the comparison year printed next to them.
            years = [i for i, h in enumerate(first.col_headers) if _YEAR_RE.search(h) and i < len(first.cells) and _NUM_RE.search(first.cells[i])]
            cols = years if cols[0] in years and len(years) == 2 else cols
        if not cols and not plan.statement and all(set(_stems(r[0].cells[r[3]])) <= set(_stems(page.title or "")) for r in kept if r[3] < len(r[0].cells)):
            # "FIFA World Cup finals | 1998 2006 2018" at the foot of a page on a World Cup:
            # the row is named like the page itself, and no column is the one asked for.
            continue
        score += 2.5 if cols else 0.0
        if not plan.statement:
            # A group table repeats a team with its group-stage figures only.
            if re.search(r"\bgroup\b", name, re.I) and "group" not in q_set:
                score -= 2.5
            if re.search(r"\b(?:overall|final|ranking|standings)\b", name, re.I) and re.search(r"\b(?:overall|final|standings|rankings?|full|tournament|all)\b", plan.raw, re.I):
                score += 1.0
            if "group" not in q_set and re.search(r"\b(?:standings|tournament|goals|GF|GA)\b", plan.raw):
                # The same team stands in a group table (3 played) and in the full one (7 played).
                at = next((i for i, h in enumerate(first.col_headers) if re.fullmatch(r"\W*(?:Pld|MP|GP|P|Played|Matches(?:\s+played)?|Games(?:\s+played)?)\W*", h, re.I)), -1)
                if 0 <= at < len(first.cells) and (m := re.match(r"\d{1,2}\b", first.cells[at])):
                    score += 0.8 * min(7, int(m.group(0)))
        if plan.statement and not cols and len(asked := _dates(plan.core)) == 1:
            # No year above the columns: statements print the reporting year first.
            year = next(iter(asked))[:4]
            nums = [i for i, c in enumerate(first.cells) if c and i != kept[0][3] and _NUM_RE.search(c)]
            if len(nums) > 1 and not any(_YEAR_RE.search(h) for h in first.col_headers) and year in f"{page.url} {page.title} {page.date}":
                cols = nums[:1]
        if found is None or score > found.score:
            found = ExactRows([r[0] for r in kept], cols, score, len(kept), on_statement)
    return found


def _plain_cell(c: str) -> str:
    c = re.sub(r"^\$\s+(?=[\d(])", "$", c)
    return re.sub(r"\s*(?:\[[A-Za-z0-9]{1,3}\]|[*†‡§])+\s*$", "", c).strip()


def table_lines(blocks: list[Block], cols: list[int] | None = None, names: dict[int, str] | None = None) -> list[str]:
    """Header once, then each row's own cells side by side, as printed in the table.

    Repeating the header inside every cell separates figures that belong together.
    """
    first = blocks[0]
    width = max(len(b.cells) for b in blocks)
    shown = [i for i in range(width) if any(i < len(b.cells) and b.cells[i] for b in blocks)]
    if cols:
        label_i = next((i for i, c in enumerate(first.cells) if c and i not in cols and re.search(r"[A-Za-z]{2}", c)), None)
        shown = [i for i in shown if i in cols or i == label_i]
    heads = [re.sub(r",(?=\d{4}\b)", ", ", first.col_headers[i]).strip() if i < len(first.col_headers) else "" for i in shown]
    titled = any(heads)
    if titled and (not heads[0] or len(heads[0]) > 40):
        heads[0] = "Item"  # an unnamed first column still needs its place, or every heading shifts
    lines = [" | ".join(h or "-" for h in heads)] if titled else []
    for b in blocks:
        cells = [_plain_cell(b.cells[i]) if i < len(b.cells) else "" for i in shown]
        if names and b.position in names:
            k = next((j for j, c in enumerate(cells) if re.search(r"[A-Za-z]{2}", c)), 0)
            cells[k] = names[b.position]
        empty = "" if not titled else "-"
        lines.append(" | ".join(c or empty for c in cells) if titled else " | ".join(c for c in cells if c))
    return [ln for ln in lines if ln.strip(" |-")]


def _short_head(b: Block, i: int, only: bool) -> str:
    """Column heading; for one figure "September 30, 2023" becomes "2023", unless two columns share that year.

    A day number beside the figure ("43,715 (September 30, 2023)") can be taken for the answer.
    """
    h = re.sub(r",(?=\d{4}\b)", ", ", b.col_headers[i]) if i < len(b.col_headers) else ""
    years = _YEAR_RE.findall(h)
    if only and _DAY_RE.search(h) and len(set(years)) == 1 and len(_dates(h)) == 1:
        same = [j for j, x in enumerate(b.col_headers) if years[0] in x and j < len(b.cells) and _NUM_RE.search(b.cells[j])]
        if len(same) == 1:
            return years[0]
    return h


def _short_unit(unit: str) -> str:
    """"(In millions, except number of shares, which are reflected in thousands...)" -> "In millions"."""
    m = re.search(r"((?:(?:US\s+)?dollars|amounts|USD|\$)?\s*\bin\s+(?:millions|thousands|billions)(?:\s+of\s+(?:US\s+)?dollars)?)", unit, re.I)
    return m.group(1).strip() if m and re.search(r"except", unit, re.I) else unit


def _row_text(b: Block, cols: list[int]) -> str:
    label = next((c for c in b.cells if c and re.search(r"[A-Za-z]{2}", c)), "")
    label_i = b.cells.index(label) if label else -1
    parts = []
    for i, c in enumerate(b.cells):
        if not c or i == label_i or (cols and i not in cols):
            continue
        h = _short_head(b, i, len(cols) == 1)
        # The figure follows the row name directly. A date in between ("Goodwill - June 30, 2023: 67,886")
        # puts another number first, and a reader looking for the figure can take the 30.
        parts.append(f"{c} ({h})" if h and _DAY_RE.search(h) else f"{h}: {c}" if h else c)
    return f"{_plain_cell(label)} — {'; '.join(parts)}"


def render_rows(page: PageRecord, blocks: list[Block], cols: list[int]) -> str:
    first = blocks[0]
    # "aapl-20230930" is a file name, not a title.
    where = [page.title] if page.title and not re.fullmatch(r"[a-z]+-\d{8}\w*", page.title) else []
    for x in (first.heading_path[-1] if first.heading_path else "", first.caption):
        if x and x not in where and x != page.title:
            where.append(x if len(x) < 40 else _short_unit(x))
    rows = []
    names: dict[int, str] = {}
    for b in blocks:
        text = _row_text(b, cols)
        if re.match(r"total\s+—", text, re.I):
            group = next((x for x in reversed(page.blocks[: b.position]) if x.table_id == b.table_id and not any(_NUM_RE.search(c) for c in x.cells)), None)
            if group is not None:
                label = next((c for c in group.cells if c), group.text)
                names[b.position] = re.split(r"[,:(]", label)[0].strip()
                text = f"{names[b.position]} — {text}"
        rows.append(text)
    unit = next((h for h in first.col_headers if re.search(r"million|thousand|billion", h, re.I)), "") or first.unit_note
    if not unit and (m := re.search(r"\| (\(?[^|]{0,60}\bin (?:millions|thousands|billions)\b[^|]*)$", first.text, re.I)):
        unit = m.group(1)  # a unit line inside the table is kept at the end of each row's text
    unit = _short_unit(unit)
    if unit and unit.lower() not in " ".join(where).lower():
        where.append(unit)
    where = where or [page.title or page.url]
    lines = rows
    if len(blocks) > 1 or len(cols) != 1:
        same = len({b.table_id for b in blocks}) == 1
        grid = table_lines(blocks, cols, names) if same else []
        if grid:
            lines = grid
    return " · ".join(where) + "\n" + "\n".join(lines)


def open_rows(page: PageRecord, slice_id: str) -> tuple[list[Block], str] | None:
    m = re.fullmatch(r"row-(\d+(?:\.\d+)*)(?:-c(\d+(?:\.\d+)*))?", slice_id or "")
    if not m:
        return None
    by_pos = {b.position: b for b in page.blocks}
    blocks = [by_pos[int(p)] for p in m.group(1).split(".") if int(p) in by_pos]
    cols = [int(c) for c in (m.group(2) or "").split(".") if c]
    return (blocks, render_rows(page, blocks, cols)) if blocks else None


# ---------------------------------------------------------------- opinions

_SENT_RE = re.compile(r"(?<=[.!?”\"])\s+(?=[A-Z“\"(\[])")
_ABBR_RE = re.compile(r"(?:\b(?:v|vs|No|Nos|Inc|Corp|Co|Mr|Mrs|Dr|St|Id|Cir|Ct|Stat|App|Supp|cf|Cf|e\.\s?g|i\.\s?e|Sec|Art|Amend|Const|U\.\s?S|S)\.|\b[A-Z]\.)$")
_CONCLUDE_RE = re.compile(
    r"\b(?:we\s+(?:\w+\s+)?(?:hold|conclude|find|agree|reject)|held|therefore|accordingly|must|cannot|can\s+not|no\s+(?:constitutional\s+)?right|there\s+is\s+no|has\s+no|inherently|unless|does\s+not)\b",
    re.I,
)


def split_sentences(text: str) -> list[str]:
    out: list[str] = []
    for part in _SENT_RE.split(text):
        if out and _ABBR_RE.search(out[-1]):
            out[-1] += " " + part
        else:
            out.append(part)
    return out


CITE_RE = re.compile(r"\b\d{1,4}\s+(?:F\.?\s*(?:4th|3d|2d)|F\.|U\.\s?S\.|S\.?\s*Ct\.)\s+\d{1,4}\b(?:\s*\([^)]*\d{4}\))?", re.I)
_COURT_WORDS_RE = re.compile(r"\b(?:majority|court|supreme|opinion|holding|held|exact|sentence|quote|case|about|decision|dissent)\b", re.I)


def cited_topic(query: str) -> str:
    """What a search for a cited case is about: its words without the case name and citation."""
    m = CITE_RE.search(query or "")
    if not m or plan_query(query).is_claim:
        return ""
    after = _COURT_WORDS_RE.sub(" ", query[m.end():])
    return " ".join(after.split()) if len(_stems(after)) >= 2 else ""


def is_opinion(page: PageRecord) -> bool:
    return bool(re.search(r"\bv\.?\s", page.title or "") or re.search(r"static\.case\.law|/supremecourt/text/|supreme\.justia\.com/cases", page.url))


def deciding_sentences(page: PageRecord, query: str, limit: int = 6) -> list[tuple[Block, int]]:
    """Sentences of the court's opinion closest to the claim, conclusions first."""
    topic = cited_topic(query)
    want = set(_stems(topic or plan_query(query).core))
    pool: list[tuple[Block, int, str, set[str]]] = []
    body = page.blocks
    if topic:
        # Some texts print the reporter's syllabus and the lawyers' names above the opinion, and notes below it.
        start = next((i for i, b in enumerate(body) if _DELIVERED_RE.search(b.text)), -1)
        if 0 <= start < 0.6 * len(body):
            body = body[start + 1 :]
        end = next((i for i, b in enumerate(body) if re.match(r"\W*footnotes?\W*$", b.text, re.I)), len(body))
        body = body[:end] if end > 5 else body
        # A page can carry every opinion under one heading: stop where another justice starts to write.
        other = next((i for i, b in enumerate(body) if i > 2 and _SEPARATE_RE.match(b.text)), len(body))
        body = body[:other]
    for b in body:
        part = (b.heading_path[0] if b.heading_path else "").lower()
        if b.block_type == "heading" or "dissent" in part or "concur" in part or "head matter" in part:
            continue
        for i, s in enumerate(split_sentences(b.text)):
            if 25 <= len(s) <= 1200:
                toks = _stems(s)
                # "unequal" answers a claim about "equal".
                pool.append((b, i, s, set(toks) | {t[2:] for t in toks if t.startswith(("un", "in")) and t[2:] in want}))
    if not pool:
        return []
    df = Counter(t for p in pool for t in p[3] & want)
    n = len(pool)
    ranked = []
    for b, i, s, toks in pool:
        gain = sum(math.log(1 + n / df[t]) for t in toks & want)
        if len(toks & want) < 2:
            continue
        gain /= 1 + len(s) / 420
        if _CONCLUDE_RE.search(s):
            gain *= 1.35
        ranked.append((gain, b, i))
    ranked.sort(key=lambda r: -r[0])
    picks = [(b, i) for _, b, i in ranked[:limit]]
    if not topic:
        return picks
    held = _holding(pool, want)
    strong = held[1] >= 2
    extra = [p for p in held[0] if p not in picks] if not strong else held[0]
    return [*extra, *(p for p in picks if p not in extra)] if strong else [*picks, *extra]


_SEPARATE_RE = re.compile(
    r"\W*(?:(?:Mr\.|Mrs\.|Ms\.)\s+)?(?:The\s+)?(?:Chief\s+)?Justice\s+[A-Z][\w'’.]+(?:\s*,[^.;:]{0,160})?,?\s+(?:concurr|dissent)|\W*[A-Z][A-Z'’]+,\s*(?:C\.\s*)?J\.,[^.;:]{0,120}(?:concurr|dissent)|\W*(?:concurrence|dissent)(?:ing\s+opinion)?\W*$", re.I)
_DELIVERED_RE = re.compile(r"\bdelivered\s+the\s+(?:unanimous\s+)?opinion\s+of\s+the\s+Court\b", re.I)
_HOLD_RE = re.compile(r"\b(?:we|the\s+court)\s+(?:\w+,?\s+){0,2}(?:hold|holds|conclude|concludes)\b", re.I)


def _holding(pool: list[tuple[Block, int, str, set[str]]], want: set[str]) -> tuple[list[tuple[Block, int]], int]:
    """The passage where the court states its conclusion: "We conclude ...", the sentence after it, "we hold ...".

    The sentence that decides a claim often stands right there in words of its own
    and shares few of them with the search.
    """
    best: list[tuple[Block, int]] = []
    best_s = (0, 0)
    for at, (b, i, s, toks) in enumerate(pool):
        if not _HOLD_RE.search(s):
            continue
        run = [(b, i, s, toks)]
        for x in pool[at + 1 : at + 3]:
            if x[0] is not b:
                break
            run.append(x)
        seen = set().union(*(r[3] for r in run)) & want
        score = (len(seen), sum(1 for r in run if _HOLD_RE.search(r[2])))
        if score > best_s:
            best, best_s = [(r[0], r[1]) for r in run], score
    return best, best_s[0]


def plain_holding(page: PageRecord, query: str, picks: list[tuple[Block, int]]) -> list[tuple[Block, int]]:
    """The holding alone, when its first sentence speaks to nearly every term of the claim.

    "We hold that there is no constitutional right under the Fifth Amendment to effective
    assistance of counsel in a removal proceeding" needs no further passages beside it.
    """
    want = set(_stems(cited_topic(query) or ""))
    if len(want) < 5 or not picks:
        return []
    b, i = picks[0]
    first = split_sentences(b.text)[i]
    if not _HOLD_RE.search(first) or len(want & set(_stems(first))) < 0.8 * len(want):
        return []
    # "See Coleman v. Thompson, 501 U.S. 722" sends the reader elsewhere; it decides nothing.
    return [(x, j) for x, j in picks[:3] if x is b and i <= j <= i + 2 and not (j > i and re.match(r"(?:See|Cf\.|Accord|Id\.)[\s,]", split_sentences(x.text)[j]))]


def sentences_id(picks: list[tuple[Block, int]]) -> str:
    return "sen-" + ".".join(f"{b.position}_{i}" for b, i in picks)


def render_sentences(page: PageRecord, picks: list[tuple[Block, int]]) -> str:
    return "\n".join([page.title or page.url, *(split_sentences(b.text)[i] for b, i in picks)])


def open_sentences(page: PageRecord, slice_id: str) -> tuple[list[Block], str] | None:
    if not re.fullmatch(r"sen-\d+_\d+(?:\.\d+_\d+)*", slice_id or ""):
        return None
    by_pos = {b.position: b for b in page.blocks}
    picks: list[tuple[Block, int]] = []
    for part in slice_id[4:].split("."):
        pos, i = map(int, part.split("_"))
        if pos in by_pos and i < len(split_sentences(by_pos[pos].text)):
            picks.append((by_pos[pos], i))
    return ([b for b, _ in picks], render_sentences(page, picks)) if picks else None
