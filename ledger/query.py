"""Turn an agent's question into the words that should drive retrieval.

Benchmark-style questions carry instructions ("Answer in millions"), exclusions
("not the goodwill note") and citations next to the thing being asked. Treating
all of it as keywords ranks the excluded section or a cover page first.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache

from .fresh import extract_all_dates

_CLAIM_RE = re.compile(r"\b(?:cites?|claim)\b.*?[\"“]([^\"”]{15,})[\"”]", re.I | re.S)
_ABOUT_RE = re.compile(r"\bopinion\s+about\s+(.+?)[.?]?\s*$", re.I | re.S)
_NEGATED_RE = re.compile(
    r"[,(]?\s*\b(?:but\s+not|not\s+(?:only\s+)?(?:the|a|an|only|in|from|its|either|just)\b|not\s+(?=[A-Z])|rather\s+than|instead\s+of"
    r"|(?:do\s+not|don['’]t)\s+(?:use|substitute|include|count)|as\s+distinct\s+from|excluding)\b[^.;?]*",
)
_INSTRUCTION_RE = re.compile(
    r"^\s*(?:answer\b|label\b|cite\b|report\s+each\b|give\s+both\s+dates\b|give\s+the\s+newest\s+date\b|then\s+answer\b|call\s+find\b)", re.I
)
_AS_OF_RE = re.compile(r"\b[Aa]s\s+of\s+([A-Z][a-z]+\.?\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+[A-Z][a-z]+\s+\d{4}|\d{4}-\d{2}-\d{2})")
_WANTS_DATE_RE = re.compile(r"\b(?:when|what\s+dates?|which\s+dates?|both\s+dates|on\s+what\s+date|release\s+dates?)\b", re.I)
_STATEMENT_RE = re.compile(
    r"\b(balance\s+sheets?|statements?\s+of\s+(?:financial\s+position|operations|income|cash\s+flows)|income\s+statements?)\b", re.I
)
_TABLE_RE = re.compile(r"\b(?:tables?|columns?|rows?|standings|rankings|10-?K|annual\s+report|registry|MIBenum|storage\s+sizes?|census|medals?|by\s+(?:province|state|country|nation)|goals\s+(?:for|against))\b", re.I)
_TEST_RE = re.compile(r"\b(?:real\s+tests?|tested|benchmark(?:ed|s)?|measured|measurements?|evidence|proof)\b", re.I)
_FILING_WORDS_RE = re.compile(
    r"\b(?:per|from|form|10-?[kq]|annual\s+reports?|fiscal\s+year|fy\s*\d{2,4}|inc|corp|corporation|company|co|consolidated)\b\.?", re.I
)


@dataclass(frozen=True)
class QueryPlan:
    raw: str
    core: str
    negated: str = ""
    is_claim: bool = False
    wants_table: bool = False
    wants_dates: bool = False
    wants_test: bool = False
    statement: str = ""
    as_of: date | None = field(default=None)


@lru_cache(maxsize=512)
def plan_query(query: str) -> QueryPlan:
    raw = " ".join((query or "").split())
    m = _CLAIM_RE.search(raw)
    if m:
        about = _ABOUT_RE.search(raw[m.end():])
        core = m.group(1) + (" " + about.group(1) if about else "")
        return QueryPlan(raw=raw, core=core, is_claim=True)

    negated: list[str] = []

    def _cut(mm: re.Match[str]) -> str:
        negated.append(mm.group(0))
        return " "

    kept: list[str] = []
    for sentence in re.split(r"(?<=[.?!;])\s+(?=[A-Z])", raw):
        if _INSTRUCTION_RE.match(sentence):
            continue
        kept.append(_NEGATED_RE.sub(_cut, sentence))
    core = " ".join(" ".join(kept).split())
    if len(core.split()) < 3:
        core, negated = raw, []

    statement = ""
    sm = _STATEMENT_RE.search(core)
    if sm:
        statement = sm.group(1).lower()
        trimmed = " ".join(_FILING_WORDS_RE.sub(" ", core).split())
        core = trimmed if len(trimmed.split()) >= 3 else core

    as_of = None
    am = _AS_OF_RE.search(raw)
    if am:
        found = extract_all_dates(am.group(1))
        if found:
            try:
                as_of = date.fromisoformat(found[0])
            except ValueError:
                as_of = None
    return QueryPlan(
        raw=raw,
        core=core,
        negated=" ".join(negated),
        wants_table=bool(statement or _TABLE_RE.search(core)),
        wants_dates=bool(_WANTS_DATE_RE.search(raw)),
        wants_test=bool(_TEST_RE.search(raw)),
        statement=statement,
        as_of=as_of,
    )
