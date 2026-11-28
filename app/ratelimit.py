"""In-memory fixed-window rate limiting.

The app runs as a single process (one uvicorn worker), so counters live in a dict. With several
instances each one counts on its own; put a shared store behind `RateLimiter` if you scale out.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

MAX_KEYS = 50_000


@dataclass(frozen=True, slots=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    retry_after: int


class RateLimiter:
    def __init__(self, *, window_seconds: int = 60, clock: Callable[[], float] = time.time) -> None:
        self._window = window_seconds
        self._clock = clock
        self._counts: dict[tuple[str, str], tuple[int, int]] = {}  # key -> (window, count)

    def hit(self, bucket: str, subject: str, limit: int) -> RateLimitResult:
        now = self._clock()
        window = int(now // self._window)
        key = (bucket, subject)
        stored = self._counts.get(key)
        count = stored[1] + 1 if stored and stored[0] == window else 1
        if len(self._counts) >= MAX_KEYS and key not in self._counts:
            self._prune(window)
        self._counts[key] = (window, count)
        allowed = count <= limit
        reset_in = max(1, int((window + 1) * self._window - now + 0.999))
        return RateLimitResult(
            allowed=allowed,
            limit=limit,
            remaining=max(0, limit - count),
            retry_after=0 if allowed else min(reset_in, self._window),
        )

    def _prune(self, window: int) -> None:
        stale = [k for k, (w, _) in self._counts.items() if w != window]
        for k in stale:
            del self._counts[k]
        if len(self._counts) >= MAX_KEYS:  # everything is current: drop the oldest half
            for k in list(self._counts)[: MAX_KEYS // 2]:
                del self._counts[k]

    def reset(self) -> None:
        self._counts.clear()

    def __len__(self) -> int:
        return len(self._counts)
