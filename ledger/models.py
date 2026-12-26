"""Core data models for Ledger."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_ISO_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _normalize_iso_date(raw: str | None) -> str | None:
    if not raw:
        return None
    candidate = raw.strip()[:10]
    return candidate if _ISO_DATE_ONLY_RE.match(candidate) else None


def _trim_why(text: str, max_len: int = 300) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= max_len:
        return cleaned
    cut = cleaned[: max_len - 1]
    space = cut.rfind(" ")
    if space > max_len // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:-") + "…"


_WARNING_CODE_MAP: dict[str, str] = {
    "login_required": "login_required",
    "slice_not_found": "not_found",
    "not_found": "not_found",
    "http_404": "not_found",
    "superseded": "outdated",
    "future_dated": "outdated",
    "outdated": "outdated",
    "freshness_unmatched": "outdated",
    "hidden_removed": "injection",
    "injection_flag": "injection",
    "quoted_injection": "injection",
    "injection": "injection",
    "truncated": "partial",
    "pages_skipped": "partial",
    "page_skipped": "partial",
    "partial": "partial",
    "timeout": "partial",
    "deadline": "partial",
}


def warning_code(kind: str) -> str:
    """Map internal Ledger warning kinds to official agent-search/1 codes."""
    return _WARNING_CODE_MAP.get((kind or "").strip().lower(), "other")


def block_kind(block_type: str) -> str:
    """Map internal block types to official agent-search/1 slice kinds."""
    bt = (block_type or "").strip().lower()
    if bt == "table_row":
        return "table"
    if bt == "chart":
        return "chart"
    return "section"


def estimate_tokens(text: str) -> int:
    """Estimate nonnegative token count (~4 chars per token)."""
    return max(0, (len(text or "") + 3) // 4)


@dataclass
class WarningItem:
    """Structured warning attached to a page, block, or API reply."""

    kind: str
    detail: str

    @property
    def code(self) -> str:
        return warning_code(self.kind)

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "kind": self.kind,
            "detail": _trim_why(self.detail, 300),
        }


@dataclass
class LinkRef:
    """Outbound link or named reference extracted from a block."""

    name: str
    url: str
    off_origin: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "url": self.url, "off_origin": self.off_origin}


@dataclass
class Block:
    """Atomic citable unit extracted from a page."""

    slice_id: str
    block_type: str  # heading | paragraph | list_item | table_row
    position: int
    heading_path: list[str]
    text: str
    url: str
    title: str = ""
    table_headers: list[str] = field(default_factory=list)
    version: str | None = None
    date: str | None = None
    is_official: bool = False
    is_canonical: bool = False
    is_deprecated: bool = False
    is_future: bool = False
    links: list[LinkRef] = field(default_factory=list)
    names: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    warnings: list[WarningItem] = field(default_factory=list)
    status: str = "current"  # current | superseded | conflict | flagged

    def search_text(self) -> str:
        # Headings already contain their title in `text`; don't double-count via heading_path.
        hp = "" if self.block_type == "heading" else " ".join(self.heading_path)
        title_ctx = self.title if (self.block_type != "heading" and self.title and self.title not in hp) else ""
        parts = [
            title_ctx,
            hp,
            " ".join(self.table_headers),
            self.text,
            " ".join(self.names),
            " ".join(self.aliases),
            " ".join(l.name for l in self.links),
        ]
        return " ".join(p for p in parts if p)

    def to_outline_item(self) -> dict[str, Any]:
        preview = self.text[:140] + ("…" if len(self.text) > 140 else "")
        if self.block_type in ("heading", "table_row"):
            title = _trim_why(self.text, 150)
        elif self.heading_path and not (len(self.heading_path) == 1 and self.title and self.heading_path[0].strip().lower() == self.title.strip().lower()):
            hp_short = _trim_why(" > ".join(self.heading_path[-2:]), 40)
            title = _trim_why(f"{hp_short} — {self.text[:100]}", 150)
        else:
            title = _trim_why(self.text, 150)
        return {
            "slice_id": self.slice_id,
            "kind": block_kind(self.block_type),
            "title": title,
            "tokens": estimate_tokens(self.text),
            "type": self.block_type,
            "position": self.position,
            "heading_path": self.heading_path,
            "preview": preview,
            "status": self.status,
            "version": self.version,
            "date": _normalize_iso_date(self.date),
            "warnings": [w.to_dict() for w in self.warnings],
        }

    def to_result_block(
        self,
        score: float,
        trust: float | None = None,
        why: str | None = None,
    ) -> dict[str, Any]:
        trust_val = max(0.0, min(1.0, float(trust if trust is not None else min(1.0, score / 5.0))))
        if why is None:
            parts = []
            if self.heading_path:
                parts.append(" > ".join(self.heading_path[-2:]))
            if self.text:
                parts.append(self.text)
            why = " — ".join(parts) if parts else "Matched query terms."
        return {
            "url": self.url,
            "title": self.title or self.url,
            "date": _normalize_iso_date(self.date),
            "trust": round(trust_val, 4),
            "why": _trim_why(why, 300),
            "slice_id": self.slice_id,
            "type": self.block_type,
            "position": self.position,
            "heading_path": self.heading_path,
            "snippet": self.text,
            "score": round(score, 4),
            "status": self.status,
            "version": self.version,
            "names": self.names,
            "aliases": self.aliases,
            "links": [l.to_dict() for l in self.links],
            "warnings": [w.to_dict() for w in self.warnings],
        }


@dataclass
class PageRecord:
    """Extracted representation of one fetched page for one role."""

    url: str
    canonical_url: str
    title: str
    role: str
    version: str | None = None
    date: str | None = None
    is_official: bool = False
    is_canonical: bool = False
    is_snippet_fallback: bool = False
    rendered_with_js: bool = False
    blocks: list[Block] = field(default_factory=list)
    outbound_links: list[LinkRef] = field(default_factory=list)
    warnings: list[WarningItem] = field(default_factory=list)
    dropped_hidden_count: int = 0
    dropped_reasons: list[str] = field(default_factory=list)
    inbound_count: int = 0
