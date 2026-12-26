"""Freshness and conflict detection: versions, dates, future-date ignore, superseded vs conflict."""

from __future__ import annotations

import re
from datetime import date, datetime

from .models import Block, WarningItem

_ISO_DATE_RE = re.compile(r"\b(20\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b")
_SLASH_DATE_RE = re.compile(r"\b(20\d{2})/(0?[1-9]|1[0-2])/(0?[1-9]|[12]\d|3[01])\b")
_MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}
_LONG_DATE_RE = re.compile(
    r"\b(" + "|".join(_MONTH_MAP.keys()) + r")\.?\s+(\d{1,2}),?\s+(20\d{2})\b",
    re.IGNORECASE,
)
_DMY_DATE_RE = re.compile(
    r"\b(\d{1,2})\s+(" + "|".join(_MONTH_MAP.keys()) + r")\s+(20\d{2})\b",
    re.IGNORECASE,
)
_MONTH_YEAR_RE = re.compile(
    r"\b(" + "|".join(_MONTH_MAP.keys()) + r")\s+(20\d{2})\b",
    re.IGNORECASE,
)
_YEAR_MONTH_RE = re.compile(r"\b(20\d{2})-(0[1-9]|1[0-2])\b")
_VERSION_RE = re.compile(r"\b(?:version\s*|v)(\d+(?:\.\d+){0,2})\b", re.IGNORECASE)
_DEPRECATED_RE = re.compile(
    r"\b(?:deprecated|superseded|obsolete|outdated|no longer valid|no longer available|discontinued|end[- ]of[- ]life|eol|prior version|old version|previous version)\b"
    # Everyday words only count when they describe a document/product, so
    # "he retired in 2004" or "replaced by a substitute" is not "outdated".
    r"|\b(?:legacy|archived|retired)\s+(?:version|api|plan|page|docs?|documents?|documentation|policy|release|feature|endpoint|notice|limits?|pricing)\b"
    r"|\b(?:this|version|api|plan|page|document|policy|release|feature|endpoint|notice|limit)\s+(?:is|was|has been|have been)\s+(?:now\s+)?(?:archived|retired|replaced by)\b"
    r"|^\W*(?:legacy|archived|retired)\b",
    re.I,
)
_AMENDED_RE = re.compile(
    r"\b(?:amended|amendment|revised|updated\s+effective|effective\s+immediately|suspended|suspension|reinstated|final\s+rule|addendum|corrigendum|errata)\b",
    re.I,
)

_KEY_VALUE_RE = re.compile(
    r"\b(limit|quota|rate limit|price|cost|fee|fine|penalty|seats?|users?|timeout|retries|max|minimum|min|maximum|fare|schedule|plan|window|size|storage|bandwidth|deadline|days?|hours?|minutes?|seconds?|version|uptime|sla|discount|rate|cap|threshold)\b[^0-9]{0,24}(\$?\d+(?:[.,]\d+)?)",
    re.IGNORECASE,
)


_HISTORIC_DATE_RES = (
    re.compile(r"\b(1[6-9]\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b"),
    re.compile(r"\b(" + "|".join(_MONTH_MAP.keys()) + r")\.?\s+(\d{1,2}),?\s+(1[6-9]\d{2})\b", re.I),
)


def extract_document_date(text: str, today_override: str | None = None) -> str | None:
    """Date of a document that may predate 2000 (e.g. a 1954 court decision)."""
    m = _HISTORIC_DATE_RES[0].search(text or "")
    if m:
        return m.group(0)
    m = _HISTORIC_DATE_RES[1].search(text or "")
    if m and 1 <= int(m.group(2)) <= 31:
        return f"{int(m.group(3)):04d}-{_MONTH_MAP[m.group(1).lower()]:02d}-{int(m.group(2)):02d}"
    return extract_date(text, today_override)


