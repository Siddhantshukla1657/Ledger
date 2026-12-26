"""Per-role in-memory index and access policy for /inspect and /open."""

from __future__ import annotations

from collections import defaultdict

from .discover import normalize_url
from .fetch import normalize_role
from .models import PageRecord, WarningItem


class RoleIndex:
    """Isolated in-memory page store for a single caller role."""

    def __init__(self, role: str) -> None:
        self.role = role
        self.pages: dict[str, PageRecord] = {}

    def put(self, page: PageRecord) -> None:
        key = normalize_url(page.url)
        final_key = normalize_url(page.canonical_url)
        self.pages[key] = page
        # Only register the canonical alias if not already indexed under its real URL
        if final_key != key and final_key not in self.pages:
            self.pages[final_key] = page

    def get(self, url: str) -> PageRecord | None:
        return self.pages.get(normalize_url(url))

    def all_pages(self) -> list[PageRecord]:
        # Deduplicate aliases pointing to the same PageRecord
        seen: set[int] = set()
        unique: list[PageRecord] = []
        for page in self.pages.values():
            pid = id(page)
            if pid not in seen:
                seen.add(pid)
                unique.append(page)
        return unique

    def refresh_inbound_counts(self) -> None:
        counts: dict[str, int] = defaultdict(int)
        pages = self.all_pages()
        for page in pages:
            src = normalize_url(page.url)
            for link in page.outbound_links:
                if not link.off_origin:
                    dst = normalize_url(link.url)
                    if dst != src:
                        counts[dst] += 1
        for page in pages:
            page.inbound_count = counts.get(normalize_url(page.url), 0)


class IndexStore:
    """Collection of isolated per-role indexes."""

    def __init__(self) -> None:
        self._by_role: dict[str, RoleIndex] = {}

    def for_role(self, role: str | None) -> RoleIndex:
        norm = normalize_role(role)
        idx = self._by_role.get(norm)
        if idx is None:
            idx = RoleIndex(norm)
            self._by_role[norm] = idx
        return idx

    def resolve_for_unscoped_url(self, url: str) -> tuple[PageRecord | None, list[WarningItem]]:
        """Policy from docs/architecture.md section 8 for /inspect and /open.

        1. Prefer the anonymous view if present.
        2. Else if exactly one role has indexed this URL, serve that view.
        3. Else return None with a role_ambiguous warning.
        """
        norm_url = normalize_url(url)
        anon_idx = self._by_role.get("anonymous")
        if anon_idx and (page := anon_idx.get(norm_url)) is not None:
            return page, []

        matches: list[tuple[str, PageRecord]] = []
        for role_name, idx in self._by_role.items():
            if role_name == "anonymous":
                continue
            page = idx.get(norm_url)
            if page is not None:
                matches.append((role_name, page))

        if len(matches) == 1:
            return matches[0][1], [
                WarningItem(
                    kind="role_inferred",
                    detail="Served from the only role that indexed this URL; confirm caller role semantics.",
                )
            ]
        if len(matches) > 1:
            sigs = {
                (p.title, tuple((b.slice_id, b.text) for b in p.blocks))
                for _, p in matches
            }
            if len(sigs) == 1:
                return matches[0][1], []
            return None, [
                WarningItem(
                    kind="role_ambiguous",
                    detail="Multiple roles hold this URL and no role was sent on this endpoint.",
                )
            ]
        return None, []
