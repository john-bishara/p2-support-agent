"""Per-client rate limit for the public demo: at most `limit` requests per client in any 60-second window."""

from __future__ import annotations

import threading
import time
from collections import deque


class RateLimiter:
    def __init__(self, limit: int, window_s: float = 60.0, max_clients: int = 10_000) -> None:
        self.limit = limit
        self.window_s = window_s
        self.max_clients = max_clients
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, client: str, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else now
        with self._lock:
            if len(self._hits) >= self.max_clients and client not in self._hits:
                self._forget_idle(t)  # bounded memory: drop clients with no recent request
            hits = self._hits.setdefault(client, deque())
            while hits and t - hits[0] >= self.window_s:
                hits.popleft()
            if len(hits) >= self.limit:
                return False
            hits.append(t)
            return True

    def _forget_idle(self, t: float) -> None:
        for key in [k for k, v in self._hits.items() if not v or t - v[-1] >= self.window_s]:
            del self._hits[key]