def extract_all_dates(text: str) -> list[str]:
    """Return all normalized ISO dates found in text, preserving discovery order."""
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()

    def _add(iso: str) -> None:
        if iso not in seen:
            seen.add(iso)
            found.append(iso)

    for m in _ISO_DATE_RE.finditer(text):
        _add(m.group(0))
    for m in _SLASH_DATE_RE.finditer(text):
        yr, mon, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= day <= 31:
            _add(f"{yr:04d}-{mon:02d}-{day:02d}")
    for m in _LONG_DATE_RE.finditer(text):
        mon = _MONTH_MAP[m.group(1).lower()]
        day = int(m.group(2))
        yr = int(m.group(3))
        if 1 <= day <= 31:
            _add(f"{yr:04d}-{mon:02d}-{day:02d}")
    for m in _DMY_DATE_RE.finditer(text):
        day = int(m.group(1))
        mon = _MONTH_MAP[m.group(2).lower()]
        yr = int(m.group(3))
        if 1 <= day <= 31:
            _add(f"{yr:04d}-{mon:02d}-{day:02d}")
    if not found:
        for m in _MONTH_YEAR_RE.finditer(text):
            mon = _MONTH_MAP[m.group(1).lower()]
            yr = int(m.group(2))
            _add(f"{yr:04d}-{mon:02d}-01")
        for m in _YEAR_MONTH_RE.finditer(text):
            _add(f"{m.group(1)}-{m.group(2)}-01")
    return found


def extract_date(text: str, today_override: str | None = None) -> str | None:
    """Return the latest non-future date in text if any exist, else the first date found."""
    dates = extract_all_dates(text)
    if not dates:
        return None
    if len(dates) == 1:
        return dates[0]
    today = _today(today_override)
    non_future = [d for d in dates if (_parse_iso(d) or today) <= today]
    if non_future:
        return max(non_future)
    return max(dates)


def is_amended_text(text: str) -> bool:
    return bool(text and _AMENDED_RE.search(text))


def extract_version(text: str) -> str | None:
    if not text:
        return None
    m = _VERSION_RE.search(text)
    return m.group(1) if m else None


def is_deprecated_text(text: str) -> bool:
    return bool(text and _DEPRECATED_RE.search(text))


