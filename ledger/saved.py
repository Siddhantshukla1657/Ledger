"""Saved copies of public pages, for when the live page does not answer.

The live page always comes first. A copy is used only when the site fails or is
too slow, and only for a week. Pages behind a sign-in, local addresses and test
sites are never saved.
"""

from __future__ import annotations

import gzip
import hashlib
import ipaddress
import json
import os
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

MAX_AGE_S = 7 * 86400
FRESH_S = 3600  # a copy this young is not written again
MAX_ITEM = 30 * 1024 * 1024
MAX_TOTAL = 600 * 1024 * 1024
PASSING_FAULT = re.compile(r"^(?:timeout|http_error|deadline|empty_body|http_429|http_5\d\d)$")


def may_save(url: str) -> bool:
    p = urlparse(url)
    host = (p.hostname or "").lower()
    if p.scheme not in ("http", "https") or "." not in host or p.username or host.endswith((".local", ".localhost", ".test", ".internal", "produck.dev")):
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        return True


class SavedPages:
    def __init__(self, folder: Path) -> None:
        self.folder = folder / "pages"

    def _path(self, url: str, role: str) -> Path:
        return self.folder / (hashlib.sha256(f"{role}\n{url}".encode()).hexdigest()[:40] + ".gz")

    def age(self, url: str, role: str) -> float | None:
        """Seconds since the copy was made; None when there is none to use."""
        try:
            age = time.time() - self._path(url, role).stat().st_mtime
        except OSError:
            return None
        return age if age <= MAX_AGE_S else None

    def load(self, url: str, role: str) -> dict[str, Any] | None:
        if self.age(url, role) is None:
            return None
        try:
            with gzip.open(self._path(url, role), "rb") as f:
                head = json.loads(f.readline())
                body = f.read()
        except (OSError, EOFError, ValueError):
            return None
        if head.get("url") != url:
            return None
        raw = head.pop("raw")
        return {**head, "body": "" if raw else body.decode("utf-8", "replace"), "raw_bytes": body if raw else b""}

    def save(self, url: str, role: str, final_url: str, status: int, content_type: str, body: str, raw_bytes: bytes, rendered: bool) -> None:
        data = raw_bytes or body.encode("utf-8", "replace")
        if not data or len(data) > MAX_ITEM:
            return
        head = {"url": url, "final_url": final_url, "status_code": status, "content_type": content_type, "rendered_with_js": rendered, "raw": bool(raw_bytes)}
        path = self._path(url, role)
        tmp = path.with_suffix(f".{os.getpid()}.{time.monotonic_ns()}.tmp")
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            with gzip.open(tmp, "wb", compresslevel=1) as f:
                f.write(json.dumps(head).encode() + b"\n" + data)
            tmp.replace(path)
        except OSError:
            tmp.unlink(missing_ok=True)

    def prune(self) -> None:
        try:
            files = sorted(((p.stat().st_mtime, p.stat().st_size, p) for p in self.folder.glob("*.gz")), reverse=True)
        except OSError:
            return
        total = 0
        for made, size, p in files:
            total += size
            if total > MAX_TOTAL or time.time() - made > MAX_AGE_S:
                try:
                    p.unlink(missing_ok=True)
                except OSError:
                    pass
