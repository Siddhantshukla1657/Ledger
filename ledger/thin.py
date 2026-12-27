"""Short replies for pages the open-web search picked.

An agent pays for every character of a reply. These helpers drop what it has already
been told: a site name after the page title, a heading that repeats the title, a long
slice id. The evidence itself is never shortened here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from .models import _trim_why

TITLE_CHARS = 40  # outline title of the slice that answers
WHY_CHARS = 60  # when the first slice holds the whole answer

_LEAD_RE = re.compile(r"^(?:Relevant sections|Court's own words|Best evidence|Full page) — ")
_WIKI_RE = re.compile(r" - Wikipedia\b(?=$| · )")
_LOOKUP_RE = re.compile(r"row-|sen-|ev-[\d.]+-w$")


def plain_title(title: str, headings: Iterable[str] = ()) -> str:
    """"PEP 695 – Type Parameter Syntax | peps.python.org" -> "PEP 695 – Type Parameter Syntax".

    A page that carries the first part of its title as a heading confirms where the site name starts:
    "Go 1.24 is released! - The Go Programming Language".
    """
    title = _WIKI_RE.sub("", title or "")
    named = [h for h in headings if len(h) >= 8 and re.match(re.escape(h) + r"\s+[-–|·]\s", title)]
    if named:
        return max(named, key=len)
    head = title.split(" | ")[0].strip()
    return head if len(head) >= 8 else title


def title_fit(title: str, query: str) -> int:
    """Words of the page's name that the question uses, less those it does not."""
    asked = set(re.findall(r"\w+", (query or "").lower()))
    words = set(re.findall(r"\w+", plain_title(title).lower()))
    return 2 * len(words & asked) - len(words)


def outline_title(title: str) -> str:
    return _trim_why(_LEAD_RE.sub("", title), TITLE_CHARS)


def is_lookup(slice_id: str) -> bool:
    """Table rows, sections of a specification, and a court's holding: one question, one answer."""
    return bool(_LOOKUP_RE.match(slice_id or ""))


def content(text: str, title: str) -> str:
    """The same evidence under a short heading."""
    lines = (text or "").split("\n")
    if len(lines) < 2:
        return text
    paths = {i: m.group(1).split(" > ") for i, ln in enumerate(lines) if (m := re.fullmatch(r"\[(.+)\]", ln))}
    short = plain_title(title, [p for path in paths.values() for p in path])
    head = short + lines[0][len(title):] if title and lines[0].startswith(title) else lines[0]
    out = [_WIKI_RE.sub("", head)]
    for i, ln in enumerate(lines[1:], 1):
        if i in paths:
            path = [p for p in paths[i] if plain_title(p) != short]
            if not path:
                continue
            ln = f"[{path[-1]}]"  # "15.3.4. 203 Non-Authoritative Information" names its own place
        out.append(ln)
    return "\n".join(out)


class ShortIds:
    """"ev-107.108.109.110-w" costs more than some answers; the agent gets "s1" and hands it back."""

    def __init__(self) -> None:
        self._long: dict[tuple[str, str], str] = {}
        self._short: dict[tuple[str, str], str] = {}
        self._count: dict[str, int] = {}

    def give(self, page: str, slice_id: str) -> str:
        if len(slice_id) <= 4:
            return slice_id
        key = (page, slice_id)
        if key not in self._short:
            n = self._count[page] = self._count.get(page, 0) + 1
            self._short[key] = f"s{n}"
            self._long[(page, f"s{n}")] = slice_id
        return self._short[key]

    def alias(self, page: str, short: str, slice_id: str) -> None:
        """The same page under the address it redirected to."""
        self._long.setdefault((page, short), slice_id)

    def full(self, page: str, slice_id: str) -> str:
        return self._long.get((page, slice_id), slice_id)
