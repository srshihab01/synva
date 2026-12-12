"""Failure throttle for password-style guesses (vault unlock, etc.)."""
from __future__ import annotations

import time
from collections import defaultdict, deque


class FailureThrottle:
    """Block a key after ``limit`` failures inside ``window`` seconds."""

    def __init__(self, limit: int = 5, window: int = 300, max_keys: int = 10000) -> None:
        self.limit, self.window, self.max_keys = limit, window, max_keys
        self._fails: dict[str, deque] = defaultdict(deque)

    def _prune(self, key: str, now: float) -> deque:
        q = self._fails[key]
        while q and now - q[0] > self.window:
            q.popleft()
        return q

    def blocked(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        return len(self._prune(key, now)) >= self.limit

    def record_failure(self, key: str, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        if len(self._fails) > self.max_keys:
            self._fails.clear()
        self._prune(key, now).append(now)

    def clear(self, key: str) -> None:
        self._fails.pop(key, None)


vault_throttle = FailureThrottle(limit=5, window=300)
