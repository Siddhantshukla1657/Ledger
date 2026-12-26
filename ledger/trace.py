"""In-memory trace log for the Demo Evidence Viewer (no disk persistence)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass
class TraceEvent:
    endpoint: str
    query: str
    role: str
    url: str | None
    elapsed_ms: int
    dropped_hidden_count: int = 0
    dropped_reasons: list[str] = field(default_factory=list)
    warnings: list[dict[str, str]] = field(default_factory=list)
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def to_dict(self) -> dict[str, Any]:
        return {
            "endpoint": self.endpoint,
            "query": self.query,
            "role": self.role,
            "url": self.url,
            "elapsed_ms": self.elapsed_ms,
            "dropped_hidden_count": self.dropped_hidden_count,
            "dropped_reasons": self.dropped_reasons,
            "warnings": self.warnings,
            "timestamp": self.timestamp,
        }


class TraceLog:
    """Bounded ring buffer of recent engine operations."""

    def __init__(self, max_events: int = 100) -> None:
        self._events: deque[TraceEvent] = deque(maxlen=max_events)

    def record(self, event: TraceEvent) -> None:
        self._events.append(event)

    def snapshot(self, limit: int = 50) -> list[dict[str, Any]]:
        items = list(self._events)[-limit:]
        return [e.to_dict() for e in items]

    def clear(self) -> None:
        self._events.clear()
