"""Fixed-window rate limiter keyed by arbitrary strings (IP, email, user id).

In-memory, so limits are per process. Fine for a single Render instance; move the
counters to Redis/Postgres before scaling horizontally.
"""

import threading
import time

from app.core.errors import AppError


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, tuple[float, int]] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int, window_seconds: int) -> None:
        now = time.monotonic()
        with self._lock:
            started, count = self._hits.get(key, (now, 0))
            if now - started >= window_seconds:
                started, count = now, 0
            count += 1
            self._hits[key] = (started, count)
            if len(self._hits) > 50_000:
                self._evict(now)
        if count > limit:
            retry_after = max(1, int(window_seconds - (now - started)))
            raise AppError(
                429,
                "RATE_LIMITED",
                "Too many requests. Try again later.",
                {"retry_after_seconds": retry_after},
                headers={"Retry-After": str(retry_after)},
            )

    def _evict(self, now: float, max_age: int = 3600) -> None:
        for key in [k for k, (s, _) in self._hits.items() if now - s > max_age]:
            del self._hits[key]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = RateLimiter()

MINUTE = 60
HOUR = 3600
