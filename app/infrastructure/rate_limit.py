"""Counting what one caller has done lately, so it can be stopped.

**What this defends against.** Not a determined attacker with a botnet -- that
is a job for whatever sits in front of this server -- but the two things that
actually happen to an application like this one. Somebody discovers that
``POST /api/resumes`` costs a model call and a LaTeX compilation and calls it in
a loop, and the month ends with a bill. And somebody points a credential
stuffer at ``POST /auth/login`` and works through a list. Both are ordinary,
both are cheap to run, and neither needs any skill at all.

**Fixed windows, not a sliding log.** The old implementation kept every
timestamp per key, which is exact and is also unbounded memory keyed on
something the caller chooses -- a slow way to be knocked over by the traffic it
was added to survive. A fixed window is one integer per key per window: it lets
through at most twice the ceiling across a window boundary, and that is a price
worth paying for a counter that cannot grow.

**Two adapters, and the choice is the deployment's.**

``RedisRateLimiter``  the real one. The count is shared, so two gunicorn workers
                      enforce one ceiling rather than two, and it survives a
                      restart -- which matters, because a restart is exactly
                      when somebody hammering the door gets a free round.
``InMemoryRateLimiter`` the fallback: a laptop, a test, a deployment with no
                      Redis. Honest about being per-process.

**It fails open.** If Redis is unreachable the request is allowed, and that is
deliberate: this is a ceiling on abuse, not an authorisation check, and a broken
counter must not become an outage for everybody. The failure is logged once per
window rather than per request, because a Redis that is down would otherwise
produce one log line per request -- which is its own denial of service.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict

from ..domain.ports import RateLimitVerdict

log = logging.getLogger(__name__)

#: How many distinct keys the in-memory limiter will track.
#:
#: The key is an IP address or an account id, so the number of them is chosen by
#: whoever is calling -- which makes an unbounded dictionary a way to run this
#: process out of memory by rotating source addresses. Oldest evicted first: the
#: eviction is itself an amnesty, so the ceiling has to be large enough that it
#: only happens under an attack that Redis should be handling anyway.
MAX_TRACKED_KEYS = 100_000

#: How often a Redis that is refusing connections is allowed to say so.
FAILURE_LOG_SECONDS = 60


def _window_start(now: float, window_seconds: int) -> int:
    return int(now // window_seconds) * window_seconds


class InMemoryRateLimiter:
    """Fixed windows in process memory. One process, one count."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # Ordered so the oldest key is the one evicted, which is the closest
        # thing to "least useful" available without paying for real LRU.
        self._counts: OrderedDict[tuple[str, int], int] = OrderedDict()

    def hit(self, key: str, limit: int, window_seconds: int) -> RateLimitVerdict:
        if limit <= 0:
            return RateLimitVerdict(allowed=True, limit=limit, remaining=-1, retry_after=0)

        now = time.time()
        start = _window_start(now, window_seconds)
        retry_after = max(1, int(start + window_seconds - now))
        slot = (key, start)

        with self._lock:
            self._forget_old_windows(start)

            used = self._counts.get(slot, 0) + 1
            self._counts[slot] = used
            self._counts.move_to_end(slot)

            while len(self._counts) > MAX_TRACKED_KEYS:
                self._counts.popitem(last=False)

        return RateLimitVerdict(
            allowed=used <= limit,
            limit=limit,
            remaining=max(0, limit - used),
            retry_after=retry_after if used > limit else 0,
        )

    def _forget_old_windows(self, start: int) -> None:
        """Drop counts for windows that have closed.

        Called under the lock, and only cheap because the dictionary is ordered
        by last use: the stale entries collect at the front.
        """
        while self._counts:
            (_, window), _count = next(iter(self._counts.items()))

            if window >= start:
                return

            self._counts.popitem(last=False)


class RedisRateLimiter:
    """Fixed windows in Redis, so every process enforces the same ceiling.

    ``INCR`` then ``EXPIRE``, pipelined, which is the whole algorithm. ``INCR``
    on a missing key creates it at 1, so the first hit of a window and the
    hundredth are the same operation, and the expiry is set every time rather
    than only on creation -- one extra command against the alternative, which is
    a key that outlives its window when the ``EXPIRE`` lands on a lost
    connection and then never lets that caller through again.
    """

    def __init__(self, client: object, prefix: str = 'ratelimit') -> None:
        self._client = client
        self._prefix = prefix
        self._complained_at = 0.0

    def hit(self, key: str, limit: int, window_seconds: int) -> RateLimitVerdict:
        if limit <= 0:
            return RateLimitVerdict(allowed=True, limit=limit, remaining=-1, retry_after=0)

        now = time.time()
        start = _window_start(now, window_seconds)
        retry_after = max(1, int(start + window_seconds - now))
        slot = f'{self._prefix}:{key}:{start}'

        try:
            pipeline = self._client.pipeline()  # type: ignore[attr-defined]
            pipeline.incr(slot)
            # Twice the window, so a key is still readable while the next window
            # opens and nothing depends on the two clocks agreeing to the second.
            pipeline.expire(slot, window_seconds * 2)
            used = int(pipeline.execute()[0])
        except Exception as failure:  # noqa: BLE001 -- see the module docstring
            self._complain(failure)

            return RateLimitVerdict(allowed=True, limit=limit, remaining=-1, retry_after=0)

        return RateLimitVerdict(
            allowed=used <= limit,
            limit=limit,
            remaining=max(0, limit - used),
            retry_after=retry_after if used > limit else 0,
        )

    def _complain(self, failure: Exception) -> None:
        """Say it once a minute, not once a request."""
        now = time.monotonic()

        if now - self._complained_at < FAILURE_LOG_SECONDS:
            return

        self._complained_at = now
        log.warning(
            'The rate limiter cannot reach Redis and is allowing everything through: %s',
            failure,
        )


#: Asks for the in-process limiter by name.
#:
#: Empty would do the same, except that an empty environment variable reads as
#: "unset" and falls back to the default -- so there has to be a value that
#: means *this* rather than nothing. The test suite uses it: pointed at the
#: developer\'s Redis, the counts would outlive the test that made them and the
#: suite would pass or fail depending on the order it ran in.
IN_MEMORY = 'memory'


def build_rate_limiter(url: str) -> InMemoryRateLimiter | RedisRateLimiter:
    """The limiter this deployment can honestly run.

    Redis when there is one and the library is installed, memory otherwise. It
    says which at boot: a ceiling that is quietly per-process is the kind of
    thing somebody discovers from a bill.
    """
    if not url or url == IN_MEMORY:
        log.info('No Redis for rate limiting: counting in this process only.')

        return InMemoryRateLimiter()

    try:
        import redis  # noqa: PLC0415 -- optional, and only needed on this path

        client = redis.Redis.from_url(url, socket_timeout=0.25, socket_connect_timeout=0.25)
        client.ping()
    except Exception as failure:  # noqa: BLE001
        log.warning(
            'Rate limiting falls back to this process only, which multiplies every '
            'ceiling by the number of workers: %s',
            failure,
        )

        return InMemoryRateLimiter()

    log.info('Rate limiting counts in Redis, shared across workers.')

    return RedisRateLimiter(client)


__all__ = [
    'IN_MEMORY',
    'InMemoryRateLimiter',
    'RedisRateLimiter',
    'build_rate_limiter',
]
