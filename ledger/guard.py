"""Deadline budgets, byte caps, and contract-safe JSON shaping."""

from __future__ import annotations

import json
import time
from typing import Any


class Deadline:
    """Monotonic deadline tracker for a single API request."""

    def __init__(self, timeout_s: float) -> None:
        self.timeout_s = max(0.2, timeout_s)
        self.started = time.monotonic()
        self.ends_at = self.started + self.timeout_s

    def remaining(self) -> float:
        return max(0.0, self.ends_at - time.monotonic())

    def expired(self) -> bool:
        return time.monotonic() >= self.ends_at

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)


def json_byte_length(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def ensure_no_error_field(payload: dict[str, Any]) -> dict[str, Any]:
    """Never emit a top-level `error` key (forbidden by agent-search/1)."""
    payload.pop("error", None)
    return payload


def cap_find_response(payload: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    """Trim lowest-ranked results until payload fits within max_bytes."""
    ensure_no_error_field(payload)
    results = list(payload.get("results", []))[:10]
    for item in results:
        if isinstance(item, dict):
            if "why" in item and isinstance(item["why"], str) and len(item["why"]) > 300:
                item["why"] = item["why"][:299].rstrip() + "…"
            if "trust" in item and isinstance(item["trust"], (int, float)):
                item["trust"] = round(max(0.0, min(1.0, float(item["trust"]))), 4)
    payload["results"] = results
    while json_byte_length(payload) > max_bytes and results:
        results.pop()
    if json_byte_length(payload) > max_bytes:
        payload["warnings"] = list(payload.get("warnings", []))[:3]
    return payload


def cap_inspect_response(payload: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    """Trim outline items from the end until payload fits within max_bytes."""
    ensure_no_error_field(payload)
    outline = list(payload.get("outline", []))
    payload["outline"] = outline
    trimmed = False
    while json_byte_length(payload) > max_bytes and outline:
        outline.pop()
        trimmed = True
    if trimmed:
        warnings = list(payload.get("warnings", []))
        warnings.append(
            {
                "code": "partial",
                "kind": "truncated",
                "detail": "Outline trimmed to fit the 64 KB response limit.",
            }
        )
        payload["warnings"] = warnings
        while json_byte_length(payload) > max_bytes and outline:
            outline.pop()
    return payload


def cap_open_response(payload: dict[str, Any], max_bytes: int) -> dict[str, Any]:
    """Safely truncate oversized block content to fit within max_bytes."""
    ensure_no_error_field(payload)
    if json_byte_length(payload) <= max_bytes:
        return payload
    content = str(payload.get("content", ""))
    warnings = list(payload.get("warnings", []))
    warnings.append(
        {
            "code": "partial",
            "kind": "truncated",
            "detail": "Block content trimmed at a safe boundary to fit the 256 KB limit.",
        }
    )
    payload["warnings"] = warnings
    lo, hi = 0, len(content)
    best = ""
    while lo <= hi:
        mid = (lo + hi) // 2
        payload["content"] = content[:mid]
        if json_byte_length(payload) <= max_bytes:
            best = content[:mid]
            lo = mid + 1
        else:
            hi = mid - 1
    # Prefer cutting on a whitespace boundary when reasonable
    if best and len(best) > 64:
        cut = max(best.rfind("\n"), best.rfind(" "))
        if cut > int(len(best) * 0.8):
            best = best[:cut].rstrip()
    payload["content"] = best
    return payload
