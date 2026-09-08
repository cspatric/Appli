"""Per-IP generation ceiling.

Each generation costs a model call and a compilation, so it is worth three lines
to keep an insistent refresh from turning into a bill at the end of the month.

The count lives in process memory: enough for the real usage (one person, one
tab) and it does not pay the price of a Redis just for this. With several
processes the effective ceiling multiplies by however many there are, and a
restart resets the count; if that ever matters, this is the place to change.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict

WINDOW_SECONDS = 3600


class InMemoryRateLimiter:
    """Sliding hourly window, keyed by caller."""

    def __init__(self, hourly_limit: int) -> None:
        self._hourly_limit = hourly_limit
        self._lock = threading.Lock()
        self._stamps: dict[str, list[float]] = defaultdict(list)

    def allow(self, key: str) -> bool:
        """Record the attempt and say whether it was within the ceiling."""
        if self._hourly_limit <= 0:
            return True

        now = time.monotonic()

        with self._lock:
            recent = [stamp for stamp in self._stamps[key] if now - stamp < WINDOW_SECONDS]

            if len(recent) >= self._hourly_limit:
                self._stamps[key] = recent

                return False

            recent.append(now)
            self._stamps[key] = recent

        return True