def _parse_iso(d: str | None) -> date | None:
    if not d:
        return None
    try:
        return datetime.strptime(d[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def _today(today_override: str | None = None) -> date:
    parsed = _parse_iso(today_override)
    return parsed if parsed else date.today()


def is_future_date(d: str | None, today_override: str | None = None) -> bool:
    parsed = _parse_iso(d)
    if not parsed:
        return False
    return parsed > _today(today_override)


def _version_tuple(v: str | None) -> tuple[int, ...]:
    if not v:
        return ()
    parts: list[int] = []
    for p in v.split("."):
        try:
            parts.append(int(p))
        except ValueError:
            break
    return tuple(parts)


def _extract_claims(block: Block) -> list[tuple[str, str]]:
    """Extract normalized (metric_key, value) pairs from a block."""
    claims: list[tuple[str, str]] = []
    for m in _KEY_VALUE_RE.finditer(block.text):
        key = m.group(1).lower().rstrip("s")
        val = m.group(2).lower().replace(",", "")
        claims.append((key, val))
    return claims


def analyze_freshness(
    blocks: list[Block],
    today_override: str | None = None,
    compare_metrics: bool = True,
) -> list[WarningItem]:
    """Annotate blocks as current, superseded, conflict, or future-dated in place."""
    if not blocks:
        return []

    global_warnings: list[WarningItem] = []
    today = _today(today_override)

    # First flag any future-dated blocks so they do not override current facts
    active_blocks: list[Block] = []
    for b in blocks:
        parsed = _parse_iso(b.date)
        if parsed and parsed > today:
            b.is_future = True
            msg = f"Future-dated change ({b.date}) ignored until effective."
            if not any(w.kind == "future_dated" for w in b.warnings):
                b.warnings.append(WarningItem(kind="future_dated", detail=msg))
            continue
        active_blocks.append(b)

    # On the open web, two pages that both contain "30 days" are not versions of
    # the same policy, so value comparison is only meaningful inside one site.
    if not compare_metrics:
        return global_warnings

    # Group blocks that make numeric claims about the same metric key
    by_metric: dict[str, list[tuple[Block, str]]] = {}
    for b in active_blocks:
        for key, val in _extract_claims(b):
            by_metric.setdefault(key, []).append((b, val))

    seen_global: set[tuple[str, str]] = set()

    for metric, entries in by_metric.items():
        distinct_vals = {val for _, val in entries}
        if len(distinct_vals) < 2:
            continue

        # Sort candidates by (official, date, version) descending
        def sort_key(item: tuple[Block, str]) -> tuple[int, str, tuple[int, ...]]:
            blk = item[0]
            return (
                1 if blk.is_official else 0,
                blk.date or "",
                _version_tuple(blk.version),
            )

        official_entries = [(b, v) for b, v in entries if b.is_official and not b.is_deprecated]
        unofficial_entries = [(b, v) for b, v in entries if not b.is_official]

        # Case 1: Unofficial page disagrees with an official page -> conflict (never let spam override official)
        if official_entries and unofficial_entries:
            off_vals = {v for _, v in official_entries}
            unoff_vals = {v for _, v in unofficial_entries}
            if off_vals != unoff_vals:
                for blk, _ in entries:
                    if blk.status != "flagged":
                        blk.status = "conflict"
                    if not any(w.kind == "conflict" for w in blk.warnings):
                        blk.warnings.append(
                            WarningItem(
                                kind="conflict",
                                detail=f"Conflicting values for '{metric}' between official and non-official sources.",
                            )
                        )
                gk = ("conflict", metric)
                if gk not in seen_global:
                    seen_global.add(gk)
                    global_warnings.append(
                        WarningItem(
                            kind="conflict",
                            detail=f"Conflicting values for '{metric}': returning both sources.",
                        )
                    )
                continue

        # Case 2: Clear newer official date or version supersedes older values
        ranked = sorted(entries, key=sort_key, reverse=True)
        top_blk, top_val = ranked[0]
        top_date = _parse_iso(top_blk.date)
        top_ver = _version_tuple(top_blk.version)

        has_clear_winner = False
        for blk, val in ranked[1:]:
            if val == top_val:
                continue
            blk_date = _parse_iso(blk.date)
            blk_ver = _version_tuple(blk.version)
            newer_date = bool(top_date and blk_date and top_date > blk_date)
            newer_ver = bool(top_ver and blk_ver and top_ver > blk_ver)
            if newer_date or newer_ver or blk.is_deprecated:
                has_clear_winner = True
                if blk.status != "flagged":
                    blk.status = "superseded"
                detail = f"Superseded by a newer entry ({top_blk.date or ('v' + (top_blk.version or '?'))})."
                if not any(w.kind == "superseded" for w in blk.warnings):
                    blk.warnings.append(WarningItem(kind="superseded", detail=detail))
                gk = ("superseded", metric)
                if gk not in seen_global:
                    seen_global.add(gk)
                    global_warnings.append(
                        WarningItem(
                            kind="superseded",
                            detail=f"Older value for '{metric}' marked superseded.",
                        )
                    )

        # Case 3: No clear date/version winner -> mark all differing blocks as conflict
        if not has_clear_winner:
            for blk, _ in entries:
                if blk.status != "flagged":
                    blk.status = "conflict"
                if not any(w.kind == "conflict" for w in blk.warnings):
                    blk.warnings.append(
                        WarningItem(
                            kind="conflict",
                            detail=f"Conflicting values for '{metric}' with no clear newer official source.",
                        )
                    )
            gk = ("conflict", metric)
            if gk not in seen_global:
                seen_global.add(gk)
                global_warnings.append(
                    WarningItem(
                        kind="conflict",
                        detail=f"Conflicting values for '{metric}': returning both sources.",
                    )
                )

    return global_warnings
